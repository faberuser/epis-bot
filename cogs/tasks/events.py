"""Mirrors the events of one game server as Discord scheduled events.

The game server decides everything shown: `/cheat/events` lists current and
upcoming events with their names, texts and times, and `/cheat/event-banner`
serves their pictures. Nothing about the game is known here, so new events and
bosses need no bot update.
"""

import base64
import binascii
import json
import logging
from datetime import datetime, timedelta, timezone

import discord
from discord.ext import commands, tasks

import settings

from ..utils.announcement_feed import DATA_ROOT, read_state, write_state
from ..utils.gm_api import GMClient, GMError

log = logging.getLogger(__name__)

OPEN = (discord.EventStatus.scheduled, discord.EventStatus.active)
# Discord refuses a start in the past, so a running event starts this soon.
START_DELAY = timedelta(seconds=30)
# Not worth announcing with less than this left.
MIN_LEFT = timedelta(minutes=10)


class GameEvent:
    """One event of the feed, cut to Discord's limits."""

    def __init__(self, data):
        self.id = str(data["Id"])
        self.name = str(data["Title"]).strip()[:100]
        self.description = str(data.get("Description") or "").strip()[:1000]
        self.location = (str(data.get("Location") or "").strip() or "In game")[:100]
        self.begin = datetime.fromtimestamp(int(data["Begin"]), timezone.utc)
        self.end = datetime.fromtimestamp(int(data["End"]), timezone.utc)
        banner = data.get("Banner") or {}
        self.banner = banner.get("Key")
        self.banner_version = banner.get("Version")
        if not self.id or not self.name or self.end <= self.begin:
            raise ValueError(f"unusable event {self.id!r}")

    def details(self):
        """What Discord shows, to notice changes."""
        return [
            self.name, self.description, self.location,
            int(self.begin.timestamp()), int(self.end.timestamp()),
        ]


class GameEvents(commands.Cog):
    def __init__(self, client, server, guild_id, *, data_root=DATA_ROOT):
        self.client = client
        self.api = GMClient(server.address, server.key)
        self.guild_id = guild_id
        self.path = data_root / "events" / "scheduled.json"
        # feed ID -> {"event": Discord ID, "details": [...], "banner": version}
        self.state = read_state(self.path)

    async def cog_load(self):
        self.poll.change_interval(minutes=settings.EVENTS_POLL_MINUTES)
        self.poll.start()

    async def cog_unload(self):
        self.poll.cancel()

    @tasks.loop(minutes=30)
    async def poll(self):
        try:
            await self.sync()
        except GMError as error:
            # Never treat an unreachable server as "no events".
            log.warning("Game events not updated: %s", error)
        except discord.Forbidden:
            log.error("Game events need the Create Events permission in server %s", self.guild_id)
        except (discord.HTTPException, OSError):
            log.exception("Game events not updated")

    @poll.before_loop
    async def before_poll(self):
        await self.client.wait_until_ready()

    async def feed(self):
        result = await self.api.post("/cheat/events")
        if not isinstance(result.get("Events"), list):
            raise GMError("the game server has no event feed yet; update it.")
        try:
            return [GameEvent(data) for data in result["Events"]]
        except (KeyError, TypeError, ValueError, AttributeError, OverflowError) as error:
            raise GMError(f"the event feed is not usable: {error!r}") from error

    async def sync(self):
        guild = self.client.get_guild(self.guild_id)
        if guild is None:
            log.error("The bot is not in EVENTS_GUILD_ID %s", self.guild_id)
            return
        feed = await self.feed()
        existing = {event.id: event for event in await guild.fetch_scheduled_events(with_counts=False)}
        wanted = {event.id for event in feed}
        for feed_id in [feed_id for feed_id in self.state if feed_id not in wanted]:
            event = existing.get(self.state[feed_id]["event"])
            if await self.attempt(feed_id, self.close(event)):
                del self.state[feed_id]
                self.save()
        for event in feed:
            await self.attempt(event.id, self.update(guild, existing, event))

    async def attempt(self, feed_id, action):
        """Run one change; a refused one must not stop the others."""
        try:
            await action
            return True
        except discord.NotFound:
            return True  # Already gone.
        except discord.Forbidden:
            raise
        except (discord.HTTPException, GMError) as error:
            log.warning("Game event %s not updated: %s", feed_id, error)
            return False

    async def close(self, event):
        """The game no longer lists it: it is over, or was called off."""
        if event is None:
            return
        if event.status is discord.EventStatus.active:
            await event.end()
        elif event.status is discord.EventStatus.scheduled:
            await event.delete()

    async def update(self, guild, existing, event):
        known = self.state.get(event.id)
        if known is None:
            current = self.adopt(existing, event)
        else:
            current = existing.get(known["event"])
            if current is None:
                return  # A moderator removed it; leave this run alone.
        if current is None:
            await self.create(guild, event)
        elif current.status in OPEN:
            await self.edit(current, event, known or {})

    def adopt(self, existing, event):
        """The bot's own event for this run, if its record was lost."""
        tracked = {known["event"] for known in self.state.values()}
        for current in existing.values():
            if (
                current.creator_id == self.client.user.id
                and current.id not in tracked
                and current.name == event.name
                and current.end_time == event.end
            ):
                return current
        return None

    async def create(self, guild, event):
        now = discord.utils.utcnow()
        if event.end - now < MIN_LEFT:
            return
        image = await self.banner(event)
        running = event.begin <= now + START_DELAY
        created = await guild.create_scheduled_event(
            name=event.name,
            description=event.description,
            start_time=now + START_DELAY if running else event.begin,
            end_time=event.end,
            entity_type=discord.EntityType.external,
            privacy_level=discord.PrivacyLevel.guild_only,
            location=event.location,
            **({"image": image} if image else {}),
        )
        self.remember(event, created, image is not None)
        log.info("Created game event %s: %s", event.id, event.name)
        if running:
            try:
                await created.start()
            except discord.HTTPException as error:
                # Discord starts it by itself at its start time.
                log.info("Game event %s starts by itself: %s", event.id, error)

    async def edit(self, current, event, known):
        new_banner = event.banner_version != known.get("banner")
        if known.get("details") == event.details() and not new_banner:
            return
        image = await self.banner(event) if new_banner else None
        if known.get("details") == event.details() and image is None:
            return  # Only the banner changed, and it can't be fetched now.
        changes = {
            "name": event.name,
            "description": event.description,
            "end_time": event.end,
            "location": event.location,
        }
        # A started event keeps its start.
        if current.status is discord.EventStatus.scheduled and event.begin > discord.utils.utcnow():
            changes["start_time"] = event.begin
        if image:
            changes["image"] = image
        await current.edit(**changes)
        self.remember(event, current, image is not None or not new_banner)
        log.info("Updated game event %s: %s", event.id, event.name)

    def remember(self, event, current, banner_current):
        previous = self.state.get(event.id, {}).get("banner")
        self.state[event.id] = {
            "event": current.id,
            "details": event.details(),
            # A banner that could not be fetched is tried again next time.
            "banner": event.banner_version if banner_current else previous,
        }
        self.save()

    def save(self):
        write_state(self.path, self.state)

    async def banner(self, event):
        """The picture, or None: an event without one is still worth showing."""
        if not event.banner:
            return None
        try:
            result = await self.api.post("/cheat/event-banner", {"Action": "get", "Key": event.banner})
            return base64.b64decode(result["Image"], validate=True)
        except (GMError, KeyError, TypeError, binascii.Error) as error:
            log.warning("No banner for game event %s: %s", event.id, error)
            return None


async def setup(client):
    if not settings.EVENTS_GUILD_ID or settings.EVENTS_SERVER is None:
        log.info("Game events disabled; set EVENTS_GUILD_ID and a game server.")
        return
    try:
        cog = GameEvents(client, settings.EVENTS_SERVER, settings.EVENTS_GUILD_ID)
    except json.JSONDecodeError:
        log.exception("data/events/scheduled.json is damaged; fix or delete it")
        raise
    await client.add_cog(cog)
