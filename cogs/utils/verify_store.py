"""SQLite record of verification passes, failures, cooldowns and attempts per Discord user.

State is keyed by Discord user ID, so leaving and rejoining the server changes nothing.
"""

import json
import sqlite3
from pathlib import Path

from .verify_bank import SECTIONS

SCHEMA = """
CREATE TABLE IF NOT EXISTS verify_users (
    user_id INTEGER PRIMARY KEY,
    passed_at INTEGER,
    passed_by INTEGER,
    failures INTEGER NOT NULL DEFAULT 0,
    cooldown_until INTEGER,
    blocked INTEGER NOT NULL DEFAULT 0,
    left_at INTEGER
);
CREATE TABLE IF NOT EXISTS verify_attempts (
    id INTEGER PRIMARY KEY,
    user_id INTEGER NOT NULL,
    started_at INTEGER NOT NULL,
    finished_at INTEGER,
    result TEXT NOT NULL DEFAULT 'in_progress',
    english_score INTEGER,
    english_total INTEGER,
    rules_score INTEGER,
    rules_total INTEGER,
    detail TEXT
);
CREATE INDEX IF NOT EXISTS verify_attempts_user ON verify_attempts (user_id, started_at);
CREATE TABLE IF NOT EXISTS verify_threads (
    thread_id INTEGER PRIMARY KEY,
    user_id INTEGER NOT NULL,
    delete_at INTEGER
);
"""
# Columns added after the first release, created on older databases at startup.
ADDED_COLUMNS = {
    "verify_attempts": ("typed_score INTEGER", "typed_total INTEGER"),
    # Set when a moderator takes a pass away (revoke or block), cleared by the next pass:
    # until then the member's game accounts stay suspended.
    # passed_parts: JSON list of the parts passed in failed tests, which the next test skips.
    "verify_users": ("revoked_at INTEGER", "passed_parts TEXT"),
}


class VerifyStore:
    def __init__(self, path):
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(path)
        self.db.row_factory = sqlite3.Row
        with self.db:
            self.db.executescript(SCHEMA)
            for table, columns in ADDED_COLUMNS.items():
                have = {row["name"] for row in self.db.execute(f"PRAGMA table_info({table})")}
                for column in columns:
                    if column.split()[0] not in have:
                        self.db.execute(f"ALTER TABLE {table} ADD COLUMN {column}")
                        if column.startswith("passed_parts "):
                            self._fill_passed_parts()

    def _fill_passed_parts(self):
        """Work out passed_parts for members who failed before the column existed."""
        rows = self.db.execute(
            "SELECT a.* FROM verify_attempts a JOIN verify_users u ON u.user_id = a.user_id"
            " WHERE a.result = 'failed' AND u.passed_at IS NULL AND u.revoked_at IS NULL AND u.blocked = 0"
            " ORDER BY a.started_at, a.id"
        ).fetchall()
        for row in rows:  # oldest first, so each member ends with their latest test
            # A test stops at the first part failed, so every part before the last one was passed.
            reached = [section for section in SECTIONS if row[f"{section}_total"] is not None]
            self.db.execute(
                "UPDATE verify_users SET passed_parts = ? WHERE user_id = ?",
                (json.dumps(reached[:-1]), row["user_id"]),
            )

    def close(self):
        self.db.close()

    def _ensure(self, user_id):
        self.db.execute("INSERT OR IGNORE INTO verify_users (user_id) VALUES (?)", (user_id,))

    def user(self, user_id) -> dict | None:
        row = self.db.execute("SELECT * FROM verify_users WHERE user_id = ?", (user_id,)).fetchone()
        return dict(row) if row else None

    def passed_parts(self, user_id) -> list[str]:
        """Parts the member passed in earlier failed tests and needn't take again."""
        return json.loads((self.user(user_id) or {}).get("passed_parts") or "[]")

    def attempts(self, user_id, limit=5) -> list[dict]:
        rows = self.db.execute(
            "SELECT * FROM verify_attempts WHERE user_id = ? ORDER BY started_at DESC, id DESC LIMIT ?",
            (user_id, limit),
        )
        return [dict(row) for row in rows]

    def finished_attempts(self, since=0) -> list[dict]:
        """Tests passed or failed since a time, oldest first; restarts and blocks don't count."""
        rows = self.db.execute(
            "SELECT user_id, started_at, result, english_total, typed_total, rules_total FROM verify_attempts"
            " WHERE result IN ('passed', 'failed') AND started_at >= ? ORDER BY started_at, id",
            (since,),
        )
        return [dict(row) for row in rows]

    def start_attempt(self, user_id, now) -> int:
        with self.db:
            cursor = self.db.execute(
                "INSERT INTO verify_attempts (user_id, started_at) VALUES (?, ?)", (user_id, now)
            )
        return cursor.lastrowid or 0

    def finish_attempt(self, attempt_id, now, result, scores: dict, detail):
        """scores maps each part reached ("english", "rules", "typed") to (score, total)."""
        values = []
        for section in ("english", "rules", "typed"):
            values += scores.get(section, (None, None))
        with self.db:
            self.db.execute(
                "UPDATE verify_attempts SET finished_at = ?, result = ?, english_score = ?,"
                " english_total = ?, rules_score = ?, rules_total = ?, typed_score = ?,"
                " typed_total = ?, detail = ? WHERE id = ?",
                (now, result, *values, json.dumps(detail), attempt_id),
            )

    def interrupt_unfinished(self) -> int:
        """Close attempts a restart cut off; they don't count as failures."""
        with self.db:
            cursor = self.db.execute(
                "UPDATE verify_attempts SET result = 'interrupted' WHERE result = 'in_progress'"
            )
        return cursor.rowcount

    # Test threads, kept until deleted so a restart can't leave one behind.

    def add_thread(self, thread_id, user_id):
        with self.db:
            self.db.execute(
                "INSERT OR REPLACE INTO verify_threads (thread_id, user_id) VALUES (?, ?)", (thread_id, user_id)
            )

    def schedule_thread(self, thread_id, delete_at):
        with self.db:
            self.db.execute("UPDATE verify_threads SET delete_at = ? WHERE thread_id = ?", (delete_at, thread_id))

    def expire_open_threads(self, now):
        """Threads of tests still running when the bot stopped: delete them now."""
        with self.db:
            self.db.execute("UPDATE verify_threads SET delete_at = ? WHERE delete_at IS NULL", (now,))

    def due_threads(self, now) -> list[int]:
        rows = self.db.execute("SELECT thread_id FROM verify_threads WHERE delete_at <= ?", (now,))
        return [row["thread_id"] for row in rows]

    def forget_thread(self, thread_id):
        with self.db:
            self.db.execute("DELETE FROM verify_threads WHERE thread_id = ?", (thread_id,))

    def record_pass(self, user_id, now, by=None):
        with self.db:
            self._ensure(user_id)
            self.db.execute(
                "UPDATE verify_users SET passed_at = ?, passed_by = ?, cooldown_until = NULL,"
                " revoked_at = NULL, passed_parts = NULL WHERE user_id = ?",
                (now, by, user_id),
            )

    def record_failure(self, user_id, now, cooldown_hours: list[int], passed_parts: list[str]) -> int:
        """Count a failure and return when the member may try again (Unix time).

        passed_parts are all the parts passed so far, which the next test skips.
        """
        with self.db:
            self._ensure(user_id)
            (failures,) = self.db.execute(
                "SELECT failures FROM verify_users WHERE user_id = ?", (user_id,)
            ).fetchone()
            failures += 1
            until = now + 3600 * cooldown_hours[min(failures, len(cooldown_hours)) - 1]
            self.db.execute(
                "UPDATE verify_users SET failures = ?, cooldown_until = ?, passed_parts = ? WHERE user_id = ?",
                (failures, until, json.dumps(passed_parts), user_id),
            )
        return until

    def revoke(self, user_id, now):
        with self.db:
            self._ensure(user_id)
            self.db.execute(
                "UPDATE verify_users SET passed_at = NULL, passed_by = NULL, passed_parts = NULL, revoked_at = ?"
                " WHERE user_id = ?",
                (now, user_id),
            )

    def reset(self, user_id):
        """Clear failures, cooldown and block so the member can test now.

        A pass, a revoke and the parts already passed stay.
        """
        with self.db:
            self.db.execute(
                "UPDATE verify_users SET failures = 0, cooldown_until = NULL, blocked = 0"
                " WHERE user_id = ?",
                (user_id,),
            )

    def block(self, user_id, now):
        with self.db:
            self._ensure(user_id)
            self.db.execute(
                "UPDATE verify_users SET blocked = 1, passed_at = NULL, passed_by = NULL, passed_parts = NULL,"
                " revoked_at = COALESCE(revoked_at, ?) WHERE user_id = ?",
                (now, user_id),
            )

    def set_left(self, user_id, left_at):
        """Mark a known member as gone (a time) or back (None)."""
        with self.db:
            self.db.execute(
                "UPDATE verify_users SET left_at = ? WHERE user_id = ?", (left_at, user_id)
            )
