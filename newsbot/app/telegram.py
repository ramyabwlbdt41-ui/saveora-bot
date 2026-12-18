from __future__ import annotations

import json
import logging
from typing import Any

import requests

log = logging.getLogger(__name__)


class TelegramError(RuntimeError):
    def __init__(
        self,
        description: str,
        *,
        error_code: int | None = None,
        parameters: dict[str, Any] | None = None,
    ):
        super().__init__(description)
        self.description = description
        self.error_code = error_code
        self.parameters = parameters or {}

    @property
    def retry_after(self) -> int | None:
        value = self.parameters.get("retry_after")
        try:
            return int(value) if value is not None else None
        except (TypeError, ValueError):
            return None


class TelegramAPI:
    def __init__(self, token: str):
        self.token = token
        self.base = f"https://api.telegram.org/bot{token}"

    def call(
        self,
        method: str,
        params: dict[str, Any] | None = None,
        *,
        files: dict[str, Any] | None = None,
        timeout: int = 60,
    ) -> Any:
        data = dict(params or {})
        for key in ("reply_markup", "media"):
            if key in data and not isinstance(data[key], str):
                data[key] = json.dumps(data[key], ensure_ascii=False)
        try:
            response = requests.post(
                f"{self.base}/{method}",
                data=data,
                files=files,
                timeout=timeout,
            )
        except requests.RequestException as exc:
            raise TelegramError(f"network error: {exc}") from exc

        try:
            payload = response.json()
        except ValueError as exc:
            raise TelegramError(
                f"invalid Telegram response (HTTP {response.status_code})"
            ) from exc

        if not payload.get("ok"):
            raise TelegramError(
                payload.get("description", "Telegram API error"),
                error_code=payload.get("error_code"),
                parameters=payload.get("parameters"),
            )
        return payload.get("result")

    # ------------------------------------------------------------------ basic API
    def get_me(self) -> dict[str, Any]:
        return self.call("getMe")

    def get_chat(self, chat_id: str) -> dict[str, Any]:
        return self.call("getChat", {"chat_id": chat_id})

    def get_chat_member(self, chat_id: str, user_id: int) -> dict[str, Any]:
        return self.call("getChatMember", {"chat_id": chat_id, "user_id": user_id})

    def get_updates(
        self,
        offset: int,
        *,
        timeout: int = 5,
        allowed_updates: list[str] | None = None,
    ) -> list[dict[str, Any]]:
        params: dict[str, Any] = {"offset": offset, "timeout": timeout}
        if allowed_updates:
            params["allowed_updates"] = json.dumps(allowed_updates)
        return self.call(
            "getUpdates",
            params,
            timeout=timeout + 15,
        )

    def answer_callback_query(self, callback_query_id: str, text: str = "") -> None:
        self.call(
            "answerCallbackQuery",
            {"callback_query_id": callback_query_id, "text": text[:200]},
            timeout=20,
        )

    # -------------------------------------------------------------------- sending
    def send_message(
        self,
        chat_id: str,
        text: str,
        *,
        reply_markup: dict[str, Any] | None = None,
        disable_web_page_preview: bool = True,
        parse_mode: str | None = None,
        split: bool = True,
    ) -> list[dict[str, Any]]:
        results: list[dict[str, Any]] = []
        chunks = split_text(text) if split else [text]
        for chunk in chunks:
            params: dict[str, Any] = {
                "chat_id": chat_id,
                "text": chunk,
                "disable_web_page_preview": "true" if disable_web_page_preview else "false",
            }
            if parse_mode:
                params["parse_mode"] = parse_mode
            if reply_markup is not None:
                params["reply_markup"] = reply_markup
            results.append(self.call("sendMessage", params, timeout=60))
            reply_markup = None
        return results

    def edit_message_text(
        self,
        chat_id: str,
        message_id: int,
        text: str,
        *,
        reply_markup: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        params: dict[str, Any] = {
            "chat_id": chat_id,
            "message_id": message_id,
            "text": text,
            "disable_web_page_preview": "true",
        }
        if reply_markup is not None:
            params["reply_markup"] = reply_markup
        return self.call("editMessageText", params, timeout=30)

    def edit_message_caption(
        self,
        chat_id: str,
        message_id: int,
        caption: str,
    ) -> dict[str, Any]:
        return self.call(
            "editMessageCaption",
            {"chat_id": chat_id, "message_id": message_id, "caption": caption[:1024]},
            timeout=30,
        )

    def edit_message_reply_markup(
        self,
        chat_id: str,
        message_id: int,
        reply_markup: dict[str, Any] | None,
    ) -> dict[str, Any]:
        return self.call(
            "editMessageReplyMarkup",
            {
                "chat_id": chat_id,
                "message_id": message_id,
                "reply_markup": reply_markup or {"inline_keyboard": []},
            },
            timeout=30,
        )

    def send_photo(
        self,
        chat_id: str,
        photo: bytes | str,
        *,
        caption: str | None = None,
        parse_mode: str | None = None,
    ) -> dict[str, Any]:
        params: dict[str, Any] = {"chat_id": chat_id}
        files = None
        if isinstance(photo, bytes):
            files = {"photo": ("photo.jpg", photo)}
        else:
            params["photo"] = photo
        if caption:
            params["caption"] = caption
            if parse_mode:
                params["parse_mode"] = parse_mode
        return self.call("sendPhoto", params, files=files, timeout=120)

    def send_video(
        self,
        chat_id: str,
        video: bytes | str,
        *,
        caption: str | None = None,
        parse_mode: str | None = None,
    ) -> dict[str, Any]:
        params: dict[str, Any] = {"chat_id": chat_id}
        files = None
        if isinstance(video, bytes):
            files = {"video": ("video.mp4", video)}
        else:
            params["video"] = video
        if caption:
            params["caption"] = caption
            if parse_mode:
                params["parse_mode"] = parse_mode
        return self.call("sendVideo", params, files=files, timeout=180)

    def send_document(
        self,
        chat_id: str,
        document: bytes,
        *,
        filename: str = "file.bin",
        caption: str | None = None,
    ) -> dict[str, Any]:
        params: dict[str, Any] = {"chat_id": chat_id}
        if caption:
            params["caption"] = caption[:1024]
        return self.call(
            "sendDocument",
            params,
            files={"document": (filename, document)},
            timeout=180,
        )

    def send_media_group(
        self,
        chat_id: str,
        media: list[dict[str, Any]],
        files: dict[str, Any] | None = None,
    ) -> list[dict[str, Any]]:
        return self.call(
            "sendMediaGroup",
            {"chat_id": chat_id, "media": media},
            files=files,
            timeout=240,
        )

    def copy_message(
        self,
        chat_id: str,
        from_chat_id: str,
        message_id: int,
        *,
        disable_notification: bool = False,
    ) -> dict[str, Any]:
        return self.call(
            "copyMessage",
            {
                "chat_id": chat_id,
                "from_chat_id": from_chat_id,
                "message_id": message_id,
                "disable_notification": "true" if disable_notification else "false",
            },
            timeout=60,
        )

    def delete_message(self, chat_id: str, message_id: int) -> bool:
        return bool(
            self.call(
                "deleteMessage",
                {"chat_id": chat_id, "message_id": message_id},
                timeout=30,
            )
        )

    # -------------------------------------------------------------------- helpers
    @staticmethod
    def download(url: str, max_bytes: int | None = None) -> bytes:
        with requests.get(url, stream=True, timeout=90) as response:
            response.raise_for_status()
            chunks: list[bytes] = []
            total = 0
            for chunk in response.iter_content(chunk_size=64 * 1024):
                if not chunk:
                    continue
                total += len(chunk)
                if max_bytes is not None and total > max_bytes:
                    raise TelegramError(f"media exceeds {max_bytes // (1024 * 1024)} MB")
                chunks.append(chunk)
            return b"".join(chunks)


def split_text(text: str, limit: int = 4000) -> list[str]:
    text = (text or "").strip()
    if not text:
        return [""]
    if len(text) <= limit:
        return [text]
    chunks: list[str] = []
    remaining = text
    while remaining:
        if len(remaining) <= limit:
            chunks.append(remaining)
            break
        cut = remaining.rfind("\n", 0, limit)
        if cut < limit * 0.5:
            cut = remaining.rfind(" ", 0, limit)
        if cut < limit * 0.5:
            cut = limit
        chunks.append(remaining[:cut].strip())
        remaining = remaining[cut:].strip()
    return [chunk for chunk in chunks if chunk]
