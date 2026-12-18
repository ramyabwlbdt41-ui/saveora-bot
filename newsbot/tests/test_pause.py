from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from app.config import Config
from app.parser import ParsedPost
from app.worker import NewsBot


class PauseResumeTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.cfg = Config(
            bot_token="test",
            target_channel="@test",
            seed_channels=["alpha", "beta"],
            rewrite_provider="none",
            db_path=Path(self.tmp.name) / "bot.db",
            log_path=Path(self.tmp.name) / "bot.log",
        )
        self.bot = NewsBot(self.cfg)
        self.bot.db.initialize()
        self.bot.db.seed_channels(self.cfg.seed_channels)
        self.bot.db.update_channel("alpha", last_seen_id=100, title="Alpha")
        self.bot.db.update_channel("beta", last_seen_id=200, title="Beta")
        self.bot.db.insert_post(
            channel="alpha",
            message_id=100,
            event_time="2026-12-18T00:00:00+00:00",
            text="خبر قديم",
            media=[],
            url="",
            normalized="",
            publish_after="2026-12-18T00:00:00+00:00",
        )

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

    def test_pause_discards_pending_and_stops_fetching(self) -> None:
        removed = self.bot.pause_publishing(1)
        self.assertEqual(removed, 1)
        self.assertEqual(self.bot.db.kv_get("paused"), "1")
        self.assertEqual(self.bot.db.counts().get("pending", 0), 0)
        self.assertEqual(self.bot.db.counts().get("discarded", 0), 1)
        with patch("app.worker.fetch_posts") as fetch:
            self.bot.fetch_due_channels()
        fetch.assert_not_called()

    def test_resume_skips_old_backlog_and_never_publishes_it(self) -> None:
        self.bot.pause_publishing(1)
        self.add_pending("alpha", 101)
        with patch(
            "app.worker.bootstrap_channel",
            side_effect=lambda ch: (150, ch.title(), ""),
        ):
            removed, baselines = self.bot.resume_publishing(1)
        self.assertEqual(removed, 1)
        self.assertEqual(baselines, {"alpha": 150, "beta": 150})
        self.assertIsNone(self.bot.db.kv_get("paused"))
        self.assertEqual(self.bot.db.get_channel("alpha")["last_seen_id"], 150)
        self.assertEqual(self.bot.db.get_channel("beta")["last_seen_id"], 150)
        self.assertEqual(self.bot.db.counts().get("pending", 0), 0)

        # A post that arrives after resuming (id > baseline) is processed.
        new_post = ParsedPost(
            channel="alpha",
            message_id=151,
            event_time="2026-12-18T10:00:00+00:00",
            text="خبر جديد بعد التشغيل",
            media=[],
            url="https://t.me/alpha/151",
        )
        with patch("app.worker.fetch_posts", return_value=([new_post], 151)):
            self.bot.fetch_due_channels()
        latest = self.bot.db.get_latest_post()
        self.assertIsNotNone(latest)
        self.assertEqual(latest["message_id"], 151)
        self.assertEqual(latest["text"], "خبر جديد بعد التشغيل")

    def test_resume_baseline_failure_resets_channel_for_rebootstrap(self) -> None:
        with patch(
            "app.worker.bootstrap_channel",
            side_effect=RuntimeError("network"),
        ):
            _, baselines = self.bot.resume_publishing(1)
        self.assertEqual(baselines, {})
        self.assertEqual(self.bot.db.get_channel("alpha")["last_seen_id"], 0)
        self.assertIsNone(self.bot.db.kv_get("paused"))


if __name__ == "__main__":
    unittest.main()
