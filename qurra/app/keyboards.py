from __future__ import annotations

from aiogram.types import InlineKeyboardMarkup
from aiogram.utils.keyboard import InlineKeyboardBuilder

from app.config import settings


def main_menu() -> InlineKeyboardMarkup:
    kb = InlineKeyboardBuilder()
    kb.button(text="🎲 الروليت السريع", callback_data="quick:new")
    kb.button(text="➕ إنشاء سحب", callback_data="draw:new")
    kb.button(text="🗳 مسابقة تصويت", callback_data="contest:new")
    kb.button(text="🎁 سحوباتي", callback_data="mydraws")
    kb.button(text="🎮 الألعاب", callback_data="games")
    kb.button(text="📊 الإحصائيات", callback_data="stats")
    kb.button(text="🔐 تحقق من سحب", callback_data="verify:help")
    kb.button(text="📜 الشروط والأحكام", callback_data="terms")
    kb.button(text="🔒 الخصوصية", callback_data="privacy")
    kb.button(text="🛠 الدعم الفني", url=settings.support_url)
    kb.adjust(2, 2, 2, 2, 2)
    return kb.as_markup()


def chat_picker_kb(chats: list, prefix: str) -> InlineKeyboardMarkup:
    """قائمة المحادثات المتاحة + إدخال يدوي + رجوع."""
    kb = InlineKeyboardBuilder()
    for chat in chats:
        title = (chat.title or chat.username or str(chat.id))[:32]
        icon = "📢" if chat.type == "channel" else "👥"
        kb.button(text=f"{icon} {title}", callback_data=f"{prefix}:{chat.id}")
    kb.button(text="✍️ إدخال رابط/معرّف يدويًا", callback_data=f"{prefix}:manual")
    kb.button(text="🔙 رجوع", callback_data="home")
    kb.adjust(1)
    return kb.as_markup()


def draw_kb(token: str, ended: bool = False) -> InlineKeyboardMarkup:
    kb = InlineKeyboardBuilder()
    if not ended:
        kb.button(text="⊕ الانضمام إلى السحب", callback_data=f"j:{token}")
        kb.button(text="🏁 إنهاء السحب", callback_data=f"end:{token}")
    kb.button(text="🔗 مشاركة السحب", callback_data=f"share:{token}")
    kb.adjust(2, 1)
    return kb.as_markup()


def quick_kb(
    token: str, ended: bool = False, target: int | None = None, count: int = 0
) -> InlineKeyboardMarkup:
    """أزرار الروليت السريع.

    - أثناء الجمع: «انضمام» + «إيقاف والسحب»
    - عند اكتمال العدد: «سحب الفائز» فقط (يختفي زر الإيقاف)
    """
    kb = InlineKeyboardBuilder()
    if not ended:
        if target and count >= int(target):
            kb.button(text="🎯 سحب الفائز", callback_data=f"qs:{token}")
        else:
            kb.button(text="⊕ انضمام", callback_data=f"j:{token}")
            kb.button(text="⏹ إيقاف والسحب", callback_data=f"qs:{token}")
    kb.adjust(2)
    return kb.as_markup()


def vote_kb(token: str, options: list[str], ended: bool = False) -> InlineKeyboardMarkup:
    kb = InlineKeyboardBuilder()
    if not ended:
        for i, opt in enumerate(options):
            kb.button(text=f"{i + 1}️⃣ {opt[:45]}", callback_data=f"vote:{token}:{i}")
        kb.button(text="🏁 إنهاء التصويت", callback_data=f"cstop:{token}")
    kb.adjust(1)
    return kb.as_markup()


def settings_kb(s: dict) -> InlineKeyboardMarkup:
    on, off = "✅", "✖️"
    kb = InlineKeyboardBuilder()
    kb.button(text=f"منع الرشق {on if s.get('captcha') else off}", callback_data="ds:captcha")
    kb.button(text=f"سحب تلقائي {on if s.get('auto') else off}", callback_data="ds:auto")
    kb.button(text=f"بريميوم فقط {on if s.get('premium_only') else off}", callback_data="ds:premium_only")
    kb.button(text=f"نظام التذاكر {on if s.get('tickets') else off}", callback_data="ds:tickets")
    kb.button(text=f"إخفاء العدد {on if s.get('hide_count') else off}", callback_data="ds:hide_count")
    kb.button(text=f"إشعار الانضمام {on if s.get('notify') else off}", callback_data="ds:notify")
    kb.button(text="التالي ✅", callback_data="ds:next")
    kb.adjust(2, 2, 2, 1)
    return kb.as_markup()


def condition_kb() -> InlineKeyboardMarkup:
    kb = InlineKeyboardBuilder()
    kb.button(text="📢 اشتراك قناة", callback_data="dc:channel")
    kb.button(text="⏭ تخطي", callback_data="dc:skip")
    kb.adjust(1)
    return kb.as_markup()


def confirm_kb() -> InlineKeyboardMarkup:
    kb = InlineKeyboardBuilder()
    kb.button(text="✅ نشر السحب", callback_data="dc:publish")
    kb.button(text="❌ إلغاء", callback_data="dc:cancel")
    kb.adjust(1)
    return kb.as_markup()


def captcha_kb(token: str, options: list[int]) -> InlineKeyboardMarkup:
    kb = InlineKeyboardBuilder()
    for opt in options:
        kb.button(text=str(opt), callback_data=f"cap:{token}:{opt}")
    kb.adjust(4)
    return kb.as_markup()


def games_kb() -> InlineKeyboardMarkup:
    kb = InlineKeyboardBuilder()
    kb.button(text="✊ حجرة ورقة مقص", callback_data="g:rps")
    kb.button(text="🎲 النرد", callback_data="g:dice")
    kb.button(text="🔢 خمّن الرقم", callback_data="g:num")
    kb.button(text="🔙 رجوع", callback_data="home")
    kb.adjust(1)
    return kb.as_markup()


def rps_kb() -> InlineKeyboardMarkup:
    kb = InlineKeyboardBuilder()
    kb.button(text="✊ حجرة", callback_data="rps:rock")
    kb.button(text="📄 ورقة", callback_data="rps:paper")
    kb.button(text="✂️ مقص", callback_data="rps:scissors")
    kb.button(text="🔙 رجوع", callback_data="games")
    kb.adjust(3, 1)
    return kb.as_markup()


def num_kb() -> InlineKeyboardMarkup:
    kb = InlineKeyboardBuilder()
    for n in range(1, 6):
        kb.button(text=str(n), callback_data=f"num:{n}")
    kb.button(text="🔙 رجوع", callback_data="games")
    kb.adjust(5, 1)
    return kb.as_markup()
