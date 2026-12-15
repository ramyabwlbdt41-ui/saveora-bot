from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any

import requests
from bs4 import BeautifulSoup

USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/125.0 Safari/537.36"
)
BASE_URL = "https://t.me/s"
REQUEST_TIMEOUT = 25


class PreviewError(RuntimeError):
    pass


@dataclass(slots=True)
class ParsedPost:
    channel: str
    message_id: int
    event_time: str
    text: str
    media: list[dict[str, Any]] = field(default_factory=list)
    url: str = ""


_session = requests.Session()
_session.headers.update({"User-Agent": USER_AGENT, "Accept-Language": "ar,en;q=0.8"})


def _clean_text(value: str) -> str:
    value = value.replace("\u200b", "").replace("\u200c", "").replace("\u200d", "")
    value = value.replace("\ufeff", "").replace("\xa0", " ")
    value = re.sub(r"[ \t]+", " ", value)
    value = re.sub(r"\n{3,}", "\n\n", value)
    return value.strip()


def _extract_style_url(style: str) -> str | None:
    match = re.search(r"url\((['\"]?)(.*?)\1\)", style or "")
    if not match:
        return None
    url = match.group(2).strip()
    return url or None


def _iso_from_tag(tag: Any) -> str:
    if tag and tag.get("datetime"):
        raw = tag["datetime"].strip()
        try:
            dt = datetime.fromisoformat(raw.replace("Z", "+00:00"))
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            return dt.astimezone(timezone.utc).isoformat()
        except ValueError:
            pass
    return datetime.now(timezone.utc).isoformat()


def parse_page(html: str, channel: str) -> list[ParsedPost]:
    soup = BeautifulSoup(html, "html.parser")
    posts: list[ParsedPost] = []

    for div in soup.select("div.tgme_widget_message[data-post]"):
        data_post = (div.get("data-post") or "").strip()
        if "/" not in data_post:
            continue
        _, raw_id = data_post.rsplit("/", 1)
        try:
            message_id = int(raw_id)
        except ValueError:
            continue

        text_div = div.select_one(".tgme_widget_message_text")
        if text_div:
            for br in text_div.find_all("br"):
                br.replace_with("\n")
            text = _clean_text(text_div.get_text(" ", strip=True))
        else:
            text = ""

        if text_div:
            links: list[str] = []
            for a in text_div.select("a[href]"):
                href = (a.get("href") or "").strip()
                if href.startswith("http") and href not in text and href not in links:
                    links.append(href)
            if links:
                text = (text + "\n" + "\n".join(links)).strip()

        media: list[dict[str, Any]] = []
        seen_urls: set[str] = set()

        for photo in div.select("a.tgme_widget_message_photo_wrap"):
            url = _extract_style_url(photo.get("style", ""))
            if url and url not in seen_urls:
                seen_urls.add(url)
                media.append({"type": "photo", "url": url})

        for video in div.select("video[src]"):
            url = (video.get("src") or "").strip()
            if url and url not in seen_urls:
                seen_urls.add(url)
                media.append({"type": "video", "url": url})

        time_tag = div.select_one("time[datetime]")
        event_time = _iso_from_tag(time_tag)

        posts.append(
            ParsedPost(
                channel=channel,
                message_id=message_id,
                event_time=event_time,
                text=text,
                media=media,
                url=f"https://t.me/{channel}/{message_id}",
            )
        )

    posts.sort(key=lambda p: p.message_id)
    return posts


def fetch_page(channel: str, before: int | None = None) -> str:
    url = f"{BASE_URL}/{channel}"
    if before is not None:
        url += f"?before={before}"
    try:
        response = _session.get(url, timeout=REQUEST_TIMEOUT)
    except requests.RequestException as exc:
        raise PreviewError(f"network error: {exc}") from exc
    if response.status_code != 200:
        raise PreviewError(f"HTTP {response.status_code}")
    html = response.text
    if "tgme_widget_message" not in html and "tgme_channel_history" not in html:
        raise PreviewError("no public web preview for this channel")
    return html


def get_channel_title(html: str, fallback: str) -> str:
    soup = BeautifulSoup(html, "html.parser")
    meta = soup.select_one('meta[property="og:title"]')
    if meta and meta.get("content"):
        return _clean_text(meta["content"])
    title = soup.select_one(".tgme_channel_info_header_title")
    if title:
        return _clean_text(title.get_text(" ", strip=True))
    return fallback


def validate_channel(channel: str) -> str:
    html = fetch_page(channel)
    posts = parse_page(html, channel)
    if not posts:
        raise PreviewError("the channel has no readable public posts")
    return get_channel_title(html, channel)


def bootstrap_channel(channel: str) -> tuple[int, str, str]:
    """Return (latest_message_id, title, html) without publishing history."""
    html = fetch_page(channel)
    posts = parse_page(html, channel)
    title = get_channel_title(html, channel)
    latest = max((p.message_id for p in posts), default=0)
    return latest, title, html


def fetch_posts(
    channel: str,
    since_id: int,
    max_pages: int = 8,
) -> tuple[list[ParsedPost], int]:
    """Fetch posts newer than since_id, paginating backwards when needed."""
    if since_id <= 0:
        latest, _, _ = bootstrap_channel(channel)
        return [], latest

    html = fetch_page(channel)
    first_posts = parse_page(html, channel)
    if not first_posts:
        return [], 0

    latest_id = max(p.message_id for p in first_posts)
    if latest_id <= since_id:
        return [], latest_id

    collected: dict[int, ParsedPost] = {
        p.message_id: p for p in first_posts if p.message_id > since_id
    }

    oldest_id = min(p.message_id for p in first_posts)
    before = oldest_id
    pages = 1

    while oldest_id > since_id and pages < max_pages:
        try:
            older_html = fetch_page(channel, before=before)
        except PreviewError:
            break
        older_posts = parse_page(older_html, channel)
        if not older_posts:
            break
        for post in older_posts:
            if post.message_id > since_id:
                collected[post.message_id] = post
        next_oldest = min(p.message_id for p in older_posts)
        if next_oldest >= oldest_id:
            break
        oldest_id = next_oldest
        before = oldest_id
        pages += 1

    result = sorted(collected.values(), key=lambda p: p.message_id)
    return result, latest_id
