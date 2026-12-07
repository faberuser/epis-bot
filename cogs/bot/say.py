"""/say: post a message as the bot, written like a normal Discord message.

Slash command options lose line breaks, so the text comes from a form with a
multi-line box (up to 4000 characters) or from an attached .md/.txt file.
Longer text is sent as several messages, split between lines. Only members
with Manage Server may use it, and only in channels they can post in.
"""

import logging
import re

import discord
from discord import app_commands
from discord.ext import commands

log = logging.getLogger(__name__)

LIMIT = 2000  # Characters in one Discord message.
MAX_FILE_BYTES = 100_000
FENCE = "```"
MESSAGE_LINK = re.compile(r"/channels/(\d+)/(\d+)/(\d+)")


def split_message(text: str, limit: int = LIMIT) -> list[str]:
    """Pieces of at most `limit` characters, split between lines when possible;
    a code block cut in two is closed and reopened so both halves render."""
    pieces = []
    text = text.strip("\n")
    reopen = ""
    while text:
        text = reopen + text
        if len(text) <= limit:
            pieces.append(text)
            break
        room = limit - len(FENCE) - 1  # Space to close a code block.
        cut = text.rfind("\n", 0, room)
        if cut <= len(reopen):
            cut = text.rfind(" ", 0, room)
        if cut <= len(reopen):
            cut = room
        piece, text = text[:cut], text[cut:].lstrip("\n")
        reopen = ""
        if piece.count(FENCE) % 2:
            # Reopen with the same language tag, e.g. ```py.
            opening = piece[piece.rfind(FENCE):].split("\n", 1)[0]
            piece += "\n" + FENCE
            reopen = opening + "\n"
        pieces.append(piece)
    return [p for p in pieces if p.strip()]


def mentions(allow: bool) -> discord.AllowedMentions:
    return discord.AllowedMentions.all() if allow else discord.AllowedMentions.none()


# Channels /say can post in and edit messages of.
POSTABLE = (discord.TextChannel, discord.Thread, discord.VoiceChannel)


def can_post(member: discord.abc.User, channel) -> str | None:
    """Why the member or the bot can't post there, or None."""
    if not isinstance(channel, POSTABLE):
        return "Pick a text channel or thread."
    if not isinstance(member, discord.Member):
        return "Use this in a server."
    if not member.guild_permissions.manage_guild:
        return "You need the Manage Server permission."
    mine = channel.permissions_for(member)
    if not (mine.view_channel and mine.send_messages):
        return f"You can't post in {channel.mention} yourself."
    bot = channel.permissions_for(channel.guild.me)
    if not (bot.view_channel and bot.send_messages):
        return f"I can't post in {channel.mention}: give me View Channel and Send Messages there."
    return None


async def post(channel, text: str, allow_mentions: bool) -> discord.Message | None:
    """Send the text, split as needed; the first message, or None if the text
    was only blank lines (nothing sent)."""
    first = None
    for piece in split_message(text):
        message = await channel.send(piece, allowed_mentions=mentions(allow_mentions))
        first = first or message
    return first


class SayModal(discord.ui.Modal, title="Post as the bot"):
    text = discord.ui.TextInput(
        label="Message (Discord markdown works)",
        style=discord.TextStyle.paragraph,
        max_length=4000,
        placeholder="**Bold**, *italic*, # Headings, - lists, ```code```, links, emoji…",
    )

    def __init__(self, channel, allow_mentions: bool):
        super().__init__()
        self.channel = channel
        self.allow_mentions = allow_mentions

    async def on_submit(self, interaction: discord.Interaction):
        await interaction.response.defer(ephemeral=True, thinking=True)
        try:
            message = await post(self.channel, self.text.value, self.allow_mentions)
        except discord.HTTPException as error:
            await interaction.followup.send(f"Couldn't post it: {error.text or error}", ephemeral=True)
            return
        if message is None:
            await interaction.followup.send("There was nothing to post: the message was blank.", ephemeral=True)
            return
        log.info("%s (%s) posted with /say in #%s", interaction.user, interaction.user.id, self.channel)
        await interaction.followup.send(f"Posted: {message.jump_url}", ephemeral=True)


class EditModal(discord.ui.Modal, title="Edit the bot's message"):
    text = discord.ui.TextInput(label="Message", style=discord.TextStyle.paragraph, max_length=LIMIT)

    def __init__(self, message: discord.Message, allow_mentions: bool):
        super().__init__()
        self.message = message
        self.allow_mentions = allow_mentions
        self.text.default = message.content

    async def on_submit(self, interaction: discord.Interaction):
        try:
            await self.message.edit(content=self.text.value, allowed_mentions=mentions(self.allow_mentions))
        except discord.HTTPException as error:
            await interaction.response.send_message(f"Couldn't edit it: {error.text or error}", ephemeral=True)
            return
        log.info("%s (%s) edited %s with /say-edit", interaction.user, interaction.user.id, self.message.jump_url)
        await interaction.response.send_message(f"Edited: {self.message.jump_url}", ephemeral=True)


class Say(commands.Cog):
    def __init__(self, bot: commands.Bot):
        self.bot = bot

    @app_commands.command(name="say", description="Post a message as the bot (Discord markdown works)")
    @app_commands.describe(
        channel="Where to post it (default: this channel)",
        file="A .md or .txt file to post instead of typing it in the form",
        allow_mentions="Let @everyone, @here, role and user mentions ping (default: no pings)",
    )
    @app_commands.guild_only()
    @app_commands.default_permissions(manage_guild=True)
    async def say(
        self,
        interaction: discord.Interaction,
        channel: discord.TextChannel | discord.Thread | None = None,
        file: discord.Attachment | None = None,
        allow_mentions: bool = False,
    ):
        target = channel or interaction.channel
        problem = can_post(interaction.user, target)
        if problem:
            await interaction.response.send_message(problem, ephemeral=True)
            return
        if file is None:
            await interaction.response.send_modal(SayModal(target, allow_mentions))
            return
        if file.size > MAX_FILE_BYTES:
            await interaction.response.send_message("That file is too big (100 KB at most).", ephemeral=True)
            return
        await interaction.response.defer(ephemeral=True, thinking=True)
        try:
            text = (await file.read()).decode("utf-8-sig")
        except UnicodeDecodeError:
            await interaction.followup.send("That file isn't plain text (UTF-8). Use a .md or .txt file.", ephemeral=True)
            return
        if not text.strip():
            await interaction.followup.send("That file is empty.", ephemeral=True)
            return
        try:
            message = await post(target, text.replace("\r\n", "\n"), allow_mentions)
        except discord.HTTPException as error:
            await interaction.followup.send(f"Couldn't post it: {error.text or error}", ephemeral=True)
            return
        if message is None:
            await interaction.followup.send("That file has only blank lines.", ephemeral=True)
            return
        parts = len(split_message(text.replace("\r\n", "\n")))
        log.info("%s (%s) posted %s with /say in #%s", interaction.user, interaction.user.id, file.filename, target)
        await interaction.followup.send(
            f"Posted{f' as {parts} messages' if parts > 1 else ''}: {message.jump_url}", ephemeral=True
        )

    @commands.command(name="say", help="Post the rest of your message as the bot: say [#channel] <text or attached file>")
    @commands.guild_only()
    async def say_prefix(self, ctx: commands.Context):
        """A normal message keeps its markdown and line breaks, so the text is
        taken as typed: everything after the command, or an attached file."""
        if ctx.guild is None or not isinstance(ctx.author, discord.Member):
            return
        if not ctx.author.guild_permissions.manage_guild:
            await ctx.reply("You need the Manage Server permission.", mention_author=False)
            return
        text = ctx.message.content[len(ctx.prefix or "") + len(ctx.invoked_with or ""):]
        target = ctx.channel
        # An optional channel mention first: say #announcements ...
        match = re.match(r"\s*<#(\d+)>", text)
        if match:
            target = ctx.guild.get_channel_or_thread(int(match.group(1)))
            text = text[match.end():]
        text = text.strip("\n").lstrip(" ")
        attachment = ctx.message.attachments[0] if ctx.message.attachments else None
        if attachment is not None and not text:
            if attachment.size > MAX_FILE_BYTES:
                await ctx.reply("That file is too big (100 KB at most).", mention_author=False)
                return
            try:
                text = (await attachment.read()).decode("utf-8-sig").replace("\r\n", "\n")
            except UnicodeDecodeError:
                await ctx.reply("That file isn't plain text (UTF-8). Use a .md or .txt file.", mention_author=False)
                return
        if not text.strip():
            await ctx.reply(
                f"Write the message after the command, e.g. `{ctx.clean_prefix}say #news **Hello**`, "
                "or attach a .md/.txt file. Pings are off; use `/say` with `allow_mentions` to ping.",
                mention_author=False,
            )
            return
        problem = can_post(ctx.author, target)
        if problem:
            await ctx.reply(problem, mention_author=False)
            return
        try:
            message = await post(target, text, allow_mentions=False)
        except discord.HTTPException as error:
            await ctx.reply(f"Couldn't post it: {error.text or error}", mention_author=False)
            return
        if message is None:
            await ctx.reply("There was nothing to post: the message was blank.", mention_author=False)
            return
        log.info("%s (%s) posted with %ssay in #%s", ctx.author, ctx.author.id, ctx.prefix, target)
        if target == ctx.channel:
            try:
                await ctx.message.delete()  # Leave only the bot's message behind.
            except discord.HTTPException:
                pass
        else:
            await ctx.reply(f"Posted: {message.jump_url}", mention_author=False)

    @app_commands.command(name="say-edit", description="Edit a message the bot posted")
    @app_commands.describe(
        message_link="The message's link (right-click it → Copy Message Link)",
        allow_mentions="Let mentions in the new text ping (default: no pings)",
    )
    @app_commands.guild_only()
    @app_commands.default_permissions(manage_guild=True)
    async def say_edit(self, interaction: discord.Interaction, message_link: str, allow_mentions: bool = False):
        match = MESSAGE_LINK.search(message_link)
        if interaction.guild is None or not match or int(match.group(1)) != interaction.guild_id:
            await interaction.response.send_message("That isn't a link to a message in this server.", ephemeral=True)
            return
        channel = interaction.guild.get_channel_or_thread(int(match.group(2)))
        problem = can_post(interaction.user, channel)
        if problem or not isinstance(channel, POSTABLE):
            await interaction.response.send_message(problem or "Pick a text channel or thread.", ephemeral=True)
            return
        try:
            message = await channel.fetch_message(int(match.group(3)))
        except discord.HTTPException:
            await interaction.response.send_message("I can't find that message.", ephemeral=True)
            return
        if self.bot.user is None or message.author.id != self.bot.user.id:
            await interaction.response.send_message("I can only edit my own messages.", ephemeral=True)
            return
        await interaction.response.send_modal(EditModal(message, allow_mentions))


async def setup(bot):
    await bot.add_cog(Say(bot))
