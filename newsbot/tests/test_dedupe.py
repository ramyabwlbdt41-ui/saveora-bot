from __future__ import annotations

import tempfile
import unittest
from datetime import timedelta
from pathlib import Path

from app.config import Config
from app.db import iso, utcnow
from app.dedupe import (
    choose_best,
    extract_numbers,
    is_better,
    normalize_for_match,
    numbers_compatible,
    similarity,
)
from app.parser import ParsedPost
from app.worker import NewsBot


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

    def test_comma_and_plain_numbers_are_compatible(self) -> None:
        a = "لترتفع حصيلة الشهداء إلى 1,794 شهيدًا"
        b = "لترتفع حصيلة الشهداء إلى 1794 شهيدًا"
        self.assertTrue(numbers_compatible(a, b))
        self.assertGreater(similarity(a, b), 0.8)

    def test_same_toll_different_wording_is_similar(self) -> None:
        a = (
            "عاجل | وزارة الصحة في غزة: 6 شهداء، بينهم اثنان ارتقيا متأثرَين "
            "بجراحهما، و12 مصابًا وصلوا المستشفيات خلال 48 ساعة، لترتفع حصيلة "
            "الشهداء منذ وقف إطلاق النار إلى 1794 شهيدًا."
        )
        b = (
            "وزارة الصحة بغزة: 6 شهداء و12 مصابًا خلال 48 ساعة، لترتفع حصيلة "
            "العدوان إلى 74,933 شهيدًا و176,638 مصابًا."
        )
        self.assertGreaterEqual(similarity(a, b), 0.28)

    def test_different_stories_are_not_similar(self) -> None:
        a = "الاحتلال يغلق بوابة محطة عرابة على شارع جنين نابلس"
        b = "طائرة استطلاع من نوع هيرمز 450 تحلق في أجواء شمال شرق مخيم جباليا"
        self.assertLess(similarity(a, b), 0.28)

    def test_same_template_different_place_is_not_duplicate(self) -> None:
        a = "اطلاق نار مكثف من قبل آليات الإحتلال المتوغلة شرق قرية المصدر"
        b = "متابعة إطلاق نار متقطع من قبل آليات الاحتلال شرق حي الزيتون جنوب شرق مدينة غزة"
        self.assertEqual(similarity(a, b), 0.0)
        c = "تجدد إطلاق النار بشكل مكثف شرق منطقة بطن السمين جنوبي خان يونس تجاه خيام النازحين ومنازل المواطنين."
        self.assertEqual(similarity(c, b), 0.0)

    def test_same_event_cross_channel_paraphrase_stays_similar(self) -> None:
        a = "عاجل | طيران الاحتلال يشن غارتين على جنوب غرب مدينة دير البلح، وسط قطاع غزة."
        b = "غارتان من طيران الاحتلال المسير جنوب غربي مدينة دير البلح وسط قطاع غزة."
        self.assertGreaterEqual(similarity(a, b), 0.34)

    def test_opposite_directions_are_not_duplicates(self) -> None:
        a = "انفجارين شمال خان يونس"
        b = "انفجارين جنوب خان يونس"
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


class StoreDedupeTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.cfg = Config(
            bot_token="test",
            target_channel="@test",
            seed_channels=["mohnadQ", "nusaairat1", "QudsN"],
            rewrite_provider="none",
            db_path=Path(self.tmp.name) / "bot.db",
            log_path=Path(self.tmp.name) / "bot.log",
            dedup_threshold=0.34,
        )
        self.bot = NewsBot(self.cfg)
        self.bot.db.initialize()

    def tearDown(self) -> None:
        self.bot._main_db.close()
        self.tmp.cleanup()

    def store(self, channel: str, message_id: int, text: str) -> dict:
        post = ParsedPost(
            channel=channel,
            message_id=message_id,
            event_time=iso(utcnow() - timedelta(seconds=15)),
            text=text,
            media=[],
            url=f"https://t.me/{channel}/{message_id}",
        )
        self.bot.store_post(post, {"username": channel})
        latest = self.bot.db.get_latest_post()
        assert latest is not None
        return latest

    def test_same_template_different_place_stays_pending(self) -> None:
        first = self.store(
            "mohnadQ",
            1,
            "اطلاق نار مكثف من قبل آليات الإحتلال المتوغلة شرق قرية المصدر",
        )
        second = self.store(
            "nusaairat1",
            2,
            "تجدد إطلاق النار بشكل مكثف شرق منطقة بطن السمين جنوبي خان يونس تجاه خيام النازحين ومنازل المواطنين.",
        )
        third = self.store(
            "nusaairat1",
            3,
            "اطلاق نار كثيف من قبل آليات الإحتلال شرق قرية المصدر",
        )
        shelling = self.store(
            "QudsN",
            4,
            "عاجل | طيران الاحتلال يشن غارتين على جنوب غرب مدينة دير البلح، وسط قطاع غزة.",
        )
        self.assertEqual(first["status"], "pending")
        self.assertEqual(second["status"], "pending")
        self.assertEqual(third["status"], "duplicate")
        self.assertEqual(third["duplicate_of"], first["id"])
        self.assertEqual(shelling["status"], "pending")

    def test_duplicate_rows_do_not_chain_to_stale_leaders(self) -> None:
        now = utcnow()
        old_id = self.bot.db.insert_post(
            channel="QudsN",
            message_id=10,
            event_time=iso(now - timedelta(hours=20)),
            text="خبر قديم عن الاعتقالات في الضفة الغربية",
            media=[],
            url="",
            normalized="",
            publish_after=iso(now - timedelta(hours=20)),
        )
        recent_id = self.bot.db.insert_post(
            channel="nusaairat1",
            message_id=11,
            event_time=iso(now - timedelta(minutes=5)),
            text="قصف مدفعي على بلدة خزاعة شرق خان يونس",
            media=[],
            url="",
            normalized="",
            publish_after=iso(now - timedelta(minutes=4)),
        )
        assert old_id is not None and recent_id is not None
        self.bot.db.set_duplicate(recent_id, old_id)

        fresh = self.store(
            "mohnadQ",
            12,
            "قصف مدفعي على بلدة خزاعة شرق خان يونس",
        )
        self.assertEqual(fresh["status"], "pending")
        self.assertIsNone(fresh["duplicate_of"])


if __name__ == "__main__":
    unittest.main()
