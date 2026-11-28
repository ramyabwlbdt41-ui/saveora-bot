from __future__ import annotations

import datetime as dt

from aiogram import Bot, F, Router
from aiogram.exceptions import TelegramBadRequest
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, Message
from sqlalchemy.ext.asyncio import AsyncSession

from app.db import Draw, ensure_chat, utcnow
from app.keyboards import condition_kb, confirm_kb, draw_kb, settings_kb
from app.services.draw import hash_seed, new_seed, new_token
from app.services.engine import draw_text
from app.texts import CREATE_INTRO, SETTINGS_INTRO

router = Router(name="create")

DEFAULT_SETTINGS = {
    "captcha": True,
    "auto": True,
    "premium_only": False,
    "tickets": False,
    "hide_count": False,
    "notify": True,
}


class NewDraw(StatesGroup):
    chat = State()
    text = State()
    winners = State()
    condition = State()
    settings = State()
    confirm = State()


async def check_permissions(bot: Bot, chat_id: int, user_id: int) -> tuple[bool, str]:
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


async def send_settings(message: Message, state: FSMContext) -> None:
    data = await state.get_data()
    s = data.get("settings") or dict(DEFAULT_SETTINGS)
    await state.update_data(settings=s)
    await state.set_state(NewDraw.settings)
    await message.answer(SETTINGS_INTRO, reply_markup=settings_kb(s))


@router.callback_query(F.data == "draw:new")
async def start_create(cb: CallbackQuery, state: FSMContext, bot: Bot) -> None:
    await state.clear()
    if cb.message is None:
        await cb.answer()
        return

    chat = cb.message.chat
    if chat.type in ("group", "supergroup", "channel"):
        ok, err = await check_permissions(bot, chat.id, cb.from_user.id)
        if not ok:
            await cb.answer(err, show_alert=True)
            return
        await state.update_data(chat_id=chat.id, chat_title=chat.title or str(chat.id))
        await state.set_state(NewDraw.text)
        await cb.message.answer(CREATE_INTRO)
    else:
        await state.set_state(NewDraw.chat)
        await cb.message.answer(
            "<b>➕ إنشاء سحب جديد</b>\n\n"
            "أرسل معرف القناة/المجموعة (<code>@username</code>) أو آيديها (<code>-100...</code>).\n\n"
            "تأكد أنك مشرف، وأن البوت مضاف كمشرف أيضًا."
        )
    await cb.answer()


@router.message(NewDraw.chat)
async def got_chat(message: Message, state: FSMContext, bot: Bot) -> None:
    chat = message.forward_from_chat
    if chat is None:
        origin = getattr(message, "forward_origin", None)
        if origin is not None:
            chat = getattr(origin, "chat", None) or getattr(origin, "sender_chat", None)

    if chat is None:
        raw = (message.text or "").strip()
        if not raw:
            await message.answer(
                "📨 قلّد رسالة من القناة/المجموعة، أو أرسل <code>@username</code> أو الآيدي."
            )
            return
        try:
            chat = await bot.get_chat(raw)
        except TelegramBadRequest:
            await message.answer("ما قدرت أجد هذه القناة. تأكد من المعرف أو الآيدي.")
            return

    ok, err = await check_permissions(bot, chat.id, message.from_user.id)
    if not ok:
        await message.answer(err)
        return

    await state.update_data(chat_id=chat.id, chat_title=chat.title or str(chat.id))
    await state.set_state(NewDraw.text)
    await message.answer(CREATE_INTRO)


@router.message(NewDraw.text, F.text)
async def got_text(message: Message, state: FSMContext) -> None:
    await state.update_data(
        text=message.html_text,
        plain=(message.text or "")[:120],
    )
    await state.set_state(NewDraw.winners)
    await message.answer("كم عدد الفائزين؟ أرسل رقمًا من <b>1</b> إلى <b>50</b>.")


@router.message(NewDraw.winners, F.text)
async def got_winners(message: Message, state: FSMContext) -> None:
    try:
        count = int((message.text or "").strip())
        if not 1 <= count <= 50:
            raise ValueError
    except ValueError:
        await message.answer("أرسل رقمًا صحيحًا بين 1 و 50.")
        return

    await state.update_data(winners=count)
    await state.set_state(NewDraw.condition)
    await message.answer(
        "<b>شرط المشاركة</b>\n\nهل تريد إلزام المشاركين بالاشتراك في قناة معينة؟",
        reply_markup=condition_kb(),
    )


@router.callback_query(F.data == "dc:channel", NewDraw.condition)
async def cond_channel(cb: CallbackQuery, state: FSMContext) -> None:
    await state.update_data(need_channel=True)
    if cb.message:
        await cb.message.edit_text(
            "أرسل معرف القناة المطلوبة (مثال: <code>@mychannel</code>).\n"
            "لازم يكون البوت عضوًا فيها حتى يقدر يتحقق من الاشتراك."
        )
    await cb.answer()


@router.callback_query(F.data == "dc:skip", NewDraw.condition)
async def cond_skip(cb: CallbackQuery, state: FSMContext) -> None:
    await cb.answer()
    if cb.message:
        await send_settings(cb.message, state)


@router.message(NewDraw.condition, F.text)
async def cond_text(message: Message, state: FSMContext, bot: Bot) -> None:
    raw = (message.text or "").strip()
    try:
        chat = await bot.get_chat(raw)
    except TelegramBadRequest:
        await message.answer("معرف غير صالح. جرّب مثلًا <code>@mychannel</code>.")
        return

    await state.update_data(
        required_channel=chat.id,
        required_channel_username=chat.username,
    )
    await send_settings(message, state)


@router.callback_query(F.data.startswith("ds:"), NewDraw.settings)
async def toggle_setting(cb: CallbackQuery, state: FSMContext) -> None:
    key = cb.data.split(":", 1)[1]
    data = await state.get_data()
    s = data.get("settings") or dict(DEFAULT_SETTINGS)

    if key == "next":
        await state.set_state(NewDraw.confirm)
        summary = (
            "<b>مراجعة السحب</b>\n\n"
            f"👥 القناة: <b>{data.get('chat_title')}</b>\n"
            f"🏆 عدد الفائزين: <b>{data.get('winners')}</b>\n"
            f"📢 شرط قناة: <b>{data.get('required_channel_username') or 'لا يوجد'}</b>\n"
            f"🛡 منع الرشق: <b>{'✅' if s.get('captcha') else '✖️'}</b>\n"
            f"⏱ سحب تلقائي: <b>{'✅' if s.get('auto') else '✖️'}</b>\n"
            f"⭐ بريميوم فقط: <b>{'✅' if s.get('premium_only') else '✖️'}</b>\n"
            f"🎟 نظام التذاكر: <b>{'✅' if s.get('tickets') else '✖️'}</b>\n\n"
            "اضغط «نشر السحب» للتأكيد."
        )
        if cb.message:
            await cb.message.edit_text(summary, reply_markup=confirm_kb())
        await cb.answer()
        return

    if key in s:
        s[key] = not bool(s[key])
        await state.update_data(settings=s)
        if cb.message:
            await cb.message.edit_reply_markup(reply_markup=settings_kb(s))
    await cb.answer()


@router.callback_query(F.data == "dc:cancel")
async def cancel_create(cb: CallbackQuery, state: FSMContext) -> None:
    await state.clear()
    if cb.message:
        await cb.message.edit_text("❌ تم إلغاء إنشاء السحب.")
    await cb.answer()


@router.callback_query(F.data == "dc:publish", NewDraw.confirm)
async def publish_draw(cb: CallbackQuery, state: FSMContext, session: AsyncSession, bot: Bot) -> None:
    data = await state.get_data()
    await state.clear()

    if cb.message is None:
        await cb.answer()
        return

    settings = dict(data.get("settings") or DEFAULT_SETTINGS)
    if data.get("required_channel"):
        settings["required_channel"] = data["required_channel"]
        settings["required_channel_username"] = data.get("required_channel_username")

    try:
        chat_obj = await bot.get_chat(data["chat_id"])
        await ensure_chat(session, chat_obj)
    except TelegramBadRequest:
        pass

    seed = new_seed()
    draw = Draw(
        token=new_token(),
        chat_id=data["chat_id"],
        creator_id=cb.from_user.id,
        mode="channel",
        title=(data.get("plain") or "سحب")[:120],
        description=data.get("text"),
        winners_count=int(data["winners"]),
        status="active",
        seed=seed,
        seed_hash=hash_seed(seed),
        settings=settings,
        ends_at=utcnow() + dt.timedelta(hours=24),
    )
    session.add(draw)
    await session.commit()

    text = await draw_text(session, draw)
    try:
        msg = await bot.send_message(draw.chat_id, text, reply_markup=draw_kb(draw.token))
    except TelegramBadRequest as exc:
        await cb.message.edit_text(f"❌ تعذر النشر: {exc.message}")
        await cb.answer()
        return

    draw.message_id = msg.message_id
    await session.commit()

    await cb.message.edit_text(
        "✅ <b>تم نشر السحب بنجاح</b>\n\n"
        f"🔑 رمز السحب: <code>{draw.token}</code>\n"
        f"🔐 للتحقق: <code>/verify {draw.token}</code>"
    )
    await cb.answer("تم النشر ✅")
