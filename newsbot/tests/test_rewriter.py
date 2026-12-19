from __future__ import annotations

import unittest
from unittest.mock import patch

from app.config import Config
from app.rewriter import (
    Rewriter,
    RewriteResult,
    _user_prompt,
    SYSTEM_PROMPT,
)


class FakeResponse:
    def __init__(self, status_code: int, payload: dict | None = None, text: str = ""):
        self.status_code = status_code
        self._payload = payload or {}
        self.text = text or ""

    def json(self):
        return self._payload


def gemini_ok(text: str) -> FakeResponse:
    return FakeResponse(
        200,
        {
            "candidates": [
                {"content": {"parts": [{"text": text}]}}
            ]
        },
    )


class RewriterTests(unittest.TestCase):
    def make(self, **overrides) -> Rewriter:
        params = dict(
            bot_token="test",
            target_channel="@test",
            seed_channels=["ShehabTelegram2"],
            gemini_api_key="key",
            gemini_model="model-a",
            gemini_models=["model-a", "model-b"],
            rewrite_provider="auto",
            groq_api_key="",
        )
        params.update(overrides)
        return Rewriter(Config(**params))

    def test_providers_exclude_pollinations_when_gemini_key_exists(self) -> None:
        rewriter = self.make()
        self.assertEqual(rewriter.providers, ["gemini"])

    def test_validate_accepts_house_style_with_same_numbers(self) -> None:
        original = "وزارة الصحة بغزة: 6 شهداء و12 مصابًا خلال 48 ساعة، لترتفع الحصيلة إلى 1,794 شهيدًا."
        rewritten = (
            "الصحة تعلن حصيلة جديدة للضحايا في غزة\n\n"
            "أعلنت وزارة الصحة في قطاع غزة تسجيل 6 شهداء و12 مصابًا خلال 48 ساعة، "
            "لترتفع بذلك الحصيلة إلى 1794 شهيدًا."
        )
        ok, reason = Rewriter._validate(original, rewritten)
        self.assertTrue(ok, reason)

    def test_validate_rejects_changed_or_missing_numbers(self) -> None:
        original = "وزارة الصحة بغزة: 6 شهداء و12 مصابًا خلال 48 ساعة."
        rewritten = "أعلنت وزارة الصحة في غزة عن سقوط 7 شهداء و12 مصابًا خلال ساعات."
        ok, reason = Rewriter._validate(original, rewritten)
        self.assertFalse(ok)
        self.assertIn("numbers", reason)

    def test_validate_rejects_source_branding(self) -> None:
        original = "إطلاق نار مكثف جنوبي مدينة خان يونس"
        rewritten = "إطلاق نار مكثف جنوبي مدينة خان يونس، وفق متابعة شهاب"
        ok, reason = Rewriter._validate(original, rewritten)
        self.assertFalse(ok)
        self.assertIn("branding", reason)

    def test_validate_rejects_copy_paste(self) -> None:
        original = "إطلاق نار مكثف من دبابات الاحتلال جنوبي مدينة خان يونس"
        ok, reason = Rewriter._validate(original, original)
        self.assertFalse(ok)
        self.assertTrue(ok is False)

    def test_validate_rejects_too_short(self) -> None:
        original = "أكد مسؤولون في ست منظمات إغاثية استمرار القيود على دخول المساعدات إلى غزة"
        rewritten = "القيود مستمرة"
        ok, _ = Rewriter._validate(original, rewritten)
        self.assertFalse(ok)

    def test_clean_output_strips_markdown_and_preface(self) -> None:
        raw = "**النص النهائي:**\n\nعنوان الخبر\n\nمتن الخبر"
        cleaned = Rewriter._clean_output(raw)
        self.assertEqual(cleaned, "عنوان الخبر\n\nمتن الخبر")

    def test_skip_reply_is_reported_as_duplicate(self) -> None:
        rewriter = self.make()
        with patch("app.rewriter.requests.post", return_value=gemini_ok("SKIP")):
            result = rewriter.rewrite(
                "وزارة الصحة بغزة: 6 شهداء و12 مصابًا خلال 48 ساعة",
                recent=["الصحة تعلن: 6 شهداء و12 مصابًا في غزة"],
            )
        self.assertEqual(result.status, "duplicate")
        self.assertEqual(result.text, "")

    def test_rotates_to_next_model_on_429(self) -> None:
        rewriter = self.make()
        original = "وزارة الصحة بغزة: 6 شهداء و12 مصابًا خلال 48 ساعة."
        rewritten = (
            "الصحة تعلن حصيلة جديدة\n\n"
            "أعلنت وزارة الصحة في غزة تسجيل 6 شهداء و12 مصابًا خلال 48 ساعة."
        )
        calls: list[str] = []

        def fake_post(url, **kwargs):
            calls.append(url)
            if "/model-a:" in url:
                return FakeResponse(429, text="quota exceeded")
            return gemini_ok(rewritten)

        with patch("app.rewriter.requests.post", side_effect=fake_post):
            result = rewriter.rewrite(original)

        self.assertEqual(result.status, "ok", result.error)
        self.assertEqual(result.text, rewritten)
        self.assertEqual(len(calls), 2)
        self.assertIn("model-b", calls[1])
        # model-a is cooling down now; next call must go straight to model-b.
        calls.clear()
        with patch("app.rewriter.requests.post", side_effect=fake_post):
            rewriter.rewrite(original)
        self.assertEqual(len(calls), 1)
        self.assertIn("model-b", calls[0])

    def test_all_models_rate_limited_defers_instead_of_copy_paste(self) -> None:
        rewriter = self.make(gemini_models=["model-a"])
        limited = FakeResponse(429, text="quota exceeded")
        with patch("app.rewriter.requests.post", return_value=limited):
            first = rewriter.rewrite("خبر عاجل: إطلاق نار جنوبي خان يونس", allow_defer=True)
        self.assertEqual(first.status, "deferred")
        self.assertGreater(first.retry_after, 0)
        # Next call skips the cooling model without even calling the API.
        with patch("app.rewriter.requests.post") as post:
            second = rewriter.rewrite(
                "خبر عاجل: إطلاق نار جنوبي خان يونس", allow_defer=True
            )
        post.assert_not_called()
        self.assertEqual(second.status, "deferred")
        # After all allowed waits, the worker gets cleaned text as a fallback.
        with patch("app.rewriter.requests.post") as post:
            final = rewriter.rewrite(
                "خبر عاجل: إطلاق نار جنوبي خان يونس", allow_defer=False
            )
        post.assert_not_called()
        self.assertEqual(final.status, "fallback_template")
        self.assertEqual(final.text, "خبر عاجل: إطلاق نار جنوبي خان يونس")

    def test_prompt_includes_recent_posts_and_skip_rule(self) -> None:
        prompt = _user_prompt(
            "خبر جديد",
            strict=True,
            recent=["خبر منشور سابق"],
        )
        self.assertIn("خبر جديد", prompt)
        self.assertIn("خبر منشور سابق", prompt)
        self.assertIn("SKIP", prompt)
        self.assertIn("مهم جدًا", prompt)

    def test_system_prompt_requests_house_style(self) -> None:
        self.assertIn("خانيونس الإخبارية", SYSTEM_PROMPT)
        self.assertIn("عنوان", SYSTEM_PROMPT)
        self.assertIn("لا تضف", SYSTEM_PROMPT)

    def test_rewrite_strips_branding_before_sending_to_model(self) -> None:
        rewriter = self.make()
        original = "عاجل | مراسل شهاب: إطلاق نار جنوبي خان يونس"
        expected = (
            "إطلاق نار جنوبي خان يونس\n\n"
            "أفادت الأنباء بإطلاق نار جنوبي مدينة خان يونس."
        )
        captured: list[str] = []

        def fake_post(url, **kwargs):
            captured.append(kwargs["json"]["contents"][0]["parts"][0]["text"])
            return gemini_ok(expected)

        with patch("app.rewriter.requests.post", side_effect=fake_post):
            result = rewriter.rewrite(original)
        self.assertEqual(result.status, "ok", result.error)
        news_part = captured[0].split("الخبر المطلوب صياغته:")[-1]
        self.assertNotIn("مراسل شهاب", news_part)
        self.assertNotIn("شهاب", result.text)

    def test_fallback_template_cleans_clutter(self) -> None:
        rewriter = self.make(gemini_api_key="", rewrite_provider="none")
        result = rewriter.rewrite(
            "📌 #صور | إطلاق نار جنوبي خان يونس https://x.co/1"
        )
        self.assertEqual(result.status, "fallback_template")
        self.assertEqual(result.text, "صور إطلاق نار جنوبي خان يونس")


if __name__ == "__main__":
    unittest.main()
