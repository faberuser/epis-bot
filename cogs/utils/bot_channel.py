"""Keep prefix commands to the bot channels in BOT_CHANNEL_IDS, such as #bot-spam.

Put @bot_channel_only() on a command, or call check_bot_channel from a cog's
cog_check to cover all its prefix commands. (A group made with
invoke_without_command=True doesn't run its checks for its subcommands.)
With BOT_CHANNEL_IDS blank, or in a server that has none of those channels,
the command works anywhere. Elsewhere the member's message is deleted and a
short notice, deleted soon after, points to the bot channel.
"""

import discord
from discord.ext import commands

import settings


class WrongChannel(commands.CheckFailure):
    """A command used outside the bot channels; the member was already told."""

    handled = True


def in_bot_channel(channel) -> bool:
    allowed = settings.BOT_CHANNEL_IDS
    return channel.id in allowed or getattr(channel, "parent_id", None) in allowed


async def check_bot_channel(ctx: commands.Context, hint: str = "") -> bool:
    """True in a bot channel; elsewhere tells the member and raises WrongChannel.

    `hint` ends the notice, e.g. " (or `/account` anywhere)".
    """
    allowed = settings.BOT_CHANNEL_IDS
    if not allowed or ctx.guild is None or in_bot_channel(ctx.channel):
        return True
    here = [channel_id for channel_id in allowed if ctx.guild.get_channel(channel_id)]
    if not here:
        return True
    try:
        await ctx.message.delete()
    except discord.HTTPException:
        pass
    where = ", ".join(f"<#{channel_id}>" for channel_id in here)
    await ctx.send(
        f"{ctx.author.mention} Use this command in {where}{hint}.",
        delete_after=15,
    )
    raise WrongChannel()


def bot_channel_only(hint: str = ""):
    """A check limiting a prefix command to the bot channels."""

    async def predicate(ctx: commands.Context) -> bool:
        return await check_bot_channel(ctx, hint)

    return commands.check(predicate)
