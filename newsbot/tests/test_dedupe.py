from __future__ import annotations

import unittest

from app.dedupe import (
    choose_best,
    extract_numbers,
    is_better,
    normalize_for_match,
    numbers_compatible,
    similarity,
)


class DedupeTests(unittest.TestCase):
    def test_exact_duplicate(self) -> None:
        text = "مصدر لشبكة قدس: الاحتلال يعتقل مسافرين اثنين خلال عودتهما إلى القطاع"
        self.assertEqual(similarity(text, text), 1.0)

    def test_near_duplicate(self) -> None:
        a = "استشهاد الحكيم همام ناهض عيد متأثراً بإصابته جراء استهداف مباشر قبل عدة أسابيع"
        b = "استشهاد الحكيم: همام ناهض عيد، بقصف قبل عدة أسابيع وسط قطاع غزة"
        self.assertGreater(similarity(a, b), 0.34)

    def test_different_numbers_are_not_duplicates(self) -> None:
        a = "ارتفاع حصيلة الشهداء إلى 3 في القطاع"
        b = "ارتفاع حصيلة الشهداء إلى 5 في القطاع"
        self.assertFalse(numbers_compatible(a, b))
        self.assertEqual(similarity(a, b), 0.0)

    def test_arabic_digits(self) -> None:
        self.assertIn("15", extract_numbers("الموعد ١٥ كانون الأول"))

    def test_normalize(self) -> None:
        self.assertEqual(normalize_for_match("إسرائيل ١٥"), "اسرائيل 15")

    def test_choose_best_prefers_longer_then_earlier(self) -> None:
        short = {
            "id": 1,
            "text": "خبر قصير",
            "media_json": "[]",
            "event_time": "2026-12-14T12:00:00+00:00",
            "priority": 0,
        }
        long = {
            "id": 2,
            "text": "خبر أطول فيه تفاصيل أكثر عن الحدث",
            "media_json": "[]",
            "event_time": "2026-12-14T12:00:05+00:00",
            "priority": 0,
        }
        self.assertTrue(is_better(long, short))
        self.assertEqual(choose_best([short, long])["id"], 2)

    def test_priority_wins(self) -> None:
        low = {
            "id": 1,
            "text": "خبر طويل فيه تفاصيل كثيرة جدًا عن الحدث",
            "media_json": "[]",
            "event_time": "2026-12-14T12:00:00+00:00",
            "priority": 0,
        }
        high = {
            "id": 2,
            "text": "خبر قصير",
            "media_json": "[]",
            "event_time": "2026-12-14T12:00:00+00:00",
            "priority": 10,
        }
        self.assertTrue(is_better(high, low))


if __name__ == "__main__":
    unittest.main()
