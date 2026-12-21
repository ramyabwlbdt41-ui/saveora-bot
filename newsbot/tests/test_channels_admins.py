from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock

from app.config import Config
from app.worker import NewsBot


class ChannelDeletionTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.cfg = Config(
            bot_token="test",
            target_channel="@test",
            admin_ids={1732018269},
            seed_channels=["alpha", "beta"],
            rewrite_provider="none",
            db_path=Path(self.tmp.name) / "bot.db",
            log_path=Path(self.tmp.name) / "bot.log",
        )
        self.bot = NewsBot(self.cfg)
        self.bot.api = MagicMock()
        self.bot.db.initialize()
        self.bot.db.seed_channels(self.cfg.seed_channels)

    def tearDown(self) -> None:
        self.bot._main_db.close()
        self.tmp.cleanup()

    def add_pending(self, channel: str, message_id: int) -> None:
        self.bot.db.insert_post(
            channel=channel,
            message_id=message_id,
            event_time="2026-12-18T00:00:00+00:00",
            text="خبر قديم",
            media=[],
            url="",
            normalized="",
            publish_after="2026-12-18T00:00:00+00:00",
        )

    def test_deleted_channel_is_not_reseeded_on_restart(self) -> None:
        self.bot.db.remove_channel("alpha")
        self.assertIsNone(self.bot.db.get_channel("alpha"))
        self.add_pending("alpha", 101)
        self.bot.db.remove_channel("alpha")
        # Simulate restart: seed_channels runs again on every startup.
        self.bot.db.seed_channels(self.cfg.seed_channels)
        self.assertIsNone(self.bot.db.get_channel("alpha"))
        self.assertIsNotNone(self.bot.db.get_channel("beta"))
        self.assertEqual(self.bot.db.counts().get("pending", 0), 0)
        self.assertEqual(self.bot.db.counts().get("discarded", 0), 1)

    def test_readding_deleted_channel_works(self) -> None:
        self.bot.db.remove_channel("alpha")
        self.bot.db.add_channel("alpha", title="Alpha")
        self.assertIsNotNone(self.bot.db.get_channel("alpha"))
        self.bot.db.seed_channels(self.cfg.seed_channels)
        self.assertIsNotNone(self.bot.db.get_channel("alpha"))

    def test_delete_callback_removes_channel_and_updates_list(self) -> None:
        self.bot.handle_callback(
            {
                "id": "cb1",
                "from": {"id": 1732018269},
                "message": {"chat": {"id": 55}, "message_id": 10},
                "data": "del:alpha",
            }
        )
        self.assertIsNone(self.bot.db.get_channel("alpha"))
        self.bot.db.seed_channels(self.cfg.seed_channels)
        self.assertIsNone(self.bot.db.get_channel("alpha"))


class AdminManagementTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.cfg = Config(
            bot_token="test",
            target_channel="@test",
            admin_ids={1732018269},
            seed_channels=[],
            rewrite_provider="none",
            db_path=Path(self.tmp.name) / "bot.db",
            log_path=Path(self.tmp.name) / "bot.log",
        )
        self.bot = NewsBot(self.cfg)
        self.bot.api = MagicMock()
        self.bot.db.initialize()

    def tearDown(self) -> None:
        self.bot._main_db.close()
        self.tmp.cleanup()

    def send(self, user_id: int, text: str, **extra) -> None:
        message = {
            "chat": {"id": user_id, "type": "private"},
            "from": {"id": user_id},
            "text": text,
        }
        message.update(extra)
        self.bot.handle_message(message)

    def test_add_admin_by_id_and_remove_via_callback(self) -> None:
        self.bot.handle_callback(
            {
                "id": "cb1",
                "from": {"id": 1732018269},
                "message": {"chat": {"id": 55}, "message_id": 10},
                "data": "addadmin",
            }
        )
        self.assertEqual(self.bot.pending_state.get(1732018269), "awaiting_admin")
        self.send(1732018269, "555123")
        self.assertTrue(self.bot.is_admin(555123))
        self.assertIn(555123, self.bot.db.list_admins())

        self.bot.handle_callback(
            {
                "id": "cb2",
                "from": {"id": 1732018269},
                "message": {"chat": {"id": 55}, "message_id": 10},
                "data": "rmadmin:555123",
            }
        )
        self.assertFalse(self.bot.is_admin(555123))
        self.assertNotIn(555123, self.bot.db.list_admins())

    def test_add_admin_by_forwarded_message(self) -> None:
        self.bot.pending_state[1732018269] = "awaiting_admin"
        self.send(
            1732018269,
            "",
            photo=[{"file_id": "x"}],
            forward_origin={"type": "user", "sender_user": {"id": 777001}},
        )
        self.assertTrue(self.bot.is_admin(777001))

    def test_add_admin_by_username(self) -> None:
        self.bot.api.call.return_value = {"id": 888002, "type": "private"}
        self.bot.pending_state[1732018269] = "awaiting_admin"
        self.send(1732018269, "@new_admin")
        self.assertTrue(self.bot.is_admin(888002))
        self.bot.api.call.assert_called_with(
            "getChat", {"chat_id": "@new_admin"}
        )

    def test_fixed_admin_cannot_be_removed(self) -> None:
        self.bot.handle_callback(
            {
                "id": "cb1",
                "from": {"id": 1732018269},
                "message": {"chat": {"id": 55}, "message_id": 10},
                "data": "rmadmin:1732018269",
            }
        )
        self.assertTrue(self.bot.is_admin(1732018269))

    def test_new_admin_can_use_bot(self) -> None:
        self.bot.db.add_admin(555123)
        self.bot.handle_callback(
            {
                "id": "cb1",
                "from": {"id": 555123},
                "message": {"chat": {"id": 55}, "message_id": 10},
                "data": "admins",
            }
        )
        self.bot.api.edit_message_text.assert_called()
        args = self.bot.api.edit_message_text.call_args[0]
        self.assertIn("555123", args[2])
        self.assertIn("1732018269", args[2])


if __name__ == "__main__":
    unittest.main()
