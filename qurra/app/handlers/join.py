from __future__ import annotations

from aiogram import Bot, F, Router
from aiogram.exceptions import TelegramBadRequest, TelegramForbiddenError
from aiogram.types import CallbackQuery
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db import Draw, Participant, get_draw
from app.keyboards import captcha_kb
from app.services import captcha
from app.services.engine import (
    add_participant,
    count_participants,
    finish_draw,
    mention,
    refresh_draw_message,
)

router = Router(name="join")


async def _missing_channel(bot: Bot, draw: Draw, user_id: int) -> str | None:
    s = draw.settings or {}
    channel = s.get("required_channel")
    if not channel:
        return None
    try:
        member = await bot.get_chat_member(channel, user_id)
    except TelegramBadRequest:
        return None
    if member.status in ("left", "kicked"):
        username = s.get("required_channel_username")
        return f"@{username}" if username else "القناة المطلوبة"
    return None


async def _already_joined(session: AsyncSession, draw: Draw, user_id: int) -> bool:
    res = await session.execute(
        select(Participant.id).where(
            Participant.draw_id == draw.id,
            Participant.user_id == user_id,
        )
    )
    return res.scalar_one_or_none() is not None


async def _send_captcha_private(bot: Bot, user_id: int, token: str) -> bool:
    """يرسل سؤال التحقق في الخاص. يعيد False إذا لم يقدر (البوت محظور/لم يبدأ)."""
    (a, b), options = captcha.issue(user_id, token)
    try:
        await bot.send_message(
            user_id,
            "🔐 <b>تحقق أنك إنسان</b>\n\n"
            f"كم ناتج <b>{a} + {b}</b>؟\n\n"
            "بعد الإجابة الصحيحة تُسجَّل مشاركتك في السحب.",
            reply_markup=captcha_kb(token, options),
        )
        return True
    except (TelegramForbiddenError, TelegramBadRequest):
        return False


async def _notify_creator(bot: Bot, draw: Draw, user_id: int) -> None:
    if not (draw.settings or {}).get("notify"):
        return
    try:
        await bot.send_message(
            draw.creator_id,
            f"👤 انضم {mention(None, user_id)} إلى سحبك <code>{draw.token}</code>",
        )
    except TelegramBadRequest:
        pass


async def _complete(cb: CallbackQuery, session: AsyncSession, bot: Bot, draw: Draw) -> bool:
    """يسجّل المشاركة، ويُنهي الروليت تلقائيًا فور اكتمال العدد."""
    added = await add_participant(session, draw, cb.from_user)
    if not added:
        await cb.answer("أنت مشارك بالفعل ✅")
        return False

    target = (draw.settings or {}).get("quick_target")
    if target:
        count = await count_participants(session, draw.id)
        if count >= int(target):
            await finish_draw(bot, session, draw)
            await cb.answer("اكتمل العدد وتم السحب ✅", show_alert=True)
            await _notify_creator(bot, draw, cb.from_user.id)
            return True

    await refresh_draw_message(bot, session, draw)
    await cb.answer("تم انضمامك للسحب ✅")
    await _notify_creator(bot, draw, cb.from_user.id)
    return True


@router.callback_query(F.data.startswith("j:"))
async def join(cb: CallbackQuery, session: AsyncSession, bot: Bot) -> None:
    token = cb.data.split(":", 1)[1]
    draw = await get_draw(session, token)

    if draw is None:
        await cb.answer("السحب غير موجود", show_alert=True)
        return
    if draw.status != "active":
        await cb.answer("انتهى هذا السحب", show_alert=True)
        return

    s = draw.settings or {}

    if s.get("premium_only") and not cb.from_user.is_premium:
        await cb.answer("هذا السحب لمشتركي تيليجرام بريميوم فقط ⭐", show_alert=True)
        return

    missing = await _missing_channel(bot, draw, cb.from_user.id)
    if missing:
        await cb.answer(f"اشترك أولًا في {missing} ثم أعد المحاولة", show_alert=True)
        return

    if await _already_joined(session, draw, cb.from_user.id):
        await cb.answer("أنت مشارك بالفعل ✅")
        return

    # التحقق يتم في الخاص فقط — لا ننشر أي شيء في القناة/المجموعة
    if s.get("captcha"):
        if await _send_captcha_private(bot, cb.from_user.id, token):
            await cb.answer("📩 أرسلنا لك سؤال التحقق في الخاص", show_alert=True)
        else:
            me = await bot.me()
            await cb.answer(
                f"لازم تتحقق أولًا. افتح البوت: @{me.username}",
                url=f"https://t.me/{me.username}?start=cap_{token}",
            )
        return

    await _complete(cb, session, bot, draw)


@router.callback_query(F.data.startswith("cap:"))
async def captcha_answer(cb: CallbackQuery, session: AsyncSession, bot: Bot) -> None:
    _, token, answer = cb.data.split(":", 2)

    if not captcha.check(cb.from_user.id, token, int(answer)):
        await cb.answer("❌ إجابة خاطئة، جرّب مرة أخرى", show_alert=True)
        return

    draw = await get_draw(session, token)
    if draw is None or draw.status != "active":
        await cb.answer("انتهى هذا السحب", show_alert=True)
        return

    # نعدّل رسالة التحقق في الخاص فقط (بدون أي أثر في القناة)
    if cb.message:
        try:
            await cb.message.edit_text("✅ تم التحقق.")
        except TelegramBadRequest:
            pass

    added = await _complete(cb, session, bot, draw)

    if added and cb.message:
        await cb.message.answer(
            "🎉 <b>تم التحقق وتسجيلك في السحب</b>\n"
            f"🔑 الرمز: <code>{draw.token}</code>"
        )
