from __future__ import annotations

from aiogram import Bot
from aiogram.exceptions import TelegramBadRequest


async def check_admin(bot: Bot, chat_id: int, user_id: int) -> tuple[bool, str]:
    """يتأكد أن البوت مشرف وأن المستخدم مشرف في المحادثة."""
    try:
        bot_member = await bot.get_chat_member(chat_id, bot.id)
    except TelegramBadRequest:
        return False, "البوت ليس عضوًا في هذه القناة/المجموعة. أضفه أولًا."
    if bot_member.status not in ("administrator", "creator"):
        return False, "البوت ليس مشرفًا هناك. ارفعه مشرفًا أولًا."

    try:
        user_member = await bot.get_chat_member(chat_id, user_id)
    except TelegramBadRequest:
        return False, "تعذر التحقق من صلاحيتك في هذه القناة."
    if user_member.status not in ("administrator", "creator"):
        return False, "أنت لست مشرفًا في هذه القناة/المجموعة."
    return True, ""
