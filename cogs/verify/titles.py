"""Title roles: members show the title they wear in the game as a Discord role.

Every minute the bot asks each game server in TITLE_SERVERS which title every
linked member put on last, on any of their accounts (`discord` on
/cheat/title). The latest one of all servers becomes the member's role; taking
it off shows the title another account still wears, or none. The same answer has
each title's name, colour and icon version (`Catalog`); when the server's list changes,
the bot renames and recolours the role it already made and gives it the new icon. Icons
need a Discord server with role icons (boost level 2). Where servers disagree, the
first in TITLE_SERVERS counts. The weekly rank 1 titles (`rank_one`) are listed
apart from other members; the bot makes those roles at the start and keeps
them. The other roles are made when someone first wears the title and deleted
after a week without one.

The bot only ever gives, takes, changes, moves and deletes roles it made itself, whose
IDs it keeps in title_roles.json. New roles go below TITLE_ROLES_BELOW (or the
bot's own role) once; moderators can then move them, as long as they stay below
the bot's role. Title roles have no permissions and can't be mentioned.
"""

import asyncio
import base64
import binascii
import json
import logging
import time
from pathlib import Path

import discord
from discord.ext import commands, tasks

import settings

from ..utils.gm_api import GMClient, GMError

log = logging.getLogger(__name__)

PATH = "/cheat/title"
STATE = settings.VERIFY_QUESTIONS_PATH.parent / "title_roles.json"
REASON = "Title worn in the game"
KEEP_UNUSED = 7 * 86_400
# Discord allows 250 roles in a server; the last few stay free for moderators.
MAX_ROLES = 240


class Titles(commands.Cog):
    def __init__(self, bot: commands.Bot):
        self.bot = bot
        self.servers = {config.name: GMClient(config.address, config.key) for config in settings.TITLE_SERVERS}
        # Each title's name, colour, `icon` and `rank_one`, from the servers' last answers.
        self.catalog: dict[str, dict] = {}
        # The server each title's entry comes from.
        self.sources: dict[str, str] = {}
        # Each server's last answer, used while it can't be reached.
        self.answers: dict[str, dict] = {}
        # The bot's roles by title, when each was last worn, and those still to be moved into place.
        self.roles: dict[str, int] = {}
        self.worn: dict[str, float] = {}
        self.unplaced: list[int] = []
        # The icon version each role was given.
        self.icons: dict[str, str] = {}
        self.warned: set[str] = set()
        self.load()

    async def cog_load(self):
        self.sync.start()

    async def cog_unload(self):
        self.sync.cancel()

    def load(self):
        try:
            state = json.loads(STATE.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return
        self.roles, self.worn, self.unplaced = state["roles"], state["worn"], state["unplaced"]
        self.icons = state.get("icons", {})

    def save(self):
        STATE.parent.mkdir(parents=True, exist_ok=True)
        temporary = STATE.with_suffix(".tmp")
        temporary.write_text(
            json.dumps({"roles": self.roles, "worn": self.worn, "unplaced": self.unplaced, "icons": self.icons}),
            encoding="utf-8",
        )
        temporary.replace(STATE)

    def warn_once(self, message: str):
        """For problems that last until someone changes something, not every minute."""
        if message not in self.warned:
            self.warned.add(message)
            log.warning(message)

    # What members wear

    async def fetch(self) -> bool:
        """Ask every server; False while one has never answered, as its titles are unknown."""
        for name, api in self.servers.items():
            try:
                # A server without titles yet has no such list (or, with 404, no such action).
                self.answers[name] = await api.post(PATH, {"Action": "discord"})
            except GMError as error:
                if error.status == 404:
                    self.answers[name] = {}
                else:
                    log.warning("Could not fetch worn titles from %s: %s", name, error)
        if len(self.answers) < len(self.servers):
            return False
        self.catalog, self.sources = {}, {}
        for name in self.servers:
            for title, entry in (self.answers[name].get("Catalog") or {}).items():
                if title not in self.catalog:
                    self.catalog[title], self.sources[title] = entry, name
        if not self.catalog:
            # Without names every role would be taken away.
            self.warn_once("No game server sends a title list yet; title roles stay as they are.")
        return bool(self.catalog)

    def wanted(self, guild: discord.Guild) -> dict[int, str]:
        """The title each member in the Discord server shows."""
        latest: dict[int, tuple[int, str]] = {}
        for answer in self.answers.values():
            for item in answer.get("Members") or []:
                member, title = int(item["DiscordId"]), item["Title"]
                if guild.get_member(member) is None:
                    continue
                if member not in latest or item["EquippedAt"] > latest[member][0]:
                    latest[member] = (item["EquippedAt"], title)
        titles = {member: title for member, (_, title) in latest.items()}
        for title in set(titles.values()) - self.catalog.keys():
            self.warn_once(f"Title {title} is in no server's title list; members wearing it get no role.")
        return {member: title for member, title in titles.items() if title in self.catalog}

    # The roles

    def rank_one(self, title: str) -> bool:
        return bool(self.catalog.get(title, {}).get("rank_one"))

    async def new_icon(self, guild: discord.Guild, title: str, role: discord.Role | None = None) -> dict:
        """`display_icon` for a role that doesn't have the title's icon yet; else nothing.

        An icon that can't be fetched now is tried again the next minute."""
        if "ROLE_ICONS" not in guild.features:
            self.warn_once("This Discord server has no role icons (boost level 2); title roles get none.")
            return {}
        version = self.catalog[title].get("icon")
        if version is None:
            return {"display_icon": None} if role is not None and title in self.icons else {}
        if role is not None and role.icon is not None and self.icons.get(title) == version:
            return {}
        try:
            answer = await self.servers[self.sources[title]].post(PATH, {"Action": "discord-icon", "Title": title})
            return {"display_icon": base64.b64decode(answer["Image"], validate=True)}
        except (GMError, KeyError, binascii.Error) as error:
            log.warning("Could not fetch the icon of title %s: %s", title, error)
            return {}

    def remember_icon(self, title: str, icon: dict):
        if icon:
            if icon["display_icon"] is None:
                self.icons.pop(title, None)
            else:
                self.icons[title] = self.catalog[title]["icon"]
            self.save()

    async def delete(self, guild: discord.Guild, title: str, reason: str):
        role = guild.get_role(self.roles[title])
        if role is not None:
            await role.delete(reason=reason)
        self.unplaced = [role_id for role_id in self.unplaced if role_id != self.roles[title]]
        del self.roles[title]
        self.worn.pop(title, None)
        self.icons.pop(title, None)
        self.save()

    async def clean_up(self, guild: discord.Guild, used: set[str], needed: int) -> int:
        """Delete roles nobody wore for a week, and more when Discord's role limit is near.

        Returns how many roles can still be made."""
        spare = sorted(
            (title for title in self.roles if title not in used and not self.rank_one(title)),
            key=lambda title: self.worn.get(title, 0),
        )
        # Counted here: the bot's role list changes only a moment after a deletion.
        free = MAX_ROLES - len(guild.roles)
        excess = needed - free
        for index, title in enumerate(spare):
            if index < excess or time.time() - self.worn.get(title, 0) > KEEP_UNUSED:
                free += guild.get_role(self.roles[title]) is not None
                await self.delete(guild, title, "Nobody wears this title")
        return free

    async def create(self, guild: discord.Guild, title: str) -> discord.Role:
        entry = self.catalog[title]
        icon = await self.new_icon(guild, title)
        role = await guild.create_role(
            name=entry["name"],
            colour=discord.Colour.from_str(entry["colour"]),
            permissions=discord.Permissions.none(),
            hoist=self.rank_one(title),
            mentionable=False,
            reason=REASON,
            **icon,
        )
        self.roles[title] = role.id
        self.worn[title] = time.time()
        self.unplaced.append(role.id)
        self.icons.pop(title, None)
        self.remember_icon(title, icon)
        self.save()
        return role

    async def restyle(self, guild: discord.Guild):
        """Give the bot's existing roles the name, colour and icon the server's list now has."""
        for title, role_id in self.roles.items():
            role, entry = guild.get_role(role_id), self.catalog.get(title)
            if role is None or entry is None:
                continue
            name, colour = entry["name"], discord.Colour.from_str(entry["colour"])
            hoist = self.rank_one(title)
            icon = await self.new_icon(guild, title, role)
            if (role.name, role.colour, role.hoist) == (name, colour, hoist) and not icon:
                continue
            try:
                await role.edit(name=name, colour=colour, hoist=hoist, reason="The title changed in the game", **icon)
                self.remember_icon(title, icon)
            except discord.Forbidden:
                raise
            except discord.HTTPException as error:
                log.warning("Could not update the role of title %s: %s", title, error)

    async def place(self, guild: discord.Guild):
        """Move new roles below the chosen role, rank 1 titles above the others."""
        for _ in range(20):  # Discord announces new roles to the bot a moment after making them.
            if all(guild.get_role(role_id) for role_id in self.unplaced):
                break
            await asyncio.sleep(0.5)
        titles = {role_id: title for title, role_id in self.roles.items()}
        new = [role for role in guild.roles if role.id in self.unplaced and role.id in titles]
        if new:
            order = [role for role in guild.roles if role not in new]  # Lowest first.
            top = guild.me.top_role
            anchor = guild.get_role(settings.TITLE_ROLES_BELOW)
            if settings.TITLE_ROLES_BELOW and anchor is None:
                self.warn_once("TITLE_ROLES_BELOW is not a role in the server; using the bot's own role.")
            if anchor is None or anchor > top or anchor.is_default():
                anchor = top
            ranks = [title for title in self.catalog if self.rank_one(title)]
            new_ranks = [role for title in reversed(ranks) for role in new if role.id == self.roles.get(title)]
            order[order.index(anchor):order.index(anchor)] = new_ranks
            # The others go below the lowest rank 1 role, wherever moderators moved those.
            placed_ranks = [role for role in order if role < top or role in new_ranks]
            placed_ranks = [role for role in placed_ranks if self.rank_one(titles.get(role.id, ""))]
            index = order.index(placed_ranks[0] if placed_ranks else anchor)
            order[index:index] = [role for role in new if role not in new_ranks]
            # Only what moves, and never the roles above the bot's own, which it may not touch.
            moves: dict[discord.abc.Snowflake, int] = {
                role: position
                for position, role in enumerate(order[:order.index(top)])
                if position and role.position != position
            }
            if moves:
                await guild.edit_role_positions(moves, reason=REASON)
        self.unplaced = [role_id for role_id in self.unplaced if guild.get_role(role_id) is None and role_id in titles]
        self.save()

    async def update(self, guild: discord.Guild):
        """Match every member's title role to what they wear."""
        wanted = self.wanted(guild)
        used = set(wanted.values())
        await self.restyle(guild)
        now = time.time()
        for title in used & self.roles.keys():
            self.worn[title] = now
        ranks = {title for title in self.catalog if self.rank_one(title)}
        missing = [title for title in self.catalog if title in used | ranks]
        # A role a moderator deleted is made again once it's needed.
        missing = [title for title in missing if title not in self.roles or guild.get_role(self.roles[title]) is None]
        free = max(await self.clean_up(guild, used, len(missing)), 0)
        if len(missing) > free:
            self.warn_once(f"The server has {MAX_ROLES} roles or more, so some titles get no role.")
        made: dict[str, discord.Role] = {}
        for title in missing[:free]:
            made[title] = await self.create(guild, title)
        if self.unplaced:
            await self.place(guild)
        self.save()

        roles = {title: made.get(title) or guild.get_role(role_id) for title, role_id in self.roles.items()}
        mine = {role.id for role in roles.values() if role is not None}
        for member_id, title in wanted.items():
            member, role = guild.get_member(member_id), roles.get(title)
            if member is not None and role is not None and member.get_role(role.id) is None:
                await self.change(member.add_roles(role, reason=REASON), member)
        for member in guild.members:
            worn = roles.get(wanted.get(member.id, ""))
            old = [role for role in member.roles if role.id in mine and role != worn]
            if old:
                await self.change(member.remove_roles(*old, reason=REASON), member)

    async def change(self, request, member: discord.Member):
        """One failed member (they may have just left) must not stop the others."""
        try:
            await request
        except discord.Forbidden:
            raise
        except discord.HTTPException as error:
            log.warning("Could not change the title role of %s: %s", member.id, error)

    @tasks.loop(minutes=1)
    async def sync(self):
        guild = self.bot.get_guild(settings.VERIFY_GUILD_ID)
        if guild is None or not guild.chunked or not await self.fetch():
            return
        try:
            await self.update(guild)
        except discord.Forbidden:
            self.warn_once("Can't change title roles: the bot needs Manage Roles, and its role above every title role.")
        except discord.HTTPException as error:
            log.warning("Could not update title roles: %s", error)

    @sync.before_loop
    async def before_sync(self):
        await self.bot.wait_until_ready()


async def setup(bot):
    if not (settings.TITLE_ROLES and settings.VERIFY_ENABLED and settings.TITLE_SERVERS):
        log.info("Title roles disabled; set TITLE_ROLES=1, verification and GAME_SERVERS.")
        return
    await bot.add_cog(Titles(bot))
