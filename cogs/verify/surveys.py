"""Player surveys in Discord, rewarded with mail in the game.

Staff (Manage Server) upload a survey as a JSON file with `survey create` and put
its button in a channel with `survey post`. Verified members answer in Discord
forms, a page of up to five questions at a time. Each page is saved, so a member
can stop and go on later, also after a bot restart.

A finished survey pays its reward once per member on every game server in
SURVEY_REWARD_SERVERS, to a linked account that has entered the game; a member
with several picks one. The game server keeps its own record per member and
survey (`discord` on /cheat/mail), so asking again never pays twice. A member
without an account, or while a server is down, presses the button again later.
"""

import asyncio
import io
import json
import logging
import time

import discord
from discord.ext import commands

import settings

from ..utils.announcement_feed import DATA_ROOT
from ..utils.gm_api import GMClient, GMError
from ..utils.survey_form import DESCRIPTION, LABEL, SurveyError, pages, parse_survey, summary, to_csv
from ..utils.survey_store import SurveyStore

log = logging.getLogger(__name__)

DATABASE = DATA_ROOT / "surveys" / "surveys.sqlite3"
MAIL_PATH = "/cheat/mail"
MAX_FILE = 200_000
# Discord lets the bot change a private message for 15 minutes.
VIEW_SECONDS = 840
EXAMPLE = {
    "title": "December player survey",
    "description": "Tell us what to work on next. It takes about 2 minutes.",
    "reward": {"gem": 500, "days": 30, "title": "Survey reward", "content": "Thank you for your answers!"},
    "questions": [
        {"text": "How much do you enjoy the game right now?", "type": "scale", "from": 1, "to": 5, "low": "Not at all", "high": "Very much"},
        {"text": "What do you play most?", "type": "choice", "options": ["Raids", "Arena", "Guild content", "Story"]},
        {"text": "What should we improve?", "type": "multiple", "options": ["Balance", "New heroes", "Events", "Performance"]},
        {"text": "Anything else you want to tell us?", "type": "text", "long": True, "required": False},
    ],
}


def reward_fields(survey: dict) -> dict:
    reward = survey["reward"]
    return {
        "Title": reward["title"], "Content": reward["content"], "Gem": reward["gem"],
        "Items": ",".join(reward["items"]), "Hours": reward["days"] * 24,
    }


class PageForm(discord.ui.Modal):
    """One page of questions."""

    def __init__(self, cog: "Surveys", record: dict, page: int):
        super().__init__(title=record["survey"]["title"][:45])
        self.cog, self.record, self.page = cog, record, page
        self.fields: dict[int, discord.ui.Select | discord.ui.TextInput] = {}
        for index in pages(record["survey"])[page]:
            question = record["survey"]["questions"][index]
            text, required = question["text"], question["required"]
            if question["type"] == "text":
                field = discord.ui.TextInput(
                    style=discord.TextStyle.paragraph if question["long"] else discord.TextStyle.short,
                    required=required, max_length=2000 if question["long"] else 200,
                )
            else:
                field = discord.ui.Select(
                    # Values are positions: an option's text is only for people.
                    options=[discord.SelectOption(label=o, value=str(n)) for n, o in enumerate(question["options"])],
                    min_values=int(required),
                    max_values=len(question["options"]) if question["type"] == "multiple" else 1,
                    required=required,
                    placeholder="Pick one or more" if question["type"] == "multiple" else "Pick one",
                )
            self.fields[index] = field
            description = None
            if len(text) > LABEL:
                if len(text) > DESCRIPTION:
                    self.add_item(discord.ui.TextDisplay(f"**Question {index + 1}**\n{text}"))
                else:
                    description = text
                text = f"Question {index + 1}"
            self.add_item(discord.ui.Label(text=text, description=description, component=field))

    async def on_submit(self, interaction: discord.Interaction):
        answers = {}
        for index, field in self.fields.items():
            if isinstance(field, discord.ui.Select):
                options = self.record["survey"]["questions"][index]["options"]
                answers[str(index)] = [options[int(value)] for value in field.values]
            else:
                answers[str(index)] = field.value.strip()
        await self.cog.submit(interaction, self.record["id"], self.page, answers)


class NextPage(discord.ui.View):
    """Opens the next form. A form can't open another one, so a button is needed between pages."""

    def __init__(self, cog: "Surveys", record: dict, page: int):
        super().__init__(timeout=VIEW_SECONDS)
        self.cog, self.record, self.page = cog, record, page
        self.open.label = "Continue" if page else "Start"

    @discord.ui.button(label="Start", style=discord.ButtonStyle.success)
    async def open(self, interaction: discord.Interaction, button: discord.ui.Button):
        await interaction.response.send_modal(PageForm(self.cog, self.record, self.page))


class PickAccounts(discord.ui.View):
    """A list per game server where the member has several accounts."""

    def __init__(self, cog: "Surveys", record: dict, choices: dict[str, list[dict]]):
        super().__init__(timeout=VIEW_SECONDS)
        for server, accounts in list(choices.items())[:5]:
            picker = discord.ui.Select(
                placeholder=f"{server}: which account gets the reward?"[:150],
                options=[
                    discord.SelectOption(label=a["Username"], description=(a.get("Nick") or "")[:100] or None)
                    for a in accounts[:25]
                ],
            )

            async def picked(interaction: discord.Interaction, server=server, picker=picker):
                await interaction.response.edit_message(content="Sending your reward…", view=None)
                await cog.show_rewards(interaction, record, {server: picker.values[0]})

            picker.callback = picked
            self.add_item(picker)


class TakeSurvey(discord.ui.DynamicItem[discord.ui.Button], template=r"survey:take:(?P<id>\d+)"):
    """The button of a posted survey; it keeps working after a restart."""

    def __init__(self, survey_id: int, label: str = "Take the survey"):
        super().__init__(
            discord.ui.Button(label=label, style=discord.ButtonStyle.primary, custom_id=f"survey:take:{survey_id}")
        )
        self.survey_id = survey_id

    @classmethod
    async def from_custom_id(cls, interaction, item, match):
        return cls(int(match["id"]))

    async def callback(self, interaction: discord.Interaction):
        cog = interaction.client.get_cog("Surveys")  # type: ignore[attr-defined]
        await cog.take(interaction, self.survey_id)


class Surveys(commands.Cog):
    def __init__(self, bot: commands.Bot, *, path=DATABASE):
        self.bot = bot
        self.store = SurveyStore(path)
        self.servers = {s.name: GMClient(s.address, s.key) for s in settings.SURVEY_REWARD_SERVERS}

    async def cog_load(self):
        self.bot.add_dynamic_items(TakeSurvey)

    async def cog_unload(self):
        self.bot.remove_dynamic_items(TakeSurvey)
        self.store.close()

    async def cog_check(self, ctx: commands.Context) -> bool:
        return (
            ctx.guild is not None
            and ctx.guild.id == settings.VERIFY_GUILD_ID
            and isinstance(ctx.author, discord.Member)
            and ctx.author.guild_permissions.manage_guild
        )

    # Answering

    async def take(self, interaction: discord.Interaction, survey_id: int):
        async def say(text, **kwargs):
            await interaction.response.send_message(text, ephemeral=True, **kwargs)

        guild, member = interaction.guild, interaction.user
        role = guild.get_role(settings.VERIFY_MEMBER_ROLE_ID) if guild and guild.id == settings.VERIFY_GUILD_ID else None
        if not isinstance(member, discord.Member) or role is None or role not in member.roles:
            return await say("Pass verification first; then you can answer surveys.")
        record = self.store.get(survey_id)
        if record is None:
            return await say("This survey no longer exists.")
        response = self.store.response(survey_id, member.id)
        if response["finished_at"]:
            if not record["survey"]["reward"]:
                return await say("You already answered this survey. Thank you!")
            # Also after closing: whoever answered can still get the reward.
            await interaction.response.defer(ephemeral=True, thinking=True)
            return await self.show_rewards(interaction, record)
        if record["closed"]:
            return await say("This survey is closed.")
        page, count = response["page"], len(pages(record["survey"]))
        text = (
            f"You stopped at page {page + 1} of {count}. Your earlier answers are saved."
            if page
            else f"{len(record['survey']['questions'])} questions on {count} page{'s' if count > 1 else ''}. "
            "The development team sees your answers with your Discord name. You can't change a page after sending it."
        )
        await say(text, view=NextPage(self, record, page))

    async def submit(self, interaction: discord.Interaction, survey_id: int, page: int, answers: dict):
        """Save a page sent from the private message's button, which is then edited."""
        record = self.store.get(survey_id)
        if record is None or record["closed"]:
            return await interaction.response.edit_message(content="This survey was closed meanwhile.", view=None)
        count = len(pages(record["survey"]))
        last = page + 1 == count
        saved = self.store.save_page(
            survey_id, interaction.user.id, str(interaction.user), page, answers, int(time.time()), last=last
        )
        if not saved:
            return await interaction.response.edit_message(
                content="You already sent this page. Press the survey's button again to go on.", view=None
            )
        if not last:
            return await interaction.response.edit_message(
                content=f"Page {page + 1} of {count} saved.", view=NextPage(self, record, page + 1)
            )
        log.info("%s (%s) finished survey %s", interaction.user, interaction.user.id, survey_id)
        if not record["survey"]["reward"]:
            return await interaction.response.edit_message(content="Thank you for your answers!", view=None)
        await interaction.response.edit_message(content="Thank you! Sending your reward…", view=None)
        await self.show_rewards(interaction, record)

    # Rewards

    async def show_rewards(self, interaction: discord.Interaction, record: dict, picked: dict[str, str] | None = None):
        text, choices = await self.pay(record, interaction.user.id, picked or {})
        view = PickAccounts(self, record, choices) if choices else None
        await interaction.edit_original_response(content=text[:2000], view=view)

    async def pay(self, record: dict, user_id: int, picked: dict[str, str]) -> tuple[str, dict[str, list[dict]]]:
        """Send what the member hasn't got yet: (what to tell them, accounts to pick from per server)."""
        survey, choices, again = record["survey"], {}, False
        done = self.store.rewards(record["id"], user_id)

        async def one(name: str, api: GMClient) -> tuple[str, bool]:
            if name in done:
                return f"**{name}**: sent to `{done[name]}`. Look in your mailbox in the game.", False
            try:
                accounts = (await api.post("/cheat/discord", {"Action": "list", "DiscordId": user_id}))["Accounts"]
                accounts = [a for a in accounts if a.get("AccountId") and not a.get("Banned")]
                if not accounts:
                    return (
                        f"**{name}**: you have no linked account that has entered the game yet. "
                        "Create or link one with `/account` and sign in to the game once.", True,
                    )
                username = picked.get(name) or (accounts[0]["Username"] if len(accounts) == 1 else None)
                if username is None:
                    choices[name] = accounts
                    return f"**{name}**: pick the account that gets the reward.", False
                reply = await api.post(MAIL_PATH, {
                    "Action": "discord", "DiscordId": user_id, "Username": username, "Key": record["reward_key"],
                    **reward_fields(survey),
                })
            except GMError as error:
                log.warning("Survey %s reward for %s on %s failed: %s", record["id"], user_id, name, error)
                return f"**{name}**: couldn't send it ({error})", True
            self.store.add_reward(record["id"], user_id, name, reply["Username"])
            log.info("Survey %s reward for %s on %s: %s", record["id"], user_id, name, reply)
            return f"**{name}**: sent to `{reply['Username']}`. Look in your mailbox in the game.", False

        results = await asyncio.gather(*(one(name, api) for name, api in self.servers.items()))
        again = any(retry for _, retry in results)
        lines = ["Thank you for your answers!", f"Reward: **{survey['reward']['label']}**", *(line for line, _ in results)]
        if again:
            lines.append("Press the survey's button again later to get what is missing.")
        return "\n".join(lines), choices

    # Staff commands

    async def find(self, ctx: commands.Context, survey_id: int) -> dict | None:
        record = self.store.get(survey_id)
        if record is None:
            await ctx.reply(f"There is no survey {survey_id}. See `{ctx.clean_prefix}survey list`.", mention_author=False)
        return record

    @commands.group(name="survey", invoke_without_command=True, help="Player surveys: survey <example|create|post|list|results|close|open>")
    async def survey(self, ctx: commands.Context):
        p = ctx.clean_prefix
        await ctx.reply(
            f"`{p}survey example`: an example survey file to edit\n"
            f"`{p}survey create`: create a survey from an attached JSON file\n"
            f"`{p}survey post <id> [#channel]`: post its button\n"
            f"`{p}survey list`: surveys and how many members answered\n"
            f"`{p}survey results <id>`: send you the results by DM\n"
            f"`{p}survey close <id>` / `{p}survey open <id>`: stop or allow answers\n"
            f"Rewards go to: {', '.join(self.servers) or 'no game server is set'}.",
            mention_author=False,
        )

    @survey.command(name="example", help="An example survey file to edit")
    async def example(self, ctx: commands.Context):
        data = json.dumps(EXAMPLE, indent=2, ensure_ascii=False).encode()
        await ctx.reply(
            f"Edit this file and send it with `{ctx.clean_prefix}survey create`.",
            file=discord.File(io.BytesIO(data), "survey.json"), mention_author=False,
        )

    @survey.command(name="create", help="Create a survey from an attached JSON file")
    async def create(self, ctx: commands.Context):
        if len(ctx.message.attachments) != 1 or ctx.message.attachments[0].size > MAX_FILE:
            await ctx.reply(f"Attach one JSON file. `{ctx.clean_prefix}survey example` sends one to start from.", mention_author=False)
            return
        try:
            survey = parse_survey(await ctx.message.attachments[0].read())
        except SurveyError as error:
            await ctx.reply(f"Not created. {error}"[:2000], mention_author=False)
            return
        if survey["reward"]:
            if not self.servers:
                await ctx.reply("Not created. The survey has a reward, but no game server is set in `GAME_SERVERS`.", mention_author=False)
                return
            # A wrong item code should fail here, not when members have answered.
            for name, api in self.servers.items():
                try:
                    await api.post(MAIL_PATH, {"Action": "check", **reward_fields(survey)})
                except GMError as error:
                    await ctx.reply(f"Not created. **{name}** can't send this reward: {error}"[:2000], mention_author=False)
                    return
        survey_id = self.store.create(survey, ctx.author.id, int(time.time()))
        reward = f"**{survey['reward']['label']}** on {', '.join(self.servers)}" if survey["reward"] else "none"
        await ctx.reply(
            f"Created survey **{survey_id}** with {len(survey['questions'])} questions on {len(pages(survey))} page(s). "
            f"Reward: {reward}.\nPost it with `{ctx.clean_prefix}survey post {survey_id} #channel`.",
            mention_author=False,
        )

    @survey.command(name="post", help="Post a survey's button: survey post <id> [#channel]")
    async def post(self, ctx: commands.Context, survey_id: int, channel: discord.TextChannel | None = None):
        record = await self.find(ctx, survey_id)
        if record is None:
            return
        survey, target = record["survey"], channel or ctx.channel
        embed = discord.Embed(title=survey["title"], description=survey["description"] or None, color=settings.EMBED_COLOR)
        if survey["reward"]:
            embed.add_field(name="Reward", value=survey["reward"]["label"])
            embed.set_footer(text="Sent to your linked game account by mail, once per server: " + ", ".join(self.servers))
        view = discord.ui.View(timeout=None)
        view.add_item(TakeSurvey(survey_id))
        try:
            await target.send(embed=embed, view=view)
        except discord.Forbidden:
            await ctx.reply(f"I can't post in {target.mention}: I need Send Messages and Embed Links there.", mention_author=False)
            return
        if target != ctx.channel:
            await ctx.reply(f"Posted in {target.mention}.", mention_author=False)

    @survey.command(name="list", help="Surveys and how many members answered")
    async def list_surveys(self, ctx: commands.Context):
        lines = [
            f"**{r['id']}** {discord.utils.escape_markdown(r['survey']['title'][:80])}: {r['finished']} answered"
            + (", closed" if r["closed"] else "")
            for r in self.store.recent()
        ]
        await ctx.reply("\n".join(lines) or "No surveys yet.", mention_author=False)

    @survey.command(name="results", help="Send you a survey's results by DM: survey results <id>")
    async def results(self, ctx: commands.Context, survey_id: int):
        record = await self.find(ctx, survey_id)
        if record is None:
            return
        responses = self.store.finished(survey_id)
        text = f"{len(responses)} members answered.\n"
        counts = self.store.reward_counts(survey_id)
        if counts:
            text += "Rewards sent: " + ", ".join(f"{name} {n}" for name, n in counts.items()) + "\n"
        text += "\n" + summary(record["survey"], [r["answers"] for r in responses])
        if len(text) > 4000:
            text = text[:3950].rsplit("\n", 1)[0] + "\n… the CSV file has everything."
        embed = discord.Embed(title=f"Survey {survey_id}: {record['survey']['title']}"[:256], description=text, color=settings.EMBED_COLOR)
        file = discord.File(io.BytesIO(to_csv(record["survey"], responses)), f"survey-{survey_id}.csv")
        # Answers carry members' names, so they never go in a channel.
        try:
            await ctx.author.send(embed=embed, file=file)
        except discord.Forbidden:
            await ctx.reply("I can't DM you. Allow direct messages from this server and try again.", mention_author=False)
            return
        await ctx.reply("Sent to your DMs.", mention_author=False)

    @survey.command(name="close", help="Stop answers to a survey: survey close <id>")
    async def close(self, ctx: commands.Context, survey_id: int):
        if await self.find(ctx, survey_id):
            self.store.set_closed(survey_id, True)
            await ctx.reply(f"Survey {survey_id} is closed. Members who finished it can still get their reward.", mention_author=False)

    @survey.command(name="open", help="Allow answers to a closed survey again: survey open <id>")
    async def reopen(self, ctx: commands.Context, survey_id: int):
        if await self.find(ctx, survey_id):
            self.store.set_closed(survey_id, False)
            await ctx.reply(f"Survey {survey_id} is open.", mention_author=False)


async def setup(bot):
    if not settings.VERIFY_ENABLED:
        log.info("Surveys disabled; set VERIFY_GUILD_ID and VERIFY_MEMBER_ROLE_ID.")
        return
    await bot.add_cog(Surveys(bot))
