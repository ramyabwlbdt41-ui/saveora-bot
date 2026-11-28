from __future__ import annotations

import logging

from aiogram.exceptions import TelegramBadRequest
from aiogram.types import CallbackQuery

log = logging.getLogger(__name__)

_PATCHED = False


def patch_callback_answer() -> None:
    """يجعل cb.answer() لا يرمي استثناءً إذا كان الزر قديمًا/منتهي الصلاحية.

    تيليجرام يرفض الإجابة على أزرار مضى عليها وقت طويل برسالة
    "query is too old and response timeout expired or query ID is invalid".
    بدون هذا الترقيع يتوقف الهاندلر عند أول سطر ويضيع باقي منطق الزر.
    """
    global _PATCHED
    if _PATCHED:
        return

    original = CallbackQuery.answer

    async def safe_answer(self: CallbackQuery, *args, **kwargs):  # type: ignore[no-untyped-def]
        try:
            return await original(self, *args, **kwargs)
        except TelegramBadRequest as exc:
            if "query is too old" in str(exc) or "query ID is invalid" in str(exc):
                log.debug("تم تجاهل إجابة زر منتهي الصلاحية: %s", self.id)
                return True
            raise

    CallbackQuery.answer = safe_answer  # type: ignore[method-assign]
    _PATCHED = True
