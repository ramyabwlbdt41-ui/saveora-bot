from __future__ import annotations

import re

from aiogram import Bot
from aiogram.exceptions import TelegramBadRequest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db import Chat
from app.services.perms import check_admin

_LINK_RE = re.compile(r"(?:https?://)?t\.me/([A-Za-z0-9_]+)")


async def list_admin_chats(
    session: AsyncSession, bot: Bot, user_id: int, limit: int = 10
) -> list[Chat]:
    """المحادثات المسجّلة التي المستخدم والبوت مشرفان فيها."""
    res = await session.execute(select(Chat).order_by(Chat.id.desc()).limit(limit * 3))
    found: list[Chat] = []
    for chat in res.scalars().all():
        if chat.type not in ("group", "supergroup", "channel"):
            continue
        ok, _ = await check_admin(bot, chat.id, user_id)
        if ok:
            found.append(chat)
        if len(found) >= limit:
            break
    return found


def normalize_chat_input(raw: str) -> str:
    """يحوّل روابط t.me إلى @username."""
    raw = raw.strip()
    match = _LINK_RE.search(raw)
    if match:
        return "@" + match.group(1)
    return raw


async def resolve_chat(bot: Bot, raw: str):
    """يجلب كائن المحادثة من @username أو رابط أو آيدي، أو None."""
    try:
        return await bot.get_chat(normalize_chat_input(raw))
    except TelegramBadRequest:
        return None
