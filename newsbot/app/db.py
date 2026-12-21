from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterable

from .dedupe import normalize_for_match


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).isoformat()


def now_iso() -> str:
    return iso(utcnow())


class Database:
    def __init__(self, path: Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(str(self.path), timeout=10)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA busy_timeout=8000")
        self.conn.execute("PRAGMA journal_mode=WAL")
        self.conn.execute("PRAGMA synchronous=NORMAL")
        self.conn.execute("PRAGMA foreign_keys=ON")

    def close(self) -> None:
        self.conn.close()

    def initialize(self) -> None:
        self.conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS channels (
                username TEXT PRIMARY KEY,
                title TEXT NOT NULL DEFAULT '',
                priority INTEGER NOT NULL DEFAULT 0,
                enabled INTEGER NOT NULL DEFAULT 1,
                last_seen_id INTEGER NOT NULL DEFAULT 0,
                last_fetch_at TEXT,
                last_error TEXT,
                added_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS posts (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                channel TEXT NOT NULL,
                message_id INTEGER NOT NULL,
                event_time TEXT NOT NULL,
                text TEXT NOT NULL DEFAULT '',
                media_json TEXT NOT NULL DEFAULT '[]',
                url TEXT NOT NULL DEFAULT '',
                normalized TEXT NOT NULL DEFAULT '',
                status TEXT NOT NULL DEFAULT 'pending',
                duplicate_of INTEGER,
                rewrite TEXT,
                rewrite_status TEXT,
                rewrite_waits INTEGER NOT NULL DEFAULT 0,
                attempts INTEGER NOT NULL DEFAULT 0,
                next_attempt_at TEXT,
                publish_after TEXT NOT NULL,
                last_error TEXT,
                created_at TEXT NOT NULL,
                updated_at TEXT,
                sent_at TEXT,
                UNIQUE(channel, message_id)
            );

            CREATE INDEX IF NOT EXISTS idx_posts_status_due
                ON posts(status, publish_after);
            CREATE INDEX IF NOT EXISTS idx_posts_event_time
                ON posts(event_time);
            CREATE INDEX IF NOT EXISTS idx_posts_duplicate_of
                ON posts(duplicate_of);

            CREATE TABLE IF NOT EXISTS admins (
                user_id INTEGER PRIMARY KEY,
                added_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS kv (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL
            );
            """
        )
        self._migrate()
        self.conn.commit()

    def _migrate(self) -> None:
        """Bring older databases up to the current schema."""
        columns = {row["name"] for row in self.conn.execute("PRAGMA table_info(posts)")}
        if "updated_at" not in columns:
            self.conn.execute("ALTER TABLE posts ADD COLUMN updated_at TEXT")
        if "rewrite_waits" not in columns:
            self.conn.execute(
                "ALTER TABLE posts ADD COLUMN rewrite_waits INTEGER NOT NULL DEFAULT 0"
            )

    # ------------------------------------------------------------------ channels
    def _removed_channels(self) -> set[str]:
        raw = self.kv_get("removed_channels", "[]") or "[]"
        try:
            values = json.loads(raw)
        except (TypeError, ValueError):
            return set()
        if not isinstance(values, list):
            return set()
        return {str(v).strip().lower() for v in values if str(v).strip()}

    def _save_removed_channels(self, removed: set[str]) -> None:
        self.conn.execute(
            "INSERT INTO kv (key, value) VALUES ('removed_channels', ?) "
            "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            (json.dumps(sorted(removed), ensure_ascii=False),),
        )

    def seed_channels(self, usernames: Iterable[str]) -> None:
        now = now_iso()
        removed = self._removed_channels()
        for username in usernames:
            if username.strip().lower() in removed:
                continue
            self.conn.execute(
                """
                INSERT OR IGNORE INTO channels
                    (username, title, priority, enabled, last_seen_id, added_at, updated_at)
                VALUES (?, '', 0, 1, 0, ?, ?)
                """,
                (username, now, now),
            )
        self.conn.commit()

    def add_channel(self, username: str, title: str = "", priority: int = 0) -> None:
        now = now_iso()
        removed = self._removed_channels()
        removed.discard(username.strip().lower())
        self._save_removed_channels(removed)
        self.conn.execute(
            """
            INSERT INTO channels
                (username, title, priority, enabled, last_seen_id, added_at, updated_at)
            VALUES (?, ?, ?, 1, 0, ?, ?)
            ON CONFLICT(username) DO UPDATE SET
                title = excluded.title,
                enabled = 1,
                priority = excluded.priority,
                updated_at = excluded.updated_at
            """,
            (username, title, priority, now, now),
        )
        self.conn.commit()

    def remove_channel(self, username: str) -> None:
        removed = self._removed_channels()
        removed.add(username.strip().lower())
        self._save_removed_channels(removed)
        self.conn.execute("DELETE FROM channels WHERE username = ?", (username,))
        self.conn.execute(
            """
            UPDATE posts
            SET status = 'discarded', last_error = 'source channel removed',
                updated_at = ?
            WHERE channel = ? AND status = 'pending'
            """,
            (now_iso(), username),
        )
        self.conn.commit()

    def list_channels(self, enabled_only: bool = False) -> list[dict[str, Any]]:
        sql = "SELECT * FROM channels"
        if enabled_only:
            sql += " WHERE enabled = 1"
        sql += " ORDER BY username"
        return [dict(row) for row in self.conn.execute(sql).fetchall()]

    def get_channel(self, username: str) -> dict[str, Any] | None:
        row = self.conn.execute(
            "SELECT * FROM channels WHERE username = ?", (username,)
        ).fetchone()
        return dict(row) if row else None

    def update_channel(
        self,
        username: str,
        *,
        title: str | None = None,
        last_seen_id: int | None = None,
        last_fetch_at: str | None = None,
        last_error: str | None = None,
        clear_error: bool = False,
    ) -> None:
        fields: list[str] = []
        values: list[Any] = []
        if title is not None:
            fields.append("title = ?")
            values.append(title)
        if last_seen_id is not None:
            fields.append("last_seen_id = ?")
            values.append(int(last_seen_id))
        if last_fetch_at is not None:
            fields.append("last_fetch_at = ?")
            values.append(last_fetch_at)
        if clear_error:
            fields.append("last_error = NULL")
        elif last_error is not None:
            fields.append("last_error = ?")
            values.append(last_error[:2000])
        if not fields:
            return
        fields.append("updated_at = ?")
        values.append(now_iso())
        values.append(username)
        self.conn.execute(
            f"UPDATE channels SET {', '.join(fields)} WHERE username = ?", values
        )
        self.conn.commit()

    # --------------------------------------------------------------------- posts
    def insert_post(
        self,
        *,
        channel: str,
        message_id: int,
        event_time: str,
        text: str,
        media: list[dict[str, Any]],
        url: str,
        normalized: str,
        publish_after: str,
    ) -> int | None:
        now = now_iso()
        cur = self.conn.execute(
            """
            INSERT OR IGNORE INTO posts
                (channel, message_id, event_time, text, media_json, url,
                 normalized, status, publish_after, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, 'pending', ?, ?)
            """,
            (
                channel,
                int(message_id),
                event_time,
                text,
                json.dumps(media, ensure_ascii=False),
                url,
                normalized,
                publish_after,
                now,
            ),
        )
        self.conn.commit()
        return int(cur.lastrowid) if cur.rowcount else None

    def get_post(self, post_id: int) -> dict[str, Any] | None:
        row = self.conn.execute("SELECT * FROM posts WHERE id = ?", (post_id,)).fetchone()
        return dict(row) if row else None

    def set_text(self, post_id: int, text: str) -> None:
        """Replace a queued post's stored text (e.g. clean clutter from old rows)."""
        self.conn.execute(
            "UPDATE posts SET text = ?, normalized = ?, updated_at = ? WHERE id = ?",
            (text, normalize_for_match(text), now_iso(), post_id),
        )
        self.conn.commit()

    def get_recent_posts(
        self,
        since_iso: str,
        *,
        exclude_id: int | None = None,
        statuses: tuple[str, ...] = ("pending", "sent", "duplicate", "failed"),
    ) -> list[dict[str, Any]]:
        placeholders = ",".join("?" for _ in statuses)
        sql = (
            f"SELECT * FROM posts WHERE event_time >= ? "
            f"AND status IN ({placeholders})"
        )
        params: list[Any] = [since_iso, *statuses]
        if exclude_id is not None:
            sql += " AND id != ?"
            params.append(exclude_id)
        sql += " ORDER BY event_time ASC"
        return [dict(row) for row in self.conn.execute(sql, params).fetchall()]

    def set_duplicate(self, post_id: int, leader_id: int) -> None:
        self.conn.execute(
            "UPDATE posts SET status = 'duplicate', duplicate_of = ?, updated_at = ? WHERE id = ?",
            (leader_id, now_iso(), post_id),
        )
        self.conn.commit()

    def promote_leader(self, new_leader_id: int, old_leader_id: int) -> None:
        """Make new_leader the group leader and move existing duplicates to it."""
        self.conn.execute(
            "UPDATE posts SET duplicate_of = ?, updated_at = ? WHERE duplicate_of = ?",
            (new_leader_id, now_iso(), old_leader_id),
        )
        self.conn.execute(
            "UPDATE posts SET status = 'duplicate', duplicate_of = ?, updated_at = ? WHERE id = ?",
            (new_leader_id, now_iso(), old_leader_id),
        )
        self.conn.execute(
            "UPDATE posts SET status = 'pending', duplicate_of = NULL, updated_at = ? WHERE id = ?",
            (now_iso(), new_leader_id),
        )
        self.conn.commit()

    def set_rewrite(self, post_id: int, rewrite: str, status: str) -> None:
        self.conn.execute(
            "UPDATE posts SET rewrite = ?, rewrite_status = ?, updated_at = ? WHERE id = ?",
            (rewrite, status, now_iso(), post_id),
        )
        self.conn.commit()

    def get_due_posts(self, now: str, limit: int = 5) -> list[dict[str, Any]]:
        rows = self.conn.execute(
            """
            SELECT * FROM posts
            WHERE status = 'pending'
              AND duplicate_of IS NULL
              AND publish_after <= ?
              AND (next_attempt_at IS NULL OR next_attempt_at <= ?)
            ORDER BY event_time ASC, id ASC
            LIMIT ?
            """,
            (now, now, limit),
        ).fetchall()
        return [dict(row) for row in rows]

    def get_next_pending_post(self) -> dict[str, Any] | None:
        """Return the earliest unhandled post, regardless of readiness.

        The worker checks readiness itself so a newer post can never overtake
        an older pending one (strict first-in, first-out publishing order).
        """
        row = self.conn.execute(
            """
            SELECT * FROM posts
            WHERE status = 'pending'
              AND duplicate_of IS NULL
            ORDER BY event_time ASC, id ASC
            LIMIT 1
            """
        ).fetchone()
        return dict(row) if row else None

    def discard_pending_posts(self) -> int:
        """Cancel every unpublished post (used on pause/resume)."""
        cur = self.conn.execute(
            """
            UPDATE posts
            SET status = 'discarded', last_error = 'discarded on pause/resume',
                updated_at = ?
            WHERE status = 'pending'
            """,
            (now_iso(),),
        )
        self.conn.commit()
        return int(cur.rowcount or 0)

    def skip_post(self, post_id: int, reason: str) -> None:
        """Drop a queued post without publishing it (e.g. an advertisement)."""
        self.conn.execute(
            """
            UPDATE posts
            SET status = 'discarded', last_error = ?, updated_at = ?
            WHERE id = ? AND status = 'pending'
            """,
            (reason[:500], now_iso(), post_id),
        )
        self.conn.commit()

    def mark_sent(self, post_id: int) -> None:
        self.conn.execute(
            "UPDATE posts SET status = 'sent', sent_at = ?, last_error = NULL, updated_at = ? WHERE id = ?",
            (now_iso(), now_iso(), post_id),
        )
        self.conn.commit()

    def mark_failed(self, post_id: int, error: str) -> None:
        self.conn.execute(
            "UPDATE posts SET status = 'failed', last_error = ?, updated_at = ? WHERE id = ?",
            (error[:2000], now_iso(), post_id),
        )
        self.conn.commit()

    def defer_post(self, post_id: int, retry_at: str) -> None:
        """Wait for a free rewrite slot without counting a publish attempt."""
        self.conn.execute(
            """
            UPDATE posts
            SET rewrite_waits = rewrite_waits + 1,
                next_attempt_at = ?,
                updated_at = ?
            WHERE id = ?
            """,
            (retry_at, now_iso(), post_id),
        )
        self.conn.commit()

    def schedule_retry(
        self, post_id: int, error: str, retry_at: datetime, attempts: int
    ) -> None:
        self.conn.execute(
            """
            UPDATE posts
            SET attempts = ?, next_attempt_at = ?, last_error = ?, updated_at = ?
            WHERE id = ?
            """,
            (attempts, iso(retry_at), error[:2000], now_iso(), post_id),
        )
        self.conn.commit()

    def counts(self) -> dict[str, int]:
        rows = self.conn.execute(
            "SELECT status, COUNT(*) AS n FROM posts GROUP BY status"
        ).fetchall()
        return {row["status"]: int(row["n"]) for row in rows}

    def get_latest_post(self) -> dict[str, Any] | None:
        row = self.conn.execute(
            "SELECT * FROM posts ORDER BY id DESC LIMIT 1"
        ).fetchone()
        return dict(row) if row else None

    def recent_errors(self, limit: int = 5) -> list[dict[str, Any]]:
        rows = self.conn.execute(
            """
            SELECT id, channel, message_id, attempts, last_error, updated_at
            FROM posts
            WHERE last_error IS NOT NULL
            ORDER BY updated_at DESC
            LIMIT ?
            """,
            (limit,),
        ).fetchall()
        return [dict(row) for row in rows]

    # -------------------------------------------------------------------- admins
    def add_admin(self, user_id: int) -> None:
        self.conn.execute(
            "INSERT OR IGNORE INTO admins (user_id, added_at) VALUES (?, ?)",
            (int(user_id), now_iso()),
        )
        self.conn.commit()

    def list_admins(self) -> list[int]:
        return [int(row["user_id"]) for row in self.conn.execute("SELECT user_id FROM admins").fetchall()]

    def remove_admin(self, user_id: int) -> None:
        self.conn.execute("DELETE FROM admins WHERE user_id = ?", (int(user_id),))
        self.conn.commit()

    def is_admin(self, user_id: int) -> bool:
        row = self.conn.execute(
            "SELECT 1 FROM admins WHERE user_id = ?", (int(user_id),)
        ).fetchone()
        return bool(row)

    # ------------------------------------------------------------------------ kv
    def kv_get(self, key: str, default: str | None = None) -> str | None:
        row = self.conn.execute("SELECT value FROM kv WHERE key = ?", (key,)).fetchone()
        return row["value"] if row else default

    def kv_set(self, key: str, value: str) -> None:
        self.conn.execute(
            "INSERT INTO kv (key, value) VALUES (?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            (key, value),
        )
        self.conn.commit()

    def kv_delete(self, key: str) -> None:
        self.conn.execute("DELETE FROM kv WHERE key = ?", (key,))
        self.conn.commit()
