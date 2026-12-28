"""SQLite record of surveys, members' answers and the rewards they got."""

import json
import secrets
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS surveys (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    reward_key TEXT NOT NULL UNIQUE,
    survey TEXT NOT NULL,
    created_by INTEGER NOT NULL,
    created_at INTEGER NOT NULL,
    closed INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS responses (
    survey_id INTEGER NOT NULL,
    user_id INTEGER NOT NULL,
    user_name TEXT NOT NULL,
    page INTEGER NOT NULL DEFAULT 0,
    answers TEXT NOT NULL DEFAULT '{}',
    finished_at INTEGER,
    PRIMARY KEY (survey_id, user_id)
);
CREATE TABLE IF NOT EXISTS rewards (
    survey_id INTEGER NOT NULL,
    user_id INTEGER NOT NULL,
    server TEXT NOT NULL,
    username TEXT NOT NULL,
    PRIMARY KEY (survey_id, user_id, server)
);
"""


class SurveyStore:
    def __init__(self, path):
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(path)
        self.db.row_factory = sqlite3.Row
        with self.db:
            self.db.executescript(SCHEMA)

    def close(self):
        self.db.close()

    def create(self, survey: dict, user_id: int, now: int) -> int:
        # The game servers pay once per key; a random one never repeats, even with a new database.
        key = "survey:" + secrets.token_hex(8)
        with self.db:
            cursor = self.db.execute(
                "INSERT INTO surveys (reward_key, survey, created_by, created_at) VALUES (?, ?, ?, ?)",
                (key, json.dumps(survey), user_id, now),
            )
        return cursor.lastrowid or 0

    def get(self, survey_id: int) -> dict | None:
        row = self.db.execute("SELECT * FROM surveys WHERE id = ?", (survey_id,)).fetchone()
        return dict(row) | {"survey": json.loads(row["survey"])} if row else None

    def recent(self, limit=15) -> list[dict]:
        rows = self.db.execute(
            "SELECT s.*, (SELECT count(*) FROM responses r WHERE r.survey_id = s.id AND finished_at IS NOT NULL) AS finished"
            " FROM surveys s ORDER BY id DESC LIMIT ?", (limit,)
        )
        return [dict(row) | {"survey": json.loads(row["survey"])} for row in rows]

    def set_closed(self, survey_id: int, closed: bool):
        with self.db:
            self.db.execute("UPDATE surveys SET closed = ? WHERE id = ?", (int(closed), survey_id))

    def response(self, survey_id: int, user_id: int) -> dict:
        """The member's answers so far; page is the next one to answer."""
        row = self.db.execute(
            "SELECT * FROM responses WHERE survey_id = ? AND user_id = ?", (survey_id, user_id)
        ).fetchone()
        if row is None:
            return {"page": 0, "answers": {}, "finished_at": None}
        return dict(row) | {"answers": json.loads(row["answers"])}

    def save_page(self, survey_id, user_id, user_name, page: int, answers: dict, now: int, *, last: bool) -> bool:
        """Add a page's answers; False if the member already sent that page (two open forms)."""
        with self.db:
            before = self.response(survey_id, user_id)
            if before["finished_at"] or before["page"] != page:
                return False
            self.db.execute(
                "INSERT OR REPLACE INTO responses (survey_id, user_id, user_name, page, answers, finished_at)"
                " VALUES (?, ?, ?, ?, ?, ?)",
                (survey_id, user_id, user_name, page + 1, json.dumps(before["answers"] | answers), now if last else None),
            )
        return True

    def finished(self, survey_id: int) -> list[dict]:
        rows = self.db.execute(
            "SELECT * FROM responses WHERE survey_id = ? AND finished_at IS NOT NULL ORDER BY finished_at", (survey_id,)
        )
        return [
            dict(row) | {
                "answers": json.loads(row["answers"]),
                "finished": datetime.fromtimestamp(row["finished_at"], timezone.utc).strftime("%Y-%m-%d %H:%M"),
            }
            for row in rows
        ]

    def rewards(self, survey_id: int, user_id: int) -> dict[str, str]:
        """The account rewarded on each game server."""
        rows = self.db.execute(
            "SELECT server, username FROM rewards WHERE survey_id = ? AND user_id = ?", (survey_id, user_id)
        )
        return {row["server"]: row["username"] for row in rows}

    def add_reward(self, survey_id: int, user_id: int, server: str, username: str):
        with self.db:
            self.db.execute(
                "INSERT OR IGNORE INTO rewards VALUES (?, ?, ?, ?)", (survey_id, user_id, server, username)
            )

    def reward_counts(self, survey_id: int) -> dict[str, int]:
        rows = self.db.execute(
            "SELECT server, count(*) AS n FROM rewards WHERE survey_id = ? GROUP BY server ORDER BY server", (survey_id,)
        )
        return {row["server"]: row["n"] for row in rows}
