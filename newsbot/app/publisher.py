from __future__ import annotations

import html
import json
import logging
from typing import Any

from .config import Config
from .telegram import TelegramAPI, TelegramError, split_text

log = logging.getLogger(__name__)

BOLD_CHUNK_LIMIT = 3500
CAPTION_LIMIT = 1024


def bold_html(text: str) -> str:
    """Escape text and wrap it in a Telegram bold entity."""
    return f"<b>{html.escape((text or '—').strip() or '—', quote=False)}</b>"


class Publisher:
    def __init__(self, config: Config, api: TelegramAPI):
        self.config = config
        self.api = api
        self.max_bytes = config.max_media_mb * 1024 * 1024

    def _send_text(self, target: str, text: str) -> None:
        plain = (text or "").strip() or "—"
        for chunk in split_text(plain, BOLD_CHUNK_LIMIT):
            self.api.send_message(
                target,
                bold_html(chunk),
                parse_mode="HTML",
                split=False,
            )

    def publish(
        self,
        post: dict[str, Any],
        *,
        chat_id: str | None = None,
        force: bool = False,
    ) -> str:
        text = (post.get("rewrite") or post.get("text") or "").strip()
        prefix = self.config.post_prefix or ""
        if prefix and not text.startswith(prefix) and not text.startswith(prefix.strip()):
            text = prefix + text
        media = self._media(post)
        target = chat_id or self.config.target_channel
        if self.config.dry_run and not force:
            log.info(
                "[DRY RUN] would publish %s/%s (%d media, %d chars)",
                post.get("channel"),
                post.get("message_id"),
                len(media),
                len(text),
            )
            return "dry-run"

        if not media:
            self._send_text(target, text)
            return "text"

        prepared = self._prepare_media(media)
        if not prepared:
            self._send_text(target, text)
            return "text-after-media-failure"

        try:
            self._send_media(prepared, text, target)
            return "media"
        except TelegramError as exc:
            # A bad media item must not block the news text.
            if exc.error_code in {400, 413, 415}:
                log.warning("Media rejected, sending text only: %s", exc)
                self._send_text(target, text)
                return "text-after-media-rejection"
            raise

    @staticmethod
    def _media(post: dict[str, Any]) -> list[dict[str, Any]]:
        raw = post.get("media")
        if isinstance(raw, list):
            return [item for item in raw if isinstance(item, dict) and item.get("url")]
        raw_json = post.get("media_json")
        if not raw_json:
            return []
        try:
            parsed = json.loads(raw_json)
        except (TypeError, ValueError):
            return []
        return [item for item in parsed if isinstance(item, dict) and item.get("url")]

    def _prepare_media(self, media: list[dict[str, Any]]) -> list[dict[str, Any]]:
        prepared: list[dict[str, Any]] = []
        for item in media[:10]:
            url = item.get("url")
            kind = item.get("type", "photo")
            if not url:
                continue
            try:
                data = self.api.download(url, max_bytes=self.max_bytes)
            except Exception as exc:  # noqa: BLE001 - one bad item must not block the post
                log.warning("Could not download media %s: %s", url[:120], exc)
                continue
            prepared.append({"type": kind, "data": data, "url": url})
        return prepared

    def _send_media(self, media: list[dict[str, Any]], text: str, target: str) -> None:
        plain = (text or "").strip()
        caption = bold_html(plain) if 0 < len(plain) <= CAPTION_LIMIT else None
        parse_mode = "HTML" if caption else None

        if len(media) == 1:
            item = media[0]
            if item["type"] == "video":
                self.api.send_video(
                    target,
                    item["data"],
                    caption=caption,
                    parse_mode=parse_mode,
                )
            else:
                self.api.send_photo(
                    target,
                    item["data"],
                    caption=caption,
                    parse_mode=parse_mode,
                )
            if plain and caption is None:
                self._send_text(target, plain)
            return

        # Albums: up to 10 items per group.
        for start in range(0, len(media), 10):
            chunk = media[start : start + 10]
            group: list[dict[str, Any]] = []
            files: dict[str, Any] = {}
            for index, item in enumerate(chunk):
                attach = f"file{start + index}"
                files[attach] = (
                    f"{attach}.mp4" if item["type"] == "video" else f"{attach}.jpg",
                    item["data"],
                )
                entry: dict[str, Any] = {
                    "type": "video" if item["type"] == "video" else "photo",
                    "media": f"attach://{attach}",
                }
                if index == 0 and caption:
                    entry["caption"] = caption
                    entry["parse_mode"] = "HTML"
                group.append(entry)
            self.api.send_media_group(target, group, files=files)

        if plain and caption is None:
            self._send_text(target, plain)
