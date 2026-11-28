from __future__ import annotations

import random

from aiogram import Bot, F, Router
from aiogram.types import CallbackQuery
from sqlalchemy.ext.asyncio import AsyncSession

from app.db import User
from app.keyboards import games_kb, num_kb, rps_kb

router = Router(name="games")

CHOICES = {"rock": "✊ حجرة", "paper": "📄 ورقة", "scissors": "✂️ مقص"}
BEATS = {"rock": "scissors", "paper": "rock", "scissors": "paper"}

_number_targets: dict[int, int] = {}


async def _bump(session: AsyncSession, user_id: int, *, win: bool, points: int = 0) -> None:
    user = await session.get(User, user_id)
    if user is None:
        return
    if win:
        user.wins += 1
        user.points += points
    else:
        user.losses += 1
    await session.commit()


@router.callback_query(F.data == "games")
async def games_menu(cb: CallbackQuery) -> None:
    if cb.message:
        await cb.message.edit_text(
            "<b>🎮 الألعاب</b>\n\n"
            "اختر لعبة والتحدي مع البوت:",
            reply_markup=games_kb(),
        )
    await cb.answer()


@router.callback_query(F.data == "g:rps")
async def rps_menu(cb: CallbackQuery) -> None:
    if cb.message:
        await cb.message.edit_text(
            "<b>✊ حجرة ورقة مقص</b>\n\nاختر سلاحك:",
            reply_markup=rps_kb(),
        )
    await cb.answer()


@router.callback_query(F.data.startswith("rps:"))
async def rps_play(cb: CallbackQuery, session: AsyncSession) -> None:
    user_choice = cb.data.split(":", 1)[1]
    if user_choice not in CHOICES:
        await cb.answer()
        return

    bot_choice = random.choice(list(CHOICES))

    if user_choice == bot_choice:
        result = "🤝 <b>تعادل!</b>"
        await _bump(session, cb.from_user.id, win=False)
    elif BEATS[user_choice] == bot_choice:
        result = "🎉 <b>فزت!</b> +2 نقاط"
        await _bump(session, cb.from_user.id, win=True, points=2)
    else:
        result = "😅 <b>خسرت!</b>"
        await _bump(session, cb.from_user.id, win=False)

    if cb.message:
        await cb.message.edit_text(
            f"<b>✊ حجرة ورقة مقص</b>\n\n"
            f"أنت: {CHOICES[user_choice]}\n"
            f"البوت: {CHOICES[bot_choice]}\n\n"
            f"{result}",
            reply_markup=rps_kb(),
        )
    await cb.answer()


@router.callback_query(F.data == "g:dice")
async def dice_game(cb: CallbackQuery, session: AsyncSession, bot: Bot) -> None:
    if cb.message is None:
        await cb.answer()
        return

    chat_id = cb.message.chat.id
    mine = await bot.send_dice(chat_id, emoji="🎲")
    theirs = await bot.send_dice(chat_id, emoji="🎲")

    a = mine.dice.value if mine.dice else 0
    b = theirs.dice.value if theirs.dice else 0

    if a > b:
        result = "🎉 <b>فزت!</b> +3 نقاط"
        await _bump(session, cb.from_user.id, win=True, points=3)
    elif a < b:
        result = "😅 <b>خسرت!</b>"
        await _bump(session, cb.from_user.id, win=False)
    else:
        result = "🤝 <b>تعادل!</b>"
        await _bump(session, cb.from_user.id, win=False)

    await cb.message.answer(f"أنت {a} — البوت {b}\n{result}")
    await cb.answer()


@router.callback_query(F.data == "g:num")
async def num_menu(cb: CallbackQuery) -> None:
    _number_targets[cb.from_user.id] = random.randint(1, 5)
    if cb.message:
        await cb.message.edit_text(
            "<b>🔢 خمّن الرقم</b>\n\n"
            "اخترت رقمًا من 1 إلى 5 — خمّن:",
            reply_markup=num_kb(),
        )
    await cb.answer()


@router.callback_query(F.data.startswith("num:"))
async def num_play(cb: CallbackQuery, session: AsyncSession) -> None:
    guess = int(cb.data.split(":", 1)[1])
    target = _number_targets.pop(cb.from_user.id, None)

    if target is None:
        await cb.answer("اضغط «خمّن الرقم» للبدء من جديد", show_alert=True)
        return

    if guess == target:
        text = f"🎉 <b>صح!</b> الرقم كان {target} — +1 نقطة"
        await _bump(session, cb.from_user.id, win=True, points=1)
    else:
        text = f"❌ خطأ — الرقم كان <b>{target}</b>"
        await _bump(session, cb.from_user.id, win=False)

    if cb.message:
        await cb.message.edit_text(
            f"<b>🔢 خمّن الرقم</b>\n\n{text}",
            reply_markup=num_kb(),
        )
    await cb.answer()
