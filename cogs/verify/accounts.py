"""Game accounts for verified members, on every game server in GAME_SERVERS.

Members create, link, list and delete their game accounts, and reset their
passwords, with /account, and
confirm the code SprkLauncher or the Android app shows with /account verify. Every /account
command also works as a prefix command (e.account verify <code> is what
SprkLauncher and the Android app tell players to type); the prefix ones that take a password, ask
for confirmation or show accounts answer with a button only the member can
press, which opens the same private form or reply. Each
game server allows a few accounts per member (max_accounts in GAME_SERVERS)
and keeps a deleted account's slot taken for a while. Members who leave the
Discord server, are blocked from verification or have their pass revoked are
suspended on every game server, and unsuspended when they return or pass again;
a periodic sync catches anything missed while the bot was offline. A game ban
(gm.py ban) is also sent to every other game server, which follows the same
chain of devices and Discord members there, and sends back anything new it
finds, until no server finds more; it bans those members from this
Discord server, and lifting it on any game server lifts it everywhere (never a
Discord ban a moderator made by hand).
Whether a suspension or a missing link
actually refuses logins is each game server's SPRK_DISCORD_CHECKS switch;
accounts that existed before linking never need a link.
"""

import asyncio
import logging

import discord
from discord import app_commands
from discord.ext import commands, tasks

import settings

from ..utils.bot_channel import check_bot_channel
from ..utils.gm_api import GMClient, GMError

log = logging.getLogger(__name__)

PATH = "/cheat/discord"
BAN_PATH = "/cheat/ban"
# Starts the reason of every Discord ban the bot makes for a game ban, so it
# only ever lifts its own.
GAME_BAN = "sprk game ban"
LEFT = "Left the Discord server"
BLOCKED = "Blocked from verification"
REVOKED = "Verification revoked"
# A game server's reply when it doesn't know a launcher code.
WRONG_CODE_HINT = "wrong or has expired"
WRONG_CODE = "That code is wrong or has expired. Check the code SprkLauncher or the Android app shows, or start again there."


class Server:
    def __init__(self, config: settings.GameServer):
        self.name = config.name
        self.api = GMClient(config.address, config.key)
        self.max_accounts = config.max_accounts

    async def call(self, action: str, **fields) -> dict:
        # The game server uses this limit instead of its own SPRK_DISCORD_MAX_ACCOUNTS.
        return await self.api.post(PATH, {"Action": action, "MaxAccounts": self.max_accounts, **fields})


def describe(server: Server, data: dict) -> str:
    """A member's accounts on one server, for an embed or message."""
    lines = [f"**{server.name}**: {data['Used']} of {data['Max']} account slots used"]
    for account in data["Accounts"]:
        state = (
            f"plays as **{discord.utils.escape_markdown(account['Nick'])}**"
            if account.get("Nick")
            else "not played yet"
        )
        if account.get("Banned"):
            state += ", banned"
        lines.append(f"• `{account['Username']}`: {state}")
    for hold in data["Holds"]:
        lines.append(
            f"• slot of deleted `{hold['Username']}`: frees up <t:{hold['ReleasedAt']}:R>"
        )
    if not data["Accounts"] and not data["Holds"]:
        lines.append("No accounts yet.")
    if data.get("SuspendedAt"):
        lines.append(f"Suspended: {data.get('SuspendReason') or 'no reason given'}")
    return "\n".join(lines)


class CreateModal(discord.ui.Modal, title="Create a game account"):
    username = discord.ui.TextInput(
        label="Username", min_length=3, max_length=32, placeholder="Letters, numbers, _ or -"
    )
    password = discord.ui.TextInput(
        label="Password", min_length=8, max_length=128, placeholder="At least 8 characters"
    )
    confirm = discord.ui.TextInput(label="Password again", min_length=8, max_length=128)

    def __init__(self, server: Server):
        super().__init__()
        self.server = server

    async def on_submit(self, interaction: discord.Interaction):
        if self.password.value != self.confirm.value:
            await interaction.response.send_message(
                "The two passwords don't match. Run the command again.", ephemeral=True
            )
            return
        await interaction.response.defer(ephemeral=True, thinking=True)
        username = self.username.value.strip().lower()
        try:
            data = await self.server.call(
                "create",
                DiscordId=interaction.user.id,
                Username=username,
                Password=self.password.value,
            )
        except GMError as error:
            await interaction.followup.send(f"Couldn't create the account: {error}", ephemeral=True)
            return
        log.info("%s (%s) created %s on %s", interaction.user, interaction.user.id, username, self.server.name)
        await interaction.followup.send(
            f"Created `{username}` on **{self.server.name}**. Sign in with it in SprkLauncher or the Android app.\n\n"
            + describe(self.server, data),
            ephemeral=True,
        )


class LinkModal(discord.ui.Modal, title="Link an existing game account"):
    username = discord.ui.TextInput(label="Username", min_length=3, max_length=32)
    password = discord.ui.TextInput(label="Password", min_length=8, max_length=128)

    def __init__(self, server: Server):
        super().__init__()
        self.server = server

    async def on_submit(self, interaction: discord.Interaction):
        await interaction.response.defer(ephemeral=True, thinking=True)
        username = self.username.value.strip().lower()
        try:
            data = await self.server.call(
                "link",
                DiscordId=interaction.user.id,
                Username=username,
                Password=self.password.value,
            )
        except GMError as error:
            await interaction.followup.send(f"Couldn't link the account: {error}", ephemeral=True)
            return
        log.info("%s (%s) linked %s on %s", interaction.user, interaction.user.id, username, self.server.name)
        await interaction.followup.send(
            f"Linked `{username}` on **{self.server.name}** to your Discord account.\n\n"
            + describe(self.server, data),
            ephemeral=True,
        )


class PasswordModal(discord.ui.Modal, title="Reset a game account's password"):
    password = discord.ui.TextInput(
        label="New password", min_length=8, max_length=128, placeholder="At least 8 characters"
    )
    confirm = discord.ui.TextInput(label="New password again", min_length=8, max_length=128)

    def __init__(self, server: Server, username: str):
        super().__init__()
        self.server = server
        self.username = username

    async def on_submit(self, interaction: discord.Interaction):
        if self.password.value != self.confirm.value:
            await interaction.response.send_message(
                "The two passwords don't match. Run the command again.", ephemeral=True
            )
            return
        await interaction.response.defer(ephemeral=True, thinking=True)
        try:
            await self.server.call(
                "password",
                DiscordId=interaction.user.id,
                Username=self.username,
                Password=self.password.value,
            )
        except GMError as error:
            await interaction.followup.send(f"Couldn't reset the password: {error}", ephemeral=True)
            return
        log.info("%s (%s) reset the password of %s on %s", interaction.user, interaction.user.id, self.username, self.server.name)
        await interaction.followup.send(
            f"Changed the password of `{self.username}` on **{self.server.name}**. "
            "It is signed out everywhere: sign in again with the new password.",
            ephemeral=True,
        )


class ConfirmDelete(discord.ui.View):
    def __init__(self, server: Server, username: str):
        super().__init__(timeout=60)
        self.server = server
        self.username = username

    @discord.ui.button(label="Delete forever", style=discord.ButtonStyle.danger)
    async def delete(self, interaction: discord.Interaction, button: discord.ui.Button):
        self.stop()
        await interaction.response.edit_message(content="Deleting...", view=None)
        try:
            data = await self.server.call(
                "delete", DiscordId=interaction.user.id, Username=self.username
            )
        except GMError as error:
            await interaction.edit_original_response(
                content=f"Couldn't delete `{self.username}`: {error}"
            )
            return
        log.info("%s (%s) deleted %s on %s", interaction.user, interaction.user.id, self.username, self.server.name)
        await interaction.edit_original_response(
            content=f"Deleted `{self.username}` on **{self.server.name}**.\n\n"
            + describe(self.server, data)
        )

    @discord.ui.button(label="Cancel", style=discord.ButtonStyle.secondary)
    async def cancel(self, interaction: discord.Interaction, button: discord.ui.Button):
        self.stop()
        await interaction.response.edit_message(content="Nothing was deleted.", view=None)


class OwnerButton(discord.ui.View):
    """One button that only `owner` may press: how a prefix command opens a form
    (passwords never go in a channel) or answers privately (ephemeral)."""

    def __init__(self, owner: discord.abc.User, label: str, action, style=discord.ButtonStyle.primary):
        super().__init__(timeout=180)
        self.owner = owner
        self.action = action
        self.message: discord.Message | None = None
        button = discord.ui.Button(label=label, style=style)
        button.callback = self.pressed
        self.add_item(button)

    async def pressed(self, interaction: discord.Interaction):
        if interaction.user.id != self.owner.id:
            await interaction.response.send_message(
                "This button is for someone else. Run the command yourself.", ephemeral=True
            )
            return
        await self.action(interaction)

    async def on_timeout(self):
        if self.message is not None:
            try:
                await self.message.delete()
            except discord.HTTPException:
                pass


class Accounts(commands.Cog):
    account = app_commands.Group(
        name="account", description="Your game accounts", guild_only=True
    )
    admin = app_commands.Group(
        name="account-admin",
        description="Moderator tools for members' game accounts",
        guild_only=True,
        default_permissions=discord.Permissions(manage_roles=True),
    )

    def __init__(self, bot: commands.Bot):
        self.bot = bot
        self.servers = {config.name.casefold(): Server(config) for config in settings.GAME_SERVERS}

    async def cog_load(self):
        self.sync.start()
        self.guild_bans.start()

    async def cog_unload(self):
        self.sync.cancel()
        self.guild_bans.cancel()

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        return interaction.guild is not None and interaction.guild.id == settings.VERIFY_GUILD_ID

    # Helpers

    def names(self) -> str:
        return ", ".join(server.name for server in self.servers.values())

    async def pick(self, interaction: discord.Interaction, name: str) -> Server | None:
        server = self.servers.get(name.strip().casefold())
        if server is None:
            await interaction.response.send_message(
                f"Unknown server. Choose one of: {self.names()}.", ephemeral=True
            )
        return server

    async def verified(self, interaction: discord.Interaction) -> bool:
        member = interaction.user
        role = interaction.guild.get_role(settings.VERIFY_MEMBER_ROLE_ID) if interaction.guild else None
        if isinstance(member, discord.Member) and role is not None and role in member.roles:
            return True
        await interaction.response.send_message(
            "Pass verification first; then you can manage game accounts.", ephemeral=True
        )
        return False

    async def server_names(self, interaction: discord.Interaction, current: str):
        return [
            app_commands.Choice(name=server.name, value=server.name)
            for server in self.servers.values()
            if current.casefold() in server.name.casefold()
        ][:25]

    async def overview(self, user_id: int) -> str:
        async def one(server: Server) -> str:
            try:
                return describe(server, await server.call("list", DiscordId=user_id))
            except GMError as error:
                return f"**{server.name}**: couldn't check ({error})"

        return "\n\n".join(await asyncio.gather(*(one(s) for s in self.servers.values())))

    def lock_reason(self, user_id: int) -> str | None:
        """Why a member still in the Discord server can't play: blocked, or a pass revoked."""
        verification = self.bot.get_cog("Verification")
        record = verification.store.user(user_id) if verification else None  # type: ignore[attr-defined]
        if record and record["blocked"]:
            return BLOCKED
        if record and record.get("revoked_at"):
            return REVOKED
        return None

    async def set_suspended(self, user_id: int, suspended: bool, reason: str = LEFT):
        """Suspend or unsuspend a member on every game server."""
        for server in self.servers.values():
            try:
                if suspended:
                    await server.call("suspend", DiscordId=user_id, Reason=reason)
                else:
                    await server.call("unsuspend", DiscordId=user_id)
            except GMError as error:
                log.warning(
                    "Could not %s %s on %s: %s",
                    "suspend" if suspended else "unsuspend", user_id, server.name, error,
                )

    # Member commands

    @account.command(name="create", description="Create a game account linked to your Discord account")
    @app_commands.describe(server="The game server to create it on")
    @app_commands.autocomplete(server=server_names)
    async def create(self, interaction: discord.Interaction, server: str):
        if not await self.verified(interaction):
            return
        picked = await self.pick(interaction, server)
        if picked:
            await interaction.response.send_modal(CreateModal(picked))

    @account.command(name="link", description="Link a game account you already have to your Discord account")
    @app_commands.describe(server="The game server the account is on")
    @app_commands.autocomplete(server=server_names)
    async def link(self, interaction: discord.Interaction, server: str):
        if not await self.verified(interaction):
            return
        picked = await self.pick(interaction, server)
        if picked:
            await interaction.response.send_modal(LinkModal(picked))

    async def confirm(self, user: discord.abc.User, code: str) -> tuple[str | None, str]:
        """Confirms a launcher code for `user`: (a short result, or None when it failed; the full message)."""
        # The code exists on only one game server; ask each until one knows it.
        problem = WRONG_CODE
        for server in self.servers.values():
            try:
                data = await server.call("verify", DiscordId=user.id, Code=code)
            except GMError as error:
                if WRONG_CODE_HINT not in str(error):
                    problem = f"**{server.name}**: {error}"
                continue
            username = data["Username"]
            done = "Created" if data.get("Created") else "Linked"
            log.info("%s (%s) %s %s on %s with a launcher code", user, user.id, done.lower(), username, server.name)
            short = f"{done} `{username}` on **{server.name}**, linked to your Discord account. SprkLauncher or the Android app signs you in now."
            return short, short + "\n\n" + describe(server, data)
        return None, f"Couldn't confirm the code. {problem}"

    @account.command(name="verify", description="Confirm the code SprkLauncher or the Android app shows you")
    @app_commands.describe(code="The code from SprkLauncher or the Android app, like ABCD-EFGH")
    async def verify(self, interaction: discord.Interaction, code: app_commands.Range[str, 4, 32]):
        if not await self.verified(interaction):
            return
        await interaction.response.defer(ephemeral=True, thinking=True)
        _, message = await self.confirm(interaction.user, code)
        await interaction.followup.send(message, ephemeral=True)

    @account.command(name="list", description="Show your game accounts and free slots")
    async def list_accounts(self, interaction: discord.Interaction):
        await interaction.response.defer(ephemeral=True, thinking=True)
        await interaction.followup.send(await self.overview(interaction.user.id), ephemeral=True)

    @account.command(name="delete", description="Permanently delete one of your game accounts")
    @app_commands.describe(server="The game server the account is on", username="The account's username")
    @app_commands.autocomplete(server=server_names)
    async def delete(self, interaction: discord.Interaction, server: str, username: str):
        if not await self.verified(interaction):
            return
        picked = await self.pick(interaction, server)
        if not picked:
            return
        username = username.strip().lower()
        await interaction.response.send_message(
            f"Delete `{username}` on **{picked.name}**? Its game save is deleted permanently, "
            "and its slot stays taken for a few days.",
            view=ConfirmDelete(picked, username),
            ephemeral=True,
        )

    @account.command(name="reset-password", description="Set a new password for one of your game accounts")
    @app_commands.describe(server="The game server the account is on", username="The account's username")
    @app_commands.autocomplete(server=server_names)
    async def reset_password(self, interaction: discord.Interaction, server: str, username: str):
        if not await self.verified(interaction):
            return
        picked = await self.pick(interaction, server)
        if picked:
            await interaction.response.send_modal(PasswordModal(picked, username.strip().lower()))

    @reset_password.autocomplete("username")
    @delete.autocomplete("username")
    async def delete_usernames(self, interaction: discord.Interaction, current: str):
        server = self.servers.get(str(getattr(interaction.namespace, "server", "")).casefold())
        if server is None:
            return []
        try:
            data = await server.call("list", DiscordId=interaction.user.id)
        except GMError:
            return []
        return [
            app_commands.Choice(name=account["Username"], value=account["Username"])
            for account in data["Accounts"]
            if current.casefold() in account["Username"]
        ][:25]

    # Prefix commands: the same /account commands from a normal message
    # (SprkLauncher and the Android app show `e.account verify <code>`), for where slash commands
    # don't work.

    async def prefix_member(self, ctx: commands.Context) -> bool:
        """The verification server and role, as `verified` checks for slash commands."""
        if ctx.guild is None or ctx.guild.id != settings.VERIFY_GUILD_ID:
            return False
        role = ctx.guild.get_role(settings.VERIFY_MEMBER_ROLE_ID)
        if isinstance(ctx.author, discord.Member) and role is not None and role in ctx.author.roles:
            return True
        await ctx.reply("Pass verification first; then you can manage game accounts.", mention_author=False)
        return False

    async def prefix_server(self, ctx: commands.Context, name: str) -> Server | None:
        """The named server; the only one when there is one and no name is given."""
        if not name and len(self.servers) == 1:
            return next(iter(self.servers.values()))
        server = self.servers.get(name.strip().casefold())
        if server is None:
            await ctx.reply(
                f"{'Unknown server. ' if name else ''}Choose one of: {self.names()}.", mention_author=False
            )
        return server

    async def offer(self, ctx: commands.Context, text: str, label: str, action, style=discord.ButtonStyle.primary):
        view = OwnerButton(ctx.author, label, action, style)
        view.message = await ctx.reply(text, view=view, mention_author=False)

    async def cog_check(self, ctx: commands.Context) -> bool:
        # The e.account commands only work in the bot channels. Elsewhere the
        # message is deleted, so a launcher code in it stays private too.
        return await check_bot_channel(ctx, " (or `/account` anywhere)")

    @commands.group(name="account", invoke_without_command=True, help="Your game accounts: account <verify|create|link|list|delete|reset-password>")
    @commands.guild_only()
    async def account_prefix(self, ctx: commands.Context):
        p = ctx.clean_prefix
        await ctx.reply(
            "Your game accounts:\n"
            f"`{p}account verify <code>`: confirm the code SprkLauncher or the Android app shows\n"
            f"`{p}account create [server]`: create a game account\n"
            f"`{p}account link [server]`: link a game account you already have\n"
            f"`{p}account list`: show your game accounts and free slots\n"
            f"`{p}account delete <username> [server]`: delete one of your game accounts\n"
            f"`{p}account reset-password <username> [server]`: set a new password for one of your game accounts\n"
            f"Servers: {self.names()}. The same commands work as `/account`.",
            mention_author=False,
        )

    @account_prefix.command(name="verify", help="Confirm the code SprkLauncher or the Android app shows: account verify <code>")
    @commands.guild_only()
    async def verify_prefix(self, ctx: commands.Context, code: str = ""):
        if ctx.guild is None or ctx.guild.id != settings.VERIFY_GUILD_ID:
            return
        # Whoever confirms a code first gets the link: never leave one readable.
        try:
            await ctx.message.delete()
        except discord.HTTPException:
            pass
        role = ctx.guild.get_role(settings.VERIFY_MEMBER_ROLE_ID)
        if not isinstance(ctx.author, discord.Member) or role is None or role not in ctx.author.roles:
            await ctx.send(f"{ctx.author.mention} Pass verification first; then you can manage game accounts.", delete_after=30)
            return
        if not 4 <= len(code.strip()) <= 32:
            await ctx.send(
                f"{ctx.author.mention} Type `{ctx.clean_prefix}account verify <code>` with the code SprkLauncher or the Android app shows, "
                "like `ABCD-EFGH`.",
                delete_after=30,
            )
            return
        async with ctx.typing():
            short, message = await self.confirm(ctx.author, code.strip())
        # The account list goes privately; the channel only sees the outcome.
        try:
            await ctx.author.send(message)
            sent = True
        except discord.HTTPException:
            sent = False
        reply = short or message
        if short and sent:
            reply += " Details are in your DMs."
        await ctx.send(f"{ctx.author.mention} {reply}", delete_after=60)

    @account_prefix.command(name="create", help="Create a game account linked to your Discord account: account create [server]")
    @commands.guild_only()
    async def create_prefix(self, ctx: commands.Context, *, server: str = ""):
        if not await self.prefix_member(ctx):
            return
        picked = await self.prefix_server(ctx, server)
        if picked:
            async def open_form(interaction: discord.Interaction):
                await interaction.response.send_modal(CreateModal(picked))
            await self.offer(ctx, f"Create a game account on **{picked.name}**. The form is private.",
                             "Create account", open_form)

    @account_prefix.command(name="link", help="Link a game account you already have: account link [server]")
    @commands.guild_only()
    async def link_prefix(self, ctx: commands.Context, *, server: str = ""):
        if not await self.prefix_member(ctx):
            return
        picked = await self.prefix_server(ctx, server)
        if picked:
            async def open_form(interaction: discord.Interaction):
                await interaction.response.send_modal(LinkModal(picked))
            await self.offer(ctx, f"Link a game account on **{picked.name}**. The form is private.",
                             "Link account", open_form)

    @account_prefix.command(name="list", help="Show your game accounts and free slots: account list")
    @commands.guild_only()
    async def list_prefix(self, ctx: commands.Context):
        if ctx.guild is None or ctx.guild.id != settings.VERIFY_GUILD_ID:
            return
        async def show(interaction: discord.Interaction):
            await interaction.response.defer(ephemeral=True, thinking=True)
            await interaction.followup.send(await self.overview(interaction.user.id), ephemeral=True)
        await self.offer(ctx, "Your game accounts are shown only to you.", "Show my accounts", show,
                         discord.ButtonStyle.secondary)

    @account_prefix.command(name="delete", help="Permanently delete one of your game accounts: account delete <username> [server]")
    @commands.guild_only()
    async def delete_prefix(self, ctx: commands.Context, username: str = "", *, server: str = ""):
        if not await self.prefix_member(ctx):
            return
        if not username.strip():
            await ctx.reply(f"Type `{ctx.clean_prefix}account delete <username> [server]`.", mention_author=False)
            return
        picked = await self.prefix_server(ctx, server)
        if not picked:
            return
        username = username.strip().lower()
        async def confirm(interaction: discord.Interaction):
            await interaction.response.send_message(
                f"Delete `{username}` on **{picked.name}**? Its game save is deleted permanently, "
                "and its slot stays taken for a few days.",
                view=ConfirmDelete(picked, username),
                ephemeral=True,
            )
        await self.offer(ctx, f"Delete `{username}` on **{picked.name}**? You confirm it privately.",
                         "Delete…", confirm, discord.ButtonStyle.danger)

    @account_prefix.command(name="reset-password", aliases=["password"],
                            help="Set a new password for one of your game accounts: account reset-password <username> [server]")
    @commands.guild_only()
    async def reset_password_prefix(self, ctx: commands.Context, username: str = "", *, server: str = ""):
        if not await self.prefix_member(ctx):
            return
        if not username.strip():
            await ctx.reply(f"Type `{ctx.clean_prefix}account reset-password <username> [server]`.", mention_author=False)
            return
        picked = await self.prefix_server(ctx, server)
        if not picked:
            return
        username = username.strip().lower()
        async def open_form(interaction: discord.Interaction):
            await interaction.response.send_modal(PasswordModal(picked, username))
        await self.offer(ctx, f"Set a new password for `{username}` on **{picked.name}**. The form is private.",
                         "Reset password", open_form)

    # Moderator commands

    @admin.command(name="list", description="Show a member's game accounts on every server")
    async def admin_list(self, interaction: discord.Interaction, user: discord.User):
        await interaction.response.defer(ephemeral=True, thinking=True)
        await interaction.followup.send(
            f"{user.mention} (`{user.id}`)\n\n" + await self.overview(user.id),
            ephemeral=True,
            allowed_mentions=discord.AllowedMentions.none(),
        )

    @admin.command(name="whois", description="Find the Discord member who owns a game account")
    @app_commands.describe(server="The game server", username="The account's username")
    @app_commands.autocomplete(server=server_names)
    async def whois(self, interaction: discord.Interaction, server: str, username: str):
        picked = await self.pick(interaction, server)
        if not picked:
            return
        await interaction.response.defer(ephemeral=True, thinking=True)
        try:
            data = await picked.call("whois", Username=username.strip().lower())
        except GMError as error:
            await interaction.followup.send(f"Couldn't look it up: {error}", ephemeral=True)
            return
        owner = f"<@{data['DiscordId']}> (`{data['DiscordId']}`)" if data.get("DiscordId") else "not linked"
        lines = [
            f"`{data['Username']}` on **{picked.name}**",
            f"Discord: {owner}",
            f"In game: {discord.utils.escape_markdown(data['Nick'])} (account {data['AccountId']})"
            if data.get("AccountId")
            else "In game: not played yet",
        ]
        if data.get("Legacy"):
            lines.append("Existed before Discord linking: doesn't need a link")
        if data.get("Exempt"):
            lines.append(f"Exempt from Discord checks: {data.get('ExemptReason')}")
        await interaction.followup.send(
            "\n".join(lines), ephemeral=True, allowed_mentions=discord.AllowedMentions.none()
        )

    @admin.command(name="exempt", description="Let a game account skip the Discord checks (mods, testers)")
    @app_commands.describe(server="The game server", username="The account's username", reason="Why")
    @app_commands.autocomplete(server=server_names)
    async def exempt(self, interaction: discord.Interaction, server: str, username: str, reason: str):
        picked = await self.pick(interaction, server)
        if not picked:
            return
        await interaction.response.defer(ephemeral=True, thinking=True)
        try:
            data = await picked.call("exempt", Username=username.strip().lower(), Reason=reason)
        except GMError as error:
            await interaction.followup.send(f"Couldn't exempt it: {error}", ephemeral=True)
            return
        log.info("%s exempted %s on %s: %s", interaction.user, data["Username"], picked.name, reason)
        await interaction.followup.send(
            f"`{data['Username']}` on **{picked.name}** now skips the Discord checks.", ephemeral=True
        )

    @admin.command(name="unexempt", description="Make a game account pass the Discord checks again")
    @app_commands.describe(server="The game server", username="The account's username")
    @app_commands.autocomplete(server=server_names)
    async def unexempt(self, interaction: discord.Interaction, server: str, username: str):
        picked = await self.pick(interaction, server)
        if not picked:
            return
        await interaction.response.defer(ephemeral=True, thinking=True)
        try:
            data = await picked.call("unexempt", Username=username.strip().lower())
        except GMError as error:
            await interaction.followup.send(f"Couldn't change it: {error}", ephemeral=True)
            return
        await interaction.followup.send(
            f"`{data['Username']}` on **{picked.name}** "
            + ("no longer skips the Discord checks." if data.get("WasExempt") else "wasn't exempt."),
            ephemeral=True,
        )

    @admin.command(name="status", description="Show each game server's Discord settings")
    async def status(self, interaction: discord.Interaction):
        await interaction.response.defer(ephemeral=True, thinking=True)
        lines = []
        for server in self.servers.values():
            try:
                data = await server.call("policy")
            except GMError as error:
                lines.append(f"**{server.name}**: couldn't check ({error})")
                continue
            lines.append(
                f"**{server.name}**: login checks **{'on' if data['Checks'] else 'off'}**, "
                f"{data['Max']} accounts per member, deleted slots held {data['HoldDays']} days, "
                f"{data['Legacy']} existing accounts that never need a link, "
                f"{data['Unlinked']} newer accounts without one"
            )
        await interaction.followup.send("\n".join(lines), ephemeral=True)

    # Leaving and returning

    @commands.Cog.listener()
    async def on_member_remove(self, member: discord.Member):
        if member.guild.id == settings.VERIFY_GUILD_ID:
            await self.set_suspended(member.id, True, LEFT)

    @commands.Cog.listener()
    async def on_member_join(self, member: discord.Member):
        if member.guild.id == settings.VERIFY_GUILD_ID and self.lock_reason(member.id) is None:
            await self.set_suspended(member.id, False)

    @tasks.loop(minutes=30)
    async def sync(self):
        """Match suspensions to who is in the Discord server, for missed events."""
        guild = self.bot.get_guild(settings.VERIFY_GUILD_ID)
        if guild is None or not guild.chunked:
            return  # Without the full member list, everyone would look gone.
        for server in self.servers.values():
            try:
                members = (await server.call("members"))["Members"]
            except GMError as error:
                log.warning("Could not sync Discord members with %s: %s", server.name, error)
                continue
            for known in members:
                user_id = int(known["DiscordId"])
                present = guild.get_member(user_id) is not None
                reason = self.lock_reason(user_id) if present else LEFT
                try:
                    if reason and not known["SuspendedAt"]:
                        await server.call("suspend", DiscordId=user_id, Reason=reason)
                    elif not reason and known["SuspendedAt"]:
                        await server.call("unsuspend", DiscordId=user_id)
                except GMError as error:
                    log.warning("Could not sync %s on %s: %s", user_id, server.name, error)

    @sync.before_loop
    async def before_sync(self):
        await self.bot.wait_until_ready()

    # Game bans

    async def game_banned_elsewhere(self, user_id: int, source: Server) -> bool:
        """Whether another game server still bans the member; raises GMError if one can't say."""
        for server in self.servers.values():
            if server is not source and (await server.call("list", DiscordId=user_id)).get("GameBan"):
                return True
        return False

    async def lift_guild_ban(self, guild: discord.Guild, user_id: int):
        """Lift the member's Discord ban if the bot made it for a game ban."""
        try:
            ban = await guild.fetch_ban(discord.Object(id=user_id))
        except discord.NotFound:
            return
        if (ban.reason or "").startswith(GAME_BAN):
            await guild.unban(discord.Object(id=user_id), reason=f"{GAME_BAN} lifted")

    async def share_bans(self):
        """Send each game server's new and lifted ban cases to every other one."""
        for source in self.servers.values():
            try:
                pending = (await source.api.post(BAN_PATH, {"Action": "shared-cases"})).get("Pending") or []
            except GMError as error:
                log.warning("Could not fetch shared bans from %s: %s", source.name, error)
                continue
            for case in pending:
                lifted = bool(case["Lifted"])
                fields = {"Action": "mirror-lift", "ShareId": case["ShareId"]} if lifted else {
                    "Action": "mirror", "ShareId": case["ShareId"], "Reason": f"{case['Reason']} (on {source.name})",
                    "Until": case.get("Until") or 0, "Devices": "\n".join(case["Devices"]),
                    "DiscordIds": ",".join(case["DiscordMembers"]),
                }
                try:
                    for target in self.servers.values():
                        if target is not source:
                            await target.api.post(BAN_PATH, fields)
                    # Only once every server has it; otherwise all are tried again (each once per ShareId).
                    await source.api.post(BAN_PATH, {"Action": "shared-synced", "ShareId": case["ShareId"], "Version": case["Version"]})
                    log.info("%s ban %s from %s on every game server", "Lifted" if lifted else "Shared", case["ShareId"], source.name)
                except GMError as error:
                    log.warning("Could not share ban %s from %s: %s", case["ShareId"], source.name, error)

    @tasks.loop(minutes=1)
    async def guild_bans(self):
        """Share game bans between game servers, then apply the Discord bans and unbans they ask for."""
        await self.share_bans()
        guild = self.bot.get_guild(settings.VERIFY_GUILD_ID)
        if guild is None:
            return
        for server in self.servers.values():
            try:
                pending = (await server.api.post(BAN_PATH, {"Action": "guild-bans"})).get("Pending") or []
            except GMError as error:
                log.warning("Could not fetch game bans from %s: %s", server.name, error)
                continue
            for item in pending:
                user_id, ban = int(item["DiscordId"]), bool(item["Ban"])
                try:
                    if ban:
                        reason = f"{GAME_BAN} on {server.name}: {item.get('Reason') or 'no reason'}"[:512]
                        await guild.ban(discord.Object(id=user_id), reason=reason, delete_message_seconds=0)
                    elif not await self.game_banned_elsewhere(user_id, server):
                        await self.lift_guild_ban(guild, user_id)
                    await server.api.post(BAN_PATH, {"Action": "guild-synced", "DiscordId": user_id, "Ban": int(ban)})
                    log.info("%s %s in Discord for a game ban on %s", "Banned" if ban else "Unbanned", user_id, server.name)
                except discord.Forbidden:
                    log.warning("Can't apply game bans in Discord: the bot needs the Ban Members permission.")
                    return
                except (discord.HTTPException, GMError) as error:
                    # Stays pending; tried again next time.
                    log.warning("Could not %s %s for %s: %s", "ban" if ban else "unban", user_id, server.name, error)

    @guild_bans.before_loop
    async def before_guild_bans(self):
        await self.bot.wait_until_ready()


async def setup(bot):
    if not (settings.VERIFY_ENABLED and settings.GAME_SERVERS):
        log.info("Game accounts disabled; set verification and GAME_SERVERS (or GM_SERVER and GM_KEY).")
        return
    await bot.add_cog(Accounts(bot))
