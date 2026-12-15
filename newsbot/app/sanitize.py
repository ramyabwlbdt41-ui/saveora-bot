"""Remove source-channel links and signatures without touching the news itself."""
from __future__ import annotations

import re
from typing import Iterable

TG_LINK_RE = re.compile(
    r"https?://(?:www\.)?(?:t\.me|telegram\.me|telegram\.dog)/[^\s<>\"']+",
    re.IGNORECASE,
)
HANDLE_RE = re.compile(r"(?<![\w@])@([A-Za-z0-9_]{4,32})")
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
    """Drop t.me links, source handles and signature-only lines.

    News content is preserved; only the channel's own promotion is removed.
    """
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
