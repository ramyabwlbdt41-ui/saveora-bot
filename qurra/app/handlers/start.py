from __future__ import annotations

from aiogram import F, Router
from aiogram.filters import Command, CommandStart
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message
from sqlalchemy.ext.asyncio import AsyncSession

from app.db import get_contest, get_draw
from app.keyboards import captcha_kb, draw_kb, main_menu, quick_kb
from app.services import captcha
from app.services.engine import count_participants, draw_text
from app.texts import WELCOME

router = Router(name="start")


@router.message(CommandStart())
async def cmd_start(message: Message, state: FSMContext, session: AsyncSession) -> None:
    await state.clear()

    parts = (message.text or "").split(maxsplit=1)
    payload = parts[1].strip() if len(parts) > 1 else ""

    if payload.startswith("d_"):
        draw = await get_draw(session, payload[2:])
        if draw is not None:
            text = await draw_text(session, draw)
            ended = draw.status != "active"
            if draw.mode == "quick":
                count = await count_participants(session, draw.id)
                target = (draw.settings or {}).get("quick_target")
                kb = quick_kb(draw.token, ended, target, count)
            else:
                kb = draw_kb(draw.token, ended)
            await message.answer(text, reply_markup=kb)
            return

    if payload.startswith("cap_"):
        token = payload[4:]
        draw = await get_draw(session, token)
        if draw is None or draw.status != "active":
            await message.answer("انتهى هذا السحب أو غير موجود.")
            return
        (a, b), options = captcha.issue(message.from_user.id, token)
        await message.answer(
            "🔐 <b>تحقق أنك إنسان</b>\n\n"
            f"كم ناتج <b>{a} + {b}</b>؟\n\n"
            "بعد الإجابة الصحيحة تُسجَّل مشاركتك في السحب.",
            reply_markup=captcha_kb(token, options),
        )
        return

    if payload.startswith("c_"):
        contest = await get_contest(session, payload[2:])
        if contest is not None:
            await message.answer(
                f"🗳 <b>مسابقة تصويت</b>\n\n{contest.question}\n\n"
                "صوّت من الرسالة المنشورة في المحادثة 👇"
            )
            return

    await message.answer(WELCOME, reply_markup=main_menu())


@router.callback_query(F.data == "home")
async def go_home(cb: CallbackQuery, state: FSMContext) -> None:
    await state.clear()
    if cb.message:
        await cb.message.edit_text(WELCOME, reply_markup=main_menu())
    await cb.answer()


@router.message(Command("cancel"))
async def cancel_cmd(message: Message, state: FSMContext) -> None:
    await state.clear()
    await message.answer("تم الإلغاء. اختر من القائمة 👇", reply_markup=main_menu())
