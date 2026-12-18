from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from app.ads import detect_ad, is_advertisement
from app.config import Config
from app.parser import ParsedPost
from app.worker import NewsBot

SALON_AD = (
    "اعلان ممول 🌸 ✨ صالون الأناقة – جمالك عنواننا ✨ 🌸 لأنكِ تستحقين الدلال "
    "والجمال، يقدم لكِ صالون الأناقة أجمل خدمات العناية بالشعر والبشرة بأسعار "
    "منافسة جداً 💗 أسعار خدماتنا: - سشوار شعر طويل أو قصير: 30 شيكل. "
    "📞 للحجز والاستفسار: 0599224749 💬 واتساب: 00972599224749"
)
HASHTAG_AD = (
    '#اعلان_ممول كفي شوب "كوستا" يفتح أبوابه للزبائن الكرام. '
    "العنوان: النصيرات - مفترق الزهور. للحجز والتواصل: 0598331108"
)
UNPAID_AD = (
    "إعلان غير مدفوع 🖨️ ✨ خدماتنا بين إيديكم في مكتبة ومطبعة حروف! "
    "📍 البريج – دوار السكران 📱 00970567227819 🌷 أهلاً وسهلاً بالجميع"
)
SHOP_PROMO = (
    "كافي شوب زمان (الصفطاوي) قهوة.. مذاق خاص وجو رياضي مميز نستقبل الزبائن. "
    "📍 النصيرات – شارع صلاح الدين بالقرب من معرض الحويجي "
    "📞 للتواصل والاستفسار: 0599063460"
)
RENTAL_AD = (
    "متوفر شقه صغيره وحلوه باطون تحت مظله للايجار المطلوب عيله صغيره "
    "النصيرات شرق ملعب الشقاقي بجوار مخبز الحاج. للتواصل / 0592010050"
)
FOOD_AD = (
    "💥 💥 متوفر غدا الجمعة 💥 💥 🍲 مفتول جاهز بالبصل والتوابل الصح 👌 "
    "✨ *مذاق أصيل.. وجودة مميزة* ✨ 💰 السعر: الكيلو 20 شيكل "
    "📆 موعد التسليم: غدا بعد الصلاة للتواصل: 0590000000"
)

NEWS_WITH_ANNOUNCEMENT = (
    "أيزنكوت يؤجل إعلان تشكيل الحكومة ينتظر موافقة حزب يهودت هتوراه لإعلانها."
)
LOST_FOUND = (
    "📢 إعلان فقدان وقعت مني سوارة ذهب 🕓 الوقت: بين صلاة المغرب والعشاء "
    "📍 المسار: من عند مسجد حماد الحسنات حتى شارع كوفي شوب العاصمة "
    "📞 على من يجدها التواصل على الرقم: 0595328923 جزاكم الله خيرًا 🌸"
)
MISSING_PERSON = (
    "اعلان عن مفقود فقدان المواطن : غسان جمال ياسين نازح بالنصيرات "
    "علي من يجده التواصل جوال : 0597594209"
)
OFFICIAL_NOTICE = (
    "⚫ إعلان هام للمواطنين الراغبين في العودة إلى قطاع غزة تُعلن الجهات "
    "المختصة عن إمكانية تقديم طلبات استعجال العودة، عبر رقم الواتساب الرسمي "
    "لسفارة دولة فلسطين في القاهرة. رقم الواتساب: +201223301974"
)
CHARITY_APPEAL = (
    "🚨 نداء لأهل الخير والكرم والجود داخل وخارج غزة قيمة السهم 100 شيكل، (30$) "
    "ممكن تكون سبب بفرج كبير لعيلة محتاجة.. ساهم ولو بسهم واحد."
)
EXCHANGE_NEWS = "سعر صرف الدولار مقابل الشيكل اليوم الخميس: 3.21 شيكل."


class AdDetectionTests(unittest.TestCase):
    def test_sponsored_salon_ad_is_detected(self) -> None:
        self.assertTrue(is_advertisement(SALON_AD))

    def test_hashtag_sponsored_ad_is_detected(self) -> None:
        self.assertEqual(detect_ad(HASHTAG_AD), "marker: إعلان ممول")

    def test_unpaid_ad_is_detected(self) -> None:
        self.assertTrue(is_advertisement(UNPAID_AD))

    def test_shop_promo_without_label_is_detected(self) -> None:
        self.assertTrue(is_advertisement(SHOP_PROMO))

    def test_rental_ad_is_detected(self) -> None:
        self.assertTrue(is_advertisement(RENTAL_AD))

    def test_food_sale_ad_is_detected(self) -> None:
        self.assertTrue(is_advertisement(FOOD_AD))

    def test_news_mentioning_announcement_is_kept(self) -> None:
        self.assertIsNone(detect_ad(NEWS_WITH_ANNOUNCEMENT))

    def test_lost_and_found_is_kept(self) -> None:
        self.assertIsNone(detect_ad(LOST_FOUND))

    def test_missing_person_notice_is_kept(self) -> None:
        self.assertIsNone(detect_ad(MISSING_PERSON))

    def test_official_public_notice_is_kept(self) -> None:
        self.assertIsNone(detect_ad(OFFICIAL_NOTICE))

    def test_charity_appeal_is_kept(self) -> None:
        self.assertIsNone(detect_ad(CHARITY_APPEAL))

    def test_price_news_is_kept(self) -> None:
        self.assertIsNone(detect_ad(EXCHANGE_NEWS))


class AdSkipTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        cfg = Config(
            bot_token="test",
            target_channel="@test",
            seed_channels=["alpha"],
            rewrite_provider="none",
            db_path=Path(self.tmp.name) / "bot.db",
            log_path=Path(self.tmp.name) / "bot.log",
        )
        self.bot = NewsBot(cfg)
        self.bot.db.initialize()
        self.bot.db.seed_channels(cfg.seed_channels)
        self.channel = self.bot.db.get_channel("alpha")

    def tearDown(self) -> None:
        self.bot._main_db.close()
        self.tmp.cleanup()

    def make_post(self, message_id: int, text: str) -> ParsedPost:
        return ParsedPost(
            channel="alpha",
            message_id=message_id,
            event_time="2026-12-18T10:00:00+00:00",
            text=text,
            media=[],
            url=f"https://t.me/alpha/{message_id}",
        )

    def test_ad_is_not_stored(self) -> None:
        self.bot.store_post(self.make_post(1, SALON_AD), self.channel)
        self.assertIsNone(self.bot.db.get_latest_post())
        self.assertEqual(self.bot.db.counts().get("pending", 0), 0)

    def test_normal_news_is_stored(self) -> None:
        text = "🔴 عاجل | استشهاد الشاب حمودة طافش برصاص الاحتلال شرق خان يونس."
        self.bot.store_post(self.make_post(2, text), self.channel)
        latest = self.bot.db.get_latest_post()
        self.assertIsNotNone(latest)
        self.assertEqual(latest["message_id"], 2)

    def test_queued_ad_is_discarded_at_publish_time(self) -> None:
        post_id = self.bot.db.insert_post(
            channel="alpha",
            message_id=3,
            event_time="2026-12-18T10:00:00+00:00",
            text=SALON_AD,
            media=[],
            url="https://t.me/alpha/3",
            normalized="",
            publish_after="2020-01-01T00:00:00+00:00",
        )
        with patch.object(self.bot.publisher, "publish") as publish:
            self.bot.process_due_posts()
        publish.assert_not_called()
        stored = self.bot.db.get_post(post_id)
        self.assertEqual(stored["status"], "discarded")
        self.assertEqual(stored["last_error"], "advertisement")


if __name__ == "__main__":
    unittest.main()
