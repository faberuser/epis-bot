"""GM commands for testers, relayed to the sprk server's private admin listener.

Every command lives under the `gm` group and only runs in the GM_CHANNEL_IDS channels.
To add one: write a `@gm.command(...)` method that calls `self.request(...)`.
"""

import logging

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
            "(protianus, mountain, xanadus, an index, or auto)"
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


async def setup(client):
    if not (settings.GM_SERVER and settings.GM_KEY and settings.GM_CHANNEL_IDS):
        log.info("GM commands disabled; set GM_SERVER, GM_KEY and GM_CHANNEL_IDS.")
        return
    await client.add_cog(GM(client))
