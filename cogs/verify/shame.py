"""Hall of Shame: game bans posted to Discord channels.

Every minute the bot asks each game server in GAME_SERVERS for the ban cases it
made since last time (`shame` on /cheat/ban) and posts each one to
SHAME_CHANNEL_ID: the account the ban was made on (its game nickname and
username, and the Discord member linked to it), the reason, the game server and
how long it lasts. Accounts and members the ban only reached through a shared
device or Discord member are left out of the public post, since they may be
family or a shared PC; SHAME_STAFF_CHANNEL_ID, if set, gets a fuller post with
them. A case mirrored from another game server is posted only by the server it
came from. When a ban is lifted or runs out, the bot deletes the public post
and marks the staff post as lifted. No IP addresses, locations or device IDs
are ever posted. On first start the bot begins with the next new ban, without
posting older ones.

The staff channel also gets security alerts: each game server's new security
flags of the kinds in SHAME_ALERT_KINDS (`flag-feed`; by default `honeypot`, a
decoy server route only a cheater calls, and `decoy`, a decoy in the client
that was changed), one post per account per minute, with the account's open
weight toward a ban wave. Alerts never ban: ban waves are delayed on purpose,
so a cheater can't tell which change was caught. Keep the staff channel
private for the same reason.
"""

import logging
import sqlite3
import time

import discord
from discord.ext import commands, tasks

import settings

from ..utils.gm_api import GMClient, GMError

log = logging.getLogger(__name__)

BAN_PATH = "/cheat/ban"
DATABASE = settings.VERIFY_QUESTIONS_PATH.parent / "shame.sqlite3"
SHAME_COLOR = discord.Colour.dark_red()
SCHEMA = """
CREATE TABLE IF NOT EXISTS shame_cursor (
    server TEXT PRIMARY KEY,
    after INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS shame_posts (
    server TEXT NOT NULL,
    case_id INTEGER NOT NULL,
    channel_id INTEGER,
    message_id INTEGER,
    staff_channel_id INTEGER,
    staff_message_id INTEGER,
    PRIMARY KEY (server, case_id)
);
"""


def text(value) -> str:
    return discord.utils.escape_markdown(str(value)) if value else "—"


def length(case: dict) -> str:
    until = case.get("Until")
    return f"Until <t:{until}:f> (<t:{until}:R>)" if until else "Permanent"


class Shame(commands.Cog):
    def __init__(self, bot: commands.Bot):
        self.bot = bot
        self.servers = {config.name: GMClient(config.address, config.key) for config in settings.GAME_SERVERS}
        DATABASE.parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(DATABASE)
        with self.db:
            self.db.executescript(SCHEMA)

    async def cog_load(self):
        self.feed.start()

    async def cog_unload(self):
        self.feed.cancel()
        self.db.close()

    # Storage

    def cursor(self, server: str) -> int | None:
        row = self.db.execute("SELECT after FROM shame_cursor WHERE server = ?", (server,)).fetchone()
        return row[0] if row else None

    def set_cursor(self, server: str, after: int):
        with self.db:
            self.db.execute(
                "INSERT INTO shame_cursor (server, after) VALUES (?, ?) "
                "ON CONFLICT (server) DO UPDATE SET after = excluded.after",
                (server, after),
            )

    def watched(self, server: str) -> list[int]:
        rows = self.db.execute("SELECT case_id FROM shame_posts WHERE server = ? ORDER BY case_id", (server,))
        return [row[0] for row in rows]

    # Posts

    async def channel(self, channel_id: int) -> discord.abc.Messageable | None:
        if not channel_id:
            return None
        channel = self.bot.get_channel(channel_id)
        if channel is None:
            try:
                channel = await self.bot.fetch_channel(channel_id)
            except discord.HTTPException as error:
                log.warning("Can't open Hall of Shame channel %s: %s", channel_id, error)
                return None
        return channel if isinstance(channel, discord.abc.Messageable) else None

    async def discord_name(self, discord_id) -> str:
        if not discord_id:
            return "Not linked"
        user = self.bot.get_user(int(discord_id))
        if user is None:
            try:
                user = await self.bot.fetch_user(int(discord_id))
            except discord.HTTPException:
                return f"<@{discord_id}>"
        shown = f"@{text(user.name)}"
        if user.global_name and user.global_name != user.name:
            shown += f" ({text(user.global_name)})"
        return f"{shown}\n<@{discord_id}>"

    async def public_embed(self, server: str, case: dict) -> discord.Embed:
        embed = discord.Embed(
            title=f"Banned: {text(case['Nick'])}",
            colour=SHAME_COLOR,
            timestamp=discord.utils.utcnow(),
        )
        embed.add_field(name="Game nickname", value=text(case["Nick"]))
        embed.add_field(name="Game username", value=text(case.get("Username")))
        embed.add_field(name="Discord", value=await self.discord_name(case.get("DiscordId")))
        embed.add_field(name="Reason", value=text(case["Reason"])[:1024], inline=False)
        embed.add_field(name="Game server", value=text(server))
        embed.add_field(name="Ban", value=length(case))
        embed.add_field(name="Banned", value=f"<t:{case['Created']}:f>")
        return embed

    async def staff_embed(self, server: str, case: dict) -> discord.Embed:
        embed = await self.public_embed(server, case)
        embed.title = f"Case {case['CaseId']}: {text(case['Nick'])}"
        embed.add_field(name="Account ID", value=str(case["AccountId"]))
        embed.add_field(
            name="Reach",
            value=f"{case['Accounts']} account(s), {case['Devices']} device(s), "
            f"{len(case['DiscordMembers'])} Discord member(s)",
        )
        others = [
            f"• {text(other['Nick'])} (`{other['Username']}`)" if other.get("Username") else f"• {text(other['Nick'])}"
            for other in case["Others"]
        ]
        if others:
            embed.add_field(
                name="Also banned through a shared device or Discord member",
                value="\n".join(others)[:1024],
                inline=False,
            )
        members = [f"<@{member}>" for member in case["DiscordMembers"]]
        if members:
            embed.add_field(name="Discord members banned", value=" ".join(members)[:1024], inline=False)
        embed.set_footer(text="Staff only. Check linked accounts before acting on them: a shared PC links family too.")
        return embed

    async def post(self, server: str, case: dict) -> bool:
        """Post a case; False if a channel couldn't take it, to try again next time."""
        public = await self.channel(settings.SHAME_CHANNEL_ID)
        staff = await self.channel(settings.SHAME_STAFF_CHANNEL_ID)
        if (settings.SHAME_CHANNEL_ID and public is None) or (settings.SHAME_STAFF_CHANNEL_ID and staff is None):
            return False
        sent = staff_sent = None
        try:
            if public is not None:
                sent = await public.send(embed=await self.public_embed(server, case))
            if staff is not None:
                staff_sent = await staff.send(embed=await self.staff_embed(server, case))
        except discord.HTTPException as error:
            log.warning("Could not post ban case %s from %s: %s", case["CaseId"], server, error)
            # Don't leave half a post behind: the whole case is posted again next time.
            if sent is not None:
                try:
                    await sent.delete()
                except discord.HTTPException:
                    pass
            return False
        with self.db:
            self.db.execute(
                "INSERT OR REPLACE INTO shame_posts VALUES (?, ?, ?, ?, ?, ?)",
                (
                    server,
                    case["CaseId"],
                    sent and sent.channel.id,
                    sent and sent.id,
                    staff_sent and staff_sent.channel.id,
                    staff_sent and staff_sent.id,
                ),
            )
        log.info("Posted ban case %s from %s to the Hall of Shame", case["CaseId"], server)
        return True

    async def remove(self, channel_id: int | None, message_id: int | None):
        if not (channel_id and message_id):
            return
        channel = await self.channel(channel_id)
        if channel is None:
            return
        try:
            await channel.get_partial_message(message_id).delete()  # type: ignore[union-attr]
        except discord.NotFound:
            pass

    async def lifted(self, server: str, case_id: int):
        row = self.db.execute(
            "SELECT channel_id, message_id, staff_channel_id, staff_message_id FROM shame_posts "
            "WHERE server = ? AND case_id = ?",
            (server, case_id),
        ).fetchone()
        if row is None:
            return
        channel_id, message_id, staff_channel_id, staff_message_id = row
        try:
            await self.remove(channel_id, message_id)
            staff = await self.channel(staff_channel_id) if staff_message_id else None
            if staff is not None:
                try:
                    await staff.get_partial_message(staff_message_id).edit(  # type: ignore[union-attr]
                        content=f"**Lifted** <t:{int(time.time())}:f>"
                    )
                except discord.NotFound:
                    pass
        except discord.HTTPException as error:
            # Stays watched; tried again next time.
            log.warning("Could not take down ban case %s from %s: %s", case_id, server, error)
            return
        with self.db:
            self.db.execute("DELETE FROM shame_posts WHERE server = ? AND case_id = ?", (server, case_id))
        log.info("Took ban case %s from %s off the Hall of Shame", case_id, server)

    # Security alerts

    async def alert_embed(self, server: str, flags: list[dict]) -> discord.Embed:
        first = flags[0]
        kinds = sorted({flag["Kind"] for flag in flags})
        name = first.get("Nick") or first["LoginId"]
        embed = discord.Embed(
            title=f"{', '.join(kinds).capitalize()}: {text(name)}",
            colour=discord.Colour.orange(),
            timestamp=discord.utils.utcnow(),
        )
        embed.add_field(name="Game nickname", value=text(first.get("Nick")))
        embed.add_field(name="Game username", value=text(first.get("Username")))
        embed.add_field(name="Discord", value=await self.discord_name(first.get("DiscordId")))
        lines = [f"• {flag['Kind']} `{flag['Detail'] or '-'}` <t:{flag['At']}:R>" for flag in flags]
        embed.add_field(name=f"Flags ({len(flags)})", value="\n".join(lines)[:1024], inline=False)
        embed.add_field(name="Game server", value=text(server))
        embed.add_field(name="Account ID", value=str(first.get("AccountId") or "—"))
        embed.add_field(
            name="Open weight",
            value=f"{flags[-1]['OpenWeight']}" + (" (already banned)" if first.get("Banned") else ""),
        )
        embed.set_footer(text="Not banned automatically: review with security-review, then a ban wave.")
        return embed

    async def alerts(self, server: str, api: GMClient):
        key = f"{server}#flags"
        after = self.cursor(key)
        fields = {"Action": "flag-feed", "Kinds": ",".join(settings.SHAME_ALERT_KINDS)}
        if after is not None:
            fields["After"] = after
        try:
            reply = await api.post(BAN_PATH, fields)
        except GMError as error:
            log.warning("Could not fetch security flags from %s: %s", server, error)
            return
        if after is None:
            self.set_cursor(key, int(reply["Latest"]))
            return
        flags = reply.get("Flags") or []
        if not flags:
            return
        staff = await self.channel(settings.SHAME_STAFF_CHANNEL_ID)
        if staff is None:
            return
        by_account: dict[str, list[dict]] = {}
        for flag in flags:
            by_account.setdefault(flag["LoginId"], []).append(flag)
        posted = 0
        for group in by_account.values():
            try:
                await staff.send(embed=await self.alert_embed(server, group))
                posted += 1
            except discord.HTTPException as error:
                log.warning("Could not post a security alert for %s from %s: %s", group[0]["LoginId"], server, error)
        # Nothing went out (the channel is down): the same flags again next time.
        # Otherwise move on, so a posted alert is never repeated.
        if posted:
            self.set_cursor(key, int(flags[-1]["FlagId"]))

    # The feed

    @tasks.loop(minutes=1)
    async def feed(self):
        for server, api in self.servers.items():
            if settings.SHAME_STAFF_CHANNEL_ID and settings.SHAME_ALERT_KINDS:
                await self.alerts(server, api)
            after = self.cursor(server)
            fields = {"Action": "shame", "Watch": ",".join(map(str, self.watched(server)))}
            if after is not None:
                fields["After"] = after
            try:
                reply = await api.post(BAN_PATH, fields)
            except GMError as error:
                log.warning("Could not fetch ban cases for the Hall of Shame from %s: %s", server, error)
                continue
            if after is None:
                # First run: start with the next ban rather than post every old one.
                self.set_cursor(server, int(reply["Latest"]))
                continue
            for case in reply.get("New") or []:
                if not case["Lifted"] and not await self.post(server, case):
                    break
                self.set_cursor(server, int(case["CaseId"]))
            for case_id in reply.get("Lifted") or []:
                await self.lifted(server, int(case_id))

    @feed.before_loop
    async def before_feed(self):
        await self.bot.wait_until_ready()


async def setup(bot):
    if not (settings.GAME_SERVERS and (settings.SHAME_CHANNEL_ID or settings.SHAME_STAFF_CHANNEL_ID)):
        log.info("Hall of Shame disabled; set GAME_SERVERS and SHAME_CHANNEL_ID or SHAME_STAFF_CHANNEL_ID.")
        return
    await bot.add_cog(Shame(bot))
