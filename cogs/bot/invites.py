"""clear-invites: delete every invite link of the current server.

Only members with Manage Server may use it, and the bot needs Manage Server
too (to list and delete invites). Deleting invites can't be undone, so the
command first asks the member to confirm with a button. The server's vanity
URL isn't an ordinary invite and is left alone.
"""

import logging

import discord
from discord.ext import commands

log = logging.getLogger(__name__)

CONFIRM_SECONDS = 60


async def clear_invites(guild: discord.Guild, reason: str) -> tuple[int, int]:
    """Delete the guild's invites; (deleted, failed) counts."""
    deleted = failed = 0
    for invite in await guild.invites():
        try:
            await invite.delete(reason=reason)
            deleted += 1
        except discord.NotFound:
            pass  # Expired or deleted by someone else meanwhile.
        except discord.HTTPException:
            failed += 1
            log.warning("Couldn't delete invite %s in %s", invite.code, guild.id, exc_info=True)
    return deleted, failed


class ConfirmView(discord.ui.View):
    def __init__(self, author: discord.abc.User):
        super().__init__(timeout=CONFIRM_SECONDS)
        self.author = author
        self.message: discord.Message | None = None

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id != self.author.id:
            await interaction.response.send_message("Only the member who ran the command can answer.", ephemeral=True)
            return False
        return True

    async def finish(self, interaction: discord.Interaction, content: str):
        self.stop()
        await interaction.response.edit_message(content=content, view=None)

    @discord.ui.button(label="Delete all invites", style=discord.ButtonStyle.danger)
    async def confirm(self, interaction: discord.Interaction, button: discord.ui.Button):
        guild = interaction.guild
        if guild is None:
            return
        self.stop()
        await interaction.response.edit_message(content="Deleting invites…", view=None)
        try:
            deleted, failed = await clear_invites(guild, f"Cleared by {interaction.user} ({interaction.user.id})")
        except discord.Forbidden:
            await interaction.edit_original_response(content="I need the Manage Server permission to delete invites.")
            return
        log.info("%s (%s) cleared %d invites in %s", interaction.user, interaction.user.id, deleted, guild.id)
        text = f"Deleted {deleted} invite{'s' if deleted != 1 else ''}."
        if failed:
            text += f" {failed} couldn't be deleted; try again in a moment."
        await interaction.edit_original_response(content=text)

    @discord.ui.button(label="Cancel", style=discord.ButtonStyle.secondary)
    async def cancel(self, interaction: discord.Interaction, button: discord.ui.Button):
        await self.finish(interaction, "Cancelled: no invites were deleted.")

    async def on_timeout(self):
        if self.message is not None:
            try:
                await self.message.edit(content="Timed out: no invites were deleted.", view=None)
            except discord.HTTPException:
                pass


class Invites(commands.Cog):
    def __init__(self, bot: commands.Bot):
        self.bot = bot

    @commands.command(
        name="clear-invites",
        aliases=["clearinvites"],
        help="Delete every invite link of this server, after you confirm. Needs Manage Server.",
    )
    @commands.guild_only()
    @commands.has_guild_permissions(manage_guild=True)
    async def clear_invites_command(self, ctx: commands.Context):
        guild = ctx.guild
        if guild is None:
            return
        if not guild.me.guild_permissions.manage_guild:
            await ctx.reply("I need the Manage Server permission to see and delete invites.", mention_author=False)
            return
        invites = await guild.invites()
        if not invites:
            await ctx.reply("This server has no invites to delete.", mention_author=False)
            return
        count = len(invites)
        view = ConfirmView(ctx.author)
        view.message = await ctx.reply(
            f"Delete all **{count}** invite{'s' if count != 1 else ''} of this server? "
            "Anyone with an old link won't be able to join with it. This can't be undone.",
            view=view,
            mention_author=False,
        )


async def setup(bot):
    await bot.add_cog(Invites(bot))
