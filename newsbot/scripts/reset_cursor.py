"""Rewind channel cursors so the next run re-processes recent posts (testing only)."""
from __future__ import annotations

import sqlite3
import sys
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
DB = BASE / "data" / "bot.db"

# channel -> message id to resume *after*
REWIND = {
    "asmailpress": 343760,
    "mohnadQ": 99595,
    "ressed2026aa": 4528,
    "muthanapress84": 258358,
}


def main() -> None:
    if not DB.exists():
        print(f"database not found: {DB}")
        sys.exit(1)
    conn = sqlite3.connect(str(DB))
    try:
        # Keep tests repeatable: clear posts so re-processing does not hit UNIQUE.
        conn.execute("DELETE FROM posts")
        for channel, message_id in REWIND.items():
            conn.execute(
                "UPDATE channels SET last_seen_id = ? WHERE username = ?",
                (message_id, channel),
            )
        conn.commit()
        rows = conn.execute(
            "SELECT username, last_seen_id FROM channels ORDER BY username"
        ).fetchall()
    finally:
        conn.close()

    print(f"cleared posts, rewound {len(REWIND)} channels:")
    for username, last_seen in rows:
        print(f"  {username:18} last_seen_id={last_seen}")


if __name__ == "__main__":
    main()
