from __future__ import annotations

import unittest

from app.parser import parse_page


HTML = """
<div class="tgme_widget_message" data-post="sample/123">
  <div class="tgme_widget_message_bubble">
    <a class="tgme_widget_message_photo_wrap" style="background-image:url('https://cdn.example/photo.jpg')" href="https://t.me/sample/123"></a>
    <div class="tgme_widget_message_text" dir="auto">
      خبر <b>عاجل</b> مع <a href="https://example.com/story">رابط</a>
    </div>
    <time datetime="2026-12-14T12:30:00+00:00"></time>
  </div>
</div>
<div class="tgme_widget_message" data-post="sample/124">
  <div class="tgme_widget_message_bubble">
    <a class="tgme_widget_message_video_player" href="https://t.me/sample/124">
      <video src="https://cdn.example/video.mp4"></video>
    </a>
    <div class="tgme_widget_message_text">فيديو</div>
    <time datetime="2026-12-14T12:31:00+00:00"></time>
  </div>
</div>
"""


class ParserTests(unittest.TestCase):
    def test_parse_photo_text_link(self) -> None:
        posts = parse_page(HTML, "sample")
        self.assertEqual(len(posts), 2)
        photo_post = posts[0]
        self.assertEqual(photo_post.message_id, 123)
        self.assertIn("https://cdn.example/photo.jpg", photo_post.media[0]["url"])
        self.assertIn("خبر", photo_post.text)
        self.assertIn("https://example.com/story", photo_post.text)
        self.assertEqual(photo_post.event_time, "2026-12-14T12:30:00+00:00")

    def test_parse_video(self) -> None:
        posts = parse_page(HTML, "sample")
        video_post = posts[1]
        self.assertEqual(video_post.media[0]["type"], "video")
        self.assertEqual(video_post.media[0]["url"], "https://cdn.example/video.mp4")


if __name__ == "__main__":
    unittest.main()
