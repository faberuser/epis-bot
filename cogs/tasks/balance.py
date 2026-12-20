"""Posts from krinfo's balance board, with buttons to vote on changes.

The website decides what to post, who to ping and what each button does, and checks
every press against that person's role. This cog only delivers its messages and passes
presses on. The channel is chosen on the board's Members page.

It also tells the board which pull requests were deployed to the testing server, so the
board can mark their changes as in test.
"""

import asyncio
import logging
import re
from urllib.parse import quote

import aiohttp
import discord
from discord.ext import commands, tasks

import settings

from ..utils.announcement_feed import DATA_ROOT, read_state, write_state

log = logging.getLogger(__name__)

TEST_BRANCH = "testing"  # merges into this branch deploy the server the board calls "test"
PREFIX = "balance:"  # starts the custom ID of every button and picker from the board
UNAVAILABLE = "I couldn't reach the balance board. Nothing was saved; try again in a minute or use the website."
# Buttons that open a form first: its title and question, when the board can't give them in time.
ASK = {
    "changes": ("Block until changed", "What has to change before this can go ahead?"),
    "fail": ("Report a problem", "What happened in the test?"),
    "comment": ("Comment", "Your comment. It doesn't block anything."),
}
# The board has to give this form, as it starts with the current text.
EDIT = "edit"
# Discord wants the form within 3 seconds of the press.
ASK_SECONDS = 1.5


def deployed_runs(runs, reported):
    """The newest successful deployment and the failed ones it made up for, newest first.

    A failed deployment's changes reach the server with the next successful one. `reported` is
    the last run the board was told about; without one, go back to the success before.
    """
    start = next((i for i, run in enumerate(runs) if run["conclusion"] == "success"), None)
    if start is None or runs[start]["id"] == reported:
        return []
    batch = [runs[start]]
    for run in runs[start + 1 :]:
        if run["id"] == reported or (not reported and run["conclusion"] == "success"):
            break
        batch.append(run)
    return batch


class BoardError(Exception):
    """The balance board couldn't be reached or refused the bot."""


class OtherChannel(commands.CheckFailure):
    """`balance` used outside the board's channel; ignored, as the board is private."""

    handled = True


def build_view(rows) -> discord.ui.View | None:
    if not rows:
        return None
    view = discord.ui.View(timeout=None)
    for index, row in enumerate(rows):
        if isinstance(row, dict):
            view.add_item(
                discord.ui.Select(
                    custom_id=PREFIX + row["id"],
                    placeholder=row["placeholder"],
                    options=[discord.SelectOption(**option) for option in row["options"]],
                    row=index,
                )
            )
            continue
        for button in row:
            if "url" in button:
                view.add_item(discord.ui.Button(label=button["label"], url=button["url"], row=index))
            else:
                view.add_item(
                    discord.ui.Button(
                        label=button["label"],
                        custom_id=PREFIX + button["id"],
                        style=discord.ButtonStyle[button["style"]],
                        row=index,
                    )
                )
    # on_interaction handles every press, also after a restart, so discord.py needn't keep the view.
    view.stop()
    return view


def build_message(message) -> dict:
    """The board's message as arguments for sending or editing."""
    return {
        "content": message["content"] or None,
        "embed": discord.Embed.from_dict(message["embed"]) if message["embed"] else None,
        "view": build_view(message["rows"]),
    }


class ReasonModal(discord.ui.Modal):
    def __init__(self, cog: "BalanceBoard", button_id: str, title: str, question: str, value: str = ""):
        super().__init__(title=title, timeout=3600)
        self.cog = cog
        self.button_id = button_id
        self.reason = discord.ui.TextInput(
            label=question, style=discord.TextStyle.paragraph, default=value or None, max_length=4000
        )
        self.add_item(self.reason)

    async def on_submit(self, interaction: discord.Interaction):
        await self.cog.press(interaction, self.button_id, reason=self.reason.value)


class BalanceBoard(commands.Cog):
    def __init__(self, client, *, data_root=DATA_ROOT):
        self.client = client
        self.deploys_path = data_root / "balance" / "deploys.json"
        self.deploys_problem = ""
        self.channel_id = 0
        self.unreported: dict[int, dict] = {}  # sent, but the board hasn't heard yet
        self.problem = ""

    async def cog_load(self):
        self.poll.start()
        if settings.GITHUB_REPO and settings.GITHUB_DEPLOY_WORKFLOW and settings.GITHUB_DEPLOY_BRANCH == TEST_BRANCH:
            self.deploys.change_interval(minutes=1 if settings.GITHUB_TOKEN else 5)
            self.deploys.start()

    async def cog_unload(self):
        self.poll.cancel()
        self.deploys.cancel()

    async def request(self, kind: str, **fields) -> dict:
        try:
            async with (
                aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=15)) as session,
                session.post(
                    f"{settings.BALANCE_URL}/api/balance/bot",
                    json={"type": kind, **fields},
                    headers={"Authorization": f"Bearer {settings.BALANCE_BOT_KEY}"},
                    # Never forward the key to wherever a redirect points.
                    allow_redirects=False,
                ) as response,
            ):
                if response.status == 401:
                    raise BoardError("the board refused BALANCE_BOT_KEY")
                if response.status == 404:
                    raise BoardError("the board is off, or its BALANCE_BOT_KEY is missing or under 32 characters")
                if response.status != 200:
                    raise BoardError(f"the board answered HTTP {response.status}")
                return await response.json()
        except (aiohttp.ClientError, TimeoutError, ValueError) as error:
            raise BoardError(f"the board can't be reached: {error!r}") from error

    # Posts

    @tasks.loop(seconds=15)
    async def poll(self):
        try:
            await self.poll_once()
            if self.problem:
                log.info("Balance board is back.")
            self.problem = ""
        except BoardError as error:
            # Log an outage once, not every 15 seconds.
            if str(error) != self.problem:
                log.warning("Balance posts are paused: %s", error)
            self.problem = str(error)
        except Exception:
            log.exception("Balance check failed; will retry")

    @poll.before_loop
    async def before_poll(self):
        await self.client.wait_until_ready()

    async def poll_once(self):
        for post_id, report in list(self.unreported.items()):
            await self.request("posted", **report)
            del self.unreported[post_id]
        result = await self.request("poll")
        self.channel_id = int(result["channelId"] or 0)
        sending = True
        for post in result["posts"]:
            if post["messageId"]:
                await self.update(post)
            elif sending:
                sending = await self.send(post)

    async def report(self, post, message_id):
        self.unreported[post["id"]] = {
            "id": post["id"],
            "channelId": post["channelId"],
            "messageId": str(message_id),
            "shown": post["shown"],
        }
        await self.request("posted", **self.unreported[post["id"]])
        del self.unreported[post["id"]]

    async def send(self, post) -> bool:
        """Send a new post. False if the channel can't be used, so the rest should wait."""
        message = post["message"]
        channel = self.client.get_partial_messageable(int(post["channelId"]))
        try:
            sent = await channel.send(
                **build_message(message),
                # Discord drops a repeat with the same nonce, in case this is a retry.
                nonce=f"balance-{post['id']}",
                allowed_mentions=discord.AllowedMentions(
                    everyone=False,
                    roles=False,
                    users=[discord.Object(int(user_id)) for user_id in message["pings"]],
                ),
            )
        except (discord.Forbidden, discord.NotFound):
            await self.request(
                "failed",
                id=post["id"],
                error="The bot can't post in this channel. Check the ID, and that the bot has "
                "View Channel, Send Messages and Embed Links there.",
                drop=False,
            )
            return False
        except discord.HTTPException as error:
            log.warning("Balance post %s failed: %s", post["id"], error)
            # A post Discord finds invalid would hold up all later ones.
            invalid = error.status == 400
            await self.request(
                "failed",
                id=post["id"],
                error=f"Discord refused a post (HTTP {error.status}). "
                + ("It was skipped." if invalid else "The bot will try again."),
                drop=invalid,
            )
            return invalid
        await self.report(post, sent.id)
        return True

    async def update(self, post):
        """Bring an earlier post up to date. This never pings anyone again."""
        channel = self.client.get_partial_messageable(int(post["channelId"]))
        try:
            await channel.get_partial_message(int(post["messageId"])).edit(
                **build_message(post["message"]),
                allowed_mentions=discord.AllowedMentions.none(),
            )
        except (discord.Forbidden, discord.NotFound):
            # The message or channel is gone.
            await self.request("failed", id=post["id"], error="", drop=True)
        except discord.HTTPException as error:
            log.warning("Balance post %s wasn't updated: %s", post["id"], error)
        else:
            await self.report(post, post["messageId"])

    # Deployments

    @tasks.loop(minutes=1)
    async def deploys(self):
        try:
            await self.deploys_once()
            self.deploys_problem = ""
        except (BoardError, aiohttp.ClientError, TimeoutError) as error:
            problem = str(error) or repr(error)
            if isinstance(error, aiohttp.ClientResponseError) and error.status in (403, 404):
                problem += " (GITHUB_TOKEN needs Pull requests: read and Actions: read)"
            # Log an outage once, not every minute.
            if problem != self.deploys_problem:
                log.warning("Marking deployed balance changes failed; will retry: %s", problem)
            self.deploys_problem = problem
        except Exception:
            log.exception("Marking deployed balance changes failed; will retry")

    @deploys.before_loop
    async def before_deploys(self):
        await self.client.wait_until_ready()

    async def deploys_once(self):
        """Tell the board about a new successful deployment, once."""
        headers = {"Accept": "application/vnd.github+json", "User-Agent": "epis-bot"}
        if settings.GITHUB_TOKEN:
            headers["Authorization"] = f"Bearer {settings.GITHUB_TOKEN}"
        async with aiohttp.ClientSession(headers=headers, timeout=aiohttp.ClientTimeout(total=30)) as session:

            async def api(path, **params):
                url = f"https://api.github.com/repos/{settings.GITHUB_REPO}/{path}"
                async with session.get(url, params=params) as response:
                    response.raise_for_status()
                    return await response.json()

            payload = await api(
                f"actions/workflows/{quote(settings.GITHUB_DEPLOY_WORKFLOW, safe='')}/runs",
                branch=TEST_BRANCH,
                event="push",
                per_page=50,
            )
            batch = deployed_runs(payload["workflow_runs"], read_state(self.deploys_path).get("reported"))
            if not batch:
                return
            pulls = []
            for run in reversed(batch):
                merge = re.match(r"Merge pull request #(\d+) ", run["head_commit"]["message"])
                if merge:
                    pull = await api(f"pulls/{merge[1]}")
                    commits = []
                    for page in range(1, 4):  # GitHub lists at most 250 commits
                        listed = await api(f"pulls/{merge[1]}/commits", per_page=100, page=page)
                        commits += [
                            {"message": item["commit"]["message"], "date": item["commit"]["author"]["date"]}
                            for item in listed
                        ]
                        if len(listed) < 100:
                            break
                    pulls.append(
                        {
                            "number": pull["number"],
                            "text": f"{pull['title']}\n{pull['body'] or ''}",
                            "commits": commits,
                        }
                    )
        result = await self.request("deployed", pulls=pulls)
        write_state(self.deploys_path, {"reported": batch[0]["id"]})
        marked = ", ".join(f"{ref['key']}-r{ref['number']}" for ref in result["marked"])
        log.info("Deployment %s: marked %s as in test.", batch[0]["run_number"], marked or "no balance changes")

    # Buttons

    @commands.Cog.listener()
    async def on_interaction(self, interaction: discord.Interaction):
        if interaction.type is not discord.InteractionType.component:
            return
        data = interaction.data or {}
        custom_id = str(data.get("custom_id", ""))
        if not custom_id.startswith(PREFIX):
            return
        button_id = custom_id.removeprefix(PREFIX)
        action = button_id.split(":")[0]
        if action in ASK or action == EDIT:
            # The board knows who may use this, so nobody fills in a form for nothing.
            try:
                async with asyncio.timeout(ASK_SECONDS):
                    result = await self.request("ask", userId=str(interaction.user.id), id=button_id)
            except (BoardError, TimeoutError) as error:
                log.warning("Balance form wasn't checked: %r", error)
                result = {}
            if result.get("message"):
                answer = build_message(result["message"])
                await interaction.response.send_message(**answer, ephemeral=True)
                return
            form = result.get("form")
            if form:
                modal = ReasonModal(self, button_id, form["title"], form["question"], form.get("value", ""))
            elif action in ASK:
                modal = ReasonModal(self, button_id, *ASK[action])
            else:
                await interaction.response.send_message(UNAVAILABLE, ephemeral=True)
                return
            await interaction.response.send_modal(modal)
            return
        values = data.get("values") or []
        await self.press(interaction, button_id, **({"value": values[0]} if values else {}))

    async def press(self, interaction: discord.Interaction, button_id: str, **fields):
        """Pass a press on and show the answer to that person only."""
        if interaction.message is not None and interaction.message.flags.ephemeral:
            await interaction.response.defer()  # replace their earlier private message
        else:
            await interaction.response.defer(ephemeral=True, thinking=True)
        try:
            result = await self.request("press", userId=str(interaction.user.id), id=button_id, **fields)
            answer = build_message(result["message"])
        except BoardError as error:
            log.warning("Balance button failed: %s", error)
            answer = {"content": UNAVAILABLE, "embed": None, "view": None}
            if "reason" in fields:
                # Give the text back, so it needn't be written again.
                reason = fields["reason"].replace("```", "'''")
                answer["embed"] = discord.Embed(title="What you wrote", description=f"```\n{reason}\n```")
        await interaction.edit_original_response(**answer)

    # Board overview

    @commands.command(name="balance", hidden=True)
    @commands.guild_only()
    async def balance(self, ctx):
        """Show every balance change that isn't finished, by stage."""
        if not self.channel_id or ctx.channel.id != self.channel_id:
            raise OtherChannel()
        try:
            result = await self.request("board", userId=str(ctx.author.id))
        except BoardError as error:
            log.warning("Balance overview failed: %s", error)
            await ctx.send(UNAVAILABLE)
            return
        if result["message"]:
            await ctx.send(
                **build_message(result["message"]),
                allowed_mentions=discord.AllowedMentions.none(),
            )


async def setup(client):
    if not (settings.BALANCE_URL and settings.BALANCE_BOT_KEY):
        log.info("Balance board posts disabled; set BALANCE_URL and BALANCE_BOT_KEY.")
        return
    await client.add_cog(BalanceBoard(client))
