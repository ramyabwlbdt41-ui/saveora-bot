from __future__ import annotations

import tempfile
import unittest
from datetime import timedelta
from pathlib import Path

from app.config import Config
from app.db import iso, utcnow
from app.rewriter import RewriteResult
from app.worker import NewsBot


class FakeRewriter:
    def __init__(self, defer: bool = False):
        self.defer = defer
        self.calls: list[str] = []

    def rewrite(self, text: str, *, allow_defer: bool = True) -> RewriteResult:
        self.calls.append(text)
        if self.defer:
            return RewriteResult("", "deferred", "pollinations", "rate limited", 30)
        return RewriteResult("محتوى معاد صياغته: " + text, "ok", "gemini")


class FakePublisher:
    def __init__(self) -> None:
        self.published: list[str] = []

    def publish(self, post: dict) -> str:
        self.published.append(post["text"])
        return "text"


class StrictOrderTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.cfg = Config(
            bot_token="test",
            target_channel="@test",
            rewrite_provider="none",
            db_path=Path(self.tmp.name) / "bot.db",
            log_path=Path(self.tmp.name) / "bot.log",
        )
        self.bot = NewsBot(self.cfg)
        self.bot.db.initialize()
        self.bot.rewriter = FakeRewriter()
        self.bot.publisher = FakePublisher()

    def tearDown(self) -> None:
        self.bot._main_db.close()
        self.tmp.cleanup()

    def add(
        self,
        channel: str,
        message_id: int,
        event_time: str,
        publish_after: str,
    ) -> int:
        post_id = self.bot.db.insert_post(
            channel=channel,
            message_id=message_id,
            event_time=event_time,
            text=f"خبر {message_id}",
            media=[],
            url="",
            normalized="",
            publish_after=publish_after,
        )
        assert post_id is not None
        return post_id

    def test_newer_post_cannot_overtake_unready_oldest(self) -> None:
        now = utcnow()
        self.add("a", 1, iso(now - timedelta(seconds=30)), iso(now + timedelta(seconds=30)))
        self.add("a", 2, iso(now - timedelta(seconds=10)), iso(now - timedelta(seconds=5)))

        self.bot.process_due_posts()

        self.assertEqual(self.bot.publisher.published, [])
        self.assertEqual(self.bot.rewriter.calls, [])

    def test_newer_post_cannot_overtake_deferred_oldest(self) -> None:
        now = utcnow()
        first = self.add("a", 1, iso(now - timedelta(seconds=30)), iso(now - timedelta(seconds=5)))
        self.add("a", 2, iso(now - timedelta(seconds=20)), iso(now - timedelta(seconds=5)))
        self.bot.rewriter = FakeRewriter(defer=True)

        self.bot.process_due_posts()

        self.assertEqual(self.bot.publisher.published, [])
        self.assertEqual(self.bot.rewriter.calls, ["خبر 1"])
        deferred = self.bot.db.get_post(first)
        self.assertEqual(deferred["rewrite_waits"], 1)
        self.assertGreater(deferred["next_attempt_at"], iso(now))

    def test_publishes_in_event_time_order(self) -> None:
        now = utcnow()
        self.add("b", 8, iso(now - timedelta(seconds=20)), iso(now - timedelta(seconds=5)))
        self.add("a", 3, iso(now - timedelta(seconds=40)), iso(now - timedelta(seconds=5)))
        self.add("a", 4, iso(now - timedelta(seconds=30)), iso(now - timedelta(seconds=5)))

        self.bot.process_due_posts()

        self.assertEqual(self.bot.publisher.published, ["خبر 3", "خبر 4", "خبر 8"])
        self.assertEqual(self.bot.db.counts().get("sent"), 3)

    def test_paused_bot_does_not_publish(self) -> None:
        now = utcnow()
        self.add("a", 1, iso(now - timedelta(seconds=30)), iso(now - timedelta(seconds=5)))
        self.bot.db.kv_set("paused", "1")

        self.bot.process_due_posts()

        self.assertEqual(self.bot.publisher.published, [])


if __name__ == "__main__":
    unittest.main()
