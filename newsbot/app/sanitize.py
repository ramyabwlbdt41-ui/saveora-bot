"""Remove source-channel links, signatures and clutter without touching facts."""
from __future__ import annotations

import re
from typing import Iterable

TG_LINK_RE = re.compile(
    r"https?://(?:www\.)?(?:t\.me|telegram\.me|telegram\.dog)/[^\s<>\"']+",
    re.IGNORECASE,
)
URL_RE = re.compile(r"(?:https?://|www\.)[^\s<>\"']+", re.IGNORECASE)
HANDLE_RE = re.compile(r"(?<![\w@])@([A-Za-z0-9_]{4,32})")
HASHTAG_RE = re.compile(r"#([\w\u0600-\u06FF_]+)")
EMOJI_RE = re.compile(
    "["
    "\U0001F000-\U0001FAFF"
    "\u2600-\u27BF"
    "\u2B00-\u2BFF"
    "\uFE0F\u20E3"
    "]"
)
SIGNATURE_WORDS = (
    "تابعونا",
    "تابعنا",
    "اشتركوا",
    "اشترك",
    "انضموا",
    "للانضمام",
    "قناتنا",
    "قناة",
    "بوت",
    "رابط",
)


# Source-attribution phrases removed from every channel's posts: they are
# branding, never part of the news itself.
COMMON_REMOVE_PHRASES: tuple[str, ...] = (
    r"(?:مراسل|متابعة|خاص|ألبوم)\s+(?:شهاب|شاهين)",
    r"لـ\s*شهاب",
    r"ترجمة\s+عبرية",
    r"حدشوت\s+بزمان",
)

# Extra phrases removed only from specific source channels (never from news
# published by other channels).
CHANNEL_REMOVE_PHRASES: dict[str, tuple[str, ...]] = {
    "shehabtelegram2": (
        r"شهاب\s*\|",
        r"شهاب\s*:",
        r"شاهين\s*:",
    ),
    "m7war_al_krame": (),
}


def _apply_phrases(text: str, phrases: tuple[str, ...]) -> str:
    result = text or ""
    for phrase in phrases:
        result = re.sub(
            rf"[ \t]*(?:{phrase})[ \t]*:?", " ", result, flags=re.IGNORECASE
        )
    result = re.sub(r"(?m)^[ \t]*[|:•\-–—]+[ \t]*", "", result)
    result = re.sub(r"(?m)[ \t]*[|:•\-–—]+[ \t]*$", "", result)
    result = re.sub(r"[ \t]{2,}", " ", result)
    result = re.sub(r"[ \t]*\n[ \t]*", "\n", result)
    result = re.sub(r"\n{3,}", "\n\n", result)
    return result.strip()


def strip_channel_phrases(text: str, channel: str) -> str:
    """Remove source branding (e.g. 'مراسل شهاب') from a channel's posts."""
    key = (channel or "").strip().lower().lstrip("@")
    phrases = COMMON_REMOVE_PHRASES + CHANNEL_REMOVE_PHRASES.get(key, ())
    return _apply_phrases(text, phrases)


def strip_all_channel_phrases(text: str) -> str:
    """Remove known source branding regardless of which channel it came from."""
    extra = tuple(p for items in CHANNEL_REMOVE_PHRASES.values() for p in items)
    return _apply_phrases(text, COMMON_REMOVE_PHRASES + extra)


def strip_news_clutter(text: str) -> str:
    """Clean a news text for publication: no links/emoji/hashtag/source noise.

    Only formatting noise is removed; words, names, numbers and quotes stay.
    """
    result = text or ""
    result = URL_RE.sub(" ", result)
    result = HASHTAG_RE.sub(lambda m: m.group(1).replace("_", " "), result)
    result = EMOJI_RE.sub(" ", result)
    result = re.sub(r"[ \t]*\|[ \t]*", " ", result)
    result = re.sub(r"[ \t]{2,}", " ", result)
    result = re.sub(r"(?m)^[ \t]*[\-–—:،,]+[ \t]*", "", result)
    result = re.sub(r" *\n *", "\n", result)
    result = re.sub(r"\n{3,}", "\n\n", result)
    result = re.sub(r"[ \t]+([،,.:؛;!؟?])", r"\1", result)
    return result.strip()


def _is_signature_line(line: str, channels: set[str]) -> bool:
    lowered = line.lower()
    if any(f"@{channel}" in lowered for channel in channels):
        return True
    if TG_LINK_RE.search(line):
        leftover = TG_LINK_RE.sub(" ", line)
        leftover = HANDLE_RE.sub(" ", leftover)
        leftover = re.sub(r"[^\w\u0600-\u06FF]+", " ", leftover).strip()
        if len(leftover) < 30:
            return True
    if len(line) <= 90 and any(word in line for word in SIGNATURE_WORDS) and HANDLE_RE.search(line):
        return True
    return False


def strip_source_signature(text: str, channels: Iterable[str] = ()) -> str:
    """Drop t.me links, source handles and signature-only lines."""
    channel_set = {c.strip().lower().lstrip("@") for c in channels if c and c.strip()}
    lines: list[str] = []
    for raw_line in (text or "").splitlines():
        line = raw_line.strip()
        if not line:
            lines.append("")
            continue
        if _is_signature_line(line, channel_set):
            continue
        # Keep the sentence but remove any inline channel link/handle.
        line = TG_LINK_RE.sub("", line)
        for channel in channel_set:
            line = re.sub(rf"(?<![\w@])@{re.escape(channel)}\b", "", line, flags=re.IGNORECASE)
        lines.append(line)

    result = "\n".join(lines)
    result = re.sub(r"[ \t]+", " ", result)
    result = re.sub(r" *\n *", "\n", result)
    result = re.sub(r"\n{3,}", "\n\n", result)
    return result.strip()
