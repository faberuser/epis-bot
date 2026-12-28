"""honeypot: a channel that bans whoever posts in it.

Hacked accounts post scam links in every channel they can. A member with Manage
Server turns a channel into a trap with `honeypot on`; the bot posts a warning
there, then bans anyone who sends a message in it and deletes what they sent in
the whole server in the last hour. Moderators, bots and webhooks are left alone.
Bans are reported to a log channel if one was given.
"""

import json
import logging
from pathlib import Path

import discord
from discord.ext import commands

import settings

log = logging.getLogger(__name__)

STATE = Path(__file__).resolve().parents[2] / "data" / "honeypots.json"
CONFIRM_SECONDS = 60
DELETE_SECONDS = 60 * 60
REASON = "Honeypot: posted in a trap channel (likely a hacked account)"
WARNING = (
    "# ⚠️ Do not send messages here\n"
    "This channel is a trap for hacked accounts that post scam links. "
    "**Anyone who sends a message here is banned automatically.**"
)
# Any of these makes a member a moderator, unless @everyone has it too.
MOD_PERMISSIONS = discord.Permissions(
    manage_messages=True, pin_messages=True, moderate_members=True, kick_members=True, ban_members=True
)
# What members can send themselves; joins, boosts and the like are system messages.
SENT = (discord.MessageType.default, discord.MessageType.reply)


def is_moderator(member: discord.Member) -> bool:
    mine = member.guild_permissions
    if mine.administrator or mine.manage_guild:
        return True
    return bool(mine.value & MOD_PERMISSIONS.value & ~member.guild.default_role.permissions.value)


def read_state() -> dict[int, int | None]:
    """Each trap channel's ID with its log channel's."""
    try:
        return {int(key): value for key, value in json.loads(STATE.read_text(encoding="utf-8")).items()}
    except FileNotFoundError:
        return {}


def write_state(traps: dict[int, int | None]) -> None:
    STATE.parent.mkdir(parents=True, exist_ok=True)
    partial = STATE.with_suffix(".tmp")
    partial.write_text(json.dumps(traps, indent=4), encoding="utf-8")
    partial.replace(STATE)


def missing_permissions(channel: discord.TextChannel, log_channel: discord.TextChannel | None) -> str | None:
    """What the bot still needs, or None."""
    me = channel.guild.me
    if not me.guild_permissions.ban_members:
        return "I need the Ban Members permission."
    for target in filter(None, (channel, log_channel)):
        mine = target.permissions_for(me)
        if not (mine.view_channel and mine.send_messages):
            return f"I need View Channel and Send Messages in {target.mention}."
    if log_channel and not log_channel.permissions_for(me).embed_links:
        return f"I need Embed Links in {log_channel.mention}."
    return None


class ConfirmView(discord.ui.View):
    def __init__(self, cog: "Honeypot", author: discord.abc.User, channel: discord.TextChannel, log_channel):
        super().__init__(timeout=CONFIRM_SECONDS)
        self.cog = cog
        self.author = author
        self.channel = channel
        self.log_channel = log_channel
        self.message: discord.Message | None = None

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id != self.author.id:
            await interaction.response.send_message("Only the member who ran the command can answer.", ephemeral=True)
            return False
        return True

    @discord.ui.button(label="Ban anyone who posts there", style=discord.ButtonStyle.danger)
    async def confirm(self, interaction: discord.Interaction, button: discord.ui.Button):
        self.stop()
        await interaction.response.defer()
        try:
            # The warning goes first, so nobody is banned without one.
            await self.channel.send(WARNING)
        except discord.HTTPException as error:
            await interaction.edit_original_response(content=f"Couldn't post the warning, so it's still off: {error.text or error}", view=None)
            return
        self.cog.traps[self.channel.id] = self.log_channel.id if self.log_channel else None
        write_state(self.cog.traps)
        log.info("%s (%s) made #%s (%s) a honeypot", interaction.user, interaction.user.id, self.channel, self.channel.id)
        await interaction.edit_original_response(content=f"{self.channel.mention} is now a honeypot.", view=None)

    @discord.ui.button(label="Cancel", style=discord.ButtonStyle.secondary)
    async def cancel(self, interaction: discord.Interaction, button: discord.ui.Button):
        self.stop()
        await interaction.response.edit_message(content="Cancelled: nothing changed.", view=None)

    async def on_timeout(self):
        if self.message is not None:
            try:
                await self.message.edit(content="Timed out: nothing changed.", view=None)
            except discord.HTTPException:
                pass


class Honeypot(commands.Cog):
    def __init__(self, bot: commands.Bot):
        self.bot = bot
        self.traps = read_state()
        self.banning: set[tuple[int, int]] = set()

    @commands.group(
        invoke_without_command=True,
        help="A channel that bans whoever posts in it, for hacked accounts. Needs Manage Server.",
    )
    @commands.guild_only()
    @commands.has_guild_permissions(manage_guild=True)
    async def honeypot(self, ctx: commands.Context):
        traps = [
            f"<#{channel_id}>" + (f" (reports in <#{log_id}>)" if log_id else "")
            for channel_id, log_id in self.traps.items()
            if ctx.guild.get_channel(channel_id)
        ]
        prefix = ctx.clean_prefix
        await ctx.send(
            f"Honeypots: {', '.join(traps) or 'none'}\n"
            f"`{prefix}honeypot on [#channel] [#log-channel]`: ban anyone but moderators who posts there "
            "(this channel if you name none)\n"
            f"`{prefix}honeypot off [#channel]`: turn it off"
        )

    @honeypot.command(name="on", help="Ban anyone but moderators who posts in the channel, after you confirm")
    @commands.guild_only()
    @commands.has_guild_permissions(manage_guild=True)
    async def turn_on(
        self,
        ctx: commands.Context,
        channel: discord.TextChannel | None = None,
        log_channel: discord.TextChannel | None = None,
    ):
        target = channel or ctx.channel
        if not isinstance(target, discord.TextChannel):
            await ctx.send("Use this in a text channel, or name one.")
            return
        if log_channel == target or (log_channel and log_channel.id in self.traps):
            await ctx.send("Reports need a channel that isn't a honeypot.")
            return
        if target.id in self.traps.values():
            await ctx.send(f"{target.mention} gets the reports of another honeypot.")
            return
        problem = missing_permissions(target, log_channel)
        if problem:
            await ctx.send(problem)
            return
        view = ConfirmView(self, ctx.author, target, log_channel)
        reports = f" Bans are reported in {log_channel.mention}." if log_channel else ""
        view.message = await ctx.send(
            f"Make {target.mention} a honeypot? Anyone but moderators who sends a message there is **banned at once**, "
            f"and everything they sent in this server in the last hour is deleted.{reports}",
            view=view,
        )

    @honeypot.command(name="off", help="Stop banning members who post in the channel")
    @commands.guild_only()
    @commands.has_guild_permissions(manage_guild=True)
    async def turn_off(self, ctx: commands.Context, channel: discord.TextChannel | None = None):
        target = channel or ctx.channel
        if target.id not in self.traps:
            await ctx.send(f"{target.mention} isn't a honeypot.")
            return
        del self.traps[target.id]
        write_state(self.traps)
        log.info("%s (%s) turned off the honeypot #%s (%s)", ctx.author, ctx.author.id, target, target.id)
        await ctx.send(f"{target.mention} is no longer a honeypot. You can delete my warning there.")

    @commands.Cog.listener()
    async def on_guild_channel_delete(self, channel: discord.abc.GuildChannel):
        if channel.id in self.traps:
            del self.traps[channel.id]
            write_state(self.traps)

    @commands.Cog.listener()
    async def on_message(self, message: discord.Message):
        # A thread counts as the channel it is in.
        trap = next(
            (i for i in (message.channel.id, getattr(message.channel, "parent_id", None)) if i in self.traps), None
        )
        member = message.author
        if (
            trap is None
            or message.guild is None
            or member.bot
            or message.webhook_id
            or message.type not in SENT
            or (isinstance(member, discord.Member) and is_moderator(member))
        ):
            return
        key = (message.guild.id, member.id)
        if key in self.banning:
            return  # Several messages at once: one ban deletes them all.
        self.banning.add(key)
        try:
            await self.spring(message, self.traps[trap])
        finally:
            self.banning.discard(key)

    async def spring(self, message: discord.Message, log_id: int | None):
        member, guild = message.author, message.guild
        problem = None
        try:
            await guild.ban(member, reason=REASON, delete_message_seconds=DELETE_SECONDS)
            log.info("Honeypot banned %s (%s) in %s", member, member.id, guild.id)
        except discord.HTTPException as error:
            problem = error.text or str(error)
            log.warning("Honeypot couldn't ban %s (%s) in %s: %s", member, member.id, guild.id, problem)
            try:
                await message.delete()
            except discord.HTTPException:
                pass
        channel = guild.get_channel(log_id) if log_id else None
        if channel is None:
            return
        embed = discord.Embed(
            title="Honeypot: couldn't ban a member" if problem else "Honeypot: member banned",
            description=f"{member.mention} {discord.utils.escape_markdown(str(member))} (`{member.id}`)",
            colour=settings.EMBED_COLOR,
        )
        # In a code block, so a scam link can't be clicked.
        sent = message.content.replace("`", "'")[:900] or "(no text)"
        embed.add_field(name="Message", value=f"```\n{sent}\n```", inline=False)
        if problem:
            embed.add_field(name="Problem", value=f"{problem}. Is my role above theirs?"[:1024], inline=False)
        else:
            embed.set_footer(text="Probably hacked: unban them once they have their account back.")
        try:
            await channel.send(embed=embed)
        except discord.HTTPException as error:
            log.warning("Couldn't report a honeypot ban: %s", error)


async def setup(bot):
    await bot.add_cog(Honeypot(bot))
