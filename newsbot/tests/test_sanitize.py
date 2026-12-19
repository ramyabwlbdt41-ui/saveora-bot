from __future__ import annotations

import unittest

from app.sanitize import (
    strip_all_channel_phrases,
    strip_channel_phrases,
    strip_news_clutter,
    strip_source_signature,
)


class SanitizeTests(unittest.TestCase):
    def test_removes_link_signature_line(self) -> None:
        text = "خبر مهم عن الحدث\n\nتابعونا على https://t.me/asmailpress"
        cleaned = strip_source_signature(text, ["asmailpress"])
        self.assertIn("خبر مهم عن الحدث", cleaned)
        self.assertNotIn("t.me", cleaned)
        self.assertNotIn("تابعونا", cleaned)

    def test_removes_bare_handle_line(self) -> None:
        text = "ارتفاع الحصيلة إلى 5\n@mohnadQ"
        cleaned = strip_source_signature(text, ["mohnadQ"])
        self.assertEqual(cleaned, "ارتفاع الحصيلة إلى 5")

    def test_keeps_news_with_inline_external_link(self) -> None:
        text = "تفاصيل الخبر على https://example.com/story"
        cleaned = strip_source_signature(text, ["asmailpress"])
        self.assertIn("https://example.com/story", cleaned)

    def test_strips_unknown_tme_link_but_keeps_sentence(self) -> None:
        text = "شاهد الفيديو عبر https://t.me/somechannel/123 لمتابعة التفاصيل"
        cleaned = strip_source_signature(text, ["asmailpress"])
        self.assertNotIn("t.me", cleaned)
        self.assertIn("شاهد الفيديو", cleaned)
        self.assertIn("لمتابعة التفاصيل", cleaned)

    def test_keeps_plain_news(self) -> None:
        text = "استشهاد الحكيم همام ناهض عيد متأثرا بإصابته قبل عدة أسابيع"
        self.assertEqual(strip_source_signature(text, ["asmailpress"]), text)

    def test_removes_shehab_correspondent_phrase(self) -> None:
        text = "🔴 عاجل | مراسل شهاب: استشهاد الشاب حمودة طافش"
        cleaned = strip_channel_phrases(text, "ShehabTelegram2")
        self.assertEqual(cleaned, "🔴 عاجل | استشهاد الشاب حمودة طافش")
        self.assertNotIn("مراسل شهاب", cleaned)

    def test_removes_shehab_branding_from_any_channel(self) -> None:
        for phrase in ("متابعة شهاب | ", "خاص شهاب | ", "مراسل شهاب: ", "أبو حبل لـ شهاب: "):
            text = phrase + "خبر مهم"
            cleaned = strip_all_channel_phrases(text)
            self.assertNotIn("شهاب", cleaned)

    def test_removes_m7war_branding(self) -> None:
        text = "🔹 ترجمة عبرية || حدشوت بزمان: مروحيات تحلق فوق نابلس"
        cleaned = strip_all_channel_phrases(text)
        self.assertNotIn("ترجمة عبرية", cleaned)
        self.assertNotIn("حدشوت بزمان", cleaned)
        self.assertIn("مروحيات تحلق فوق نابلس", cleaned)

    def test_strip_news_clutter(self) -> None:
        text = "📌 #صور | إطلاق نار جنوبي خان يونس https://shehabnews.net/x"
        cleaned = strip_news_clutter(text)
        self.assertEqual(cleaned, "صور إطلاق نار جنوبي خان يونس")

    def test_strip_news_clutter_keeps_names_numbers(self) -> None:
        text = "وزير الأمن أفيغدور ليبرمان: 6 شهداء و12 مصابًا خلال 48 ساعة."
        cleaned = strip_news_clutter(text)
        self.assertEqual(cleaned, text)


if __name__ == "__main__":
    unittest.main()
