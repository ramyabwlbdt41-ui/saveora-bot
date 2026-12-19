from __future__ import annotations

import json
import re
from datetime import datetime
from difflib import SequenceMatcher
from typing import Any

ARABIC_DIACRITICS = re.compile(r"[\u0610-\u061A\u064B-\u065F\u0670]")
ARABIC_DIGITS = str.maketrans("٠١٢٣٤٥٦٧٨٩", "0123456789")
URL_RE = re.compile(r"https?://\S+", re.IGNORECASE)
HASHTAG_RE = re.compile(r"#[\w\u0600-\u06FF_]+")
NUMBER_RE = re.compile(r"\d+(?:[.,:]\d+)*")

STOPWORDS = {
    "من", "في", "على", "عن", "الى", "إلى", "ان", "أن", "إن", "هذا", "هذه",
    "هو", "هي", "هم", "كان", "كانت", "يكون", "مع", "بعد", "قبل", "قال",
    "وقال", "وأوضح", "وأشار", "وقد", "التي", "الذي", "الذين", "ما", "لا",
    "لم", "لن", "قد", "كل", "بعض", "بين", "حتى", "ثم", "او", "أو", "و",
    "يا", "اي", "أي", "كما", "عند", "عندما", "الان", "الآن", "هنا", "هناك",
}


def normalize_for_match(text: str) -> str:
    text = text or ""
    text = URL_RE.sub(" ", text)
    text = ARABIC_DIACRITICS.sub("", text)
    text = text.replace("\u0640", "")
    text = text.translate(ARABIC_DIGITS)
    text = re.sub(r"[أإآٱ]", "ا", text)
    text = text.replace("ى", "ي").replace("ة", "ه")
    text = re.sub(r"[^\w\u0600-\u06FF]+", " ", text)
    text = re.sub(r"\s+", " ", text)
    return text.strip().lower()


def tokenize(text: str) -> list[str]:
    normalized = normalize_for_match(text)
    return [w for w in normalized.split() if len(w) > 1 and w not in STOPWORDS]


def extract_numbers(text: str) -> set[str]:
    text = (text or "").translate(ARABIC_DIGITS)
    return set(NUMBER_RE.findall(text))


def extract_hashtags(text: str) -> set[str]:
    return {normalize_for_match(tag) for tag in HASHTAG_RE.findall(text or "")}


def extract_links(text: str) -> set[str]:
    links = set()
    for link in URL_RE.findall(text or ""):
        links.add(link.rstrip(").,،؛;!?"))
    return links


def canonical_numbers(text: str) -> set[str]:
    """Numbers in a canonical form: «1,794» and «١٧٩٤» both become «1794»."""
    result: set[str] = set()
    for number in extract_numbers(text):
        cleaned = number.replace(",", "").replace("٬", "").strip()
        if not cleaned:
            continue
        if cleaned.replace(".", "", 1).isdigit():
            if "." in cleaned:
                cleaned = cleaned.rstrip("0").rstrip(".")
            else:
                cleaned = str(int(cleaned)) if cleaned.isdigit() else cleaned
            result.add(cleaned)
        else:
            result.add(cleaned)
    return result


def numbers_compatible(a: str, b: str) -> bool:
    na = canonical_numbers(a)
    nb = canonical_numbers(b)
    if not na or not nb:
        return True
    return not na.isdisjoint(nb)


def _char_ngrams(text: str, size: int = 4) -> set[str]:
    compact = normalize_for_match(text).replace(" ", "")
    if len(compact) < size:
        return {compact} if compact else set()
    return {compact[i : i + size] for i in range(len(compact) - size + 1)}


def similarity(a: str, b: str) -> float:
    if not a or not b:
        return 0.0
    na = normalize_for_match(a)
    nb = normalize_for_match(b)
    if not na or not nb:
        return 0.0
    if na == nb:
        return 1.0
    if not numbers_compatible(a, b):
        return 0.0

    ta = tokenize(a)
    tb = tokenize(b)
    if not ta or not tb:
        return 0.0

    sa, sb = set(ta), set(tb)
    inter = len(sa & sb)
    union = len(sa | sb)
    jaccard = inter / union if union else 0.0

    grams_a = _char_ngrams(a)
    grams_b = _char_ngrams(b)
    gram_union = len(grams_a | grams_b)
    gram_jaccard = len(grams_a & grams_b) / gram_union if gram_union else 0.0

    sequence = SequenceMatcher(None, na, nb).ratio()
    score = 0.45 * jaccard + 0.35 * gram_jaccard + 0.20 * sequence

    # Two stories that share almost all their words are duplicates even when
    # one adds a little detail.
    overlap = inter / min(len(sa), len(sb))
    if overlap >= 0.85 and jaccard >= 0.45:
        score = max(score, 0.72)

    shorter, longer = (na, nb) if len(na) <= len(nb) else (nb, na)
    if len(shorter) / max(1, len(longer)) >= 0.55 and shorter in longer:
        score = max(score, 0.72)

    return min(1.0, score)


def media_count(post: dict[str, Any]) -> int:
    raw = post.get("media")
    if isinstance(raw, list):
        return len(raw)
    raw_json = post.get("media_json")
    if raw_json:
        try:
            parsed = json.loads(raw_json)
            return len(parsed) if isinstance(parsed, list) else 0
        except (TypeError, ValueError):
            return 0
    return 0


def _timestamp(post: dict[str, Any]) -> float:
    raw = post.get("event_time") or ""
    try:
        return datetime.fromisoformat(raw.replace("Z", "+00:00")).timestamp()
    except ValueError:
        return 0.0


def selection_key(post: dict[str, Any]) -> tuple[int, int, float]:
    """Higher is better. Priority, then completeness, then earliest."""
    priority = int(post.get("priority") or 0)
    text_len = min(len(post.get("text") or ""), 3000)
    completeness = text_len + media_count(post) * 250
    return priority, completeness, -_timestamp(post)


def is_better(a: dict[str, Any], b: dict[str, Any]) -> bool:
    return selection_key(a) > selection_key(b)


def choose_best(posts: list[dict[str, Any]]) -> dict[str, Any] | None:
    if not posts:
        return None
    return max(posts, key=selection_key)
