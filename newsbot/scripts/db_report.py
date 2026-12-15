from __future__ import annotations

import sqlite3
import sys
from pathlib import Path

for stream in (sys.stdout, sys.stderr):
    try:
        stream.reconfigure(encoding="utf-8", errors="replace")
    except (AttributeError, ValueError):
        pass

DB = Path(__file__).resolve().parent.parent / "data" / "bot.db"


def main() -> None:
    conn = sqlite3.connect(str(DB))
    conn.row_factory = sqlite3.Row

    print("== channels ==")
    for row in conn.execute(
        "SELECT username, last_seen_id, last_error FROM channels ORDER BY username"
    ):
        print(f"  {row['username']:18} last={row['last_seen_id']} err={row['last_error']}")

    print("\n== status counts ==")
    for row in conn.execute("SELECT status, COUNT(*) AS n FROM posts GROUP BY status"):
        print(f"  {row['status']:10} {row['n']}")

    print("\n== rewrite stats ==")
    for row in conn.execute(
        "SELECT rewrite_status, COUNT(*) AS n FROM posts GROUP BY rewrite_status"
    ):
        print(f"  {str(row['rewrite_status']):18} {row['n']}")

    print("\n== errors ==")
    rows = list(
        conn.execute(
            "SELECT id, channel, message_id, attempts, last_error FROM posts "
            "WHERE last_error IS NOT NULL"
        )
    )
    if not rows:
        print("  none")
    for row in rows:
        print(f"  {row['id']} {row['channel']}/{row['message_id']}: {row['last_error'][:160]}")

    print("\n== sample rewrites ==")
    rows = list(
        conn.execute(
            "SELECT channel, message_id, text, rewrite FROM posts "
            "WHERE rewrite_status = 'ok' LIMIT 3"
        )
    )
    if not rows:
        print("  none yet")
    for row in rows:
        print(f"\n--- {row['channel']}/{row['message_id']}")
        print(f"ORIG: {(row['text'] or '')[:240]}")
        print(f"NEW : {(row['rewrite'] or '')[:300]}")

    conn.close()


if __name__ == "__main__":
    main()
