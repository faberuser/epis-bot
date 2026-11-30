"""Client for the sprk server's private GM (cheat) endpoints."""

import json
import logging

import aiohttp

log = logging.getLogger(__name__)


class GMError(Exception):
    """A GM request failed; the message is safe to show in Discord."""


class GMClient:
    def __init__(self, server: str, key: str, *, timeout: float = 15):
        self.server = server.rstrip("/")
        self.key = key
        self.timeout = aiohttp.ClientTimeout(total=timeout)

    async def post(self, path: str, fields: dict | None = None) -> dict:
        """POST form fields to a /cheat endpoint and return its JSON reply."""
        data = {name: str(value) for name, value in (fields or {}).items()}
        try:
            async with (
                aiohttp.ClientSession(timeout=self.timeout) as session,
                session.post(
                    self.server + path,
                    data=data,
                    headers={"Authorization": f"Bearer {self.key}"},
                    # Never forward the key to wherever a redirect points.
                    allow_redirects=False,
                ) as response,
            ):
                body = await response.text()
        except (aiohttp.ClientError, TimeoutError) as error:
            log.warning("GM request %s failed: %r", path, error)
            raise GMError("Could not reach the GM server. Is it running?") from error
        if response.status in (401, 403):
            raise GMError("The GM server rejected the configured GM key.")
        if response.status >= 300:
            log.warning("GM request %s returned HTTP %s: %s", path, response.status, body[:500])
            raise GMError(f"GM server returned HTTP {response.status}: {body[:300] or 'no details'}")
        try:
            result = json.loads(body)
        except json.JSONDecodeError:
            raise GMError("GM server returned a response that is not JSON.") from None
        if not isinstance(result, dict):
            raise GMError("GM server returned an unexpected response.")
        return result
