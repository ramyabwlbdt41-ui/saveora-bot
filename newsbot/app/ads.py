"""Detect advertisements / sponsored posts so they are never published.

Only clear ads are skipped:
- posts with an explicit sponsorship marker (e.g. "إعلان ممول", "#اعلان_ممول",
  "إعلان غير ممول", "sponsored") are always skipped;
- posts that bundle a sales call-to-action (contact/order + phone/prices or
  address + shop words) are skipped even without the word "إعلان".

Normal news that merely contains words like "إعلان" (e.g. "إعلان تشكيل
الحكومة"), missing-person notices and lost-and-found notices are kept.
"""
from __future__ import annotations

import re

ARABIC_DIACRITICS = re.compile(r"[\u0610-\u061A\u064B-\u065F\u0670\u06D6-\u06ED]")
ALEF = "[اأإآ]"

# Explicit sponsorship labels -> always an ad.
AD_MARKERS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(rf"{ALEF}علان[\s_]*ممول"), "إعلان ممول"),
    (re.compile(rf"{ALEF}علان[\s_]*مدفوع"), "إعلان مدفوع"),
    (re.compile(rf"{ALEF}علان[\s_]*غير[\s_]*ممول"), "إعلان غير ممول"),
    (re.compile(rf"{ALEF}علان[\s_]*غير[\s_]*مدفوع"), "إعلان غير مدفوع"),
    (re.compile(rf"{ALEF}علان[\s_]*تجاري"), "إعلان تجاري"),
    (re.compile(rf"{ALEF}علان[\s_]*خدماتي"), "إعلان خدماتي"),
    (re.compile(rf"{ALEF}علان[\s_]*دعائي"), "إعلان دعائي"),
    (re.compile(r"\bsponsored\b"), "sponsored"),
    (re.compile(r"\badvertisement\b"), "advertisement"),
    (re.compile(r"\bpaid\s+partnership\b"), "paid partnership"),
    (re.compile(r"\bpromo\s*code\b"), "promo code"),
    (re.compile(r"#ad\b"), "#ad"),
    (re.compile(r"(?:كود|كوبون)[\s_]*خصم"), "كود خصم"),
)

AD_PREFIX_RE = re.compile(rf"^[\s\W_]{{0,12}}{ALEF}علان(?=\s|:|،|,|-|–|—|\.|!|$)")

# Lost-and-found and missing-person notices are community service, not ads.
LOST_FOUND_RE = re.compile(
    r"(?:فقدان|مفقود|مفقودة|مفقودين|عثر|ضائع|ضائعة|تائه|التائه|سوارة|محفظة|بطاقة\s+بنك)"
)

PHONE_RE = re.compile(r"(?<!\d)(?:\d[\s\-]?){9,15}(?!\d)")

PRICE_RE = re.compile(
    r"(?:شيكل|شيقل|شواكل|₪|\$|دولار|دينار|سعر|أسعار|اسعار|خصم|تخفيض|%)"
)
CONTACT_RE = re.compile(
    r"(?:للحجز|للاستفسار|للاستعلام|للطلب|للشراء|للتواصل|واتساب|whatsapp|"
    r"اتصل|راسلنا|تواصل\s+معنا|احجز|اطلب)"
)
ADDRESS_RE = re.compile(
    r"(?:📍|العنوان|عنواننا|الموقع|شارع|مقابل|بجانب|خلف\s+|دوار|مفترق|فرعنا)"
)
COMMERCE_RE = re.compile(
    r"(?:صالون|مطعم|كافي|كفي|كوفي|كافيه|قهوة\s+مختصة|شوب|محل|متجر|سوبرماركت|"
    r"بقالة|مكتبة|مطبعة|معرض|مركز\s+تجميل|حلاق|مخبز|حلويات|ملابس|أزياء|ازياء|"
    r"عطور|جوالات|كمبيوتر|صيانة|توصيل|خدماتنا|منتجاتنا|نقدم\s+لكم|عرض\s+خاص|"
    r"افتتاح|تخفيضات|أسعارنا|اسعارنا|زبائن|الزبائن|مذاق|أجواء|اجواء)"
)
PROMO_RE = re.compile(
    r"(?:تعال\s+|تعالوا|جرّب|جرب\s|زورونا|أهلاً\s+وسهلاً|اهلا\s+وسهلا|جديدنا|"
    r"لدينا|اطلب\s+الآن|الكمية\s+محدودة|لفترة\s+محدودة|عرضنا|بأسعار|"
    r"للبيع|للإيجار|للاجار|سارٍ|ساري\s+المفعول)"
)


def _normalize(text: str) -> str:
    text = ARABIC_DIACRITICS.sub("", text or "")
    text = text.replace("\u0640", "")
    text = re.sub(r"\s+", " ", text)
    return text.strip().lower()


def detect_ad(text: str) -> str | None:
    """Return a short reason when *text* is an advertisement, else ``None``."""
    normalized = _normalize(text)
    if not normalized:
        return None

    for pattern, label in AD_MARKERS:
        if pattern.search(normalized):
            return f"marker: {label}"

    if LOST_FOUND_RE.search(normalized):
        return None

    groups = {
        "price": bool(PRICE_RE.search(normalized)),
        "contact": bool(CONTACT_RE.search(normalized)),
        "address": bool(ADDRESS_RE.search(normalized)),
        "commerce": bool(COMMERCE_RE.search(normalized)),
        "promo": bool(PROMO_RE.search(normalized)),
        "phone": bool(PHONE_RE.search(normalized)),
    }
    score = sum(
        1
        for key in ("price", "contact", "address", "commerce", "promo")
        if groups[key]
    )

    if AD_PREFIX_RE.search(normalized) and score >= 2:
        return "ad-prefix"

    if groups["contact"] and groups["phone"] and (
        groups["price"] or groups["promo"] or groups["commerce"]
    ):
        return "contact-offer"

    if groups["price"] and groups["contact"] and (
        groups["address"] or groups["commerce"]
    ):
        return "commercial-offer"

    if groups["contact"] and score >= 3:
        return "commercial-promotion"

    if groups["commerce"] and groups["address"] and groups["promo"]:
        return "shop-promotion"

    if groups["price"] and groups["commerce"] and groups["promo"]:
        return "shop-offer"

    return None


def is_advertisement(text: str) -> bool:
    return detect_ad(text) is not None
