from __future__ import annotations

from aiogram import F, Router
from aiogram.filters import Command
from aiogram.types import Message
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db import Participant, Winner, get_draw

router = Router(name="verify")


@router.message(Command("verify"))
async def verify_cmd(message: Message, session: AsyncSession) -> None:
    parts = (message.text or "").split(maxsplit=1)
    if len(parts) < 2 or not parts[1].strip():
        await message.answer("استخدم: <code>/verify رمز_السحب</code>")
        return

    draw = await get_draw(session, parts[1].strip())
    if draw is None:
        await message.answer("ما لقيت سحبًا بهذا الرمز.")
        return

    finished = draw.status == "finished"
    lines = [
        "<b>🔐 التحقق من السحب</b>",
        f"الرمز: <code>{draw.token}</code>",
        f"الحالة: <b>{'منتهي' if finished else 'نشط'}</b>",
        f"🏆 عدد الفائزين: <b>{draw.winners_count}</b>",
        "",
        "بصمة البذرة (SHA-256) — نُشرت قبل بدء المشاركة:",
        f"<code>{draw.seed_hash}</code>",
    ]

    if finished:
        ids = [
            int(i)
            for i in (
                await session.execute(
                    select(Participant.user_id).where(Participant.draw_id == draw.id)
                )
            ).scalars().all()
        ]
        winners = [
            int(i)
            for i in (
                await session.execute(
                    select(Winner.user_id)
                    .where(Winner.draw_id == draw.id)
                    .order_by(Winner.position)
                )
            ).scalars().all()
        ]

        lines += [
            "",
            "البذرة المكشوفة:",
            f"<code>{draw.seed}</code>",
            "بصمة لقطة المشاركين:",
            f"<code>{draw.snapshot_hash or '—'}</code>",
            f"👥 عدد المشاركين: <b>{len(ids)}</b>",
        ]
        if winners:
            lines.append(
                "🥇 الفائزون (IDs): " + ", ".join(f"<code>{w}</code>" for w in winners)
            )
        lines += [
            "",
            "<b>طريقة التحقق:</b>",
            "1) احسب <code>sha256(seed:user_id)</code> لكل مشارك.",
            "2) رتّب النتائج تصاعديًا.",
            "3) أول N مشاركين هم الفائزون.",
        ]
    else:
        lines += ["", "البذرة سرية حتى انتهاء السحب (Commit–Reveal)."]

    await message.answer("\n".join(lines))
