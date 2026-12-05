"""GM commands for testers, relayed to the sprk server's private admin listener.

Every command lives under the `gm` group and only runs in the GM_CHANNEL_IDS channels.
To add one: write a `@gm.command(...)` method that calls `self.request(...)`.
"""

import logging
from typing import Literal

import discord
from discord import app_commands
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

    @commands.hybrid_group(description="Tester GM commands for the sprk server")
    @commands.guild_only()
    async def gm(self, ctx):
        prefix = ctx.clean_prefix
        await ctx.send(
            "GM commands:\n"
            f"`{prefix}gm world-boss [boss] [hours]` — show or force the World Boss "
            "(protianus, mountain, xanadus, an index, or auto)\n"
            f"`{prefix}gm guild-reset <guild> [all|raid|conquest]` — restore a guild's "
            "Guild Raid and/or Guild Conquest bosses to full HP (guild name or ID)\n"
            f"`{prefix}gm guild-ticket <raid|conquest> <amount> <account ID | guild name>` — "
            "add Guild Raid tickets or Guild Conquest keys to a player or every member of a guild"
        )

    @gm.command(
        name="world-boss",
        aliases=["worldboss", "wb"],
        description="Show the World Boss, or force one over the weekly rotation",
    )
    @app_commands.describe(
        boss="protianus, mountain, xanadus, a boss index, or auto to return to the rotation",
        hours="How long a forced boss stays active (default 24)",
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

    @world_boss.autocomplete("boss")
    async def world_boss_autocomplete(self, interaction, current: str):
        options = {key: WORLD_BOSS_NAMES[index] for key, index in WORLD_BOSSES.items()}
        options["auto"] = "auto (weekly rotation)"
        return [
            app_commands.Choice(name=name, value=key)
            for key, name in options.items()
            if current.lower() in key
        ]

    @gm.command(
        name="guild-reset",
        aliases=["guildreset", "gr"],
        description="Restore a guild's Guild Raid and/or Guild Conquest bosses to full HP",
    )
    @app_commands.describe(
        guild="Guild name or ID",
        content="Which bosses to reset (default: all)",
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
    @app_commands.describe(
        content="Guild Raid tickets or Guild Conquest keys",
        amount="How many to add (1-1000)",
        account="A player's account ID",
        guild="A guild name or ID: every member gets the tickets",
    )
    async def guild_ticket(
        self,
        ctx,
        content: Literal["raid", "conquest"],
        amount: commands.Range[int, 1, 1000],
        account: int | None = None,
        guild: str | None = None,
    ):
        if (account is None) == (guild is None):
            await ctx.send("Give either an account ID or a guild.", ephemeral=True)
            return
        fields = {"Content": content.capitalize(), "Amount": amount}
        fields.update({"AccountId": account} if account is not None else guild_fields(guild))
        result = await self.request(ctx, "/cheat/guild-ticket", fields)
        if result is None:
            return
        kind = "Guild Raid tickets" if content == "raid" else "Guild Conquest keys"
        accounts = result.get("Accounts", [])
        target = guild_label(result["Guild"]) if result.get("Guild") else f"account {account}"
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
