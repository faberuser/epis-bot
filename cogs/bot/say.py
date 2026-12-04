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


def can_post(member: discord.Member, channel) -> str | None:
    """Why the member or the bot can't post there, or None."""
    if not isinstance(channel, (discord.TextChannel, discord.Thread, discord.VoiceChannel)):
        return "Pick a text channel or thread."
    if not member.guild_permissions.manage_guild:
        return "You need the Manage Server permission."
    mine = channel.permissions_for(member)
    if not (mine.view_channel and mine.send_messages):
        return f"You can't post in {channel.mention} yourself."
    bot = channel.permissions_for(channel.guild.me)
    if not (bot.view_channel and bot.send_messages):
        return f"I can't post in {channel.mention}: give me View Channel and Send Messages there."
    return None


async def post(channel, text: str, allow_mentions: bool) -> discord.Message:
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
        parts = len(split_message(text.replace("\r\n", "\n")))
        log.info("%s (%s) posted %s with /say in #%s", interaction.user, interaction.user.id, file.filename, target)
        await interaction.followup.send(
            f"Posted{f' as {parts} messages' if parts > 1 else ''}: {message.jump_url}", ephemeral=True
        )

    @app_commands.command(name="say-edit", description="Edit a message the bot posted")
    @app_commands.describe(
        message_link="The message's link (right-click it → Copy Message Link)",
        allow_mentions="Let mentions in the new text ping (default: no pings)",
    )
    @app_commands.guild_only()
    @app_commands.default_permissions(manage_guild=True)
    async def say_edit(self, interaction: discord.Interaction, message_link: str, allow_mentions: bool = False):
        match = MESSAGE_LINK.search(message_link)
        if not match or int(match.group(1)) != interaction.guild_id:
            await interaction.response.send_message("That isn't a link to a message in this server.", ephemeral=True)
            return
        channel = interaction.guild.get_channel_or_thread(int(match.group(2)))
        problem = can_post(interaction.user, channel)
        if problem:
            await interaction.response.send_message(problem, ephemeral=True)
            return
        try:
            message = await channel.fetch_message(int(match.group(3)))
        except discord.HTTPException:
            await interaction.response.send_message("I can't find that message.", ephemeral=True)
            return
        if message.author.id != self.bot.user.id:
            await interaction.response.send_message("I can only edit my own messages.", ephemeral=True)
            return
        await interaction.response.send_modal(EditModal(message, allow_mentions))


async def setup(bot):
    await bot.add_cog(Say(bot))
