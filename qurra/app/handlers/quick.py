from __future__ import annotations

from aiogram import Bot, F, Router
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, Message
from sqlalchemy.ext.asyncio import AsyncSession

from app.db import Draw, ensure_chat, get_draw
from app.keyboards import chat_picker_kb, quick_kb
from app.services.chatpick import list_admin_chats, resolve_chat
from app.services.draw import hash_seed, new_seed, new_token
from app.services.engine import count_participants, draw_text, finish_draw
from app.services.perms import check_admin

router = Router(name="quick")

QUICK_DEFAULTS = {
    # التحقق يتم في الخاص دائمًا (لا يُنشر أي شيء في القناة)
    "captcha": True,
    "auto": False,
    "premium_only": False,
    "tickets": False,
    "hide_count": False,
    "notify": False,
}


class Quick(StatesGroup):
    chat = State()
    chat_manual = State()
    count = State()


def _chat_link(chat, message_id: int) -> str | None:
    username = getattr(chat, "username", None)
    if username:
        return f"https://t.me/{username}/{message_id}"
    raw = str(getattr(chat, "id", ""))
    if raw.startswith("-100"):
        return f"https://t.me/c/{raw[4:]}/{message_id}"
    return None


async def _ask_chat(target: Message | CallbackQuery, session: AsyncSession, bot: Bot) -> None:
    chats = await list_admin_chats(session, bot, target.from_user.id)
    text = (
        "🎲 <b>روليت سريع</b>\n\n"
        "١) <b>أرسل رسالة مقلّدة (Forward)</b> من القناة أو المجموعة التي تريد النشر فيها\n"
        "   — أو أرسل <code>@username</code> / رابط <code>t.me/...</code> / الآيدي.\n\n"
        "٢) بعدها أرسل عدد المشاركين المطلوب.\n\n"
        "⚠️ البوت لازم يكون <b>مشرفًا</b> في المحادثة وأنت أيضًا مشرف."
    )
    kb = chat_picker_kb(chats, "qc")
    if isinstance(target, CallbackQuery):
        if target.message:
            await target.message.edit_text(text, reply_markup=kb)
    else:
        await target.answer(text, reply_markup=kb)


async def _accept_chat(
    message: Message, state: FSMContext, bot: Bot, session: AsyncSession, chat
) -> None:
    ok, err = await check_admin(bot, chat.id, message.from_user.id)
    if not ok:
        await message.answer(err)
        return

    await ensure_chat(session, chat)
    await session.commit()
    await state.update_data(chat_id=chat.id, chat_title=chat.title or str(chat.id))
    await state.set_state(Quick.count)
    await message.answer(
        f"✅ تم اختيار: <b>{chat.title or chat.id}</b>\n\n"
        "🔢 أرسل عدد المشاركين المطلوب (من 2 إلى 1000)."
    )


@router.callback_query(F.data == "quick:new")
async def quick_new(cb: CallbackQuery, state: FSMContext, session: AsyncSession, bot: Bot) -> None:
    await state.clear()
    if cb.message is None:
        await cb.answer()
        return
    await state.set_state(Quick.chat)
    await _ask_chat(cb, session, bot)
    await cb.answer()


@router.callback_query(F.data.startswith("qc:"), Quick.chat)
async def quick_pick_chat(cb: CallbackQuery, state: FSMContext, bot: Bot) -> None:
    raw = cb.data.split(":", 1)[1]

    if raw == "manual":
        await state.set_state(Quick.chat_manual)
        if cb.message:
            await cb.message.edit_text(
                "✍️ أرسل معرّف المحادثة:\n"
                "• <code>@username</code>\n"
                "• أو رابط <code>https://t.me/username</code>\n"
                "• أو الآيدي <code>-100...</code>\n\n"
                "أو <b>قلّد رسالة</b> من المحادثة نفسها."
            )
        await cb.answer()
        return

    chat_id = int(raw)
    ok, err = await check_admin(bot, chat_id, cb.from_user.id)
    if not ok:
        await cb.answer(err, show_alert=True)
        return

    await state.update_data(chat_id=chat_id)
    await state.set_state(Quick.count)
    if cb.message:
        await cb.message.edit_text("🔢 أرسل عدد المشاركين المطلوب (من 2 إلى 1000).")
    await cb.answer()


@router.message(Quick.chat)
@router.message(Quick.chat_manual)
async def quick_manual_chat(
    message: Message, state: FSMContext, bot: Bot, session: AsyncSession
) -> None:
    """يقبل رسالة مقلّدة من القناة/المجموعة، أو @username / رابط / آيدي."""
    forwarded = message.forward_from_chat
    if forwarded is None:
        origin = getattr(message, "forward_origin", None)
        if origin is not None:
            forwarded = getattr(origin, "chat", None) or getattr(origin, "sender_chat", None)

    if forwarded is not None:
        await _accept_chat(message, state, bot, session, forwarded)
        return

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

    await _accept_chat(message, state, bot, session, chat)


@router.message(Quick.count, F.text)
async def quick_count(message: Message, state: FSMContext, session: AsyncSession, bot: Bot) -> None:
    try:
        target = int((message.text or "").strip())
        if not 2 <= target <= 1000:
            raise ValueError
    except ValueError:
        await message.answer("أرسل رقمًا صحيحًا بين 2 و 1000.")
        return

    data = await state.get_data()
    chat_id = int(data["chat_id"])
    await state.clear()

    seed = new_seed()
    draw = Draw(
        token=new_token(),
        chat_id=chat_id,
        creator_id=message.from_user.id,
        mode="quick",
        title="روليت سريع",
        winners_count=1,
        status="active",
        seed=seed,
        seed_hash=hash_seed(seed),
        settings={**QUICK_DEFAULTS, "quick_target": target},
    )
    session.add(draw)

    chat = None
    try:
        chat = await bot.get_chat(chat_id)
        await ensure_chat(session, chat)
    except Exception:  # noqa: BLE001
        pass
    await session.commit()

    text = await draw_text(session, draw)
    try:
        msg = await bot.send_message(
            chat_id, text, reply_markup=quick_kb(draw.token, target=target, count=0)
        )
    except Exception as exc:  # noqa: BLE001
        await message.answer(f"❌ تعذر النشر في المحادثة: {exc}")
        return

    draw.message_id = msg.message_id
    await session.commit()

    link = _chat_link(chat, msg.message_id) if chat is not None else None
    lines = [
        "✅ <b>تم نشر الروليت</b>",
        "",
        f"👥 الهدف: <b>{target}</b> مشاركًا",
        f"🔑 الرمز: <code>{draw.token}</code>",
        "",
        "• زر <b>⊕ انضمام</b> للمشاركين (التحقق يصير في الخاص)",
        "• زر <b>⏹ إيقاف والسحب</b> ينهي الروليت فورًا ويختار الفائز",
        "• عند اكتمال العدد يختفي الإيقاف ويظهر زر <b>🎯 سحب الفائز</b>",
    ]
    if link:
        lines += ["", f'<a href="{link}">🔗 فتح الرسالة في المحادثة</a>']
    await message.answer("\n".join(lines))


@router.callback_query(F.data.startswith("qs:"))
async def quick_stop(cb: CallbackQuery, session: AsyncSession, bot: Bot) -> None:
    token = cb.data.split(":", 1)[1]
    draw = await get_draw(session, token)

    if draw is None:
        await cb.answer("الروليت غير موجود", show_alert=True)
        return
    if draw.creator_id != cb.from_user.id:
        await cb.answer("فقط منشئ الروليت يقدر يوقفه", show_alert=True)
        return
    if draw.status != "active":
        await cb.answer("هذا الروليت منتهي بالفعل", show_alert=True)
        return

    if await count_participants(session, draw.id) == 0:
        await cb.answer("لا يوجد مشاركون بعد", show_alert=True)
        return

    winners = await finish_draw(bot, session, draw)
    if winners:
        await cb.answer("تم السحب واختيار الفائز ✅")
    else:
        await cb.answer("لا يوجد مشاركون بعد", show_alert=True)


@router.callback_query(F.data.startswith("qp:"))
async def quick_pick(cb: CallbackQuery, session: AsyncSession, bot: Bot) -> None:
    """توافقية مع الروليتات القديمة (زر اختيار الفائز)."""
    token = cb.data.split(":", 1)[1]
    draw = await get_draw(session, token)

    if draw is None:
        await cb.answer("السحب غير موجود", show_alert=True)
        return
    if draw.creator_id != cb.from_user.id:
        await cb.answer("فقط منشئ السحب يقدر يختار الفائز", show_alert=True)
        return
    if draw.status != "active":
        await cb.answer("هذا السحب منتهي بالفعل", show_alert=True)
        return

    winners = await finish_draw(bot, session, draw)
    if winners:
        await cb.answer("تم اختيار الفائز ✅")
    else:
        await cb.answer("لا يوجد مشاركون بعد", show_alert=True)


@router.callback_query(F.data.startswith("end:"))
async def end_draw(cb: CallbackQuery, session: AsyncSession, bot: Bot) -> None:
    token = cb.data.split(":", 1)[1]
    draw = await get_draw(session, token)

    if draw is None:
        await cb.answer("السحب غير موجود", show_alert=True)
        return
    if draw.creator_id != cb.from_user.id:
        await cb.answer("فقط منشئ السحب يقدر ينهيه", show_alert=True)
        return
    if draw.status != "active":
        await cb.answer("هذا السحب منتهي بالفعل", show_alert=True)
        return

    winners = await finish_draw(bot, session, draw)
    if winners:
        await cb.answer("تم إنهاء السحب ✅")
    else:
        await cb.answer("لا يوجد مشاركون بعد", show_alert=True)


@router.callback_query(F.data.startswith("share:"))
async def share_draw(cb: CallbackQuery, bot: Bot) -> None:
    token = cb.data.split(":", 1)[1]
    me = await bot.me()
    link = f"https://t.me/{me.username}?start=d_{token}"
    await cb.answer()
    if cb.message:
        await cb.message.answer(f"🔗 رابط المشاركة:\n<code>{link}</code>")
