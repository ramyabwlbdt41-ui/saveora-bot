from __future__ import annotations

from aiogram import F, Router
from aiogram.types import CallbackQuery
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db import Chat, Draw, Participant, User, Winner
from app.keyboards import main_menu

router = Router(name="stats")


@router.callback_query(F.data == "stats")
async def show_stats(cb: CallbackQuery, session: AsyncSession) -> None:
    user = await session.get(User, cb.from_user.id)

    created = await session.scalar(
        select(func.count()).select_from(Draw).where(Draw.creator_id == cb.from_user.id)
    )
    joined = await session.scalar(
        select(func.count()).select_from(Participant).where(Participant.user_id == cb.from_user.id)
    )
    won = await session.scalar(
        select(func.count()).select_from(Winner).where(Winner.user_id == cb.from_user.id)
    )

    lines = [
        "<b>📊 إحصائياتك</b>",
        "",
        f"➕ سحوبات أنشأتها: <b>{int(created or 0)}</b>",
        f"🎯 سحوبات شاركت فيها: <b>{int(joined or 0)}</b>",
        f"🏆 مرات فوزك: <b>{int(won or 0)}</b>",
    ]
    if user:
        lines += [
            f"🎮 ألعاب فزت بها: <b>{user.wins}</b>",
            f"💔 ألعاب خسرتها: <b>{user.losses}</b>",
            f"⭐ نقاطك: <b>{user.points}</b>",
        ]

    rows = (
        await session.execute(
            select(Draw.chat_id, func.count(Draw.id).label("total"))
            .where(Draw.mode == "channel", Draw.chat_id.is_not(None))
            .group_by(Draw.chat_id)
            .order_by(func.count(Draw.id).desc())
            .limit(10)
        )
    ).all()

    if rows:
        ids = [row[0] for row in rows]
        chats = {
            c.id: c
            for c in (await session.execute(select(Chat).where(Chat.id.in_(ids)))).scalars().all()
        }
        lines += ["", "<b>🏅 أكثر القنوات نشاطًا</b>"]
        for index, (chat_id, total) in enumerate(rows, 1):
            chat = chats.get(chat_id)
            title = (chat.title if chat and chat.title else str(chat_id))[:32]
            lines.append(f"{index}. {title} — <b>{total}</b> سحب")

    if cb.message:
        await cb.message.edit_text("\n".join(lines), reply_markup=main_menu())
    await cb.answer()
