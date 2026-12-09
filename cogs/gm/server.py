"""GM commands for testers, relayed to the sprk server's private admin listener.

Every command lives under the `gm` group, as a prefix command only (no slash command),
and only runs in the GM_CHANNEL_IDS channels.
To add one: write a `@gm.command(...)` method that calls `self.request(...)`.
"""

import logging
import re
from typing import Literal

import discord
from discord.ext import commands

import settings

from ..utils.gm_api import GMClient, GMError

log = logging.getLogger(__name__)

WORLD_BOSSES = {"mountain": 3, "protianus": 4, "xanadus": 5}
WORLD_BOSS_NAMES = {3: "Mountain Fortress", 4: "Protianus", 5: "Xanadus"}


def world_boss_name(index):
    return WORLD_BOSS_NAMES.get(index, f"#{index}")


def guild_fields(guild):
    """A guild given by ID or by name."""
    guild = guild.strip()
    return {"GuildId": int(guild)} if guild.isdigit() else {"GuildName": guild}


def guild_label(info):
    return f"{info.get('GuildName')} (#{info.get('GuildId')})"


# What each ticket command adds: server Content value and the name shown.
TICKETS = {
    "raid": ("Raid", "Guild Raid tickets"),
    "conquest": ("Conquest", "Guild Conquest keys"),
    "shakmeh": ("Shakmeh", "Devourer Shakmeh tickets"),
    "eclipse": ("Eclipse", "Eclipse keys"),
}


class GM(commands.Cog):
    def __init__(self, client):
        self.client = client
        self.api = GMClient(settings.GM_SERVER, settings.GM_KEY)

    async def cog_check(self, ctx):
        # Testers use these only in the GM channels; elsewhere it's a check failure.
        return ctx.channel is not None and ctx.channel.id in settings.GM_CHANNEL_IDS

    async def request(self, ctx, path, fields=None):
        """Call the GM server; on failure reply with the reason and return None."""
        await ctx.defer()
        log.info("GM %s by %s (%s): %s", path, ctx.author, ctx.author.id, fields)
        try:
            return await self.api.post(path, fields)
        except GMError as error:
            await ctx.send(f"GM command failed: {error}")
            return None

    @commands.group(invoke_without_command=True, description="Tester GM commands for the sprk server")
    @commands.guild_only()
    async def gm(self, ctx):
        prefix = ctx.clean_prefix
        await ctx.send(
            "GM commands:\n"
            f"`{prefix}gm world-boss [boss] [hours]` — show or force the World Boss "
            "(protianus, mountain, xanadus, an index, or auto)\n"
            f"`{prefix}gm conquest [battle|apply|auto] [guild] [<n>h]` — show the Guild Conquest "
            "session, open its battle now, reopen registration (for n hours, default 1h), or return "
            "to the weekly calendar; a guild (name or ID) given is also registered for the session\n"
            f"`{prefix}gm guild-reset <guild> [all|raid|conquest]` — restore a guild's "
            "Guild Raid and/or Guild Conquest bosses to full HP (guild name or ID)\n"
            f"`{prefix}gm guild-ticket <raid|conquest> <amount> <account ID | username | guild:<name or ID>>` — "
            "add Guild Raid tickets or Guild Conquest keys to a player or every member of a guild\n"
            f"`{prefix}gm shakmeh-ticket <amount> <account ID | username | guild:<name or ID>>` — "
            "add Devourer Shakmeh tickets (may go past the normal cap)\n"
            f"`{prefix}gm eclipse-ticket <amount> <account ID | username | guild:<name or ID>>` — "
            "add Eclipse keys (may go past the normal cap)"
        )

    @gm.command(
        name="world-boss",
        aliases=["worldboss", "wb"],
        description="Show the World Boss, or force one over the weekly rotation",
    )
    async def world_boss(
        self,
        ctx,
        boss: str | None = None,
        hours: commands.Range[int, 1, 8760] = 24,
    ):
        fields = {}
        if boss is not None:
            choice = boss.strip().lower()
            if choice == "auto":
                index = 0
            elif choice in WORLD_BOSSES:
                index = WORLD_BOSSES[choice]
            elif choice.isdigit() and int(choice) > 0:
                index = int(choice)
            else:
                await ctx.send(
                    "Unknown boss. Use protianus, mountain, xanadus, a boss index, or auto.",
                    ephemeral=True,
                )
                return
            fields = {"Index": index, "Hours": hours}
        result = await self.request(ctx, "/cheat/world-boss", fields)
        if result is None:
            return
        forced = result.get("Forced")
        embed = discord.Embed(
            title="World Boss" if boss is None else "World Boss updated",
            colour=settings.EMBED_COLOR,
        )
        embed.add_field(name="Active", value=world_boss_name(result.get("Active")))
        embed.add_field(
            name="Source",
            value=f"GM override until {forced.get('Until')}" if forced else "Weekly rotation",
        )
        embed.add_field(
            name="Rotation this week", value=world_boss_name(result.get("Rotation"))
        )
        embed.set_footer(text="Players see a change the next time they open the World Boss.")
        await ctx.send(embed=embed)

    @gm.command(
        name="conquest",
        aliases=["gc"],
        description="Show Guild Conquest, open its battle now, reopen registration, or follow the calendar",
    )
    async def conquest(self, ctx, phase: Literal["battle", "apply", "auto"] | None = None, *args: str):
        # Hours are written like `2h`, so a numeric guild ID is never read as hours.
        hours = [a for a in args if re.fullmatch(r"\d+h", a, re.IGNORECASE)]
        guild = " ".join(a for a in args if a not in hours).strip()
        if len(hours) > 1 or (hours and not 1 <= int(hours[0][:-1]) <= 168):
            await ctx.send("Give hours once, as 1h to 168h.", ephemeral=True)
            return
        fields = {}
        if phase is not None:
            fields = {"Phase": phase.capitalize(), "Hours": int(hours[0][:-1]) if hours else 1}
        if guild:
            fields.update(guild_fields(guild))
        result = await self.request(ctx, "/cheat/conquest", fields)
        if result is None:
            return
        embed = discord.Embed(
            title=f"Guild Conquest session {result.get('SessionIndex')}"
            + ("" if phase is None else " updated"),
            colour=settings.EMBED_COLOR,
        )
        embed.add_field(name="Phase", value=result.get("State"))
        embed.add_field(
            name="Source",
            value="GM override (this session only)" if result.get("Forced") else "Weekly calendar",
        )
        embed.add_field(
            name="Times (UTC)",
            value=f"Registration ends {result.get('ApplyEndTime')}\n"
            f"Battle {result.get('BattleStartedTime')} → {result.get('BattleEndTime')}",
            inline=False,
        )
        if result.get("Guild"):
            info = result["Guild"]
            embed.add_field(
                name="Registered",
                value=f"{guild_label(info)}, group {info.get('GroupIndex')}",
                inline=False,
            )
        embed.set_footer(
            text="Only registered guilds can fight. Players see the change when they reopen Guild Conquest."
        )
        await ctx.send(embed=embed)

    @gm.command(
        name="guild-reset",
        aliases=["guildreset", "gr"],
        description="Restore a guild's Guild Raid and/or Guild Conquest bosses to full HP",
    )
    async def guild_reset(
        self,
        ctx,
        guild: str,
        content: Literal["all", "raid", "conquest"] = "all",
    ):
        result = await self.request(
            ctx,
            "/cheat/guild-boss-reset",
            {"Content": content.capitalize(), **guild_fields(guild)},
        )
        if result is None:
            return
        embed = discord.Embed(
            title=f"Guild bosses reset: {guild_label(result)}",
            colour=settings.EMBED_COLOR,
        )
        raids = result.get("Raid") or []
        if raids:
            embed.add_field(
                name="Guild Raid",
                value="\n".join(
                    f"Chapter {raid['ChapterIndex']}: stage {raid['DungeonIndex']}, "
                    f"{raid['MonsterHp0']:,} HP"
                    for raid in raids
                ),
                inline=False,
            )
        conquest = result.get("Conquest")
        if conquest:
            embed.add_field(
                name=f"Guild Conquest (session {conquest.get('SessionIndex')})",
                value="\n".join(
                    f"Boss {boss['Level']}: {boss['MonsterHp0']:,} HP"
                    for boss in conquest.get("Bosses", [])
                ),
                inline=False,
            )
        embed.set_footer(
            text="Kill rewards can be earned again; damage scores and rankings are kept. "
            "Players see the change when they reopen the content."
        )
        await ctx.send(embed=embed)

    @gm.command(
        name="guild-ticket",
        aliases=["guildticket", "gt"],
        description="Add Guild Raid tickets or Guild Conquest keys to a player or a whole guild",
    )
    async def guild_ticket(
        self,
        ctx,
        content: Literal["raid", "conquest"],
        amount: commands.Range[int, 1, 1000],
        account: str | None = None,
        guild: str | None = None,
    ):
        await self.add_tickets(ctx, content, amount, account, guild)

    @gm.command(
        name="shakmeh-ticket",
        aliases=["shakmehticket", "st"],
        description="Add Devourer Shakmeh tickets to a player or a whole guild",
    )
    async def shakmeh_ticket(
        self,
        ctx,
        amount: commands.Range[int, 1, 1000],
        account: str | None = None,
        guild: str | None = None,
    ):
        await self.add_tickets(ctx, "shakmeh", amount, account, guild)

    @gm.command(
        name="eclipse-ticket",
        aliases=["eclipseticket", "et"],
        description="Add Eclipse keys to a player or a whole guild",
    )
    async def eclipse_ticket(
        self,
        ctx,
        amount: commands.Range[int, 1, 1000],
        account: str | None = None,
        guild: str | None = None,
    ):
        await self.add_tickets(ctx, "eclipse", amount, account, guild)

    async def add_tickets(self, ctx, content, amount, account, guild):
        """Shared by the ticket commands: add `amount` of `content` to a player or a guild."""
        account = account.strip() if account else None
        # The prefix form has one target slot: `guild:<name or ID>` names a guild.
        if account and account.lower().startswith("guild:") and guild is None:
            account, guild = None, account[len("guild:"):]
        guild = guild.strip() if guild else None
        if (account is None) == (guild is None):
            await ctx.send("Give either an account (ID or username) or a guild.", ephemeral=True)
            return
        server_content, kind = TICKETS[content]
        fields = {"Content": server_content, "Amount": amount}
        # The server takes an account ID or a username, and refuses a value that is both.
        fields.update({"Player": account} if account is not None else guild_fields(guild))
        # Raid/Conquest keep the original route, which older servers also serve.
        path = "/cheat/guild-ticket" if content in ("raid", "conquest") else "/cheat/ticket"
        result = await self.request(ctx, path, fields)
        if result is None:
            return
        accounts = result.get("Accounts", [])
        if result.get("Guild"):
            target = guild_label(result["Guild"])
        else:
            target = f"account {accounts[0]['AccountId']}" if accounts else str(account)
            if account and not account.isdigit():
                target += f" ({account})"
        embed = discord.Embed(
            title=f"Added {amount} {kind} to {target}",
            colour=settings.EMBED_COLOR,
        )
        lines = [f"Account {a['AccountId']}: now {a['NewValue']}" for a in accounts]
        shown = "\n".join(lines[:25])
        if len(lines) > 25:
            shown += f"\n…and {len(lines) - 25} more"
        embed.add_field(name=f"Players ({len(lines)})", value=shown or "None", inline=False)
        embed.set_footer(text="Players see the new count when they reopen the content.")
        await ctx.send(embed=embed)


async def setup(client):
    if not (settings.GM_SERVER and settings.GM_KEY and settings.GM_CHANNEL_IDS):
        log.info("GM commands disabled; set GM_SERVER, GM_KEY and GM_CHANNEL_IDS.")
        return
    await client.add_cog(GM(client))
