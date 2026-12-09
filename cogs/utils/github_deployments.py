"""Live build/deploy progress for PRs merged into the deployment branch.

Each new merge is announced once, then the message is edited while the deployment
workflow runs, so people without repository access can follow every job and step.
"""

import logging
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import quote

import aiohttp
import discord
from discord.ext import tasks

import settings

from .announcement_feed import Announcement, AnnouncementFeed, read_state, write_state

log = logging.getLogger(__name__)

STEP_ICONS = {
    "success": "✅",
    "failure": "❌",
    "cancelled": "⛔",
    "skipped": "⏭️",
    "timed_out": "⌛",
    "action_required": "⏸️",
    "neutral": "➖",
    "stale": "➖",
}
PENDING_ICONS = {"in_progress": "🔄", "waiting": "⏸️"}
COLOURS = {
    "success": discord.Colour.green(),
    "failure": discord.Colour.red(),
    "timed_out": discord.Colour.red(),
    "startup_failure": discord.Colour.red(),
    "cancelled": discord.Colour.dark_grey(),
    "skipped": discord.Colour.dark_grey(),
}
WARNING = (
    "Please save your progress. Expect a brief disconnection or network errors "
    "while the server updates and restarts."
)
# A workflow job is limited to 6 hours; stop editing long after that.
GIVE_UP_SECONDS = 24 * 60 * 60


def is_pr_merge(commit):
    return len(commit.get("parents", [])) > 1 and commit["commit"][
        "message"
    ].startswith("Merge pull request #")


def parse_time(value):
    return datetime.fromisoformat(value) if value else None


def duration(seconds):
    seconds = max(0, int(seconds))
    hours, rest = divmod(seconds, 3600)
    minutes, seconds = divmod(rest, 60)
    if hours:
        return f"{hours}h {minutes:02d}m"
    if minutes:
        return f"{minutes}m {seconds:02d}s"
    return f"{seconds}s"


def span(item, now):
    """Elapsed seconds of a run, job or step, or None before it starts."""
    started = parse_time(item.get("started_at") or item.get("run_started_at"))
    if started is None:
        return None
    finished = parse_time(item.get("completed_at")) if item["status"] == "completed" else None
    return ((finished or now) - started).total_seconds()


def icon(item):
    if item["status"] == "completed":
        return STEP_ICONS.get(item.get("conclusion"), "➖")
    return PENDING_ICONS.get(item["status"], "⏳")


def merge_title(merge):
    """The PR title from a merge commit, which GitHub puts after a blank line."""
    lines = [line.strip() for line in merge["commit"]["message"].splitlines()]
    number = lines[0].removeprefix("Merge pull request ").split(" ", 1)[0]
    body = next((line for line in lines[1:] if line), "")
    return f"{number} {body}"[:256] if body else lines[0][:256]


def step_lines(job, now):
    lines = []
    for step in job.get("steps") or []:
        elapsed = span(step, now)
        timing = f" · {duration(elapsed)}" if elapsed is not None else ""
        lines.append(f"{icon(step)} {step['name'][:80]}{timing}")
    return lines


def fit(lines, current, limit=1024):
    """Lines that fit in one field, kept around the current step."""
    if len("\n".join(lines)) <= limit:
        return "\n".join(lines)
    start = max(0, min(current, len(lines) - 1) - 3)
    while start < len(lines):
        shown = lines[start:]
        while shown:
            before = f"… {start} earlier steps\n" if start else ""
            hidden = len(lines) - start - len(shown)
            after = f"\n… {hidden} more steps" if hidden else ""
            text = before + "\n".join(shown) + after
            if len(text) <= limit:
                return text
            shown = shown[:-1]
        start += 1
    return lines[-1][:limit]


def progress_embed(title, run, jobs, *, now=None):
    now = now or datetime.now(UTC)
    finished = run["status"] == "completed"
    conclusion = run.get("conclusion")
    started = parse_time(run.get("run_started_at"))
    if finished:
        ended = max(
            (parse_time(job["completed_at"]) for job in jobs if job.get("completed_at")),
            default=parse_time(run.get("updated_at")),
        )
        elapsed = (ended - started).total_seconds() if started and ended else 0
    else:
        elapsed = (now - started).total_seconds() if started else 0

    steps = [step for job in jobs for step in job.get("steps") or []]
    done = sum(step["status"] == "completed" for step in steps)
    active = next(
        (
            (job, step)
            for job in jobs
            for step in job.get("steps") or []
            if step["status"] != "completed"
        ),
        None,
    )
    failed = next(
        (
            (job, step)
            for job in jobs
            for step in job.get("steps") or []
            if step.get("conclusion") in {"failure", "timed_out", "cancelled"}
        ),
        None,
    )

    if finished and conclusion == "success":
        status = f"✅ **Deployed successfully** in **{duration(elapsed)}**."
        note = "The server may restart now if it has not already."
    elif finished:
        where = f" at **{failed[0]['name']} › {failed[1]['name']}**" if failed else ""
        outcome = {"cancelled": "cancelled", "timed_out": "timed out"}.get(
            conclusion, "failed"
        )
        status = (
            f"{STEP_ICONS.get(conclusion, '❌')} **Deployment {outcome}**"
            f"{where} after **{duration(elapsed)}**."
        )
        note = "The server was not updated by this deployment."
    elif run["status"] in {"waiting", "action_required"}:
        status = f"⏸️ **Waiting for approval** · {duration(elapsed)} elapsed."
        note = WARNING
    elif run["status"] in {"queued", "requested", "pending"} or not started:
        status = "⏳ **Queued**, waiting for a build runner."
        note = WARNING
    else:
        current = f" · now: **{active[0]['name']} › {active[1]['name']}**" if active else ""
        status = (
            f"🔄 **Building and deploying** · started <t:{int(started.timestamp())}:R>"
            f" · {duration(elapsed)} elapsed{current}"
        )
        note = WARNING

    description = status
    if steps:
        filled = round(10 * done / len(steps))
        description += f"\n`{'▰' * filled}{'▱' * (10 - filled)}` {done}/{len(steps)} steps"
    description += f"\n\n{note}"

    embed = discord.Embed(
        title=title,
        description=description,
        colour=(
            COLOURS.get(conclusion, discord.Colour.dark_grey())
            if finished
            else discord.Colour.gold()
        ),
        timestamp=now,
    )
    fields = []
    for job in jobs[:20]:
        lines = step_lines(job, now)
        elapsed_job = span(job, now)
        name = f"{icon(job)} {job['name']}"
        if elapsed_job is not None:
            name += f" · {duration(elapsed_job)}"
        current = next(
            (
                index
                for index, step in enumerate(job.get("steps") or [])
                if step["status"] != "completed"
            ),
            len(lines),
        )
        fields.append((name[:256], fit(lines, current) if lines else "Waiting to start"))
    for name, value in fields:
        embed.add_field(name=name, value=value, inline=False)
    if len(embed) > 5800:
        # Too many steps for one message: keep job-level progress only.
        embed.clear_fields()
        for name, _ in fields:
            embed.add_field(name=name, value="​", inline=False)
    embed.set_footer(
        text=f"Deployment run #{run['run_number']} · last updated"
        if not finished
        else f"Deployment run #{run['run_number']} · finished"
    )
    return embed


class GitHubDeployments(AnnouncementFeed):
    label = "GitHub Server Deployments"

    def __init__(self, client, repository, *, folder, enabled, data_root, name=None):
        super().__init__(
            client, folder, enabled=enabled, data_root=data_root, name=name
        )
        self.repository = repository
        self.branch = settings.GITHUB_DEPLOY_BRANCH
        self.workflow = settings.GITHUB_DEPLOY_WORKFLOW
        # Messages still being edited: {run id: {"title", "since", "messages"}}.
        self.live_path = Path(data_root) / folder / f"{name or 'deployments'}-live.json"
        self.live = read_state(self.live_path)
        # Authenticated polling can warn promptly without exhausting the public API limit.
        self.poll.change_interval(minutes=1 if settings.GITHUB_TOKEN else 5)
        # Two requests per tick per running deploy; idle when nothing is running.
        if settings.GITHUB_TOKEN:
            self.monitor.change_interval(seconds=15)
        else:
            self.monitor.change_interval(minutes=5)

    async def cog_load(self):
        await super().cog_load()
        if self.enabled:
            self.monitor.start()

    async def cog_unload(self):
        await super().cog_unload()
        self.monitor.cancel()

    def session(self):
        headers = {"Accept": "application/vnd.github+json", "User-Agent": "epis-bot"}
        if settings.GITHUB_TOKEN:
            headers["Authorization"] = f"Bearer {settings.GITHUB_TOKEN}"
        return aiohttp.ClientSession(
            headers=headers, timeout=aiohttp.ClientTimeout(total=30)
        )

    async def api(self, session, path, **params):
        async with session.get(
            f"https://api.github.com/repos/{self.repository}/{path}", params=params
        ) as response:
            response.raise_for_status()
            return await response.json()

    async def jobs(self, session, run):
        jobs = []
        page = 1
        while True:
            payload = await self.api(
                session, f"actions/runs/{run['id']}/jobs", per_page=100, page=page
            )
            jobs.extend(payload["jobs"])
            if len(payload["jobs"]) < 100:
                return jobs
            page += 1

    async def fetch_posts(self):
        async with self.session() as session:
            commits = await self.api(session, "commits", sha=self.branch, per_page=100)
            history = {item["sha"]: item for item in commits}
            # Restrict detection to the first-parent main history, not merged side branches.
            merges = []
            cursor = commits[0]["sha"] if commits else None
            while cursor in history:
                commit = history[cursor]
                if is_pr_merge(commit):
                    merges.append(commit)
                cursor = commit["parents"][0]["sha"] if commit["parents"] else None
            initialized = [
                set(self.seen[channel])
                for channel, active in self.channels.items()
                if active and channel in self.seen
            ]
            posts = []
            runs = None
            for merge in reversed(merges):
                identity = merge["sha"]
                if not initialized or all(identity in seen for seen in initialized):
                    # Baseline/known entries are never delivered, so need no API enrichment.
                    posts.append(Announcement(identity, discord.Embed()))
                    continue
                if runs is None:
                    payload = await self.api(
                        session,
                        f"actions/workflows/{quote(self.workflow, safe='')}/runs",
                        branch=self.branch,
                        event="push",
                        per_page=100,
                    )
                    runs = payload["workflow_runs"]
                run = next(
                    (item for item in runs if item["head_sha"] == identity), None
                )
                if run is None:
                    # Workflow creation can lag behind a merge. Retry before marking delivered.
                    raise RuntimeError(
                        "Waiting for the deployment workflow for a new main merge"
                    )
                title = merge_title(merge)
                embed = progress_embed(title, run, await self.jobs(session, run))
                posts.append(
                    Announcement(identity, embed, data={"run": run, "title": title})
                )
            return posts

    async def delivered(self, channel_id, post, message):
        if not post.data:
            return
        run = post.data["run"]
        if run["status"] == "completed":
            return
        entry = self.live.setdefault(
            str(run["id"]),
            {"title": post.data["title"], "since": datetime.now(UTC).isoformat(), "messages": []},
        )
        entry["messages"].append([channel_id, str(message.id)])
        write_state(self.live_path, self.live)

    @tasks.loop(minutes=1)
    async def monitor(self):
        if not self.live:
            return
        try:
            async with self.session() as session:
                for run_id, entry in list(self.live.items()):
                    await self.update_run(session, run_id, entry)
        except Exception:
            log.exception("%s progress update failed; will retry", self.label)

    @monitor.before_loop
    async def before_monitor(self):
        await self.client.wait_until_ready()

    async def update_run(self, session, run_id, entry):
        try:
            run = await self.api(session, f"actions/runs/{run_id}")
        except aiohttp.ClientResponseError as error:
            if error.status != 404:
                raise
            self.live.pop(run_id, None)
            write_state(self.live_path, self.live)
            return
        embed = progress_embed(entry["title"], run, await self.jobs(session, run))
        remaining = []
        for channel_id, message_id in entry["messages"]:
            channel = self.client.get_channel(int(channel_id))
            try:
                if channel is None:
                    channel = await self.client.fetch_channel(int(channel_id))
                await channel.get_partial_message(int(message_id)).edit(embed=embed)
            except (discord.NotFound, discord.Forbidden):
                continue  # Message or channel gone: stop editing it.
            except discord.HTTPException:
                log.warning("%s progress edit in %s failed", self.label, channel_id)
            remaining.append([channel_id, message_id])
        entry["messages"] = remaining
        age = (datetime.now(UTC) - datetime.fromisoformat(entry["since"])).total_seconds()
        if run["status"] == "completed" or not remaining or age > GIVE_UP_SECONDS:
            self.live.pop(run_id, None)
        write_state(self.live_path, self.live)
