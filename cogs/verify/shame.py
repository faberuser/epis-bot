"""Hall of Shame: game bans posted to Discord channels.

Every minute the bot asks each game server in GAME_SERVERS for the ban cases it
made since last time (`shame` on /cheat/ban) and posts each one to
SHAME_CHANNEL_ID: the account the ban was made on (its game nickname and
username, and the Discord member linked to it), the reason, the game server and
how long it lasts, and the rest of the chain the ban reached: accounts on the
same devices or Discord members (nickname and username) and the other Discord
members linked to them. SHAME_STAFF_CHANNEL_ID, if set, gets the same post with
the case and account IDs and how many accounts, devices and members it reached.
A case mirrored from another game server is posted only by the server it came
from, and that post lists the accounts the other servers banned under the same
case (`shame-shared`) with their server; the bot edits it as they ban more. When a ban is lifted or runs out, the bot deletes the public post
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

import json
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
# Linked Discord members named in a post (each one is a Discord lookup).
MAX_MEMBERS = 10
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
# Added later: the case's ShareId on every game server, the case as `shame`
# gave it (to rebuild the post) and the linked accounts the post shows now.
ADDED_COLUMNS = ("share_id TEXT", "case_json TEXT", "linked TEXT")


def text(value) -> str:
    return discord.utils.escape_markdown(str(value)) if value else "—"


def fit(lines: list[str], hidden: int = 0, limit: int = 1024) -> str:
    """Whole lines up to an embed field's limit, then how many weren't shown
    (`hidden`: more than `lines` holds)."""
    shown: list[str] = []
    for index, line in enumerate(lines):
        rest = len(lines) - index - 1 + hidden
        if len("\n".join([*shown, line] + ([f"…and {rest} more"] if rest else []))) > limit:
            hidden += len(lines) - index
            break
        shown.append(line)
    return "\n".join(shown + ([f"…and {hidden} more"] if hidden else []))


def length(case: dict) -> str:
    until = case.get("Until")
    return f"Until <t:{until}:f> (<t:{until}:R>)" if until else "Permanent"


# Hardware IDs the game client sends, by kind.
HARDWARE = {"machine": "Windows install", "smbios": "motherboard", "volume": "system disk"}


def reason(link: str | None = None, via: str | None = None) -> str:
    """Why the chain reached an account, from the game server's ban_link and
    the nick it was linked through: "same PC (motherboard) as Nick". Empty for
    bans from before game servers recorded it (posts stored then have neither)."""
    if link == "device":
        why = "same device"
    elif link and link.startswith("hardware:"):
        kind = HARDWARE.get(link.split(":", 1)[1])
        why = f"same PC ({kind})" if kind else "same PC"
    elif link == "discord":
        why = "same Discord account"
    else:
        return ""
    return f"{why} as {text(via)}" if via else why


class Shame(commands.Cog):
    def __init__(self, bot: commands.Bot):
        self.bot = bot
        self.servers = {config.name: GMClient(config.address, config.key) for config in settings.GAME_SERVERS}
        DATABASE.parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(DATABASE)
        with self.db:
            self.db.executescript(SCHEMA)
            have = {row[1] for row in self.db.execute("PRAGMA table_info(shame_posts)")}
            for column in ADDED_COLUMNS:
                if column.split()[0] not in have:
                    self.db.execute(f"ALTER TABLE shame_posts ADD COLUMN {column}")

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

    # The chain across game servers

    async def shared(self, share_ids: list[str]) -> dict[str, dict[str, dict]]:
        """Each server's case for each ShareId: {server: {share_id: case}}.
        A server that can't answer is left out."""
        found: dict[str, dict[str, dict]] = {}
        if not share_ids:
            return found
        for server, api in self.servers.items():
            try:
                reply = await api.post(BAN_PATH, {"Action": "shame-shared", "ShareIds": ",".join(share_ids)})
            except GMError as error:
                log.warning("Could not fetch shared ban cases from %s: %s", server, error)
                continue
            found[server] = {case["ShareId"]: case for case in reply.get("Cases") or []}
        return found

    def linked(self, origin: str, case: dict, shared: dict[str, dict[str, dict]], before: dict | None) -> dict:
        """The accounts and Discord members the ban reached besides the named
        account, per game server: {server: {"accounts": [[nick, username]],
        "hidden": n, "members": [ids]}}, each account [nick, username, link,
        via] (see `reason`). A server that didn't answer keeps what
        the post showed before; the named server falls back to the case itself."""
        result: dict[str, dict] = {}
        for server in self.servers:
            if server in shared:
                there = shared[server].get(case.get("ShareId") or "")
                if there is None:
                    continue
                accounts = [
                    [account["Nick"], account.get("Username"), account.get("Link"), account.get("Via")]
                    for account in there["Accounts"]
                    if not (server == origin and account["AccountId"] == case["AccountId"])
                ]
                own = 1 if server == origin else 0
                hidden = max(there["AccountCount"] - own - len(accounts), 0)
                members = there["DiscordMembers"]
            elif before and server in before:
                result[server] = before[server]
                continue
            elif server == origin:
                accounts = [
                    [other["Nick"], other.get("Username"), other.get("Link"), other.get("Via")]
                    for other in case["Others"]
                ]
                hidden = max(case["Accounts"] - 1 - len(accounts), 0)
                members = case["DiscordMembers"]
            else:
                continue
            members = sorted(member for member in members if member != case.get("DiscordId"))
            if accounts or hidden or members:
                result[server] = {"accounts": accounts, "hidden": hidden, "members": members}
        return result

    async def public_embed(self, server: str, case: dict, linked: dict) -> discord.Embed:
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
        # The rest of the chain on every game server: accounts on the same
        # devices or Discord members, and the other Discord members.
        others, more, members = [], 0, []
        for there, found in linked.items():
            for nick, username, *why in found["accounts"]:
                name = f"{text(nick)} (`{username}`)" if username else text(nick)
                where = f" on {text(there)}" if there != server else ""
                because = reason(*why)
                others.append(f"• {name}{where}" + (f": {because}" if because else ""))
            more += found["hidden"]
            members += [member for member in found["members"] if member not in members]
        if others or more:
            embed.add_field(name="Linked accounts also banned", value=fit(others, more), inline=False)
        if members:
            names = [(await self.discord_name(member)).replace("\n", " ") for member in members[:MAX_MEMBERS]]
            embed.add_field(
                name="Linked Discord members also banned",
                value=fit(names, max(len(members) - MAX_MEMBERS, 0)),
                inline=False,
            )
        return embed

    async def staff_embed(self, server: str, case: dict, linked: dict) -> discord.Embed:
        embed = await self.public_embed(server, case, linked)
        embed.title = f"Case {case['CaseId']}: {text(case['Nick'])}"
        embed.add_field(name="Account ID", value=str(case["AccountId"]))
        accounts = 1 + sum(len(found["accounts"]) + found["hidden"] for found in linked.values())
        servers = len({server, *linked})
        embed.add_field(
            name="Reach",
            value=f"{accounts} account(s) on {servers} game server(s), {case['Devices']} device(s) on {text(server)}",
        )
        embed.set_footer(text="Staff only. Linked accounts come from shared devices and Discord members: a shared PC links family too.")
        return embed

    async def post(self, server: str, case: dict) -> bool:
        """Post a case; False if a channel couldn't take it, to try again next time."""
        public = await self.channel(settings.SHAME_CHANNEL_ID)
        staff = await self.channel(settings.SHAME_STAFF_CHANNEL_ID)
        if (settings.SHAME_CHANNEL_ID and public is None) or (settings.SHAME_STAFF_CHANNEL_ID and staff is None):
            return False
        share_id = case.get("ShareId")
        linked = self.linked(server, case, await self.shared([share_id] if share_id else []), None)
        sent = staff_sent = None
        try:
            if public is not None:
                sent = await public.send(embed=await self.public_embed(server, case, linked))
            if staff is not None:
                staff_sent = await staff.send(embed=await self.staff_embed(server, case, linked))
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
                "INSERT OR REPLACE INTO shame_posts (server, case_id, channel_id, message_id, staff_channel_id, "
                "staff_message_id, share_id, case_json, linked) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    server,
                    case["CaseId"],
                    sent and sent.channel.id,
                    sent and sent.id,
                    staff_sent and staff_sent.channel.id,
                    staff_sent and staff_sent.id,
                    share_id,
                    json.dumps(case),
                    json.dumps(linked, sort_keys=True),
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
            fields["After"] = str(after)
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
                fields["After"] = str(after)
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
        await self.refresh()

    async def refresh(self):
        """Edit posts whose chain grew or shrank on any game server: sharing a
        ban with the other servers finishes after it is posted, and a server
        that finds more extends the case."""
        rows = self.db.execute(
            "SELECT server, case_id, channel_id, message_id, staff_channel_id, staff_message_id, share_id, case_json, linked "
            "FROM shame_posts WHERE share_id IS NOT NULL AND case_json IS NOT NULL"
        ).fetchall()
        if not rows:
            return
        shared = await self.shared(sorted({row[6] for row in rows}))
        if not shared:
            return
        for server, case_id, channel_id, message_id, staff_channel_id, staff_message_id, _, case_json, before in rows:
            case = json.loads(case_json)
            before = json.loads(before) if before else None
            linked = self.linked(server, case, shared, before)
            if json.dumps(linked, sort_keys=True) == json.dumps(before, sort_keys=True):
                continue
            try:
                for target, message, build in (
                    (channel_id, message_id, self.public_embed),
                    (staff_channel_id, staff_message_id, self.staff_embed),
                ):
                    channel = await self.channel(target) if message else None
                    if channel is not None:
                        try:
                            await channel.get_partial_message(message).edit(  # type: ignore[union-attr]
                                embed=await build(server, case, linked)
                            )
                        except discord.NotFound:
                            pass
            except discord.HTTPException as error:
                # Stays as it was; tried again next time.
                log.warning("Could not update ban case %s from %s: %s", case_id, server, error)
                continue
            with self.db:
                self.db.execute(
                    "UPDATE shame_posts SET linked = ? WHERE server = ? AND case_id = ?",
                    (json.dumps(linked, sort_keys=True), server, case_id),
                )
            log.info("Updated ban case %s from %s with its accounts on other game servers", case_id, server)

    @feed.before_loop
    async def before_feed(self):
        await self.bot.wait_until_ready()


async def setup(bot):
    if not (settings.GAME_SERVERS and (settings.SHAME_CHANNEL_ID or settings.SHAME_STAFF_CHANNEL_ID)):
        log.info("Hall of Shame disabled; set GAME_SERVERS and SHAME_CHANNEL_ID or SHAME_STAFF_CHANNEL_ID.")
        return
    await bot.add_cog(Shame(bot))
