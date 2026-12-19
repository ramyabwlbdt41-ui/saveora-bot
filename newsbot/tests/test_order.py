from __future__ import annotations

import tempfile
import unittest
from datetime import timedelta
from pathlib import Path
from unittest.mock import patch

from app.config import Config
from app.db import iso, utcnow
from app.parser import PreviewError
from app.rewriter import RewriteResult
from app.worker import NewsBot


class FakeRewriter:
    def __init__(
        self, defer: bool = False, duplicates: set[str] | None = None
    ):
        self.defer = defer
        self.duplicates = duplicates or set()
        self.calls: list[str] = []
        self.recent_calls: list[list[str]] = []

    def rewrite(
        self,
        text: str,
        *,
        allow_defer: bool = True,
        recent: list[str] | None = None,
    ) -> RewriteResult:
        self.calls.append(text)
        self.recent_calls.append(list(recent or []))
        if text in self.duplicates:
            return RewriteResult("", "duplicate", "gemini")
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
        # Unit tests must never hit the real target channel preview.
        self.channel_patch = patch(
            "app.worker.fetch_page", side_effect=PreviewError("offline")
        )
        self.channel_patch.start()

    def tearDown(self) -> None:
        self.channel_patch.stop()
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

    def test_duplicate_story_is_discarded_and_next_post_published(self) -> None:
        now = utcnow()
        first = self.add(
            "a", 1, iso(now - timedelta(seconds=30)), iso(now - timedelta(seconds=5))
        )
        second = self.add(
            "b", 2, iso(now - timedelta(seconds=20)), iso(now - timedelta(seconds=5))
        )
        self.bot.rewriter = FakeRewriter(duplicates={"خبر 2"})

        self.bot.process_due_posts()

        self.assertEqual(
            self.bot.publisher.published,
            ["خبر 1"],
        )
        self.assertEqual(self.bot.db.get_post(first)["status"], "sent")
        self.assertEqual(self.bot.db.get_post(second)["status"], "discarded")
        self.assertEqual(self.bot.db.get_post(second)["last_error"], "duplicate story")

    def test_recent_sent_rewrites_are_passed_to_rewriter(self) -> None:
        now = utcnow()
        self.add("a", 1, iso(now - timedelta(seconds=30)), iso(now - timedelta(seconds=5)))
        self.add("b", 2, iso(now - timedelta(seconds=20)), iso(now - timedelta(seconds=5)))

        self.bot.process_due_posts()

        self.assertEqual(self.bot.rewriter.recent_calls[0], [])
        self.assertEqual(
            self.bot.rewriter.recent_calls[1], ["محتوى معاد صياغته: خبر 1"]
        )

    def test_channel_history_is_used_as_recent_context(self) -> None:
        now = utcnow()
        self.add("a", 1, iso(now - timedelta(seconds=30)), iso(now - timedelta(seconds=5)))
        self.bot._channel_recent_texts = lambda: ["منشور سابق ظاهر على القناة"]

        self.bot.process_due_posts()

        self.assertEqual(
            self.bot.rewriter.recent_calls[0],
            ["منشور سابق ظاهر على القناة"],
        )

    def test_stale_post_text_is_cleaned_before_rewrite(self) -> None:
        now = utcnow()
        post_id = self.bot.db.insert_post(
            channel="shehabtelegram2",
            message_id=9,
            event_time=iso(now - timedelta(seconds=30)),
            text="🔴 عاجل | مراسل شهاب: إطلاق نار جنوبي خان يونس https://x.co/1",
            media=[],
            url="",
            normalized="",
            publish_after=iso(now - timedelta(seconds=5)),
        )
        assert post_id is not None

        self.bot.process_due_posts()

        self.assertEqual(
            self.bot.rewriter.calls,
            ["عاجل إطلاق نار جنوبي خان يونس"],
        )
        self.assertNotIn("مراسل شهاب", self.bot.db.get_post(post_id)["text"])


if __name__ == "__main__":
    unittest.main()
