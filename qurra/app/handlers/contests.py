from __future__ import annotations

import datetime as dt

from aiogram import Bot, F, Router
from aiogram.exceptions import TelegramBadRequest
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, Message
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db import Contest, Vote, ensure_chat, ensure_user, get_contest, utcnow
from app.keyboards import chat_picker_kb, vote_kb
from app.services.chatpick import list_admin_chats, resolve_chat
from app.services.contest import finish_contest, refresh_contest_message, total_votes
from app.services.draw import hash_seed, new_seed, new_token
from app.services.perms import check_admin

router = Router(name="contests")


class NewContest(StatesGroup):
    chat = State()
    chat_manual = State()
    question = State()
    options = State()
    winners = State()
    duration = State()


async def _ask_chat(target: Message | CallbackQuery, session: AsyncSession, bot: Bot) -> None:
    chats = await list_admin_chats(session, bot, target.from_user.id)
    text = (
        "🗳 <b>مسابقة تصويت</b>\n\n"
        "١) <b>أرسل رسالة مقلّدة (Forward)</b> من القناة أو المجموعة التي تريد النشر فيها\n"
        "   — أو أرسل <code>@username</code> / رابط <code>t.me/...</code> / الآيدي.\n\n"
        "٢) بعدها: السؤال ← الخيارات ← عدد الخيارات الفائزة ← مدة التصويت.\n\n"
        "⚠️ البوت لازم يكون <b>مشرفًا</b> في المحادثة وأنت أيضًا مشرف."
    )
    kb = chat_picker_kb(chats, "cc")
    if isinstance(target, CallbackQuery):
        if target.message:
            await target.message.edit_text(text, reply_markup=kb)
    else:
        await target.answer(text, reply_markup=kb)


@router.callback_query(F.data == "contest:new")
async def contest_new(
    cb: CallbackQuery, state: FSMContext, session: AsyncSession, bot: Bot
) -> None:
    await state.clear()
    if cb.message is None:
        await cb.answer()
        return
    await state.set_state(NewContest.chat)
    await _ask_chat(cb, session, bot)
    await cb.answer()


@router.callback_query(F.data.startswith("cc:"), NewContest.chat)
async def contest_pick_chat(cb: CallbackQuery, state: FSMContext, bot: Bot) -> None:
    raw = cb.data.split(":", 1)[1]

    if raw == "manual":
        await state.set_state(NewContest.chat_manual)
        if cb.message:
            await cb.message.edit_text(
                "✍️ أرسل معرّف المحادثة:\n"
                "• <code>@username</code>\n"
                "• أو رابط <code>https://t.me/username</code>\n"
                "• أو الآيدي <code>-100...</code>"
            )
        await cb.answer()
        return

    chat_id = int(raw)
    ok, err = await check_admin(bot, chat_id, cb.from_user.id)
    if not ok:
        await cb.answer(err, show_alert=True)
        return

    await state.update_data(chat_id=chat_id)
    await state.set_state(NewContest.question)
    if cb.message:
        await cb.message.edit_text("❓ أرسل نص سؤال المسابقة.")
    await cb.answer()


@router.message(NewContest.chat)
@router.message(NewContest.chat_manual)
async def contest_manual_chat(
    message: Message, state: FSMContext, bot: Bot, session: AsyncSession
) -> None:
    chat = message.forward_from_chat
    if chat is None:
        origin = getattr(message, "forward_origin", None)
        if origin is not None:
            chat = getattr(origin, "chat", None) or getattr(origin, "sender_chat", None)

    if chat is None:
        raw = (message.text or "").strip()
        if not raw:
            await message.answer(
                "📨 قلّد رسالة من القناة/المجموعة، أو أرسل <code>@username</code> أو رابطًا أو آيدي."
            )
            return
        chat = await resolve_chat(bot, raw)

    if chat is None:
        await message.answer("ما قدرت أجد هذه المحادثة. تأكد من المعرّف أو الرابط.")
        return

    ok, err = await check_admin(bot, chat.id, message.from_user.id)
    if not ok:
        await message.answer(err)
        return

    await ensure_chat(session, chat)
    await session.commit()
    await state.update_data(chat_id=chat.id)
    await state.set_state(NewContest.question)
    await message.answer(
        f"✅ تم اختيار: <b>{chat.title or chat.id}</b>\n\n"
        "❓ أرسل نص سؤال المسابقة."
    )


@router.message(NewContest.question, F.text)
async def contest_question(message: Message, state: FSMContext) -> None:
    question = (message.text or "").strip()
    if not 3 <= len(question) <= 300:
        await message.answer("نص السؤال لازم يكون بين 3 و 300 حرف.")
        return
    await state.update_data(question=question)
    await state.set_state(NewContest.options)
    await message.answer(
        "📋 أرسل خيارات التصويت، <b>كل خيار في سطر</b>.\n\n"
        "مثال:\n"
        "<code>الخيار الأول\nالخيار الثاني\nالخيار الثالث</code>\n\n"
        "من 2 إلى 10 خيارات."
    )


@router.message(NewContest.options, F.text)
async def contest_options(message: Message, state: FSMContext) -> None:
    options = [line.strip() for line in (message.text or "").splitlines() if line.strip()]
    if not 2 <= len(options) <= 10:
        await message.answer("لازم ترسل من 2 إلى 10 خيارات، كل خيار في سطر.")
        return
    if any(len(opt) > 60 for opt in options):
        await message.answer("كل خيار لازم يكون 60 حرفًا أو أقل.")
        return

    await state.update_data(options=options)
    await state.set_state(NewContest.winners)
    await message.answer(
        "🏆 كم <b>خيارًا فائزًا</b> تريد؟\n"
        "الفائز هو صاحب <b>أعلى عدد أصوات</b>.\n"
        "أرسل رقمًا من <b>1</b> إلى <b>10</b>."
    )


@router.message(NewContest.winners, F.text)
async def contest_winners(message: Message, state: FSMContext) -> None:
    try:
        count = int((message.text or "").strip())
        if not 1 <= count <= 10:
            raise ValueError
    except ValueError:
        await message.answer("أرسل رقمًا صحيحًا بين 1 و 10.")
        return

    await state.update_data(winners=count)
    await state.set_state(NewContest.duration)
    await message.answer(
        "⏳ كم دقيقة يستمر التصويت؟\n"
        "أرسل <b>0</b> إذا تريد إنهاءه يدويًا بزر «إنهاء التصويت»."
    )


@router.message(NewContest.duration, F.text)
async def contest_duration(
    message: Message, state: FSMContext, session: AsyncSession, bot: Bot
) -> None:
    try:
        minutes = int((message.text or "").strip())
        if not 0 <= minutes <= 10080:
            raise ValueError
    except ValueError:
        await message.answer("أرسل عدد دقائق صحيحًا (0 إلى 10080).")
        return

    data = await state.get_data()
    await state.clear()

    chat_id = int(data["chat_id"])
    seed = new_seed()
    contest = Contest(
        token=new_token(),
        chat_id=chat_id,
        creator_id=message.from_user.id,
        question=data["question"],
        options=data["options"],
        winners_count=int(data["winners"]),
        status="active",
        seed=seed,
        seed_hash=hash_seed(seed),
        ends_at=utcnow() + dt.timedelta(minutes=minutes) if minutes else None,
    )
    session.add(contest)
    try:
        chat = await bot.get_chat(chat_id)
        await ensure_chat(session, chat)
    except TelegramBadRequest:
        pass
    await session.commit()

    text = (
        f"🗳 <b>{contest.question}</b>\n\n"
        + "\n".join(f"{i + 1}️⃣ {opt}" for i, opt in enumerate(contest.options))
        + "\n\n👥 عدد المصوّتين: <b>0</b>\n\nصوّت من الأزرار أدناه 👇"
    )
    try:
        msg = await bot.send_message(
            chat_id, text, reply_markup=vote_kb(contest.token, contest.options)
        )
    except TelegramBadRequest as exc:
        await message.answer(f"❌ تعذر النشر في المحادثة: {exc.message}")
        return

    contest.message_id = msg.message_id
    await session.commit()

    await message.answer(
        "✅ <b>تم نشر مسابقة التصويت</b>\n\n"
        f"🔑 الرمز: <code>{contest.token}</code>\n"
        + (f"⏳ تنتهي بعد: <b>{minutes}</b> دقيقة\n" if minutes else "⏹ تُنهى يدويًا بزر «إنهاء التصويت»\n")
        + "🏆 الفائز: <b>الخيار الأكثر أصواتًا</b>\n\n"
        "صوّت من الرسالة المنشورة في المحادثة."
    )


@router.callback_query(F.data.startswith("vote:"))
async def cast_vote(cb: CallbackQuery, session: AsyncSession, bot: Bot) -> None:
    _, token, raw_idx = cb.data.split(":")
    contest = await get_contest(session, token)

    if contest is None or contest.status != "active":
        await cb.answer("انتهى هذا التصويت", show_alert=True)
        return

    idx = int(raw_idx)
    if not 0 <= idx < len(contest.options or []):
        await cb.answer("خيار غير صالح", show_alert=True)
        return

    await ensure_user(session, cb.from_user)
    res = await session.execute(
        select(Vote).where(
            Vote.contest_id == contest.id,
            Vote.user_id == cb.from_user.id,
        )
    )
    vote = res.scalar_one_or_none()
    if vote is None:
        session.add(
            Vote(contest_id=contest.id, user_id=cb.from_user.id, option_index=idx)
        )
    else:
        vote.option_index = idx

    await session.commit()
    await cb.answer("✅ تم تسجيل صوتك")
    await refresh_contest_message(bot, session, contest)


@router.callback_query(F.data.startswith("cstop:"))
async def stop_contest(cb: CallbackQuery, session: AsyncSession, bot: Bot) -> None:
    token = cb.data.split(":", 1)[1]
    contest = await get_contest(session, token)

    if contest is None:
        await cb.answer("المسابقة غير موجودة", show_alert=True)
        return
    if contest.creator_id != cb.from_user.id:
        await cb.answer("فقط منشئ المسابقة يقدر ينهيها", show_alert=True)
        return
    if contest.status != "active":
        await cb.answer("هذه المسابقة منتهية بالفعل", show_alert=True)
        return
    if await total_votes(session, contest) == 0:
        await cb.answer("لا يوجد مصوّتون بعد", show_alert=True)
        return

    winners = await finish_contest(bot, session, contest)
    if winners:
        await cb.answer("تم إنهاء التصويت وإعلان الأكثر أصواتًا ✅")
    else:
        await cb.answer("لا يوجد مصوّتون بعد", show_alert=True)
