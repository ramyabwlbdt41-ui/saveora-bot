"""Clear test posts and move every channel cursor to the newest post.

Run this right before switching DRY_RUN=0 so the channel does not receive
a backlog of old news collected during testing.
"""
from __future__ import annotations

import sys
from pathlib import Path

for stream in (sys.stdout, sys.stderr):
    try:
        stream.reconfigure(encoding="utf-8", errors="replace")
    except (AttributeError, ValueError):
        pass

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.config import load_config
from app.db import Database, now_iso
from app.parser import bootstrap_channel


def main() -> None:
    config = load_config()
    db = Database(config.db_path)
    db.initialize()

    db.conn.execute("DELETE FROM posts")
    db.kv_delete("paused")
    db.conn.commit()
    print("cleared posts and pause flag")

    for channel in db.list_channels(enabled_only=True):
        username = channel["username"]
        try:
            latest, title, _ = bootstrap_channel(username)
            db.update_channel(
                username,
                title=title,
                last_seen_id=latest,
                last_fetch_at=now_iso(),
                clear_error=True,
            )
            print(f"  {username:18} -> {latest}  {title}")
        except Exception as exc:  # noqa: BLE001
            print(f"  {username:18} FAILED: {exc}")

    print("\nDone. Now set DRY_RUN=0 in .env and restart the bot.")
    db.close()


if __name__ == "__main__":
    main()
