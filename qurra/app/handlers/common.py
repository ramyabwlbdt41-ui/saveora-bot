from __future__ import annotations

from aiogram import F, Router
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db import Draw
from app.keyboards import main_menu
from app.services.engine import count_participants
from app.texts import PRIVACY, TERMS, VERIFY_HELP, WELCOME

router = Router(name="common")


@router.callback_query(F.data == "terms")
async def show_terms(cb: CallbackQuery) -> None:
    if cb.message:
        await cb.message.edit_text(TERMS, reply_markup=main_menu())
    await cb.answer()


@router.callback_query(F.data == "privacy")
async def show_privacy(cb: CallbackQuery) -> None:
    if cb.message:
        await cb.message.edit_text(PRIVACY, reply_markup=main_menu())
    await cb.answer()


@router.callback_query(F.data == "verify:help")
async def show_verify_help(cb: CallbackQuery) -> None:
    if cb.message:
        await cb.message.edit_text(VERIFY_HELP, reply_markup=main_menu())
    await cb.answer()


@router.callback_query(F.data == "mydraws")
async def my_draws(cb: CallbackQuery, session: AsyncSession) -> None:
    res = await session.execute(
        select(Draw)
        .where(Draw.creator_id == cb.from_user.id)
        .order_by(Draw.id.desc())
        .limit(10)
    )
    draws = list(res.scalars().all())

    if not draws:
        text = "<b>🎁 سحوباتي</b>\n\nما أنشأت أي سحب بعد.\nاضغط «➕ إنشاء سحب» للبدء."
    else:
        lines = ["<b>🎁 آخر سحوباتك</b>", ""]
        for d in draws:
            n = await count_participants(session, d.id)
            status = "🟢 نشط" if d.status == "active" else "🔴 منتهي"
            lines.append(f"• <code>{d.token}</code> — {status} — 👥 {n}")
        lines += ["", "للتحقق من أي سحب: <code>/verify الرمز</code>"]
        text = "\n".join(lines)

    if cb.message:
        await cb.message.edit_text(text, reply_markup=main_menu())
    await cb.answer()


@router.message(Command("help"))
async def help_cmd(message: Message, state: FSMContext) -> None:
    await state.clear()
    await message.answer(WELCOME, reply_markup=main_menu())
