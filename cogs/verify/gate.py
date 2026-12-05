"""New-member verification: a short English test, reading questions answered by
typing (when the bank has them), then a server rules and install quiz.

Members press Start on the panel in the verification channel, and the bot opens a
private thread only they and moderators can see. Questions come one at a time, each
timed: letter buttons for multiple choice, and an ordinary message in the thread for
a typed answer. The thread is deleted a few minutes after the test. Passing grants
VERIFY_MEMBER_ROLE_ID; failing starts a cooldown that grows with each failure and
survives leaving and rejoining. Questions come from the private bank at
VERIFY_QUESTIONS_PATH, which is uploaded to the host and never committed.
Members never see which questions they got wrong, only their section scores.
"""

import asyncio
import io
import logging
import secrets
import statistics
import time
from dataclasses import dataclass, field

import discord
from discord.ext import commands, tasks

import settings

from ..utils.verify_bank import (
    LETTERS,
    MAX_TYPED_LENGTH,
    SECTIONS,
    BankError,
    Drawn,
    draw,
    load_bank,
)
from ..utils.verify_image import plain as plain_text
from ..utils.verify_image import render
from ..utils.verify_store import VerifyStore

log = logging.getLogger(__name__)

DATABASE = settings.VERIFY_QUESTIONS_PATH.parent / "state.sqlite3"
GRACE_SECONDS = 2  # allowance for network delay on each question's timer
INTRO_SECONDS = 600  # how long the Begin button waits
SECTION_NAMES = {"english": "English", "rules": "Rules and install guide", "typed": "Written answers"}
PASS_COLOUR = discord.Colour.green()
FAIL_COLOUR = discord.Colour.red()
rng = secrets.SystemRandom()


def passes(score, total, percent) -> bool:
    return total == 0 or score * 100 >= percent * total


def pass_marks() -> dict[str, int]:
    return {
        "english": settings.VERIFY_ENGLISH_PASS,
        "rules": settings.VERIFY_RULES_PASS,
        "typed": settings.VERIFY_TYPED_PASS,
    }


def question_seconds(section: str) -> int:
    return settings.VERIFY_TYPED_SECONDS if section == "typed" else settings.VERIFY_QUESTION_SECONDS


@dataclass(eq=False)
class Session:
    user_id: int
    parts: dict[str, list[Drawn]]
    section: str = "english"
    index: int = 0
    attempt_id: int = 0
    started_at: float = 0.0
    shown_at: float = 0.0
    thread: discord.Thread | None = None
    asked: int = 0  # counts questions shown, so a late button or timer is ignored
    answered: bool = True  # the question on screen has its answer (or none is shown)
    message: discord.Message | None = None  # the question on screen
    view: discord.ui.View | None = None
    timer: asyncio.Task | None = None
    results: list[dict] = field(default_factory=list)

    @property
    def current(self) -> Drawn:
        return self.parts[self.section][self.index]

    def score(self, section) -> tuple[int, int]:
        correct = sum(r["correct"] for r in self.results if r["section"] == section)
        return correct, len(self.parts[section])

    @property
    def order(self) -> list[str]:
        """The parts this test has, in the order they're asked."""
        return [section for section in SECTIONS if self.parts.get(section)]

    def title(self) -> str:
        number = self.order.index(self.section) + 1
        return f"Part {number} · {SECTION_NAMES[self.section]}"

    def seconds_left(self) -> int:
        """Longest the rest of the test can take, from the question on screen."""
        order = self.order
        here = order.index(self.section)
        total = (len(self.parts[self.section]) - self.index) * (question_seconds(self.section) + GRACE_SECONDS)
        for section in order[here + 1:]:
            total += len(self.parts[section]) * (question_seconds(section) + GRACE_SECONDS)
        return total


class StartView(discord.ui.View):
    """The persistent panel button; it keeps working across restarts."""

    def __init__(self, cog: "Verification"):
        super().__init__(timeout=None)
        self.cog = cog

    @discord.ui.button(
        label="Start verification", style=discord.ButtonStyle.success, custom_id="verify:start"
    )
    async def start(self, interaction: discord.Interaction, button: discord.ui.Button):
        await self.cog.start(interaction)


class MemberView(discord.ui.View):
    """Buttons in a member's test thread, which moderators can see but not press."""

    def __init__(self, cog: "Verification", session: Session, timeout: float | None):
        super().__init__(timeout=timeout)
        self.cog = cog
        self.session = session

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id == self.session.user_id:
            return True
        await reply(interaction, "Only the member taking this test can answer it.")
        return False


class IntroView(MemberView):
    def __init__(self, cog: "Verification", session: Session):
        super().__init__(cog, session, INTRO_SECONDS)

    @discord.ui.button(label="Begin", style=discord.ButtonStyle.primary)
    async def begin(self, interaction: discord.Interaction, button: discord.ui.Button):
        self.stop()
        await self.cog.begin(self.session, interaction)

    async def on_timeout(self):
        await self.cog.discard(self.session)


class QuestionView(MemberView):
    """A multiple-choice question's letter buttons; the session's timer ends the question."""

    def __init__(self, cog: "Verification", session: Session, drawn: Drawn):
        super().__init__(cog, session, None)
        asked = session.asked
        for index in range(len(drawn.choices)):
            button = discord.ui.Button(label=LETTERS[index], style=discord.ButtonStyle.secondary)
            button.callback = self._choose(asked, index)
            self.add_item(button)

    def _choose(self, asked, index):
        async def callback(interaction: discord.Interaction):
            await self.cog.answer(self.session, asked, interaction, index)

        return callback


async def reply(interaction: discord.Interaction, text: str):
    await interaction.response.send_message(text, ephemeral=True)


def shorten(text: str, limit: int) -> str:
    text = " ".join(text.split())
    return text if len(text) <= limit else text[: limit - 1] + "…"


def asked_line(text: str) -> str:
    """The question itself, without the passage before it."""
    lines = [line.strip() for line in text.split("\n") if line.strip() and not line.strip().startswith(">")]
    return plain_text(lines[-1] if lines else text)


def member_text(text: str) -> str:
    """Something the member typed, safe to show in an embed."""
    return f"`{text.replace('`', '') or ' '}`"


def drawn_by_id(session: Session) -> dict[str, Drawn]:
    return {drawn.question.id: drawn for part in session.parts.values() for drawn in part}


def answer_embeds(session: Session) -> list[discord.Embed]:
    """Each part's questions with the member's answers, for the moderator log."""
    drawn = drawn_by_id(session)
    embeds = []
    for section in session.order:
        results = [r for r in session.results if r["section"] == section]
        if not results:
            continue
        lines = []
        for number, result in enumerate(results, 1):
            question = drawn[result["id"]].question
            mark = "✅" if result["correct"] else "❌" if result["answered"] else "⏰"
            if "typed" in result:
                given = member_text(result["typed"])
            elif "choice" in result:
                given = discord.utils.escape_markdown(shorten(result["choice"], 120))
            else:
                given = "*no answer*"
            if "typed" in result or "choice" in result:
                if not result["answered"]:
                    given += " *(too late)*"
            line = f"{mark} **{number}.** {shorten(asked_line(question.text), 160)}\n→ {given}"
            if not result["correct"]:
                line += f" · right: {shorten(question.answer, 80)}"
            lines.append(f"{line} · {result['seconds']} s")
        score = sum(r["correct"] for r in results)
        title = f"{SECTION_NAMES[section]}: {score}/{len(session.parts[section])}"
        chunk = ""
        for line in lines:
            if len(chunk) + len(line) + 1 > 4000:
                embeds.append(discord.Embed(title=title, description=chunk, colour=settings.EMBED_COLOR))
                title, chunk = f"{SECTION_NAMES[section]} (continued)", ""
            chunk = f"{chunk}\n{line}" if chunk else line
        embeds.append(discord.Embed(title=title, description=chunk, colour=settings.EMBED_COLOR))
    return embeds


def transcript_text(session: Session) -> str:
    """The whole test as plain text: each question in full, the choices and the answers."""
    drawn = drawn_by_id(session)
    out = [f"Verification test of Discord user {session.user_id} (attempt {session.attempt_id})", ""]
    for section in session.order:
        results = [r for r in session.results if r["section"] == section]
        if not results:
            continue
        out += [f"== {SECTION_NAMES[section]} ==", ""]
        for number, result in enumerate(results, 1):
            shown = drawn[result["id"]]
            verdict = "right" if result["correct"] else "wrong" if result["answered"] else "no answer in time"
            out.append(f"{number}. [{result['id']}] {verdict}, {result['seconds']} s")
            out += ["   " + line for line in plain_text(shown.question.text).split("\n")]
            for letter, choice in zip(LETTERS, shown.choices):
                marks = []
                if choice == result.get("choice"):
                    marks.append("chosen")
                if choice == shown.question.answer:
                    marks.append("right")
                out.append(f"   {letter}. {choice}" + (f"   <- {', '.join(marks)}" if marks else ""))
            if shown.question.typed:
                out.append(f"   Typed: {result.get('typed', '(nothing)')}")
                out.append(f"   Expected: {shown.question.answer}")
            out.append("")
    return "\n".join(out)


class Verification(commands.Cog):
    def __init__(self, bot: commands.Bot):
        self.bot = bot
        self.store = VerifyStore(DATABASE)
        self.sessions: dict[int, Session] = {}
        self.bank = None
        self.granting = False

    async def cog_load(self):
        stale = self.store.interrupt_unfinished()
        if stale:
            log.info("Marked %d unfinished verification attempts as interrupted.", stale)
        # Threads of tests a restart cut off are no use: delete them now.
        self.store.expire_open_threads(int(time.time()))
        self.reload_bank()
        self.bot.add_view(StartView(self))
        self.delete_threads.start()

    async def cog_unload(self):
        self.delete_threads.cancel()
        for session in self.sessions.values():
            if session.timer is not None:
                session.timer.cancel()
        self.store.close()

    @tasks.loop(minutes=1)
    async def delete_threads(self):
        """Delete test threads whose time is up."""
        for thread_id in self.store.due_threads(int(time.time())):
            try:
                channel = self.bot.get_channel(thread_id) or await self.bot.fetch_channel(thread_id)
                await channel.delete()  # type: ignore[union-attr]
            except discord.NotFound:
                pass
            except discord.HTTPException as error:
                log.warning("Could not delete verification thread %s: %s", thread_id, error)
            self.store.forget_thread(thread_id)

    @delete_threads.before_loop
    async def before_delete_threads(self):
        await self.bot.wait_until_ready()

    async def cog_check(self, ctx):
        # Moderator commands: only in the verification server, for members who manage roles.
        return (
            ctx.guild is not None
            and ctx.guild.id == settings.VERIFY_GUILD_ID
            and isinstance(ctx.author, discord.Member)
            and ctx.author.guild_permissions.manage_roles
        )

    def reload_bank(self) -> str | None:
        """Load the bank; on error keep the previous one and return the reason."""
        try:
            bank = load_bank(settings.VERIFY_QUESTIONS_PATH)
        except BankError as error:
            log.warning("Verification question bank unavailable: %s", error)
            return str(error)
        self.bank = bank
        log.info(
            "Loaded %d English, %d rules and %d typed verification questions.",
            len(bank["english"]),
            len(bank["rules"]),
            len(bank["typed"]),
        )
        return None

    # The member's test

    async def start(self, interaction: discord.Interaction):
        member = interaction.user
        guild = interaction.guild
        if (
            guild is None
            or guild.id != settings.VERIFY_GUILD_ID
            or not isinstance(member, discord.Member)
        ):
            return await reply(interaction, "This button only works in the verification channel.")
        role = guild.get_role(settings.VERIFY_MEMBER_ROLE_ID)
        if role is None:
            log.error("Verification role %s does not exist.", settings.VERIFY_MEMBER_ROLE_ID)
            return await reply(interaction, "Verification isn't set up correctly. Please tell a moderator.")
        if role in member.roles:
            return await reply(interaction, "You're already verified.")

        record = self.store.user(member.id) or {}
        now = int(time.time())
        if record.get("blocked"):
            return await reply(
                interaction,
                "You can't take the verification test. Contact a moderator if you think this is a mistake.",
            )
        if record.get("passed_at"):
            if await self.grant(member, "Passed verification earlier"):
                return await reply(interaction, "You passed before. Welcome back!")
            return await reply(interaction, "You passed before, but I couldn't give you the role. Please tell a moderator.")
        cooldown = record.get("cooldown_until") or 0
        if cooldown > now:
            return await reply(
                interaction,
                f"You can try again <t:{cooldown}:R>. Use the time to read the rules and the install guide again.",
            )
        ready = int(member.created_at.timestamp()) + settings.VERIFY_MIN_ACCOUNT_AGE_DAYS * 86400
        if ready > now:
            return await reply(
                interaction, f"Your Discord account is too new to verify. You can start <t:{ready}:R>."
            )
        existing = self.sessions.get(member.id)
        if existing is not None:
            where = f" in {existing.thread.mention}" if existing.thread else ""
            if not existing.attempt_id:
                return await reply(interaction, f"You already have a test open{where}. Press **Begin** there.")
            ends = now + existing.seconds_left()
            return await reply(
                interaction,
                f"You already have a test open{where}. Finish it, or it will end by itself <t:{ends}:R>.",
            )
        if self.bank is None:
            return await reply(interaction, "Verification isn't available right now. Please tell a moderator.")
        channel = interaction.channel
        if not isinstance(channel, discord.TextChannel):
            return await reply(interaction, "This button only works in the verification channel.")

        session = Session(
            member.id,
            {
                "english": draw(self.bank["english"], settings.VERIFY_ENGLISH_QUESTIONS, rng),
                "rules": draw(self.bank["rules"], settings.VERIFY_RULES_QUESTIONS, rng),
                "typed": draw(self.bank.get("typed", ()), settings.VERIFY_TYPED_QUESTIONS, rng),
            },
        )
        self.sessions[member.id] = session
        await interaction.response.defer(ephemeral=True, thinking=True)
        try:
            thread = await channel.create_thread(
                name=f"Verification · {member.name}"[:100],
                type=discord.ChannelType.private_thread,
                invitable=False,
                auto_archive_duration=60,
                reason=f"Verification test for {member} ({member.id})",
            )
            self.store.add_thread(thread.id, member.id)
            session.thread = thread
            await thread.add_user(member)
        except discord.HTTPException as error:
            log.error("Could not open a verification thread for %s: %s", member.id, error)
            await self.discard(session)
            await interaction.followup.send(
                "I couldn't open your test. Please tell a moderator.", ephemeral=True
            )
            return
        marks = pass_marks()
        parts = "\n".join(
            f"**Part {number}. {SECTION_NAMES[section]}**: {len(session.parts[section])} questions, "
            f"**{question_seconds(section)} seconds** each, pass mark **{marks[section]}%**"
            + (" (you type each answer)" if section == "typed" else "")
            for number, section in enumerate(session.order, 1)
        )
        embed = discord.Embed(
            title="Verification test",
            colour=settings.EMBED_COLOR,
            description=(
                f"{parts}\n\n"
                "• This thread is private: only you and the moderators can see it.\n"
                "• Multiple-choice questions: press the letter of your answer.\n"
                "• Typed questions: send your answer here as a normal message, in a few words.\n"
                "• A question you don't answer in time counts as wrong.\n"
                "• You must pass every part. If you don't pass, you must wait before trying again, "
                "longer each time.\n\n"
                f"Read the rules and the install guide first. Press **Begin** when you're ready, "
                f"within {INTRO_SECONDS // 60} minutes."
            ),
        )
        try:
            await thread.send(
                content=member.mention,
                embed=embed,
                view=IntroView(self, session),
                allowed_mentions=discord.AllowedMentions(users=[member]),
            )
        except discord.HTTPException as error:
            log.error("Could not post in verification thread %s: %s", thread.id, error)
            await self.discard(session)
            await interaction.followup.send("I couldn't open your test. Please tell a moderator.", ephemeral=True)
            return
        await interaction.followup.send(f"Your test is ready in {thread.mention}.", ephemeral=True)

    async def discard(self, session: Session):
        """Drop a test that was never begun, and its thread."""
        if not session.attempt_id and self.sessions.get(session.user_id) is session:
            del self.sessions[session.user_id]
            if session.thread is not None:
                await self.close_thread(session.thread, 0)

    async def close_thread(self, thread: discord.Thread, keep_minutes: int):
        """Lock a test thread so nothing more is posted, and delete it later."""
        self.store.schedule_thread(thread.id, int(time.time()) + keep_minutes * 60)
        if keep_minutes:
            try:
                await thread.edit(locked=True, reason="Verification test over")
            except discord.HTTPException as error:
                log.warning("Could not lock verification thread %s: %s", thread.id, error)

    async def begin(self, session: Session, interaction: discord.Interaction):
        if self.sessions.get(session.user_id) is not session or session.attempt_id:
            await interaction.response.edit_message(view=None)
            return
        await interaction.response.edit_message(view=None)
        session.attempt_id = self.store.start_attempt(session.user_id, int(time.time()))
        session.started_at = time.monotonic()
        await self.show(session)

    async def post(self, session: Session, **fields) -> discord.Message | None:
        assert session.thread is not None
        try:
            return await session.thread.send(**fields)
        except discord.HTTPException as error:
            log.warning("Could not post in the verification thread of %s: %s", session.user_id, error)
            return None

    @staticmethod
    async def settle(message: discord.Message | None, **fields):
        """Take the buttons off an answered question."""
        if message is None:
            return
        try:
            await message.edit(view=None, **fields)
        except discord.HTTPException:
            pass

    async def picture(self, drawn: Drawn) -> discord.File | None:
        """The question drawn as a picture, or None to show it as text."""
        if not settings.VERIFY_QUESTION_IMAGES:
            return None
        try:
            png = await asyncio.to_thread(render, drawn.question.text, drawn.choices, LETTERS)
        except Exception:
            log.exception("Could not draw verification question %s; showing it as text.", drawn.question.id)
            return None
        return discord.File(io.BytesIO(png), filename="question.png")

    async def show(self, session: Session):
        drawn = session.current
        # Drawn before the timer starts, so the time it takes isn't the member's.
        picture = await self.picture(drawn)
        session.asked += 1
        view = None if drawn.question.typed else QuestionView(self, session, drawn)
        session.view = view
        deadline = int(time.time()) + question_seconds(session.section)
        if drawn.question.typed:
            how = "**Send your answer in this thread** as a normal message, in a few words, using the text."
        elif picture is not None:
            how = "Press the letter of your answer."
        else:
            how = "\n".join(f"**{LETTERS[i]}.** {choice}" for i, choice in enumerate(drawn.choices))
        question = "" if picture is not None else f"{drawn.question.text}\n\n"
        embed = discord.Embed(
            title=f"{session.title()} · "
            f"Question {session.index + 1} of {len(session.parts[session.section])}",
            description=f"{question}{how}\n\nTime runs out <t:{deadline}:R>.",
            colour=settings.EMBED_COLOR,
        )
        if picture is not None:
            embed.set_image(url="attachment://question.png")
        if drawn.question.source:
            embed.set_footer(text=drawn.question.source)
        fields = {"embed": embed, "files": [picture] if picture is not None else []}
        if view is not None:
            fields["view"] = view
        message = await self.post(session, **fields)
        if message is None:
            if self.sessions.get(session.user_id) is session:
                # The thread is gone (deleted, or the bot lost access): end the test without
                # counting it against the member.
                log.warning("Ending the verification test of %s: its thread is unreachable.", session.user_id)
                self.sessions.pop(session.user_id, None)
                self.store.finish_attempt(
                    session.attempt_id, int(time.time()), "interrupted", {}, session.results
                )
                if session.thread is not None:
                    self.store.schedule_thread(session.thread.id, int(time.time()))
            return
        session.message = message
        session.shown_at = time.monotonic()
        session.answered = False
        session.timer = asyncio.create_task(self.time_out(session, session.asked))

    async def time_out(self, session: Session, asked: int):
        await asyncio.sleep(question_seconds(session.section) + GRACE_SECONDS)
        await self.answer(session, asked, None, None)

    @commands.Cog.listener()
    async def on_message(self, message: discord.Message):
        """A typed answer: the member's message in their test thread."""
        if message.author.bot or not isinstance(message.channel, discord.Thread):
            return
        session = self.sessions.get(message.author.id)
        if (
            session is None
            or session.thread is None
            or message.channel.id != session.thread.id
            or session.answered
            or not session.current.question.typed
            or not message.content.strip()
        ):
            return
        await self.answer(session, session.asked, None, message.content.strip()[:MAX_TYPED_LENGTH])

    async def answer(
        self,
        session: Session,
        asked: int,
        interaction: discord.Interaction | None,
        response: int | str | None,
    ):
        """Record a choice's index or a typed answer, or a timeout when None, and move on."""
        if session.asked != asked or session.answered or self.sessions.get(session.user_id) is not session:
            if interaction is not None:
                await interaction.response.defer()  # a button from an old question
            return
        session.answered = True
        if session.timer is not None and session.timer is not asyncio.current_task():
            session.timer.cancel()
        session.timer = None
        if session.view is not None:
            session.view.stop()
            session.view = None
        seconds = time.monotonic() - session.shown_at
        limit = question_seconds(session.section) + GRACE_SECONDS
        answered = response is not None and seconds <= limit
        drawn = session.current
        result = {
            "id": drawn.question.id,
            "section": session.section,
            "answered": answered,
            "correct": answered and response is not None and drawn.is_correct(response),
            "seconds": round(min(seconds, limit), 1),
        }
        if isinstance(response, str):
            result["typed"] = response  # kept for moderators to review
        elif response is not None:
            result["choice"] = drawn.choices[response]
        session.results.append(result)
        # Take the buttons off the question just answered.
        if interaction is not None:
            try:
                await interaction.response.edit_message(view=None)
            except discord.HTTPException:
                pass
        elif response is None:
            await self.settle(session.message if drawn.choices else None)
            await self.post(session, content="⏰ Time's up for that question.")
        await self.advance(session)

    async def advance(self, session: Session):
        session.index += 1
        if session.index < len(session.parts[session.section]):
            return await self.show(session)
        score, total = session.score(session.section)
        if not passes(score, total, pass_marks()[session.section]):
            return await self.finish(session, passed=False)
        order = session.order
        here = order.index(session.section)
        if here + 1 < len(order):
            session.section, session.index = order[here + 1], 0
            return await self.show(session)
        await self.finish(session, passed=True)

    async def finish(self, session: Session, passed: bool):
        self.sessions.pop(session.user_id, None)
        now = int(time.time())
        order = session.order
        reached = {s: session.score(s) for s in order[: order.index(session.section) + 1]}
        self.store.finish_attempt(
            session.attempt_id, now, "passed" if passed else "failed", reached, session.results
        )
        marks = pass_marks()
        scores = [
            f"{SECTION_NAMES[s]}: **{score}/{total}** (pass mark {marks[s]}%)"
            for s, (score, total) in reached.items()
        ]
        guild = self.bot.get_guild(settings.VERIFY_GUILD_ID)
        member = guild.get_member(session.user_id) if guild else None
        granted = None
        if passed:
            self.store.record_pass(session.user_id, now)
            granted = member is not None and await self.grant(member, "Passed verification")
            embed = discord.Embed(
                title="You passed!",
                colour=PASS_COLOUR,
                description=(
                    "Welcome! The rest of the server is now open to you."
                    if granted
                    else "You passed, but I couldn't give you the member role. "
                    "The moderators have been told and will sort it out."
                ),
            )
        else:
            until = self.store.record_failure(session.user_id, now, settings.VERIFY_COOLDOWN_HOURS)
            embed = discord.Embed(
                title="You didn't pass this time",
                colour=FAIL_COLOUR,
                description=(
                    "Read the rules and the install guide again carefully. "
                    f"You can try again <t:{until}:R>."
                ),
            )
        embed.add_field(name="Your scores", value="\n".join(scores), inline=False)
        keep = settings.VERIFY_THREAD_KEEP_MINUTES
        embed.set_footer(text=f"This thread is deleted in {keep} minute{'s' if keep != 1 else ''}.")
        await self.post(session, embed=embed)
        if session.thread is not None:
            await self.close_thread(session.thread, keep)
        await self.log_attempt(session, member, passed, reached, granted)

    async def grant(self, member: discord.Member, reason: str) -> bool:
        role = member.guild.get_role(settings.VERIFY_MEMBER_ROLE_ID)
        if role is None:
            log.error("Verification role %s does not exist.", settings.VERIFY_MEMBER_ROLE_ID)
            return False
        if role in member.roles:
            return True
        try:
            await member.add_roles(role, reason=reason)
        except discord.HTTPException as error:
            log.error("Could not give %s the member role: %s", member.id, error)
            return False
        return True

    # Moderator log

    async def log_event(self, embed: discord.Embed | None = None, **fields):
        if not settings.VERIFY_LOG_CHANNEL_ID:
            return
        channel = self.bot.get_channel(settings.VERIFY_LOG_CHANNEL_ID)
        if not isinstance(channel, (discord.TextChannel, discord.Thread)):
            log.warning("Verification log channel %s not found.", settings.VERIFY_LOG_CHANNEL_ID)
            return
        if embed is not None:
            fields["embed"] = embed
        try:
            await channel.send(**fields, allowed_mentions=discord.AllowedMentions.none())
        except discord.HTTPException as error:
            log.warning("Could not post to the verification log: %s", error)

    async def log_attempt(self, session, member, passed, reached, granted):
        answered = [r["seconds"] for r in session.results if r["answered"]]
        embed = discord.Embed(
            title="Verification passed" if passed else "Verification failed",
            colour=PASS_COLOUR if passed else FAIL_COLOUR,
            description=f"<@{session.user_id}> (`{session.user_id}`)",
        )
        if member is not None:
            embed.add_field(
                name="Discord account created", value=f"<t:{int(member.created_at.timestamp())}:R>"
            )
        else:
            embed.add_field(name="Member", value="Left the server during the test")
        for section in session.order:
            score = reached.get(section)
            embed.add_field(name=SECTION_NAMES[section], value=f"{score[0]}/{score[1]}" if score else "Not reached")
        embed.add_field(name="Took", value=f"{round(time.monotonic() - session.started_at)} s")
        embed.add_field(
            name="Answer time",
            value=f"median {statistics.median(answered):.1f} s" if answered else "no answers",
        )
        embed.add_field(
            name="Timed out", value=str(sum(not r["answered"] for r in session.results))
        )
        if passed and not granted:
            embed.add_field(
                name="Role not given",
                value="Check that the bot has Manage Roles and its role is above the member role.",
                inline=False,
            )
        embed.set_footer(text="Every answer is below; the attached file has the full questions.")
        transcript = discord.File(
            io.BytesIO(transcript_text(session).encode("utf-8")),
            filename=f"verification-{session.user_id}-{session.attempt_id}.txt",
        )
        await self.log_event(embed, file=transcript)
        # The answers, one embed per part, sent in as few messages as Discord allows.
        batch, size = [], 0
        for part in answer_embeds(session):
            length = len(part)
            if batch and (size + length > 5800 or len(batch) == 10):
                await self.log_event(embeds=batch)
                batch, size = [], 0
            batch.append(part)
            size += length
        if batch:
            await self.log_event(embeds=batch)

    # Joining and leaving

    @commands.Cog.listener()
    async def on_member_join(self, member: discord.Member):
        if member.guild.id != settings.VERIFY_GUILD_ID:
            return
        record = self.store.user(member.id)
        if record is None:
            return
        self.store.set_left(member.id, None)
        if record["passed_at"] and not record["blocked"]:
            await self.grant(member, "Rejoined after passing verification")

    @commands.Cog.listener()
    async def on_member_remove(self, member: discord.Member):
        if member.guild.id == settings.VERIFY_GUILD_ID:
            self.store.set_left(member.id, int(time.time()))

    # Moderator commands: prefix only (no slash command); cog_check limits them
    # to members who manage roles in the verification server.

    @commands.group(invoke_without_command=True, description="Moderator tools for new-member verification")
    @commands.guild_only()
    async def verify(self, ctx):
        prefix = ctx.clean_prefix
        await ctx.send(
            "Verification commands:\n"
            f"`{prefix}verify panel [channel]` — post the Start button\n"
            f"`{prefix}verify status <user>` — passes, failures, cooldown and recent attempts\n"
            f"`{prefix}verify pass <member>` — verify a member without the test\n"
            f"`{prefix}verify grant-existing [confirm]` — verify everyone already in the server\n"
            f"`{prefix}verify revoke <member>` — remove a pass and the role; they can test again\n"
            f"`{prefix}verify reset <user>` — clear failures, cooldown and block\n"
            f"`{prefix}verify block <user>` — remove the role, stop them from testing and suspend their game accounts\n"
            f"`{prefix}verify reload` — reload the question bank after uploading it",
            ephemeral=True,
        )

    @verify.command(name="panel", description="Post the verification Start button")
    async def panel(self, ctx, channel: discord.TextChannel | None = None):
        target = channel or ctx.channel
        embed = discord.Embed(
            title="Verification",
            colour=settings.EMBED_COLOR,
            description=(
                "Before you can see the rest of the server, you need to pass a short test.\n\n"
                "1. Read the rules and the install guide carefully.\n"
                "2. Press **Start verification** below. The test opens in a private thread "
                "only you and the moderators can see.\n"
                "3. Answer a short English test, a few reading questions you answer by typing, "
                "then questions about the rules and the install guide. Each question is timed.\n\n"
                "If you don't pass, you can try again after a wait."
            ),
        )
        await target.send(embed=embed, view=StartView(self))
        await ctx.send(f"Posted the verification panel in {target.mention}.", ephemeral=True)

    @verify.command(name="status", description="Show a user's verification record")
    async def status(self, ctx, user: discord.User):
        record = self.store.user(user.id)
        embed = discord.Embed(title=f"Verification: {user}", colour=settings.EMBED_COLOR)
        if record is None:
            embed.description = "No verification record."
        else:
            passed = "No"
            if record["passed_at"]:
                passed = f"<t:{record['passed_at']}:f>"
                if record["passed_by"]:
                    passed += f" by <@{record['passed_by']}>"
            embed.add_field(name="Passed", value=passed)
            embed.add_field(name="Failures", value=str(record["failures"]))
            cooldown = record["cooldown_until"]
            embed.add_field(
                name="Cooldown",
                value=f"until <t:{cooldown}:f>" if cooldown and cooldown > time.time() else "None",
            )
            embed.add_field(name="Blocked", value="Yes" if record["blocked"] else "No")
            if record["left_at"]:
                embed.add_field(name="Left the server", value=f"<t:{record['left_at']}:f>")
        lines = []
        for attempt in self.store.attempts(user.id):
            line = f"<t:{attempt['started_at']}:f> — {attempt['result']}"
            if attempt["english_total"] is not None:
                line += f", English {attempt['english_score']}/{attempt['english_total']}"
            if attempt["rules_total"] is not None:
                line += f", rules {attempt['rules_score']}/{attempt['rules_total']}"
            if attempt.get("typed_total") is not None:
                line += f", typed {attempt['typed_score']}/{attempt['typed_total']}"
            lines.append(line)
        if lines:
            embed.add_field(name="Recent attempts", value="\n".join(lines), inline=False)
        await ctx.send(embed=embed, ephemeral=True, allowed_mentions=discord.AllowedMentions.none())

    @verify.command(name="pass", description="Verify a member without the test")
    async def approve(self, ctx, member: discord.Member):
        self.store.record_pass(member.id, int(time.time()), by=ctx.author.id)
        granted = await self.grant(member, f"Verified by {ctx.author}")
        await ctx.send(
            f"{member.mention} is verified."
            if granted
            else f"Recorded the pass, but couldn't give {member.mention} the role. Check the bot's role position.",
            ephemeral=True,
            allowed_mentions=discord.AllowedMentions.none(),
        )
        await self.log_event(
            discord.Embed(
                title="Verified by a moderator",
                colour=PASS_COLOUR,
                description=f"{member.mention} (`{member.id}`) by {ctx.author.mention}",
            )
        )

    @verify.command(
        name="grant-existing",
        description="Verify everyone already in the server (run once when turning verification on)",
    )
    async def grant_existing(self, ctx, confirm: bool = False):
        guild = ctx.guild
        role = guild.get_role(settings.VERIFY_MEMBER_ROLE_ID)
        if role is None:
            await ctx.send("The member role (VERIFY_MEMBER_ROLE_ID) doesn't exist.", ephemeral=True)
            return
        if self.granting:
            await ctx.send("This is already running.", ephemeral=True)
            return
        await ctx.defer(ephemeral=True)
        if not guild.chunked:
            await guild.chunk()
        # Only people here now: anyone joining while this runs takes the test.
        started = discord.utils.utcnow()
        members = [m for m in guild.members if not m.bot and (m.joined_at is None or m.joined_at <= started)]
        blocked = {m.id for m in members if (self.store.user(m.id) or {}).get("blocked")}
        todo = [m for m in members if m.id not in blocked and role not in m.roles]
        have_role = [m for m in members if m.id not in blocked and role in m.roles]
        if not confirm:
            await ctx.send(
                f"{len(todo)} members would get {role.mention}, and be recorded as verified so they "
                f"never take the test. {len(have_role)} already have the role, {len(blocked)} blocked "
                "members are skipped, and bots are left alone.\n"
                "Run it again with `confirm: True` to start. It can take a while: progress is "
                "posted in this channel.",
                ephemeral=True,
                allowed_mentions=discord.AllowedMentions.none(),
            )
            return
        self.granting = True
        try:
            now = int(time.time())
            # Members who already have the role keep it on rejoining, too.
            for member in have_role:
                if not (self.store.user(member.id) or {}).get("passed_at"):
                    self.store.record_pass(member.id, now, by=ctx.author.id)
            await ctx.send(f"Starting: {len(todo)} members to verify. Progress is below.", ephemeral=True)
            progress = await ctx.channel.send(
                f"Verifying existing members: 0/{len(todo)}…",
                allowed_mentions=discord.AllowedMentions.none(),
            )
            done = failed = 0
            stopped = None
            for index, member in enumerate(todo, 1):
                if guild.get_member(member.id) is None:
                    continue  # Left meanwhile.
                try:
                    await member.add_roles(role, reason=f"Existing member, verified by {ctx.author}")
                except discord.Forbidden:
                    stopped = "the bot isn't allowed to give the role: check Manage Roles and that its role is above the member role"
                    break
                except discord.HTTPException as error:
                    failed += 1
                    log.warning("Could not give %s the member role: %s", member.id, error)
                    continue
                self.store.record_pass(member.id, now, by=ctx.author.id)
                done += 1
                if index % 50 == 0:
                    await self.edit_progress(progress, f"Verifying existing members: {index}/{len(todo)}…")
            summary = f"Verified {done} existing members" + (f", {failed} failed (run it again to retry)" if failed else "") + "."
            if stopped:
                summary = f"Stopped after {done} members: {stopped}."
            await self.edit_progress(progress, summary)
            await self.log_event(
                discord.Embed(title="Existing members verified", colour=PASS_COLOUR, description=f"{summary} Started by {ctx.author.mention}.")
            )
        finally:
            self.granting = False

    @staticmethod
    async def edit_progress(message: discord.Message, text: str):
        try:
            await message.edit(content=text)
        except discord.HTTPException:
            pass  # Deleted or unreachable: the work goes on, and the log gets the summary.

    async def remove_role(self, guild: discord.Guild, user_id: int, reason: str) -> bool:
        member = guild.get_member(user_id)
        role = guild.get_role(settings.VERIFY_MEMBER_ROLE_ID)
        if member is None or role is None or role not in member.roles:
            return True
        try:
            await member.remove_roles(role, reason=reason)
        except discord.HTTPException as error:
            log.error("Could not remove the member role from %s: %s", user_id, error)
            return False
        return True

    @verify.command(name="revoke", description="Remove a member's pass and role; they can test again")
    async def revoke(self, ctx, member: discord.Member):
        self.store.revoke(member.id)
        removed = await self.remove_role(ctx.guild, member.id, f"Verification revoked by {ctx.author}")
        await ctx.send(
            f"Revoked {member.mention}'s verification."
            + ("" if removed else " I couldn't remove the role; check the bot's role position."),
            ephemeral=True,
            allowed_mentions=discord.AllowedMentions.none(),
        )

    @verify.command(name="reset", description="Clear a user's failures, cooldown and block")
    async def reset(self, ctx, user: discord.User):
        self.store.reset(user.id)
        accounts = self.bot.get_cog("Accounts")
        if accounts is not None and ctx.guild.get_member(user.id) is not None:
            await accounts.set_suspended(user.id, False)  # type: ignore[attr-defined]
        await ctx.send(
            f"{user.mention} can take the test again now.",
            ephemeral=True,
            allowed_mentions=discord.AllowedMentions.none(),
        )

    @verify.command(name="block", description="Remove a user's role and stop them from testing")
    async def block(self, ctx, user: discord.User):
        self.store.block(user.id)
        session = self.sessions.pop(user.id, None)
        if session is not None:
            session.answered = True
            if session.timer is not None:
                session.timer.cancel()
            if session.view is not None:
                session.view.stop()
            if session.attempt_id:
                self.store.finish_attempt(session.attempt_id, int(time.time()), "blocked", {}, session.results)
            if session.thread is not None:
                await self.close_thread(session.thread, 0)
        removed = await self.remove_role(ctx.guild, user.id, f"Verification blocked by {ctx.author}")
        accounts = self.bot.get_cog("Accounts")
        if accounts is not None:
            await accounts.set_suspended(user.id, True, "Blocked from verification")  # type: ignore[attr-defined]
        await ctx.send(
            f"Blocked {user.mention} from verification."
            + ("" if removed else " I couldn't remove the role; check the bot's role position."),
            ephemeral=True,
            allowed_mentions=discord.AllowedMentions.none(),
        )

    @verify.command(name="reload", description="Reload the question bank after uploading it")
    async def reload(self, ctx):
        error = self.reload_bank()
        if error:
            fallback = (
                "Still using the questions loaded before."
                if self.bank
                else "Verification is unavailable until this is fixed."
            )
            await ctx.send(f"Could not load the question bank: {error}\n{fallback}", ephemeral=True)
            return
        assert self.bank is not None
        english, rules, typed = (len(self.bank[s]) for s in ("english", "rules", "typed"))
        message = f"Loaded {english} English, {rules} rules and {typed} typed questions."
        if not typed:
            message += ' The test has no typed part: add a "typed" list to the bank for one.'
        if english < settings.VERIFY_ENGLISH_QUESTIONS:
            message += (
                f" Each test asks {settings.VERIFY_ENGLISH_QUESTIONS} English questions, "
                "so add more to the bank: right now everyone gets the same ones."
            )
        await ctx.send(message, ephemeral=True)


async def setup(bot):
    if not settings.VERIFY_ENABLED:
        log.info("Verification disabled; set VERIFY_GUILD_ID and VERIFY_MEMBER_ROLE_ID.")
        return
    await bot.add_cog(Verification(bot))
