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

BOT_TOKEN = (os.getenv("BOT_TOKEN") or os.getenv("POSTBOT_TOKEN") or "").strip()
OWNER_ID = int((os.getenv("OWNER_ID") or "1732018269").strip() or 0)
BRAND = "مِنبَر غزة"

HERE = Path(__file__).resolve().parent
DATA_DIR = HERE / "_data"
STATE_FILE = DATA_DIR / "state.json"
BANNER = HERE / "assets" / "banner.png"
IMPORT_FILE = HERE / "import" / "posts.json"

logging.basicConfig(format="%(asctime)s %(levelname)s %(name)s: %(message)s", level=logging.INFO)
logging.getLogger("httpx").setLevel(logging.WARNING)
log = logging.getLogger("postbot")

DEFAULT_STATE: dict[str, Any] = {
    "target": 0,           # معرّف القناة/المجموعة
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
    if not STATE["running"] or not STATE["target"] or not STATE["posts"]:
        return "—"
    left = int(STATE["next_at"] - time.time())
    if left <= 0:
        return "الآن"
    m, s = divmod(left, 60)
    if m >= 60:
        h, m = divmod(m, 60)
        return f"{h} س {m} د"
    return f"{m} د {s} ث"


def panel_text() -> str:
    n = len(STATE["posts"])
    idx = STATE["index"]
    target = STATE.get("target_name") or (f"<code>{STATE['target']}</code>" if STATE["target"] else "غير محددة")
    run = "🟢 يعمل" if STATE["running"] else "🔴 متوقف"
    lines = [
        f"🕌 <b>{BRAND}</b>",
        f"<i>نشر منشورات غزة … بهدوء وانتظام</i>",
        sep(),
        f"📡 القناة: <b>{target}</b>",
        f"⏱ كل: <b>{STATE['interval']} دقيقة</b>  ·  {run}",
        f"🗂 المنشورات: <b>{n}</b>  ·  التالي: <b>{min(idx + 1, n) if n else 0}</b>",
        f"🔁 التكرار: <b>{'مفعّل' if STATE['cycle'] else 'مرة واحدة'}</b>",
        f"📤 تم النشر: <b>{STATE['posted']}</b>",
        f"⏳ المنشور القادم: <b>{next_in()}</b>",
        sep(),
    ]
    if not STATE["target"]:
        lines.append("❗️ اربط القناة أولاً من زر «📡 القناة»")
    elif not n:
        lines.append("❗️ أضف منشوراتك من زر «➕ إضافة منشورات»")
    return "\n".join(lines)


def panel_kb() -> InlineKeyboardMarkup:
    running = STATE["running"]
    return InlineKeyboardMarkup(
        [
            [
                InlineKeyboardButton("➕ إضافة منشورات", callback_data="pb|add"),
                InlineKeyboardButton("👁 معاينة التالي", callback_data="pb|next"),
            ],
            [
                InlineKeyboardButton(f"⏱ المدة ({STATE['interval']} د)", callback_data="pb|interval"),
                InlineKeyboardButton("📡 القناة", callback_data="pb|chat"),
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
            await context.bot.send_photo(
                chat_id=update.message.chat_id,
                photo=BANNER.open("rb"),
                caption=panel_text(),
                parse_mode=ParseMode.HTML,
                reply_markup=panel_kb(),
            )
            return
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
    PENDING["chat"] = True
    await update.message.reply_text(
        "📡 <b>ربط القناة/المجموعة</b>\n\n"
        "أرسل أحد التالي:\n"
        "• معرّفها: <code>@my_channel</code>\n"
        "• أو رابطها: <code>https://t.me/my_channel</code>\n"
        "• أو <b>حوّل</b> أي رسالة منها إلى هنا\n\n"
        "⚠️ لازم تضيف البوت <b>أدمن</b> بالقناة/المجموعة أولاً.",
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

    STATE["target"] = chat.id
    STATE["target_name"] = html.escape(chat.title or chat.username or str(chat.id))
    save_state()

    note = "✅ البوت أدمن — جاهز للنشر." if is_admin else (
        "⚠️ البوت <b>ليس أدمن</b> بعد. أضفه أدمن (صلاحية نشر) وإلا سيفشل النشر."
    )
    await update.message.reply_text(
        f"📡 <b>تم الربط</b>\n{sep()}\n"
        f"الاسم: <b>{STATE['target_name']}</b>\n"
        f"المعرّف: <code>{chat.id}</code>\n\n{note}",
        parse_mode=ParseMode.HTML,
        reply_markup=panel_kb(),
    )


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
        "<b>1)</b> أضف البوت <b>أدمن</b> في قناتك/مجموعتك.\n"
        "<b>2)</b> اضغط «📡 القناة» وأرسل @اسم_القناة.\n"
        "<b>3)</b> اضغط «➕ إضافة منشورات» وأرسل كل منشوراتك (نص/صورة/فيديو/ألبوم).\n"
        "<b>4)</b> «✅ خلصت» ثم حدّد المدة «⏱».\n\n"
        "أوامر سريعة:\n"
        "<code>/panel</code> · <code>/add</code> · <code>/done</code>\n"
        "<code>/setchat @name</code> · <code>/interval 15</code> · <code>/status</code>",
        parse_mode=ParseMode.HTML,
    )


# ---------------------------------------------------------------------------
# إضافة المنشورات
# ---------------------------------------------------------------------------

async def start_add(chat_id: int, context: ContextTypes.DEFAULT_TYPE) -> None:
    global STATUS_MSG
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
    target = STATE.get("target_name") or "غير محددة"
    if STATE["index"] >= n:
        STATE["index"] = 0
        STATE["next_at"] = time.time() + STATE["interval"] * 60
        save_state()
    text = (
        f"✅ <b>تم تثبيت المنشورات</b>\n{sep()}\n"
        f"🗂 العدد الكلي: <b>{n}</b>\n"
        f"📡 القناة: <b>{html.escape(target)}</b>\n"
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

    if PENDING.get("chat"):
        PENDING.pop("chat", None)
        if msg.forward_from_chat is not None:
            chat = msg.forward_from_chat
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

    if not PENDING.get("add"):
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
    STATE["target"] = cid
    STATE["target_name"] = html.escape(title)
    save_state()
    note = "✅ البوت أدمن — جاهز للنشر." if is_admin else "⚠️ أضف البوت أدمن وإلا سيفشل النشر."
    await update.message.reply_text(
        f"📡 <b>تم الربط</b>\n{sep()}\nالاسم: <b>{STATE['target_name']}</b>\n"
        f"المعرّف: <code>{cid}</code>\n\n{note}",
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
            f"📡 القناة: <b>{STATE.get('target_name') or 'غير محددة'}</b>\n\n"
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
    if not STATE["target"]:
        if manual:
            await context.bot.send_message(OWNER_ID, "❗️ اربط القناة أولاً (📡 القناة).")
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

    try:
        await _send_entry(context, STATE["target"], entry)
    except (RetryAfter, TimedOut, NetworkError) as exc:
        log.warning("post retry: %r", exc)
        STATE["errors"] += 1
        save_state()
        return False
    except Exception as exc:  # noqa: BLE001
        log.exception("post failed")
        STATE["errors"] += 1
        save_state()
        text = str(exc)[:200]
        if "not enough rights" in text.lower() or "chat not found" in text.lower() or "bot was blocked" in text.lower():
            STATE["running"] = False
            save_state()
            await context.bot.send_message(
                OWNER_ID,
                f"⛔️ <b>توقف النشر — مشكلة في الصلاحيات</b>\n{sep()}\n"
                f"<code>{html.escape(text)}</code>\n\n"
                "تأكد أن البوت <b>أدمن</b> بالقناة (صلاحية نشر رسائل).\n"
                "وبعدها اضغط «▶️ تشغيل».",
                parse_mode=ParseMode.HTML,
                reply_markup=panel_kb(),
            )
        else:
            await context.bot.send_message(
                OWNER_ID,
                f"⚠️ <b>فشل نشر منشور</b>\n<code>{html.escape(text)}</code>\n\n"
                "غالباً انحذفت الرسالة الأصلية من محادتنا. أعد إضافتها.",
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
    log.info("posted #%s (entry %s/%s)", STATE["posted"], idx + 1, n)
    if manual:
        await context.bot.send_message(
            OWNER_ID,
            f"✅ انشره الآن للقناة (منشور {idx + 1}/{n}).\n⏳ التالي بعد {next_in()}.",
            reply_markup=panel_kb(),
        )
    return True


async def scheduler(context: ContextTypes.DEFAULT_TYPE) -> None:
    while True:
        try:
            import_pending()
            if STATE["running"] and STATE["target"] and STATE["posts"]:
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
        await q.edit_message_text(
            f"⏱ <b>المدة بين المنشورات</b>\n{sep()}\nاختر، أو أرسل <code>/interval 15</code>",
            parse_mode=ParseMode.HTML,
            reply_markup=interval_kb(),
        )
    elif action == "setint" and len(parts) > 2 and parts[2].isdigit():
        set_interval(int(parts[2]))
        await q.edit_message_text(
            f"✅ كل <b>{STATE['interval']} دقيقة</b> منشور.\n⏳ التالي: <b>{next_in()}</b>\n{sep()}",
            parse_mode=ParseMode.HTML,
            reply_markup=panel_kb(),
        )
    elif action == "chat":
        PENDING["chat"] = True
        await q.edit_message_text(
            "📡 <b>ربط القناة</b>\n\n"
            "أرسل الآن <code>@اسم_القناة</code> أو رابطها، أو <b>حوّل</b> رسالة منها.\n"
            "لازم البوت يكون <b>أدمن</b> هناك.",
            parse_mode=ParseMode.HTML,
            reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("🔙 رجوع", callback_data="pb|panel")]]),
        )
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
            await q.edit_message_text(
                "⚠️ ما قدرت أنشر — تأكد من ربط القناة + وجود منشورات + صلاحية الأدمن.",
                reply_markup=panel_kb(),
            )
    elif action == "list":
        n = len(STATE["posts"])
        await q.edit_message_text(
            f"🗂 <b>إدارة القائمة</b>\n{sep()}\n"
            f"العدد: <b>{n}</b> منشوراً\n"
            f"الموضع الحالي: <b>{min(STATE['index'] + 1, n) if n else 0}</b>\n"
            f"تم النشر: <b>{STATE['posted']}</b>\n{sep()}\n"
            "حذف الكل يحتاج تأكيد.",
            parse_mode=ParseMode.HTML,
            reply_markup=list_kb(),
        )
    elif action == "reset":
        STATE["index"] = 0
        STATE["next_at"] = time.time() + STATE["interval"] * 60
        save_state()
        await _edit_panel(q)
    elif action == "clear":
        await q.edit_message_text(
            f"⚠️ <b>تأكيد</b>\n{sep()}\nسيتم حذف <b>{len(STATE['posts'])}</b> منشوراً من القائمة.\n"
            "الرسائل نفسها تبقى في المحادثة (بس البوت بينساها).",
            parse_mode=ParseMode.HTML,
            reply_markup=InlineKeyboardMarkup(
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
        await q.edit_message_text(stats_text(), parse_mode=ParseMode.HTML, reply_markup=panel_kb())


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
        f"📡 القناة: <b>{STATE.get('target_name') or 'غير محددة'}</b>"
    )


async def _edit_panel(q) -> None:
    try:
        await q.edit_message_text(panel_text(), parse_mode=ParseMode.HTML, reply_markup=panel_kb())
    except BadRequest as exc:
        if "not modified" not in str(exc).lower():
            await q.message.reply_text(panel_text(), parse_mode=ParseMode.HTML, reply_markup=panel_kb())
    except Exception:
        await q.message.reply_text(panel_text(), parse_mode=ParseMode.HTML, reply_markup=panel_kb())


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
    log.info("%s يعمل … posts=%s target=%s interval=%s",
             BRAND, len(STATE["posts"]), STATE["target"], STATE["interval"])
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
