from __future__ import annotations

import json
import sys
from pathlib import Path

for stream in (sys.stdout, sys.stderr):
    try:
        stream.reconfigure(encoding="utf-8", errors="replace")
    except (AttributeError, ValueError):
        pass

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.config import load_config
from app.db import Database
from app.telegram import TelegramAPI


def main() -> None:
    config = load_config()
    db = Database(config.db_path)
    db.initialize()
    print("admins:", db.list_admins())

    api = TelegramAPI(config.bot_token)
    updates = api.get_updates(0, timeout=0, allowed_updates=["message", "callback_query"])
    print("pending updates:", len(updates))
    for update in updates[-5:]:
        msg = update.get("message") or update.get("callback_query", {}).get("message") or {}
        chat = msg.get("chat", {})
        user = msg.get("from", {})
        print(
            json.dumps(
                {
                    "update_id": update.get("update_id"),
                    "chat_id": chat.get("id"),
                    "chat_type": chat.get("type"),
                    "username": user.get("username"),
                    "first_name": user.get("first_name"),
                    "text": (msg.get("text") or "")[:80],
                },
                ensure_ascii=False,
            )
        )
    db.close()


if __name__ == "__main__":
    main()
