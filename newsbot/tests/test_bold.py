from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from app.config import Config
from app.publisher import bold_html
from app.publisher import Publisher


class FakeAPI:
    def __init__(self):
        self.calls = []

    def send_message(self, chat_id, text, **kwargs):
        self.calls.append(("message", chat_id, text, kwargs))
        return [{"message_id": 1}]

    def send_photo(self, chat_id, photo, **kwargs):
        self.calls.append(("photo", chat_id, kwargs))
        return {"message_id": 2}

    def send_video(self, chat_id, video, **kwargs):
        self.calls.append(("video", chat_id, kwargs))
        return {"message_id": 3}

    def send_media_group(self, chat_id, media, files=None):
        self.calls.append(("album", chat_id, media))
        return []

    def download(self, url, max_bytes=None):
        return b"img"


class BoldPublisherTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.cfg = Config(
            bot_token="test",
            target_channel="@target",
            dry_run=False,
            db_path=Path(self.tmp.name) / "bot.db",
            log_path=Path(self.tmp.name) / "bot.log",
        )
        self.api = FakeAPI()
        self.pub = Publisher(self.cfg, self.api)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_bold_html_escapes_and_wraps(self) -> None:
        self.assertEqual(bold_html("A & B < C"), "<b>A &amp; B &lt; C</b>")

    def test_text_post_is_bold_html(self) -> None:
        mode = self.pub.publish({"rewrite": "خبر عاجل", "media_json": "[]"})
        self.assertEqual(mode, "text")
        kind, chat, text, kwargs = self.api.calls[0]
        self.assertEqual(kind, "message")
        self.assertEqual(text, "<b>خبر عاجل</b>")
        self.assertEqual(kwargs.get("parse_mode"), "HTML")
        self.assertFalse(kwargs.get("split", True))

    def test_long_text_splits_into_bold_chunks(self) -> None:
        text = ("كلمة " * 1500).strip()
        self.pub.publish({"rewrite": text, "media_json": "[]"})
        self.assertGreater(len(self.api.calls), 1)
        for _, _, chunk, kwargs in self.api.calls:
            self.assertTrue(chunk.startswith("<b>") and chunk.endswith("</b>"))
            self.assertEqual(kwargs.get("parse_mode"), "HTML")

    def test_photo_caption_is_bold(self) -> None:
        post = {
            "rewrite": "خبر مصور",
            "media_json": '[{"type": "photo", "url": "https://x/p.jpg"}]',
        }
        mode = self.pub.publish(post)
        self.assertEqual(mode, "media")
        kind, _, kwargs = self.api.calls[0]
        self.assertEqual(kind, "photo")
        self.assertEqual(kwargs["caption"], "<b>خبر مصور</b>")
        self.assertEqual(kwargs["parse_mode"], "HTML")

    def test_long_photo_post_sends_bold_text_after_media(self) -> None:
        text = "خ " * 700
        post = {
            "rewrite": text,
            "media_json": '[{"type": "photo", "url": "https://x/p.jpg"}]',
        }
        self.pub.publish(post)
        self.assertEqual(self.api.calls[0][0], "photo")
        self.assertIsNone(self.api.calls[0][2]["caption"])
        self.assertEqual(self.api.calls[1][0], "message")
        self.assertTrue(self.api.calls[1][2].startswith("<b>"))

    def test_album_first_caption_is_bold(self) -> None:
        post = {
            "rewrite": "ألبوم خبر",
            "media_json": (
                '[{"type": "photo", "url": "https://x/1.jpg"},'
                ' {"type": "photo", "url": "https://x/2.jpg"}]'
            ),
        }
        self.pub.publish(post)
        kind, _, media = self.api.calls[0]
        self.assertEqual(kind, "album")
        self.assertEqual(media[0]["caption"], "<b>ألبوم خبر</b>")
        self.assertEqual(media[0]["parse_mode"], "HTML")

    def test_post_prefix_added_once_to_text_and_caption(self) -> None:
        self.cfg.post_prefix = "📰 | "
        self.pub.publish({"rewrite": "عنوان الخبر\n\nمتن الخبر", "media_json": "[]"})
        self.assertEqual(self.api.calls[0][2], "<b>📰 | عنوان الخبر\n\nمتن الخبر</b>")
        self.api.calls.clear()
        self.pub.publish(
            {"rewrite": "📰 | عنوان مسبوق", "media_json": "[]"}
        )
        self.assertEqual(self.api.calls[0][2], "<b>📰 | عنوان مسبوق</b>")
        self.api.calls.clear()
        post = {
            "rewrite": "خبر مصور",
            "media_json": '[{"type": "photo", "url": "https://x/p.jpg"}]',
        }
        self.pub.publish(post)
        self.assertEqual(self.api.calls[0][2]["caption"], "<b>📰 | خبر مصور</b>")


if __name__ == "__main__":
    unittest.main()
