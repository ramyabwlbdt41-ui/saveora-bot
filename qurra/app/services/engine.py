from __future__ import annotations

import html
import logging

from aiogram import Bot
from aiogram.exceptions import TelegramBadRequest
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.db import Draw, Participant, User, Winner, ensure_user, utcnow
from app.keyboards import draw_kb, quick_kb
from app.services.draw import hash_ids, pick_winners

log = logging.getLogger(__name__)


def mention(user: User | None, fallback_id: int) -> str:
    if user and user.first_name:
        name = html.escape(user.first_name)
    elif user and user.username:
        name = "@" + user.username
    else:
        name = f"مستخدم {fallback_id}"
    return f'<a href="tg://user?id={fallback_id}">{name}</a>'


async def count_participants(session: AsyncSession, draw_id: int) -> int:
    res = await session.execute(
        select(func.count()).select_from(Participant).where(Participant.draw_id == draw_id)
    )
    return int(res.scalar() or 0)


async def get_winners(session: AsyncSession, draw_id: int) -> list[Winner]:
    res = await session.execute(
        select(Winner).where(Winner.draw_id == draw_id).order_by(Winner.position)
    )
    return list(res.scalars().all())


async def get_users(session: AsyncSession, ids: list[int]) -> dict[int, User]:
    if not ids:
        return {}
    res = await session.execute(select(User).where(User.id.in_(ids)))
    return {u.id: u for u in res.scalars().all()}


def proof_line(draw: Draw) -> str:
    if settings.base_url:
        return f'🔐 <a href="{settings.base_url.rstrip("/")}/v/{draw.token}">تحقق من نزاهة السحب</a>'
    return f"🔐 للتحقق: <code>/verify {draw.token}</code>"


async def draw_text(session: AsyncSession, draw: Draw) -> str:
    count = await count_participants(session, draw.id)
    s = draw.settings or {}

    head = "🎲 <b>روليت سريع</b>" if draw.mode == "quick" else f"🎁 <b>{html.escape(draw.title or 'سحب')}</b>"
    lines: list[str] = [head]

    if draw.mode != "quick" and draw.description:
        lines += ["", draw.description]

    if not s.get("hide_count"):
        target = s.get("quick_target") if draw.mode == "quick" else None
        if target:
            lines.append(f"\n👥 المشاركون: <b>{count} / {int(target)}</b>")
        else:
            lines.append(f"\n👥 المشاركون: <b>{count}</b>")
    lines.append(f"🏆 عدد الفائزين: <b>{draw.winners_count}</b>")

    if draw.status == "finished":
        winners = await get_winners(session, draw.id)
        users = await get_users(session, [w.user_id for w in winners])
        lines.append("")
        if winners:
            lines.append("🏁 <b>النتيجة النهائية</b>")
            medals = ["🥇", "🥈", "🥉"]
            for w in winners:
                medal = medals[w.position - 1] if w.position <= 3 else "•"
                lines.append(f"{medal} {mention(users.get(w.user_id), w.user_id)}")
        else:
            lines.append("😕 لم يشارك أحد في هذا السحب.")
        lines += ["", proof_line(draw)]
    else:
        if draw.ends_at:
            lines.append(f"⏳ ينتهي: <b>{draw.ends_at:%Y-%m-%d %H:%M} UTC</b>")
        lines += ["", "اضغط الزر أدناه للمشاركة 👇"]

    return "\n".join(lines)


async def refresh_draw_message(bot: Bot, session: AsyncSession, draw: Draw) -> None:
    if not draw.chat_id or not draw.message_id:
        return
    text = await draw_text(session, draw)
    ended = draw.status != "active"
    if draw.mode == "quick":
        count = await count_participants(session, draw.id)
        target = (draw.settings or {}).get("quick_target")
        kb = quick_kb(draw.token, ended, target, count)
    else:
        kb = draw_kb(draw.token, ended)
    try:
        await bot.edit_message_text(
            chat_id=draw.chat_id,
            message_id=draw.message_id,
            text=text,
            reply_markup=kb,
        )
    except TelegramBadRequest as exc:
        log.debug("edit failed for draw %s: %s", draw.token, exc)


async def finish_draw(bot: Bot, session: AsyncSession, draw: Draw) -> list[int]:
    """ينهي السحب ويختار الفائزين بطريقة حتمية قابلة للتحقق."""
    if draw.status != "active":
        return []

    res = await session.execute(select(Participant.user_id).where(Participant.draw_id == draw.id))
    ids = [int(i) for i in res.scalars().all()]

    winners: list[int] = []
    if ids:
        winners = pick_winners(draw.seed, ids, draw.winners_count)
        draw.snapshot_hash = hash_ids(ids)
        for pos, uid in enumerate(winners, 1):
            session.add(Winner(draw_id=draw.id, user_id=uid, position=pos))

    draw.status = "finished"
    draw.finished_at = utcnow()
    await session.commit()
    await refresh_draw_message(bot, session, draw)
    return winners


async def add_participant(session: AsyncSession, draw: Draw, tg_user) -> bool:
    exists = await session.execute(
        select(Participant.id).where(
            Participant.draw_id == draw.id,
            Participant.user_id == tg_user.id,
        )
    )
    if exists.scalar_one_or_none() is not None:
        return False

    await ensure_user(session, tg_user)
    session.add(Participant(draw_id=draw.id, user_id=tg_user.id))
    try:
        await session.commit()
    except IntegrityError:
        # ضغطتان سريعتان على زر الانضمام
        await session.rollback()
        return False
    return True
