"""
مِنبَر غزة — بوت نشر منظّم لقناة/مجموعة.

الفكرة:
  • المالك يرسل منشوراته للبوت (نص/صورة/فيديو/ألبوم) — تُخزَّن في محادثته مع البوت.
  • البوت ينشر منشوراً واحداً كل مدة يحددها المالك (افتراضياً 15 دقيقة).
  • لوحة تحكم كاملة بالمالك + معاينة + إحصائيات + إعادة من البداية.

بدون أي رفع ملفات: النشر يتم عبر copy_message من محادثة المالك → القناة.
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import html
import json
import logging
import os
import re
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.constants import ParseMode
from telegram.error import BadRequest, Forbidden, NetworkError, RetryAfter, TimedOut
from telegram.ext import (
    Application,
    ApplicationBuilder,
    CallbackQueryHandler,
    CommandHandler,
    ContextTypes,
    MessageHandler,
    filters,
)

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

HERE = Path(__file__).resolve().parent
_TOKEN_KEY = b"minbar-gaza-2026"


def _load_token() -> str:
    tok = (os.getenv("BOT_TOKEN") or os.getenv("POSTBOT_TOKEN") or "").strip()
    if re.fullmatch(r"\d{5,12}:[A-Za-z0-9_-]{30,}", tok):
        return tok
    try:
        raw = base64.b64decode((HERE / ".tok").read_bytes())
        tok = bytes(b ^ _TOKEN_KEY[i % len(_TOKEN_KEY)] for i, b in enumerate(raw)).decode().strip()
        if re.fullmatch(r"\d{5,12}:[A-Za-z0-9_-]{30,}", tok):
            return tok
    except Exception:
        pass
    return ""


BOT_TOKEN = _load_token()
OWNER_ID = int((os.getenv("OWNER_ID") or "1732018269").strip() or 0)
BRAND = "مِنبَر غزة"

DATA_DIR = HERE / "_data"
STATE_FILE = DATA_DIR / "state.json"
BANNER = HERE / "assets" / "banner.png"
IMPORT_FILE = HERE / "import" / "posts.json"

logging.basicConfig(format="%(asctime)s %(levelname)s %(name)s: %(message)s", level=logging.INFO)
logging.getLogger("httpx").setLevel(logging.WARNING)
log = logging.getLogger("postbot")

DEFAULT_STATE: dict[str, Any] = {
    "targets": [],         # [{"id": -100..., "name": "...", "ok": True}]
    "target": 0,           # قديم — يُهاجَر تلقائياً إلى targets
    "target_name": "",
    "interval": 15,        # دقائق بين منشور وآخر
    "running": True,
    "cycle": True,         # يعيد من البداية بعد آخر منشور
    "index": 0,            # المنشور التالي
    "next_at": 0.0,        # وقت النشر القادم (unix)
    "posts": [],           # [{"ids": [..], "ts": ..}] أو [{"text": "..", "ts": ..}]
    "posted": 0,
    "errors": 0,
    "created": "",
    "imported": [],        # بصمات ملفات الاستيراد التي أُضيفت
    "pending_chat_at": 0.0,  # آخر مرة طلب المالك إضافة وجهة (ينتهي بعد 15 د)
}

PENDING: dict[str, Any] = {}     # حالة إدخال المالك
ADD_BUFFER: list[dict] = []      # رسائل جديدة قبل تجميع الألبوم
FLUSH_TASK: asyncio.Task | None = None
STATUS_MSG: Any = None           # رسالة العدّاد أثناء الإضافة


# ---------------------------------------------------------------------------
# الحالة
# ---------------------------------------------------------------------------

def load_state() -> dict[str, Any]:
    try:
        data = json.loads(STATE_FILE.read_text("utf-8"))
    except Exception:
        data = {}
    out = dict(DEFAULT_STATE)
    if isinstance(data, dict):
        out.update({k: v for k, v in data.items() if k in DEFAULT_STATE})
    if not isinstance(out.get("posts"), list):
        out["posts"] = []
    if not isinstance(out.get("targets"), list):
        out["targets"] = []
    if not out["targets"] and out.get("target"):
        try:
            out["targets"] = [
                {
                    "id": int(out["target"]),
                    "name": html.unescape(str(out.get("target_name") or out["target"])),
                    "ok": True,
                }
            ]
        except Exception:
            out["targets"] = []
    if not out.get("created"):
        out["created"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
    return out


STATE = load_state()


def save_state() -> None:
    try:
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        tmp = STATE_FILE.with_suffix(".tmp")
        tmp.write_text(json.dumps(STATE, ensure_ascii=False), "utf-8")
        tmp.replace(STATE_FILE)
    except Exception:
        log.exception("save state failed")


def add_target(cid: int, name: str) -> bool:
    """يضيف قناة/مجموعة للوجهات. يرجع True إذا كانت جديدة."""
    cid = int(cid)
    for t in STATE["targets"]:
        if int(t.get("id") or 0) == cid:
            t["name"] = (name or t.get("name") or str(cid))[:120]
            t["ok"] = True
            save_state()
            return False
    STATE["targets"].append({"id": cid, "name": (name or str(cid))[:120], "ok": True})
    save_state()
    return True


def remove_target(idx: int) -> bool:
    if 0 <= idx < len(STATE["targets"]):
        STATE["targets"].pop(idx)
        save_state()
        return True
    return False


def begin_chat_wait() -> None:
    """يفتح وضع انتظار وجهة جديدة — محفوظ بالحالة حتى ما يضيع لو أعاد جيت هاب التشغيل."""
    PENDING["chat"] = True
    STATE["pending_chat_at"] = time.time()
    save_state()


def chat_waiting() -> bool:
    if PENDING.get("chat"):
        return True
    ts = float(STATE.get("pending_chat_at") or 0)
    return bool(ts) and (time.time() - ts) < 900


def clear_chat_wait() -> None:
    PENDING.pop("chat", None)
    if STATE.get("pending_chat_at"):
        STATE["pending_chat_at"] = 0.0
        save_state()


def forwarded_chat(msg):
    """القناة/المجموعة اللي انحوّلت منها الرسالة — Bot API 7+ بيستعمل forward_origin."""
    origin = getattr(msg, "forward_origin", None)
    if origin is not None:
        chat = getattr(origin, "chat", None) or getattr(origin, "sender_chat", None)
        if chat is not None:
            return chat
    return getattr(msg, "forward_from_chat", None)


def looks_like_chat_ref(text: str) -> bool:
    """رابط t.me أو @اسم — يُفهم تلقائياً كوجهة نشر."""
    t = (text or "").strip()
    return bool(
        re.search(r"(?:t\.me|telegram\.me)/[A-Za-z0-9_+]+", t)
        or re.fullmatch(r"@[A-Za-z0-9_]{4,}", t)
    )


def import_pending() -> int:
    """يضيف منشورات نصية من import/posts.json مرة واحدة فقط (بصمة الملف)."""
    try:
        raw = IMPORT_FILE.read_bytes()
    except Exception:
        return 0
    digest = hashlib.sha256(raw).hexdigest()[:16]
    if digest in (STATE.get("imported") or []):
        return 0
    try:
        data = json.loads(raw.decode("utf-8"))
    except Exception:
        log.exception("import: ملف JSON غير صالح")
        return 0
    items = data.get("posts") if isinstance(data, dict) else data
    if not isinstance(items, list):
        return 0
    added = 0
    for it in items:
        text = it.get("text") if isinstance(it, dict) else str(it)
        text = (text or "").strip()
        if not text:
            continue
        STATE["posts"].append({"text": text, "ts": int(time.time())})
        added += 1
    STATE.setdefault("imported", []).append(digest)
    save_state()
    log.info("imported %s posts from import/posts.json (%s)", added, digest)
    return added


async def _send_entry(context: ContextTypes.DEFAULT_TYPE, chat_id: int, entry: dict) -> None:
    """ينشر منشوراً واحداً: نص جاهز أو رسالة/ألبوم محفوظ في محادثة المالك."""
    text = (entry or {}).get("text")
    if text:
        if len(text) <= 4000:
            await context.bot.send_message(
                chat_id=chat_id, text=text, disable_web_page_preview=False
            )
        else:
            for i in range(0, len(text), 4000):
                await context.bot.send_message(chat_id=chat_id, text=text[i : i + 4000])
        return
    ids = [int(i) for i in entry.get("ids") or []]
    if not ids:
        raise ValueError("منشور فارغ")
    if len(ids) == 1:
        await context.bot.copy_message(chat_id=chat_id, from_chat_id=OWNER_ID, message_id=ids[0])
    else:
        await context.bot.copy_messages(chat_id=chat_id, from_chat_id=OWNER_ID, message_ids=ids)


AR_DIGITS = str.maketrans("٠١٢٣٤٥٦٧٨٩۰۱۲۳۴۵۶۷۸۹", "01234567890123456789")
NUM_LINE = re.compile(
    r"(?m)^[ \t]*(?:#|رقم[ \t]*)?([0-9٠-٩۰-۹]{1,4})[ \t]*[.)\-–—:][ \t]*"
)


def split_numbered(text: str) -> list[str]:
    """يقصّ رسالة فيها منشورات مرقّمة (1. / ٢) / 3- …) ويشيل الأرقام."""
    if not text:
        return []
    cands: list[tuple[int, int, int]] = []
    for m in NUM_LINE.finditer(text):
        try:
            num = int(m.group(1).translate(AR_DIGITS))
        except ValueError:
            continue
        cands.append((m.start(), num, m.end()))
    if len(cands) < 3:
        return []

    def longest_chain(only_from_one: bool) -> list[tuple[int, int, int]]:
        best: list[tuple[int, int, int]] = []
        for i, (s, n, e) in enumerate(cands):
            if only_from_one and n not in (0, 1):
                continue
            run = [(s, n, e)]
            expect = n + 1
            for s2, n2, e2 in cands[i + 1 :]:
                if n2 == expect:
                    run.append((s2, n2, e2))
                    expect += 1
            if len(run) > len(best):
                best = run
        return best

    chain = longest_chain(True)
    if len(chain) < 3:
        chain = longest_chain(False)
    if len(chain) < 3:
        return []

    parts: list[str] = []
    for i, (_s, _n, e) in enumerate(chain):
        end = chain[i + 1][0] if i + 1 < len(chain) else len(text)
        body = text[e:end].strip()
        if body:
            parts.append(body)
    return parts


# ---------------------------------------------------------------------------
# نصوص ولوحات
# ---------------------------------------------------------------------------

def sep(n: int = 18) -> str:
    return "━" * n


def next_in() -> str:
    if not STATE["running"] or not STATE["targets"] or not STATE["posts"]:
        return "—"
    left = int(STATE["next_at"] - time.time())
    if left <= 0:
        return "الآن"
    m, s = divmod(left, 60)
    if m >= 60:
        h, m = divmod(m, 60)
        return f"{h} س {m} د"
    return f"{m} د {s} ث"


def targets_line() -> str:
    ts = STATE.get("targets") or []
    if not ts:
        return "📡 الوجهات: <b>غير محددة</b>"
    names = " · ".join(
        f"<b>{html.escape(str(t.get('name') or t.get('id')))}</b>" for t in ts[:3]
    )
    if len(ts) > 3:
        names += f" <i>+{len(ts) - 3}</i>"
    return f"📡 الوجهات ({len(ts)}): {names}"


def panel_text() -> str:
    n = len(STATE["posts"])
    idx = STATE["index"]
    run = "🟢 يعمل" if STATE["running"] else "🔴 متوقف"
    lines = [
        f"🕌 <b>{BRAND}</b>",
        f"<i>نشر منشورات غزة … بهدوء وانتظام</i>",
        sep(),
        targets_line(),
        f"⏱ كل: <b>{STATE['interval']} دقيقة</b>  ·  {run}",
        f"🗂 المنشورات: <b>{n}</b>  ·  التالي: <b>{min(idx + 1, n) if n else 0}</b>",
        f"🔁 التكرار: <b>{'مفعّل' if STATE['cycle'] else 'مرة واحدة'}</b>",
        f"📤 تم النشر: <b>{STATE['posted']}</b>",
        f"⏳ المنشور القادم: <b>{next_in()}</b>",
        sep(),
    ]
    if not STATE["targets"]:
        lines.append("❗️ اربط وجهة أولاً من زر «📡 الوجهات» (قناة أو مجموعة).")
    elif not n:
        lines.append("❗️ أضف منشوراتك من زر «➕ إضافة منشورات»")
    return "\n".join(lines)


def panel_kb() -> InlineKeyboardMarkup:
    running = STATE["running"]
    n_targets = len(STATE.get("targets") or [])
    label = f"📡 الوجهات ({n_targets})" if n_targets else "📡 الوجهات"
    return InlineKeyboardMarkup(
        [
            [
                InlineKeyboardButton("➕ إضافة منشورات", callback_data="pb|add"),
                InlineKeyboardButton("👁 معاينة التالي", callback_data="pb|next"),
            ],
            [
                InlineKeyboardButton(f"⏱ المدة ({STATE['interval']} د)", callback_data="pb|interval"),
                InlineKeyboardButton(label, callback_data="pb|chat"),
            ],
            [
                InlineKeyboardButton("⏸ إيقاف" if running else "▶️ تشغيل", callback_data="pb|toggle"),
                InlineKeyboardButton(
                    f"🔁 التكرار {'✓' if STATE['cycle'] else '✗'}", callback_data="pb|cycle"
                ),
            ],
            [
                InlineKeyboardButton("🗂 إدارة القائمة", callback_data="pb|list"),
                InlineKeyboardButton("📊 الإحصائيات", callback_data="pb|stats"),
            ],
            [InlineKeyboardButton("🚀 انشر الآن", callback_data="pb|now")],
        ]
    )


def targets_text() -> str:
    ts = STATE.get("targets") or []
    lines = [
        f"📡 <b>وجهات النشر</b> ({len(ts)})",
        sep(),
        targets_line(),
        "",
        "• <b>قناة:</b> ابعت رابطها <code>t.me/اسم_القناة</code> أو <code>@اسم_القناة</code> بأي وقت.",
        "• <b>أي قناة/مجموعة:</b> <b>حوّل</b> رسالة منها لهون — بدون أزرار.",
        "• <b>مجموعة:</b> أو ضيف البوت جوّاها واكتب <code>/reg</code>.",
        "",
        "البوت لازم يكون <b>أدمن</b> بكل وجهة، وبيستحمل عدة مجموعات + قناة مع بعض.",
    ]
    return "\n".join(lines)


def targets_kb() -> InlineKeyboardMarkup:
    rows: list[list[InlineKeyboardButton]] = []
    for i, t in enumerate(STATE.get("targets") or []):
        mark = "" if t.get("ok", True) else "⚠️ "
        rows.append(
            [
                InlineKeyboardButton(
                    f"{mark}{str(t.get('name') or t.get('id'))[:32]}",
                    callback_data="pb|noop",
                ),
                InlineKeyboardButton("🗑", callback_data=f"pb|rmchat|{i}"),
            ]
        )
    rows.append([InlineKeyboardButton("➕ كيف أضيف وجهة؟", callback_data="pb|chatadd")])
    rows.append([InlineKeyboardButton("🔙 رجوع", callback_data="pb|panel")])
    return InlineKeyboardMarkup(rows)


def interval_kb() -> InlineKeyboardMarkup:
    rows = []
    row = []
    for v in (5, 10, 15, 30, 45, 60, 120, 180):
        mark = "✓ " if STATE["interval"] == v else ""
        row.append(InlineKeyboardButton(f"{mark}{v} د", callback_data=f"pb|setint|{v}"))
        if len(row) == 4:
            rows.append(row)
            row = []
    if row:
        rows.append(row)
    rows.append([InlineKeyboardButton("🔙 رجوع", callback_data="pb|panel")])
    return InlineKeyboardMarkup(rows)


def list_kb() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        [
            [InlineKeyboardButton("🔄 إعادة من أول منشور", callback_data="pb|reset")],
            [InlineKeyboardButton("🗑 حذف كل المنشورات", callback_data="pb|clear")],
            [InlineKeyboardButton("🔙 رجوع", callback_data="pb|panel")],
        ]
    )


def owner_only(uid: int) -> bool:
    return uid == OWNER_ID


# ---------------------------------------------------------------------------
# الأوامر
# ---------------------------------------------------------------------------

async def cmd_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    user = update.effective_user
    if not owner_only(user.id):
        await update.message.reply_text(
            f"🕌 <b>{BRAND}</b>\n\nهذا البوت خاص بإدارة منشورات القناة.",
            parse_mode=ParseMode.HTML,
        )
        return
    if BANNER.exists():
        try:
            await context.bot.send_photo(chat_id=update.message.chat_id, photo=BANNER.open("rb"))
        except Exception:
            log.warning("banner send failed", exc_info=True)
    await update.message.reply_text(panel_text(), parse_mode=ParseMode.HTML, reply_markup=panel_kb())


async def cmd_panel(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not owner_only(update.effective_user.id):
        return
    await update.message.reply_text(panel_text(), parse_mode=ParseMode.HTML, reply_markup=panel_kb())


async def cmd_setchat(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not owner_only(update.effective_user.id):
        return
    args = context.args or []
    if args:
        await apply_chat_arg(update, context, " ".join(args))
        return
    begin_chat_wait()
    await update.message.reply_text(
        "📡 <b>إضافة وجهة نشر</b>\n\n"
        "• للقنوات/public groups: أرسل <code>@my_channel</code> أو رابطها.\n"
        "• لأي مجموعة: ضيف البوت فيها واكتب <code>/reg</code> جوّاها.\n"
        "• أو <b>حوّل</b> أي رسالة من القناة إلى هنا.\n\n"
        "⚠️ لازم البوت يكون <b>أدمن</b> حتى ينشر.",
        parse_mode=ParseMode.HTML,
    )


async def apply_chat_arg(update: Update, context: ContextTypes.DEFAULT_TYPE, text: str) -> None:
    chat_ref: Any = None
    m = re.search(r"t\.me/([A-Za-z0-9_]+)", text)
    if m:
        chat_ref = "@" + m.group(1)
    elif text.strip().startswith("@"):
        chat_ref = text.strip()
    elif re.fullmatch(r"-?\d{5,}", text.strip()):
        chat_ref = int(text.strip())
    if chat_ref is None:
        await update.message.reply_text("❌ ما فهمت المعرّف. جرّب @name أو رابط t.me.")
        return

    try:
        chat = await context.bot.get_chat(chat_ref)
    except Exception as exc:  # noqa: BLE001
        await update.message.reply_text(f"❌ ما قدرت أوصل للقناة:\n<code>{html.escape(str(exc)[:160])}</code>", parse_mode=ParseMode.HTML)
        return

    me = await context.bot.get_me()
    try:
        member = await context.bot.get_chat_member(chat.id, me.id)
        is_admin = member.status in {"administrator", "creator"}
    except Exception:
        is_admin = False

    title = chat.title or chat.username or str(chat.id)
    add_target(chat.id, title)

    note = "✅ البوت موجود — جاهز للنشر." if is_admin else (
        "⚠️ البوت <b>ليس أدمن</b> بعد. أضفه أدمن (صلاحية نشر) وإلا سيفشل النشر."
    )
    await update.message.reply_text(
        f"📡 <b>تمت إضافة وجهة</b>\n{sep()}\n"
        f"الاسم: <b>{html.escape(title)}</b>\n"
        f"المعرّف: <code>{chat.id}</code>\n"
        f"الوجهات: <b>{len(STATE['targets'])}</b>\n\n{note}",
        parse_mode=ParseMode.HTML,
        reply_markup=panel_kb(),
    )


async def cmd_reg(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """يُرسَل داخل المجموعة/القناة: /reg — نفسّرها كوجهة نشر."""
    msg = update.message
    chat = update.effective_chat
    user = update.effective_user
    if msg is None or chat is None or user is None or not owner_only(user.id):
        return
    if chat.type not in {"group", "supergroup", "channel"}:
        await msg.reply_text("أرسل /reg داخل المجموعة نفسها.")
        return
    me = await context.bot.get_me()
    try:
        member = await context.bot.get_chat_member(chat.id, me.id)
        is_admin = member.status in {"administrator", "creator"}
    except Exception:
        is_admin = False
    add_target(chat.id, chat.title or str(chat.id))
    note = "✅ أدمن — جاهز." if is_admin else "⚠️ خلّيني أدمن بهاي المجموعة وإلا ما بقدر أنشر."
    await msg.reply_text(
        f"📡 <b>تمت إضافة الوجهة</b>\n{sep()}\n"
        f"<b>{html.escape(chat.title or str(chat.id))}</b>\n"
        f"الوجهات: <b>{len(STATE['targets'])}</b>\n\n{note}",
        parse_mode=ParseMode.HTML,
    )


async def cmd_unreg(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    msg = update.message
    chat = update.effective_chat
    user = update.effective_user
    if msg is None or chat is None or user is None or not owner_only(user.id):
        return
    idx = next(
        (i for i, t in enumerate(STATE["targets"]) if int(t.get("id") or 0) == chat.id),
        None,
    )
    if idx is None:
        await msg.reply_text("هاي الوجهة مش مضافة.")
        return
    remove_target(idx)
    await msg.reply_text(f"🗑 انحذفت. الوجهات: <b>{len(STATE['targets'])}</b>", parse_mode=ParseMode.HTML)


async def cmd_interval(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not owner_only(update.effective_user.id):
        return
    args = context.args or []
    if not args or not args[0].isdigit():
        await update.message.reply_text("مثال: <code>/interval 15</code>", parse_mode=ParseMode.HTML)
        return
    set_interval(int(args[0]))
    await update.message.reply_text(
        f"⏱ المدة صارت <b>{STATE['interval']} دقيقة</b>", parse_mode=ParseMode.HTML, reply_markup=panel_kb()
    )


def set_interval(n: int) -> None:
    STATE["interval"] = max(1, min(1440, n))
    STATE["next_at"] = time.time() + STATE["interval"] * 60
    save_state()


async def cmd_add(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not owner_only(update.effective_user.id):
        return
    await start_add(update.message.chat_id, context)


async def cmd_done(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not owner_only(update.effective_user.id):
        return
    await finish_add(context)


async def cmd_status(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not owner_only(update.effective_user.id):
        return
    await update.message.reply_text(panel_text(), parse_mode=ParseMode.HTML, reply_markup=panel_kb())


async def cmd_help(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not owner_only(update.effective_user.id):
        return
    await update.message.reply_text(
        f"🕌 <b>{BRAND}</b> — دليل سريع\n{sep()}\n"
        "<b>1)</b> ضيف البوت <b>أدمن</b> بكل قناة/مجموعة بدك ينشر فيها.\n"
        "<b>2)</b> أضف الوجهات: زر «📡 الوجهات» ← أرسل @اسم_القناة.\n"
        "   وللمجموعات: اكتب <code>/reg</code> جوّا المجموعة نفسها.\n"
        "<b>3)</b> «➕ إضافة منشورات» ← ابعت منشوراتك (نص/صورة/فيديو/ألبوم/مرقّمة).\n"
        "<b>4)</b> «✅ خلصت» ← «⏱ المدة» ← 15 دقيقة.\n\n"
        "البوت بينشر نفس المنشور بكل الوجهات بنفس اللحظة.\n\n"
        "أوامر سريعة:\n"
        "<code>/panel</code> · <code>/add</code> · <code>/done</code>\n"
        "<code>/setchat @name</code> · <code>/reg</code> · <code>/unreg</code>\n"
        "<code>/interval 15</code> · <code>/status</code>",
        parse_mode=ParseMode.HTML,
    )


# ---------------------------------------------------------------------------
# إضافة المنشورات
# ---------------------------------------------------------------------------

async def start_add(chat_id: int, context: ContextTypes.DEFAULT_TYPE) -> None:
    global STATUS_MSG
    clear_chat_wait()
    PENDING["add"] = True
    ADD_BUFFER.clear()
    STATUS_MSG = await context.bot.send_message(
        chat_id,
        "➕ <b>وضع الإضافة مفعّل</b>\n"
        f"{sep()}\n"
        "أرسل الآن كل منشوراتك — نص، صورة، فيديو، أو ألبوم كامل.\n"
        "ولو عندك رسالة طويلة فيها منشورات مرقّمة (1. 2. 3.)، ابعتّها متل ما هي:\n"
        "البوت بيقصّها لحاله وبيشيل الأرقام.\n"
        "كل منشور بيوصل واحد واحد حسب الترتيب.\n\n"
        "⚠️ لا تحذف الرسائل من هنا بعد الإضافة — البوت بينشر منها مباشرة.",
        parse_mode=ParseMode.HTML,
        reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("✅ خلصت", callback_data="pb|done")]]),
    )


async def finish_add(context: ContextTypes.DEFAULT_TYPE) -> None:
    global STATUS_MSG
    PENDING.pop("add", None)
    await _flush(force=True)
    n = len(STATE["posts"])
    if STATE["index"] >= n:
        STATE["index"] = 0
        STATE["next_at"] = time.time() + STATE["interval"] * 60
        save_state()
    text = (
        f"✅ <b>تم تثبيت المنشورات</b>\n{sep()}\n"
        f"🗂 العدد الكلي: <b>{n}</b>\n"
        f"📡 الوجهات: <b>{len(STATE['targets'])}</b>\n"
        f"⏱ كل: <b>{STATE['interval']} دقيقة</b>\n"
        f"⏳ الأول بعد: <b>{next_in()}</b>"
    )
    if STATUS_MSG is not None:
        try:
            await STATUS_MSG.edit_text(text, parse_mode=ParseMode.HTML, reply_markup=panel_kb())
            STATUS_MSG = None
            return
        except Exception:
            STATUS_MSG = None
    await context.bot.send_message(STATUS_MSG_CHAT, text, parse_mode=ParseMode.HTML, reply_markup=panel_kb())


STATUS_MSG_CHAT = OWNER_ID


async def on_owner_media(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """كل رسالة من المالك: إمّا إدخال قناة أو منشور يُضاف."""
    msg = update.message
    user = update.effective_user
    if msg is None or user is None or not owner_only(user.id):
        return

    if chat_waiting():
        clear_chat_wait()
        chat = forwarded_chat(msg)
        if chat is not None:
            try:
                full = await context.bot.get_chat(chat.id)
                await _set_chat_direct(update, context, full.id, full.title or str(full.id))
            except Exception as exc:  # noqa: BLE001
                await msg.reply_text(f"❌ {html.escape(str(exc)[:160])}", parse_mode=ParseMode.HTML)
            return
        if msg.text:
            await apply_chat_arg(update, context, msg.text)
            return
        await msg.reply_text("❌ أرسل @name أو رابط t.me أو حوّل رسالة من القناة.")
        return

    in_add = bool(PENDING.get("add"))

    # بدون ما تضغط أي زر: رسالة محوّلة من قناة/مجموعة = وجهة نشر
    fwd = forwarded_chat(msg)
    if fwd is not None and not in_add:
        try:
            full = await context.bot.get_chat(fwd.id)
            await _set_chat_direct(update, context, full.id, full.title or str(full.id))
        except Exception as exc:  # noqa: BLE001
            await msg.reply_text(
                f"❌ ما قدرت أضيف الوجهة:\n<code>{html.escape(str(exc)[:160])}</code>",
                parse_mode=ParseMode.HTML,
            )
        return

    # بدون ما تضغط أي زر: رابط t.me أو @اسم = وجهة نشر
    if not in_add and msg.text and looks_like_chat_ref(msg.text):
        await apply_chat_arg(update, context, msg.text.strip())
        return

    if not in_add:
        return

    # رسالة فيها منشورات مرقّمة → تُقصّ تلقائياً وتُضاف كمنشورات نصية
    if msg.text:
        chunks = split_numbered(msg.text)
        if len(chunks) >= 3:
            await _flush(force=True)
            base = int(time.time())
            for k, body in enumerate(chunks):
                STATE["posts"].append({"text": body, "ts": base + k})
            save_state()
            log.info("split message into %s posts", len(chunks))
            await msg.reply_text(
                f"✂️ قصّيتها لـ <b>{len(chunks)}</b> منشور وأضفتهم بالترتيب.\n"
                f"🗂 المجموع: <b>{len(STATE['posts'])}</b>",
                parse_mode=ParseMode.HTML,
            )
            return

    ADD_BUFFER.append(
        {
            "id": msg.message_id,
            "mgid": msg.media_group_id,
            "ts": time.time(),
        }
    )
    _schedule_flush()
    await _update_status()


async def _set_chat_direct(update: Update, context: ContextTypes.DEFAULT_TYPE, cid: int, title: str) -> None:
    me = await context.bot.get_me()
    try:
        member = await context.bot.get_chat_member(cid, me.id)
        is_admin = member.status in {"administrator", "creator"}
    except Exception:
        is_admin = False
    add_target(cid, title)
    note = "✅ البوت أدمن — جاهز للنشر." if is_admin else "⚠️ أضف البوت أدمن وإلا سيفشل النشر."
    await update.message.reply_text(
        f"📡 <b>تمت إضافة وجهة</b>\n{sep()}\nالاسم: <b>{html.escape(title)}</b>\n"
        f"المعرّف: <code>{cid}</code>\nالوجهات: <b>{len(STATE['targets'])}</b>\n\n{note}",
        parse_mode=ParseMode.HTML,
        reply_markup=panel_kb(),
    )


def _schedule_flush() -> None:
    global FLUSH_TASK
    if FLUSH_TASK and not FLUSH_TASK.done():
        return
    FLUSH_TASK = asyncio.get_running_loop().create_task(_flush_later())


async def _flush_later() -> None:
    await asyncio.sleep(3.5)
    await _flush()


async def _flush(force: bool = False) -> None:
    if not ADD_BUFFER:
        return
    if not force and ADD_BUFFER and time.time() - ADD_BUFFER[-1]["ts"] < 3.0:
        return
    items = sorted(ADD_BUFFER, key=lambda x: x["id"])
    ADD_BUFFER.clear()

    groups: list[dict] = []
    for it in items:
        if it["mgid"] and groups and groups[-1].get("mgid") == it["mgid"]:
            groups[-1]["ids"].append(it["id"])
        else:
            groups.append({"mgid": it["mgid"], "ids": [it["id"]]})

    for g in groups:
        STATE["posts"].append({"ids": g["ids"], "ts": int(time.time())})
    save_state()
    log.info("added %s messages in %s posts", len(items), len(groups))


async def _update_status() -> None:
    if STATUS_MSG is None:
        return
    n = len(STATE["posts"]) + len(ADD_BUFFER)
    try:
        await STATUS_MSG.edit_text(
            f"➕ <b>وضع الإضافة مفعّل</b>\n{sep()}\n"
            f"🗂 وصل حتى الآن: <b>{n}</b> منشور\n"
            f"📡 الوجهات: <b>{len(STATE['targets'])}</b>\n\n"
            "كمّل الإرسال … واضغط «✅ خلصت» بالنهاية.",
            parse_mode=ParseMode.HTML,
            reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("✅ خلصت", callback_data="pb|done")]]),
        )
    except BadRequest:
        pass


# ---------------------------------------------------------------------------
# النشر
# ---------------------------------------------------------------------------

async def post_one(context: ContextTypes.DEFAULT_TYPE, manual: bool = False) -> bool:
    n = len(STATE["posts"])
    targets = STATE.get("targets") or []
    if not targets:
        if manual:
            await context.bot.send_message(OWNER_ID, "❗️ أضف وجهة أولاً (📡 الوجهات).")
        return False
    if n == 0:
        if manual:
            await context.bot.send_message(OWNER_ID, "❗️ ما في منشورات. أضفها أولاً.")
        return False

    idx = STATE["index"] % n
    entry = STATE["posts"][idx]
    if not entry.get("text") and not (entry.get("ids") or []):
        STATE["index"] = (idx + 1) % n
        save_state()
        return False

    sent = 0
    failed: list[str] = []
    for t in targets:
        chat_id = int(t.get("id") or 0)
        if not chat_id:
            continue
        try:
            await _send_entry(context, chat_id, entry)
            sent += 1
            if not t.get("ok", True):
                t["ok"] = True
        except (RetryAfter, TimedOut, NetworkError) as exc:
            log.warning("post retry (%s): %r", chat_id, exc)
            failed.append(f"{t.get('name') or chat_id}: شبكة")
        except Exception as exc:  # noqa: BLE001
            log.exception("post failed (%s)", chat_id)
            text = str(exc)[:160]
            failed.append(f"{t.get('name') or chat_id}: {text}")
            if any(
                k in text.lower()
                for k in ("not enough rights", "chat not found", "bot was blocked", "not a member")
            ):
                t["ok"] = False

    if sent == 0:
        STATE["errors"] += 1
        save_state()
        await context.bot.send_message(
            OWNER_ID,
            f"⚠️ <b>ما نُشر المنشور بأي وجهة</b>\n{sep()}\n"
            + "\n".join(f"• {html.escape(x)}" for x in failed[:6])
            + "\n\nتأكد أن البوت <b>أدمن</b> بالوجهات.",
            parse_mode=ParseMode.HTML,
        )
        return False

    STATE["index"] = (idx + 1) % n if STATE["cycle"] else idx + 1
    if STATE["index"] >= n and not STATE["cycle"]:
        STATE["index"] = n
        STATE["running"] = False
        await context.bot.send_message(
            OWNER_ID,
            f"🏁 <b>خلصت كل المنشورات</b>\n{sep()}\n"
            f"تم نشر <b>{STATE['posted'] + 1}</b> منشوراً.\n"
            "فعّل «🔁 التكرار» أو اضغط «🔄 إعادة من أول منشور».",
            parse_mode=ParseMode.HTML,
            reply_markup=panel_kb(),
        )
    STATE["posted"] += 1
    if not manual:
        STATE["next_at"] = time.time() + STATE["interval"] * 60
    save_state()
    log.info("posted #%s (entry %s/%s) to %s targets", STATE["posted"], idx + 1, n, sent)
    if manual:
        await context.bot.send_message(
            OWNER_ID,
            f"✅ انشره الآن (منشور {idx + 1}/{n}) ← {sent}/{len(targets)} وجهة.\n"
            f"⏳ التالي بعد {next_in()}.",
            reply_markup=panel_kb(),
        )
    return True


async def scheduler(context: ContextTypes.DEFAULT_TYPE) -> None:
    while True:
        try:
            import_pending()
            if STATE["running"] and STATE["targets"] and STATE["posts"]:
                now = time.time()
                if not STATE["next_at"]:
                    STATE["next_at"] = now + STATE["interval"] * 60
                    save_state()
                if now >= STATE["next_at"]:
                    ok = await post_one(context)
                    if not ok:
                        STATE["next_at"] = time.time() + max(120, STATE["interval"] * 20)
                        save_state()
        except asyncio.CancelledError:
            raise
        except Exception:
            log.exception("scheduler loop")
        await asyncio.sleep(20)


# ---------------------------------------------------------------------------
# الأزرار
# ---------------------------------------------------------------------------

async def on_cb(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    q = update.callback_query
    if q is None:
        return
    if not owner_only(q.from_user.id):
        await q.answer("هذا البوت خاص.", show_alert=True)
        return
    data = q.data or ""
    parts = data.split("|")
    action = parts[1] if len(parts) > 1 else ""
    try:
        await q.answer()
    except Exception:
        pass

    if action == "panel":
        await _edit_panel(q)
    elif action == "add":
        await start_add(q.message.chat_id, context)
    elif action == "done":
        await finish_add(context)
        try:
            await q.message.delete()
        except Exception:
            pass
    elif action == "next":
        await _preview_next(context)
        await q.answer("أرسلت لك معاينة 👁", show_alert=False)
    elif action == "interval":
        await _safe_edit(
            q,
            f"⏱ <b>المدة بين المنشورات</b>\n{sep()}\nاختر، أو أرسل <code>/interval 15</code>",
            interval_kb(),
        )
    elif action == "setint" and len(parts) > 2 and parts[2].isdigit():
        set_interval(int(parts[2]))
        await _safe_edit(
            q,
            f"✅ كل <b>{STATE['interval']} دقيقة</b> منشور.\n⏳ التالي: <b>{next_in()}</b>\n{sep()}",
            panel_kb(),
        )
    elif action == "chat":
        begin_chat_wait()
        await _safe_edit(q, targets_text(), targets_kb())
    elif action == "chatadd":
        begin_chat_wait()
        await _safe_edit(
            q,
            "📡 <b>إضافة وجهة</b>\n\n"
            "• قناة: أرسل <code>@اسم_القناة</code> هنا.\n"
            "• مجموعة: ضيف البوت جوّاها واكتب <code>/reg</code>.\n"
            "• أو <b>حوّل</b> رسالة من القناة لهون.\n\n"
            "⚠️ البوت لازم يكون <b>أدمن</b> حتى ينشر.",
            InlineKeyboardMarkup([[InlineKeyboardButton("🔙 رجوع", callback_data="pb|chat")]]),
        )
    elif action == "noop":
        return
    elif action == "rmchat" and len(parts) > 2 and parts[2].isdigit():
        remove_target(int(parts[2]))
        await _safe_edit(q, targets_text(), targets_kb())
    elif action == "toggle":
        STATE["running"] = not STATE["running"]
        if STATE["running"]:
            STATE["next_at"] = time.time() + STATE["interval"] * 60
        save_state()
        await _edit_panel(q)
    elif action == "cycle":
        STATE["cycle"] = not STATE["cycle"]
        save_state()
        await _edit_panel(q)
    elif action == "now":
        ok = await post_one(context, manual=True)
        if not ok:
            await q.answer("ما قدرت أنشر — شوف الوجهات والصلاحيات.", show_alert=True)
    elif action == "list":
        n = len(STATE["posts"])
        await _safe_edit(
            q,
            f"🗂 <b>إدارة القائمة</b>\n{sep()}\n"
            f"العدد: <b>{n}</b> منشوراً\n"
            f"الموضع الحالي: <b>{min(STATE['index'] + 1, n) if n else 0}</b>\n"
            f"تم النشر: <b>{STATE['posted']}</b>\n{sep()}\n"
            "حذف الكل يحتاج تأكيد.",
            list_kb(),
        )
    elif action == "reset":
        STATE["index"] = 0
        STATE["next_at"] = time.time() + STATE["interval"] * 60
        save_state()
        await _edit_panel(q)
    elif action == "clear":
        await _safe_edit(
            q,
            f"⚠️ <b>تأكيد</b>\n{sep()}\nسيتم حذف <b>{len(STATE['posts'])}</b> منشوراً من القائمة.\n"
            "الرسائل نفسها تبقى في المحادثة (بس البوت بينساها).",
            InlineKeyboardMarkup(
                [
                    [InlineKeyboardButton("🗑 نعم، احذف الكل", callback_data="pb|clear_yes")],
                    [InlineKeyboardButton("🔙 رجوع", callback_data="pb|list")],
                ]
            ),
        )
    elif action == "clear_yes":
        STATE["posts"] = []
        STATE["index"] = 0
        STATE["posted"] = 0
        STATE["next_at"] = 0.0
        save_state()
        await _edit_panel(q)
    elif action == "stats":
        await _safe_edit(q, stats_text(), panel_kb())


def stats_text() -> str:
    n = len(STATE["posts"])
    posted = STATE["posted"]
    per_day = int(24 * 60 / max(1, STATE["interval"]))
    days = (n / per_day) if per_day else 0
    return (
        f"📊 <b>الإحصائيات</b>\n{sep()}\n"
        f"🗂 منشورات مضافة: <b>{n}</b>\n"
        f"📤 تم نشرها: <b>{posted}</b>\n"
        f"⚠️ أخطاء: <b>{STATE['errors']}</b>\n"
        f"⏱ المدة: <b>{STATE['interval']} دقيقة</b> ({per_day} منشور/يوم)\n"
        f"🔁 الموضع: <b>{min(STATE['index'] + 1, n) if n else 0}/{n}</b>\n"
        f"🗓 دورة كاملة: <b>{days:.1f} يوم</b>\n"
        f"{targets_line()}"
    )


async def _safe_edit(q, text: str, kb=None) -> None:
    """يحاول تعديل النص، ولو الرسالة صورة يعدّل الكابشن، وإلا يبعت رسالة جديدة."""
    try:
        await q.edit_message_text(
            text, parse_mode=ParseMode.HTML, reply_markup=kb, disable_web_page_preview=True
        )
        return
    except BadRequest as exc:
        if "not modified" in str(exc).lower():
            return
    except Exception:
        pass
    try:
        await q.edit_message_caption(caption=text, parse_mode=ParseMode.HTML, reply_markup=kb)
        return
    except Exception:
        pass
    try:
        await q.message.reply_text(
            text, parse_mode=ParseMode.HTML, reply_markup=kb, disable_web_page_preview=True
        )
    except Exception:
        pass


async def _edit_panel(q) -> None:
    await _safe_edit(q, panel_text(), panel_kb())


async def _preview_next(context: ContextTypes.DEFAULT_TYPE) -> None:
    n = len(STATE["posts"])
    if not n:
        await context.bot.send_message(OWNER_ID, "🗂 ما في منشورات بعد.")
        return
    idx = STATE["index"] % n
    try:
        await _send_entry(context, OWNER_ID, STATE["posts"][idx])
        await context.bot.send_message(OWNER_ID, f"👁 منشور <b>{idx + 1}/{n}</b> (معاينة)", parse_mode=ParseMode.HTML)
    except Exception as exc:  # noqa: BLE001
        await context.bot.send_message(OWNER_ID, f"⚠️ المعاينة فشلت: <code>{html.escape(str(exc)[:150])}</code>", parse_mode=ParseMode.HTML)


async def on_err(update: object, context: ContextTypes.DEFAULT_TYPE) -> None:
    log.error("error", exc_info=context.error)


# ---------------------------------------------------------------------------
# التشغيل
# ---------------------------------------------------------------------------

def build_app() -> Application:
    app = (
        ApplicationBuilder()
        .token(BOT_TOKEN)
        .concurrent_updates(True)
        .read_timeout(60)
        .write_timeout(180)
        .build()
    )
    app.add_handler(CommandHandler("start", cmd_start))
    app.add_handler(CommandHandler("panel", cmd_panel))
    app.add_handler(CommandHandler("help", cmd_help))
    app.add_handler(CommandHandler("setchat", cmd_setchat))
    app.add_handler(CommandHandler("reg", cmd_reg))
    app.add_handler(CommandHandler("unreg", cmd_unreg))
    app.add_handler(CommandHandler("interval", cmd_interval))
    app.add_handler(CommandHandler("add", cmd_add))
    app.add_handler(CommandHandler("done", cmd_done))
    app.add_handler(CommandHandler("status", cmd_status))
    app.add_handler(CallbackQueryHandler(on_cb, pattern=r"^pb\|"))
    app.add_handler(MessageHandler(filters.ALL & ~filters.COMMAND, on_owner_media), group=2)
    app.add_error_handler(on_err)
    return app


async def serve(app: Application) -> None:
    await app.initialize()
    await app.start()
    await app.updater.start_polling(drop_pending_updates=False, bootstrap_retries=5)
    task = asyncio.get_running_loop().create_task(scheduler(app))
    log.info("%s يعمل … posts=%s targets=%s interval=%s",
             BRAND, len(STATE["posts"]), len(STATE["targets"]), STATE["interval"])
    try:
        await asyncio.Event().wait()
    finally:
        task.cancel()
        await app.updater.stop()
        await app.stop()
        await app.shutdown()


def main() -> None:
    if not BOT_TOKEN:
        raise SystemExit("BOT_TOKEN غير موجود")
    if not OWNER_ID:
        raise SystemExit("OWNER_ID غير موجود")
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    app = build_app()
    try:
        asyncio.run(serve(app))
    except (KeyboardInterrupt, SystemExit):
        pass


if __name__ == "__main__":
    main()
