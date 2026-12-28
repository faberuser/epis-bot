"""Typed settings from environment variables and an optional project .env file."""

import json
import os
from pathlib import Path

import discord
from dotenv import load_dotenv

EMBED_COLOR = discord.Colour.dark_red()


# Deployment environment variables take precedence over the local file.
load_dotenv(Path(__file__).resolve().parent / ".env", override=False, interpolate=False)


def _prefixes():
    try:
        values = json.loads(os.getenv("PREFIX", '["/", "."]'))
    except json.JSONDecodeError:
        raise ValueError(
            'PREFIX must be a JSON list of nonempty strings, e.g. ["/", "."]'
        ) from None
    if (
        not isinstance(values, list)
        or not values
        or any(not isinstance(value, str) or not value for value in values)
    ):
        raise ValueError("PREFIX must be a JSON list of nonempty strings")
    return values


def _guild_id():
    try:
        value = int(os.getenv("KRE_GUILD_ID", "0"))
    except ValueError:
        raise ValueError(
            "KRE_GUILD_ID must be a nonnegative integer (0 disables guides)"
        ) from None
    if value < 0:
        raise ValueError(
            "KRE_GUILD_ID must be a nonnegative integer (0 disables guides)"
        )
    return value


def _categories():
    raw = os.getenv("KRE_CATEGORIES", "").strip()
    if not raw:
        return []
    try:
        values = [int(value.strip()) for value in raw.split(",")]
    except ValueError:
        raise ValueError(
            "KRE_CATEGORIES must contain comma-separated positive integer category IDs"
        ) from None
    if any(value <= 0 for value in values):
        raise ValueError(
            "KRE_CATEGORIES must contain comma-separated positive integer category IDs"
        )
    return values


def _gm_server():
    server = os.getenv("GM_SERVER", "").strip().rstrip("/")
    if server and "://" not in server:
        server = "http://" + server
    return server


def _channel_ids(name):
    raw = os.getenv(name, "").strip()
    if not raw:
        return frozenset()
    try:
        values = [int(value.strip()) for value in raw.split(",")]
    except ValueError:
        raise ValueError(
            f"{name} must contain comma-separated positive integer channel IDs"
        ) from None
    if any(value <= 0 for value in values):
        raise ValueError(
            f"{name} must contain comma-separated positive integer channel IDs"
        )
    return frozenset(values)


class GameServer:
    """A game server's private GM listener, which the bot manages accounts on."""

    def __init__(self, name, address, key, max_accounts):
        self.name = name
        self.address = address
        self.key = key
        self.max_accounts = max_accounts


def _address(value):
    value = value.strip().rstrip("/")
    return value if not value or "://" in value else "http://" + value


def _game_servers():
    default_max = _integer("GAME_MAX_ACCOUNTS", 2, minimum=1, maximum=100)
    raw = os.getenv("GAME_SERVERS", "").strip()
    if not raw:
        # A single GM_SERVER still works for accounts.
        server, key = _address(os.getenv("GM_SERVER", "")), os.getenv("GM_KEY", "").strip()
        return [GameServer("Game", server, key, default_max)] if server and key else []
    hint = (
        'GAME_SERVERS must be a JSON list like '
        '[{"name": "Grinding", "address": "192.168.1.27:8082", "key": "...", "max_accounts": 2}]'
    )
    try:
        values = json.loads(raw)
    except json.JSONDecodeError:
        raise ValueError(hint) from None
    servers = []
    for value in values if isinstance(values, list) else [None]:
        if not isinstance(value, dict) or not all(
            isinstance(value.get(field), str) and value[field].strip()
            for field in ("name", "address", "key")
        ):
            raise ValueError(hint)
        max_accounts = value.get("max_accounts", default_max)
        if type(max_accounts) is not int or not 1 <= max_accounts <= 100:
            raise ValueError(f'{value["name"]}: "max_accounts" must be a whole number from 1 to 100')
        servers.append(
            GameServer(value["name"].strip()[:50], _address(value["address"]), value["key"].strip(), max_accounts)
        )
    if len({server.name.casefold() for server in servers}) != len(servers):
        raise ValueError("GAME_SERVERS names must be different")
    return servers


def _events_server():
    """The game server whose events are shown: EVENTS_SERVER's, or the first one."""
    name = os.getenv("EVENTS_SERVER", "").strip()
    if not name:
        return GAME_SERVERS[0] if GAME_SERVERS else None
    for server in GAME_SERVERS:
        if server.name.casefold() == name.casefold():
            return server
    known = ", ".join(server.name for server in GAME_SERVERS) or "none are set"
    raise ValueError(f"EVENTS_SERVER {name!r} is not a GAME_SERVERS name ({known})")


def _integer(name, default, *, minimum=0, maximum=None):
    raw = os.getenv(name, "").strip()
    if not raw:
        return default
    try:
        value = int(raw)
    except ValueError:
        value = None
    if value is None or value < minimum or (maximum is not None and value > maximum):
        bounds = f"from {minimum} to {maximum}" if maximum is not None else f"of at least {minimum}"
        raise ValueError(f"{name} must be a whole number {bounds}")
    return value


def _cooldown_hours():
    raw = os.getenv("VERIFY_COOLDOWN_HOURS", "").strip() or "24,72,168"
    try:
        values = [int(value.strip()) for value in raw.split(",")]
    except ValueError:
        values = []
    if not values or any(value < 0 for value in values):
        raise ValueError(
            "VERIFY_COOLDOWN_HOURS must be comma-separated whole hours, e.g. 24,72,168"
        )
    return values


def _project_path(name, default):
    value = Path(os.getenv(name, "").strip() or default)
    return value if value.is_absolute() else Path(__file__).resolve().parent / value


DISCORD_TOKEN = os.getenv("DISCORD_TOKEN", "").strip()
PREFIX = _prefixes()
BEARER_TOKEN = os.getenv("BEARER_TOKEN", "").strip()
STEAM_PROXY_URL = os.getenv("STEAM_PROXY_URL", "").strip() or None
GITHUB_REPO = os.getenv("GITHUB_REPO", "").strip()
GITHUB_BRANCH = os.getenv("GITHUB_BRANCH", "").strip()
GITHUB_TOKEN = os.getenv("GITHUB_TOKEN", "").strip()
GITHUB_DEPLOY_BRANCH = os.getenv("GITHUB_DEPLOY_BRANCH", "main").strip()
GITHUB_DEPLOY_WORKFLOW = os.getenv(
    "GITHUB_DEPLOY_WORKFLOW", "build-and-deploy.yml"
).strip()
KR_DEFAULT_VERSION = os.getenv("KR_DEFAULT_VERSION", "sprk").strip() or "sprk"
KR_LANGUAGE = os.getenv("KR_LANGUAGE", "en").strip() or "en"
KRE_GUILD_ID = _guild_id()
KRE_CATEGORIES = _categories()
KRE_INVITE = os.getenv("KRE_INVITE", "").strip()
# sprk GM admin listener; any blank value disables the GM commands.
GM_SERVER = _gm_server()
GM_KEY = os.getenv("GM_KEY", "").strip()
GM_CHANNEL_IDS = _channel_ids("GM_CHANNEL_IDS")
# Bot channels (e.g. #bot-spam) that some prefix commands are limited to; blank allows any channel.
BOT_CHANNEL_IDS = _channel_ids("BOT_CHANNEL_IDS")
# krinfo's balance board: its address and the key it shares with the bot; blank disables the posts.
BALANCE_URL = _address(os.getenv("BALANCE_URL", ""))
BALANCE_BOT_KEY = os.getenv("BALANCE_BOT_KEY", "").strip()
# New-member verification; a blank guild or role ID disables it.
VERIFY_GUILD_ID = _integer("VERIFY_GUILD_ID", 0)
VERIFY_MEMBER_ROLE_ID = _integer("VERIFY_MEMBER_ROLE_ID", 0)
VERIFY_LOG_CHANNEL_ID = _integer("VERIFY_LOG_CHANNEL_ID", 0)
# Hall of Shame: new game bans, public and (fuller) for staff; blank disables each.
SHAME_CHANNEL_ID = _integer("SHAME_CHANNEL_ID", 0)
SHAME_STAFF_CHANNEL_ID = _integer("SHAME_STAFF_CHANNEL_ID", 0)
# Security flag kinds the staff channel is alerted to; "none" turns alerts off.
SHAME_ALERT_KINDS = [
    kind.strip()
    for kind in (os.getenv("SHAME_ALERT_KINDS", "").strip() or "honeypot,decoy").split(",")
    if kind.strip() and kind.strip().lower() != "none"
]
# Roles for the titles members wear in the game: 1 turns them on. New ones go below
# TITLE_ROLES_BELOW, a role ID; blank uses the bot's own role.
TITLE_ROLES = _integer("TITLE_ROLES", 0, maximum=1) == 1
TITLE_ROLES_BELOW = _integer("TITLE_ROLES_BELOW", 0)
VERIFY_ENABLED = bool(VERIFY_GUILD_ID and VERIFY_MEMBER_ROLE_ID)
# The private question bank: uploaded to the data volume, never committed.
VERIFY_QUESTIONS_PATH = _project_path(
    "VERIFY_QUESTIONS_PATH", "data/verify/questions.json"
)
VERIFY_ENGLISH_PASS = _integer("VERIFY_ENGLISH_PASS", 60, maximum=100)
VERIFY_RULES_PASS = _integer("VERIFY_RULES_PASS", 60, maximum=100)
VERIFY_TYPED_PASS = _integer("VERIFY_TYPED_PASS", 60, maximum=100)
# Questions per test in each part; 0 turns the part off, more than the bank has asks all.
VERIFY_ENGLISH_QUESTIONS = _integer("VERIFY_ENGLISH_QUESTIONS", 10)
VERIFY_RULES_QUESTIONS = _integer("VERIFY_RULES_QUESTIONS", 10)
VERIFY_QUESTION_SECONDS = _integer("VERIFY_QUESTION_SECONDS", 30, minimum=10)
VERIFY_TYPED_QUESTIONS = _integer("VERIFY_TYPED_QUESTIONS", 10)
# When set, members verify by typing this phrase (hidden in the rules) instead of taking
# the test; blank keeps the test. Capitals, spaces and punctuation don't matter.
VERIFY_PHRASE = os.getenv("VERIFY_PHRASE", "").strip()
if VERIFY_ENABLED and not VERIFY_PHRASE and not (VERIFY_ENGLISH_QUESTIONS or VERIFY_RULES_QUESTIONS or VERIFY_TYPED_QUESTIONS):
    raise ValueError(
        "VERIFY_ENGLISH_QUESTIONS, VERIFY_RULES_QUESTIONS and VERIFY_TYPED_QUESTIONS can't all be 0"
    )
# Typed answers take longer than pressing a button.
VERIFY_TYPED_SECONDS = _integer("VERIFY_TYPED_SECONDS", 60, minimum=15)
# Minutes a finished test's private thread stays, so the member can read the result.
VERIFY_THREAD_KEEP_MINUTES = _integer("VERIFY_THREAD_KEEP_MINUTES", 10, minimum=1)




def _question_images() -> str:
    """How questions are shown: "" as text, "static" a still picture, "window" a few words at a time."""
    raw = os.getenv("VERIFY_QUESTION_IMAGES", "").strip().lower() or "1"
    if raw in ("0", "false", "off", "no"):
        return ""
    if raw in ("1", "true", "on", "yes", "static"):
        return "static"
    if raw == "window":
        return "window"
    raise ValueError("VERIFY_QUESTION_IMAGES must be 0, 1 (a still picture) or window")


# Questions shown as pictures, which take longer to paste into a chatbot.
VERIFY_QUESTION_IMAGES = _question_images()
VERIFY_MIN_ACCOUNT_AGE_DAYS = _integer("VERIFY_MIN_ACCOUNT_AGE_DAYS", 30)
VERIFY_COOLDOWN_HOURS = _cooldown_hours()
# Game servers whose accounts members create and link through the bot.
GAME_SERVERS = _game_servers()
# In-game events shown as scheduled events of one Discord server; a blank guild ID disables them.
EVENTS_GUILD_ID = _integer("EVENTS_GUILD_ID", 0)
EVENTS_SERVER = _events_server()
EVENTS_POLL_MINUTES = _integer("EVENTS_POLL_MINUTES", 30, minimum=5, maximum=1440)


def _named_servers(variable):
    """The GAME_SERVERS entries named in the variable, or all of them when it's blank."""
    names = [name.strip().casefold() for name in os.getenv(variable, "").split(",") if name.strip()]
    unknown = set(names) - {server.name.casefold() for server in GAME_SERVERS}
    if unknown:
        raise ValueError(f"{variable} names servers that are not in GAME_SERVERS: {', '.join(sorted(unknown))}")
    return [server for server in GAME_SERVERS if not names or server.name.casefold() in names]


# Game servers whose worn titles become Discord roles.
TITLE_SERVERS = _named_servers("TITLE_SERVERS")
# Game servers that pay the rewards of surveys.
SURVEY_REWARD_SERVERS = _named_servers("SURVEY_REWARD_SERVERS")
# The `summarize` command: a Gemini API key (blank disables it) and the model it asks.
GEMINI_API_KEY = os.getenv("GEMINI_API_KEY", "").strip()
SUMMARY_MODEL = os.getenv("SUMMARY_MODEL", "").strip() or "gemini-3.5-flash-lite"
