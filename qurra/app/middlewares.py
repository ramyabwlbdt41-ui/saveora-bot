from __future__ import annotations

import time
from typing import Any, Awaitable, Callable

from aiogram import BaseMiddleware
from aiogram.types import CallbackQuery, TelegramObject

from app.db import Session, ensure_user


class DbSessionMiddleware(BaseMiddleware):
    """جلسة قاعدة بيانات لكل تحديث."""

    async def __call__(
        self,
        handler: Callable[[TelegramObject, dict[str, Any]], Awaitable[Any]],
        event: TelegramObject,
        data: dict[str, Any],
    ) -> Any:
        async with Session() as session:
            data["session"] = session
            try:
                return await handler(event, data)
            except Exception:
                await session.rollback()
                raise


class UserMiddleware(BaseMiddleware):
    """يسجّل المستخدم تلقائيًا في أول ظهور."""

    async def __call__(
        self,
        handler: Callable[[TelegramObject, dict[str, Any]], Awaitable[Any]],
        event: TelegramObject,
        data: dict[str, Any],
    ) -> Any:
        session = data.get("session")
        user = data.get("event_from_user")
        if session is not None and user is not None:
            await ensure_user(session, user)
            await session.commit()
        return await handler(event, data)


class ThrottleMiddleware(BaseMiddleware):
    """حماية بسيطة من الضغط المتكرر على الأزرار."""

    def __init__(self, rate: float = 0.6) -> None:
        self.rate = rate
        self._last: dict[int, float] = {}

    async def __call__(
        self,
        handler: Callable[[TelegramObject, dict[str, Any]], Awaitable[Any]],
        event: TelegramObject,
        data: dict[str, Any],
    ) -> Any:
        if isinstance(event, CallbackQuery) and event.from_user is not None:
            now = time.monotonic()
            last = self._last.get(event.from_user.id, 0.0)
            if now - last < self.rate:
                await event.answer("⏳ على رسلك شوي…")
                return None
            self._last[event.from_user.id] = now
        return await handler(event, data)
