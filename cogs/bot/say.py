"""say: post a message as the bot, written like a normal Discord message.

The text is taken as typed after the command, keeping markdown and line
breaks, or from an attached .md/.txt file. Longer text is sent as several
messages, split between lines. say-edit replaces the text of a message the
bot posted. Only members with Manage Server may use them, and only in
channels they can post in. Neither ever pings.
"""

import logging
import re

import discord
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


# Channels say can post in and edit messages of.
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


async def read_text(ctx: commands.Context, text: str) -> str | None:
    """The typed text, or else the attached file's; None after replying why
    an attached file can't be used."""
    attachment = ctx.message.attachments[0] if ctx.message.attachments else None
    if attachment is None or text.strip():
        return text
    if attachment.size > MAX_FILE_BYTES:
        await ctx.reply("That file is too big (100 KB at most).", mention_author=False)
        return None
    try:
        return (await attachment.read()).decode("utf-8-sig").replace("\r\n", "\n")
    except UnicodeDecodeError:
        await ctx.reply("That file isn't plain text (UTF-8). Use a .md or .txt file.", mention_author=False)
        return None


def typed_text(ctx: commands.Context) -> str:
    """Everything after the command name, exactly as typed."""
    return ctx.message.content[len(ctx.prefix or "") + len(ctx.invoked_with or ""):]


class Say(commands.Cog):
    def __init__(self, bot: commands.Bot):
        self.bot = bot

    @commands.command(name="say", help="Post the rest of your message as the bot: say [#channel] <text or attached file>")
    @commands.guild_only()
    async def say(self, ctx: commands.Context):
        """A normal message keeps its markdown and line breaks, so the text is
        taken as typed: everything after the command, or an attached file."""
        if ctx.guild is None or not isinstance(ctx.author, discord.Member):
            return
        if not ctx.author.guild_permissions.manage_guild:
            await ctx.reply("You need the Manage Server permission.", mention_author=False)
            return
        text = typed_text(ctx)
        target = ctx.channel
        # An optional channel mention first: say #announcements ...
        match = re.match(r"\s*<#(\d+)>", text)
        if match:
            target = ctx.guild.get_channel_or_thread(int(match.group(1)))
            text = text[match.end():]
        text = await read_text(ctx, text.strip("\n").lstrip(" "))
        if text is None:
            return
        if not text.strip():
            await ctx.reply(
                f"Write the message after the command, e.g. `{ctx.clean_prefix}say #news **Hello**`, "
                "or attach a .md/.txt file. Pings are off.",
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

    @commands.command(
        name="say-edit",
        aliases=["sayedit"],
        help="Replace the text of a message the bot posted: say-edit <message link> <new text or attached file>",
    )
    @commands.guild_only()
    async def say_edit(self, ctx: commands.Context):
        if ctx.guild is None or not isinstance(ctx.author, discord.Member):
            return
        if not ctx.author.guild_permissions.manage_guild:
            await ctx.reply("You need the Manage Server permission.", mention_author=False)
            return
        usage = (
            f"Give the message's link (right-click it → Copy Message Link), then the new text: "
            f"`{ctx.clean_prefix}say-edit <link> **New text**`, or attach a .md/.txt file."
        )
        rest = typed_text(ctx)
        link = re.match(r"\s*<?(\S+)>?", rest)
        match = MESSAGE_LINK.search(link.group(1)) if link else None
        if link is None or match is None:
            await ctx.reply(usage, mention_author=False)
            return
        if int(match.group(1)) != ctx.guild.id:
            await ctx.reply("That isn't a link to a message in this server.", mention_author=False)
            return
        text = await read_text(ctx, rest[link.end():].strip("\n").lstrip(" "))
        if text is None:
            return
        if not text.strip():
            await ctx.reply(usage, mention_author=False)
            return
        if len(text) > LIMIT:
            await ctx.reply(f"The new text is too long ({len(text)} characters, {LIMIT} at most).", mention_author=False)
            return
        channel = ctx.guild.get_channel_or_thread(int(match.group(2)))
        problem = can_post(ctx.author, channel)
        if problem or not isinstance(channel, POSTABLE):
            await ctx.reply(problem or "Pick a text channel or thread.", mention_author=False)
            return
        try:
            message = await channel.fetch_message(int(match.group(3)))
        except discord.HTTPException:
            await ctx.reply("I can't find that message.", mention_author=False)
            return
        if self.bot.user is None or message.author.id != self.bot.user.id:
            await ctx.reply("I can only edit my own messages.", mention_author=False)
            return
        try:
            await message.edit(content=text, allowed_mentions=mentions(False))
        except discord.HTTPException as error:
            await ctx.reply(f"Couldn't edit it: {error.text or error}", mention_author=False)
            return
        log.info("%s (%s) edited %s with %ssay-edit", ctx.author, ctx.author.id, message.jump_url, ctx.prefix)
        await ctx.reply(f"Edited: {message.jump_url}", mention_author=False)


async def setup(bot):
    await bot.add_cog(Say(bot))
