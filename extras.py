"""
إضافات SAVEORA — تُحمَّل من bot.py ولا تغيّر أي منطق قائم:

  📝 تحويل الصوت/الفيديو إلى كلام مكتوب (Gemini) + زر «لخّصلي الكلام»
  🎧 العزل القوي (strong_sep.py) بنظام رصيد: 3 مرات مجاناً كل يوم
  ⚡️ العزل السريع للملفات المرفوعة (نفس المحرّك القديم)
  🎁 دعوات: كل صديق يدخل من لينكك = +5 مرات
  📢 اشتراك في القناة = +5 مرات هدية
  👑 المالك بلا حدود

كل شيء داخل try/except: أي فشل هنا لا يوقف بوت التحميل.
"""

from __future__ import annotations

import base64
import html
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
import uuid
from datetime import date
from pathlib import Path
from typing import Any
from urllib.parse import quote

from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.constants import ChatAction
from telegram.error import BadRequest
from telegram.ext import (
    CallbackQueryHandler,
    CommandHandler,
    ContextTypes,
    MessageHandler,
    filters,
)

B: Any = None                      # وحدة bot.py (تُمرَّر من install)
FILE_JOBS: dict[str, dict] = {}    # token → وصف الملف المرفوع
MEMO: dict[str, dict] = {}         # token → {"text": النص, "uid": ...}
SEEN: dict[int, float] = {}        # rate limit

MAX_FILE_MB = 20                   # حد تنزيل ملفات تلغرام للبوتات
MAX_AUDIO_MIN = 12                 # حد مدة التحويل/العزل القوي
FREE_PER_DAY = 3
REF_BONUS = 5
CH_BONUS = 5

AI_KEY = os.getenv("AI_KEY", "").strip()
_AI_KEY = AI_KEY
AI_BASE = (os.getenv("AI_BASE", "") or "https://generativelanguage.googleapis.com/v1beta").rstrip("/")
AI_MODELS = [
    "gemini-3.1-flash-lite",
    "gemini-3.5-flash",
    "gemini-3.6-flash",
    "gemini-3.8-flash",
    "gemini-3.1-flash-lite-preview",
]
REWARD_CHANNEL = os.getenv("REWARD_CHANNEL", "").strip()

TRANSCRIBE_PROMPT = (
    "حوّل كل الكلام الموجود في هذا المقطع إلى نص مكتوب كما هو تماماً، "
    "بنفس اللغة المنطوقة (عربي/إنجليزي/غيره)، مع علامات ترقيم وفواصل أسطر عند تغيّر المتحدث أو الموضوع. "
    "لا تكتب أي مقدمة أو تعليق أو وصف للموسيقى — النص فقط. "
    "إذا لم يوجد كلام اكتب: (لا يوجد كلام واضح)."
)

SUMMARY_PROMPT = (
    "لخّص النص التالي بالعربية بشكل واضح ومرتّب: أولاً جملة واحدة تشرح الفكرة العامة، "
    "ثم 5 إلى 9 نقاط قصيرة بأهم ما ورد. لا تخترع معلومات غير موجودة.\n\n"
)


# ---------------------------------------------------------------------------
# التهيئة
# ---------------------------------------------------------------------------

def install(bot_module: Any) -> None:
    global B
    B = bot_module


def db_path() -> Path:
    p = Path(B.DATA_DIR) / "credits.db"
    p.parent.mkdir(parents=True, exist_ok=True)
    return p


def key_file() -> Path:
    p = Path(B.DATA_DIR) / "ai.json"
    p.parent.mkdir(parents=True, exist_ok=True)
    return p


def ai_key() -> str:
    """المفتاح من البيئة أو من _data/ai.json (يُضبط بأمر /setkey من المالك)."""
    global _AI_KEY
    if _AI_KEY:
        return _AI_KEY
    try:
        data = json.loads(key_file().read_text("utf-8"))
        _AI_KEY = str(data.get("key") or "").strip()
    except Exception:
        _AI_KEY = ""
    return _AI_KEY


def save_key(key: str) -> None:
    global _AI_KEY
    _AI_KEY = key.strip()
    key_file().write_text(json.dumps({"provider": "gemini", "key": _AI_KEY}), "utf-8")


def _conn() -> sqlite3.Connection:
    con = sqlite3.connect(db_path(), timeout=15)
    con.execute(
        """
        CREATE TABLE IF NOT EXISTS c (
            uid      INTEGER PRIMARY KEY,
            name     TEXT,
            day      TEXT DEFAULT '',
            used     INTEGER DEFAULT 0,
            bonus    INTEGER DEFAULT 0,
            ref_by   INTEGER DEFAULT 0,
            ch_bonus INTEGER DEFAULT 0,
            total    INTEGER DEFAULT 0,
            created  TEXT DEFAULT ''
        )
        """
    )
    con.commit()
    return con


def _row(uid: int, name: str = "") -> dict:
    con = _conn()
    try:
        cur = con.execute("SELECT uid,name,day,used,bonus,ref_by,ch_bonus,total,created FROM c WHERE uid=?", (uid,))
        r = cur.fetchone()
        if not r:
            con.execute(
                "INSERT INTO c (uid,name,day,used,bonus,ref_by,ch_bonus,total,created) VALUES (?,?,?,0,0,0,0,0,?)",
                (uid, (name or "")[:60], "", time.strftime("%Y-%m-%d")),
            )
            con.commit()
            cur = con.execute("SELECT uid,name,day,used,bonus,ref_by,ch_bonus,total,created FROM c WHERE uid=?", (uid,))
            r = cur.fetchone()
        keys = ("uid", "name", "day", "used", "bonus", "ref_by", "ch_bonus", "total", "created")
        return dict(zip(keys, r))
    finally:
        con.close()


def _exec(sql: str, args: tuple = ()) -> None:
    con = _conn()
    try:
        con.execute(sql, args)
        con.commit()
    finally:
        con.close()


def credits_left(uid: int, name: str = "") -> tuple[int, int]:
    """(المتبقي اليوم, الرصيد الإضافي)"""
    r = _row(uid, name)
    used = r["used"] if r["day"] == date.today().isoformat() else 0
    return max(0, FREE_PER_DAY - used), max(0, int(r["bonus"] or 0))


def spend(uid: int, name: str = "") -> bool:
    if B.is_admin(uid):
        return True
    daily, bonus = credits_left(uid, name)
    today = date.today().isoformat()
    if daily > 0:
        _exec("UPDATE c SET used=used+1, day=?, total=total+1 WHERE uid=?", (today, uid))
        return True
    if bonus > 0:
        _exec("UPDATE c SET bonus=bonus-1, total=total+1, day=? WHERE uid=?", (today, uid))
        return True
    return False


def add_bonus(uid: int, n: int, name: str = "") -> None:
    _row(uid, name)
    _exec("UPDATE c SET bonus=bonus+? WHERE uid=?", (n, uid))


def is_new_user(uid: int) -> bool:
    con = _conn()
    try:
        return con.execute("SELECT 1 FROM c WHERE uid=?", (uid,)).fetchone() is None
    finally:
        con.close()


def set_ref(uid: int, inviter: int, name: str = "") -> bool:
    if uid == inviter:
        return False
    _row(uid, name)
    con = _conn()
    try:
        r = con.execute("SELECT ref_by FROM c WHERE uid=?", (uid,)).fetchone()
        if r and int(r[0] or 0):
            return False
        con.execute("UPDATE c SET ref_by=? WHERE uid=?", (inviter, uid))
        con.commit()
        return True
    finally:
        con.close()


def channel_claimed(uid: int) -> bool:
    con = _conn()
    try:
        r = con.execute("SELECT ch_bonus FROM c WHERE uid=?", (uid,)).fetchone()
        return bool(r and int(r[0] or 0))
    finally:
        con.close()


def mark_channel(uid: int) -> None:
    _exec("UPDATE c SET ch_bonus=1, bonus=bonus+? WHERE uid=?", (CH_BONUS, uid))


# ---------------------------------------------------------------------------
# القناة + اللينك
# ---------------------------------------------------------------------------

def reward_channel() -> str:
    if REWARD_CHANNEL:
        return REWARD_CHANNEL
    try:
        return str(B.conf().get("channel") or "")
    except Exception:
        return ""


def channel_url(ch: str) -> str:
    ch = (ch or "").strip()
    if not ch:
        return ""
    if ch.startswith("http"):
        return ch
    return f"https://t.me/{ch.lstrip('@')}"


def bot_username(context) -> str:
    return (getattr(context.bot, "username", "") or os.getenv("BOT_USERNAME", "") or "").lstrip("@")


def ref_link(context, uid: int) -> str:
    uname = bot_username(context)
    return f"https://t.me/{uname}?start=ref{uid}" if uname else ""


async def is_channel_member(context, uid: int) -> bool:
    ch = reward_channel()
    if not ch:
        return False
    try:
        m = await context.bot.get_chat_member(ch, uid)
        return m.status in {"member", "administrator", "creator"}
    except Exception:
        return False


# ---------------------------------------------------------------------------
# Gemini
# ---------------------------------------------------------------------------

def _gemini_call(parts: list[dict], max_tokens: int = 4096) -> str:
    key = ai_key()
    if not key:
        raise RuntimeError("مفتاح الذكاء الاصطناعي غير مضبوط — أرسل /setkey للمالك")
    body = {
        "contents": [{"parts": parts}],
        "generationConfig": {"temperature": 0.15, "maxOutputTokens": max_tokens},
    }
    payload = json.dumps(body).encode()
    last = ""
    for model in AI_MODELS:
        url = f"{AI_BASE}/models/{model}:generateContent?key={key}"
        for attempt in range(2):
            req = urllib.request.Request(url, data=payload, headers={"Content-Type": "application/json"})
            try:
                with urllib.request.urlopen(req, timeout=180) as r:
                    data = json.loads(r.read())
                cands = data.get("candidates") or []
                if not cands:
                    last = "رد فارغ"
                    break
                chunks = cands[0].get("content", {}).get("parts") or []
                text = "".join(c.get("text", "") for c in chunks).strip()
                if text:
                    return text
                last = "رد فارغ"
                break
            except urllib.error.HTTPError as exc:
                last = f"{exc.code}: {exc.read().decode()[:160]}"
                if exc.code in (429, 500, 503):
                    time.sleep(1.5 + attempt)
                    continue
                break
            except Exception as exc:  # noqa: BLE001
                last = f"{type(exc).__name__}: {str(exc)[:120]}"
                time.sleep(1.0)
                continue
    raise RuntimeError(last or "تعذّر الوصول للموديل")


def transcribe(path: Path) -> str:
    raw = path.read_bytes()
    b64 = base64.b64encode(raw).decode()
    mime = "audio/mpeg" if path.suffix.lower() == ".mp3" else "audio/wav"
    return _gemini_call(
        [
            {"text": TRANSCRIBE_PROMPT},
            {"inline_data": {"mime_type": mime, "data": b64}},
        ],
        max_tokens=8192,
    )


def summarize(text: str) -> str:
    return _gemini_call([{"text": SUMMARY_PROMPT + text[:24000]}], max_tokens=2048)


# ---------------------------------------------------------------------------
# واجهة الكريدت
# ---------------------------------------------------------------------------

def credits_text(context, uid: int, name: str = "") -> str:
    daily, bonus = credits_left(uid, name)
    ch = reward_channel()
    lines = [
        "🎁 <b>رصيدك</b>",
        "━━━━━━━━━━━━━━━━━━",
        f"🎧 العزل القوي مجاناً اليوم: <b>{daily}/{FREE_PER_DAY}</b>",
        f"➕ رصيد إضافي: <b>{bonus}</b>",
        "",
        f"👥 كل صديق يدخل من لينكك = <b>+{REF_BONUS}</b>",
        f"📢 اشتراك في القناة = <b>+{CH_BONUS}</b> هدية",
    ]
    if B.is_admin(uid):
        lines += ["", "👑 أنت المالك — استخدامك <b>بلا حدود</b>."]
    if ch:
        lines += ["", f"📡 القناة: {html.escape(channel_url(ch))}"]
    return "\n".join(lines)


def credits_keyboard(context, uid: int) -> InlineKeyboardMarkup:
    rows: list[list[InlineKeyboardButton]] = []
    ch = reward_channel()
    if ch and not channel_claimed(uid) and not B.is_admin(uid):
        rows.append([InlineKeyboardButton(f"📢 اشترك بالقناة (+{CH_BONUS})", url=channel_url(ch))])
        rows.append([InlineKeyboardButton("✅ اشتركت — احسب الهدية", callback_data="ex|chjoin")])
    link = ref_link(context, uid)
    if link:
        share = f"https://t.me/share/url?url={quote(link)}&text={quote('جرّب بوت SAVEORA — تحميل فيديوهات + تحويل الصوت لكلام')}"
        rows.append([InlineKeyboardButton("📤 شارك لينك الدعوة", url=share)])
    rows.append([InlineKeyboardButton("🔄 تحديث", callback_data="ex|credits")])
    return InlineKeyboardMarkup(rows)


async def cmd_credits(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    uid = update.effective_user.id
    name = update.effective_user.first_name or ""
    _row(uid, name)
    txt = credits_text(context, uid, name)
    link = ref_link(context, uid)
    if link:
        txt += f"\n\n🔗 لينك الدعوة الخاص بك:\n<code>{html.escape(link)}</code>"
    await update.message.reply_text(
        txt, parse_mode="HTML", reply_markup=credits_keyboard(context, uid),
        disable_web_page_preview=True,
    )


async def on_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """دعوة عبر /start ref123 — تُضاف مرة واحدة."""
    msg = update.message
    if msg is None:
        return
    user = update.effective_user
    args = getattr(context, "args", None) or []
    payload = (args[0] if args else "").strip()
    _row(user.id, user.first_name or "")
    if not payload.startswith("ref"):
        return
    try:
        inviter = int(payload[3:])
    except ValueError:
        return
    if set_ref(user.id, inviter, user.first_name or ""):
        add_bonus(inviter, REF_BONUS)
        try:
            await context.bot.send_message(
                inviter,
                f"🎉 <b>صديق جديد انضم من لينكك!</b>\n"
                f"تمت إضافة <b>+{REF_BONUS}</b> إلى رصيدك.\n"
                f"شوف رصيدك: /credits",
                parse_mode="HTML",
            )
        except Exception:
            pass


# ---------------------------------------------------------------------------
# استقبال ملفات المستخدم
# ---------------------------------------------------------------------------

def _media_of(msg) -> tuple[str, Any]:
    if msg.audio:
        return "audio", msg.audio
    if msg.voice:
        return "voice", msg.voice
    if msg.video:
        return "video", msg.video
    if msg.video_note:
        return "video_note", msg.video_note
    if msg.document:
        mime = (msg.document.mime_type or "").lower()
        if mime.startswith("audio"):
            return "audio", msg.document
        if mime.startswith("video"):
            return "video", msg.document
    return "", None


def _cleanup_jobs() -> None:
    now = time.time()
    for t in [t for t, j in FILE_JOBS.items() if now - j["ts"] > 2 * 3600]:
        FILE_JOBS.pop(t, None)
    while len(FILE_JOBS) > 40:
        FILE_JOBS.pop(min(FILE_JOBS, key=lambda k: FILE_JOBS[k]["ts"]), None)


async def on_user_media(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    msg = update.message
    if msg is None:
        return
    user = update.effective_user
    if user is None or not B.is_allowed(user.id):
        return
    if B.is_admin(user.id) and B.PENDING.get(user.id):
        return  # المالك في وضع النشر

    kind, obj = _media_of(msg)
    if not obj:
        return

    B.track_user(user.id, user.first_name or "")
    token = uuid.uuid4().hex[:8]
    FILE_JOBS[token] = {
        "file_id": obj.file_id,
        "kind": kind,
        "uid": user.id,
        "ts": time.time(),
        "name": (getattr(obj, "file_name", None) or f"{kind}_{token}")[:80],
        "duration": int(getattr(obj, "duration", 0) or 0),
        "size": int(getattr(obj, "file_size", 0) or 0),
        "mime": (getattr(obj, "mime_type", "") or ""),
        "width": getattr(obj, "width", None),
        "height": getattr(obj, "height", None),
    }
    _cleanup_jobs()

    size_mb = FILE_JOBS[token]["size"] / 1048576
    note = f"\n📦 {size_mb:.1f} MB" if size_mb else ""
    if size_mb > MAX_FILE_MB:
        note += f"\n⚠️ حد التنزيل {MAX_FILE_MB} MB — الملف أكبر، جرّب نسخة أصغر."

    rows = [
        [InlineKeyboardButton("📝 تحويل لكلام مكتوب", callback_data=f"ex|stt|{token}")],
        [InlineKeyboardButton("🎧 العزل القوي — بدون موسيقى", callback_data=f"ex|strong|{token}")],
        [InlineKeyboardButton("⚡️ العزل السريع", callback_data=f"ex|fast|{token}")],
        [InlineKeyboardButton("🎁 رصيدي", callback_data="ex|credits")],
    ]
    await msg.reply_text(
        "🎬 <b>ملفّك جاهز للمعالجة</b>\n"
        "━━━━━━━━━━━━━━━━━━\n"
        "📝 <b>تحويل لكلام مكتوب</b> — النص الكامل + زر تلخيص\n"
        "🎧 <b>العزل القوي</b> — فصل الكلام عن الموسيقى بجودة عالية\n"
        "⚡️ <b>العزل السريع</b> — نفس المحرّك القديم، أسرع\n"
        f"{note}",
        parse_mode="HTML",
        reply_markup=InlineKeyboardMarkup(rows),
    )


# ---------------------------------------------------------------------------
# أزرار الفيديو المُحمَّل (تُضاف لكيبورد bot.py)
# ---------------------------------------------------------------------------

def extra_media_rows(token: str) -> list[list[InlineKeyboardButton]]:
    return [
        [InlineKeyboardButton("🎧 العزل القوي (جودة أعلى)", callback_data=f"ex|strong|{token}")],
        [InlineKeyboardButton("📝 تحويل لكلام مكتوب", callback_data=f"ex|stt|{token}")],
    ]


# ---------------------------------------------------------------------------
# تنزيل ملف المستخدم
# ---------------------------------------------------------------------------

async def _fetch_file(context, job: dict, workdir: Path) -> Path:
    if job["size"] and job["size"] > MAX_FILE_MB * 1048576:
        raise RuntimeError(
            f"حجم الملف {job['size'] / 1048576:.1f} MB — الحد {MAX_FILE_MB} MB "
            "(قيود تلغرام على تنزيل ملفات البوتات)."
        )
    ext = Path(job["name"]).suffix or {
        "audio": ".mp3", "voice": ".ogg", "video": ".mp4", "video_note": ".mp4",
    }.get(job["kind"], ".bin")
    dest = workdir / f"src{ext}"
    tgf = await context.bot.get_file(job["file_id"])
    await tgf.download_to_drive(str(dest))
    if not dest.exists() or dest.stat().st_size == 0:
        raise RuntimeError("تعذّر تنزيل الملف من تلغرام.")
    return dest


def _job_from_token(token: str) -> dict | None:
    """يحوّل توكن (ملف مرفوع أو فيديو محمّل) إلى وصف موحّد."""
    fj = FILE_JOBS.get(token)
    if fj:
        return {"source": "upload", **fj}
    jb = B.JOBS.get(token)
    if jb:
        return {
            "source": "download",
            "path": jb["path"],
            "uid": jb["user"],
            "duration": jb.get("duration") or 0,
            "width": jb.get("width"),
            "height": jb.get("height"),
            "name": (jb.get("title") or "video")[:80],
            "ext": jb.get("ext") or ".mp4",
            "kind": "video" if jb.get("width") else "audio",
            "size": 0,
        }
    return None


def _is_video(job: dict) -> bool:
    if job.get("kind") in {"video", "video_note"}:
        return True
    if job.get("width"):
        return True
    return (job.get("ext") or "").lower() in {".mp4", ".mkv", ".webm", ".mov", ".m4v"}


# ---------------------------------------------------------------------------
# المعالجة
# ---------------------------------------------------------------------------

async def _extract_audio(src: Path, dest: Path) -> None:
    loop = __import__("asyncio").get_running_loop()
    await loop.run_in_executor(
        None,
        lambda: B.run_ffmpeg(["-y", "-i", str(src), "-vn", "-ac", "2", "-ar", "44100", str(dest)]),
    )


async def _strong_vocals(wav: Path, outdir: Path, prog: dict) -> Path:
    import asyncio

    def work() -> Path:
        sys.path.insert(0, str(Path(__file__).resolve().parent))
        import strong_sep

        x, sr = strong_sep.read_wav(wav)
        y = strong_sep.separate(x, sr, progress=lambda p: prog.__setitem__("pct", p))
        out = outdir / "strong_vocals.wav"
        strong_sep.write_wav(out, y, strong_sep.SR)
        return out

    return await asyncio.get_running_loop().run_in_executor(None, work)


async def _send_result(context, chat_id: int, job: dict, path: Path, caption: str) -> None:
    with open(path, "rb") as fh:
        if _is_video(job) and path.suffix.lower() in {".mp4", ".mkv", ".webm"}:
            await context.bot.send_video(
                chat_id=chat_id, video=fh, filename=path.name, caption=caption,
                parse_mode="HTML", width=job.get("width"), height=job.get("height"),
                duration=job.get("duration") or None, supports_streaming=True,
                read_timeout=600, write_timeout=900,
            )
        else:
            await context.bot.send_audio(
                chat_id=chat_id, audio=fh, filename=path.name, caption=caption,
                parse_mode="HTML", title=(Path(job.get("name") or "audio").stem)[:60],
                read_timeout=600, write_timeout=900,
            )


async def do_strong(update: Update, context: ContextTypes.DEFAULT_TYPE, token: str) -> None:
    q = update.callback_query
    uid = q.from_user.id
    job = _job_from_token(token)
    if not job:
        await _edit(q, "⌛️ انتهت صلاحية الملف — أرسله من جديد.")
        return
    if job["uid"] != uid:
        await _edit(q, "⛔ هذا الملف ليس لك.")
        return
    if not B.ffmpeg_exe():
        await _edit(q, "🎞 ffmpeg غير متاح على السيرفر — أبلغ المالك.")
        return
    if job.get("duration") and job["duration"] > MAX_AUDIO_MIN * 60:
        await _edit(
            q,
            f"⏱ المقطع {B.fmt_duration(job['duration'])} أطول من حد العزل القوي "
            f"({MAX_AUDIO_MIN} دقيقة). جرّب مقطعاً أقصر أو ⚡️ العزل السريع.",
        )
        return
    if not B.is_admin(uid) and not spend(uid, q.from_user.first_name or ""):
        await _edit(
            q,
            "🎁 <b>انتهى رصيد العزل القوي لهذا اليوم</b>\n"
            f"المجاني: {FREE_PER_DAY} مرات كل يوم.\n\n"
            "👥 كل صديق يدخل من لينكك = +5\n"
            "📢 اشترك بالقناة = +5\n\n"
            "شوف رصيدك: /credits",
            kb=credits_keyboard(context, uid),
        )
        return

    workdir = Path(tempfile.mkdtemp(prefix="saveora_strong_"))
    try:
        await _edit(q, "🎧 <b>1/3 · تجهيز الملف…</b>", parse_mode="HTML")
        if job["source"] == "upload":
            src = await _fetch_file(context, job, workdir)
        else:
            src = Path(job["path"])
            if not src.exists():
                await _edit(q, "⌛️ انتهت صلاحية الملف — أرسله من جديد.")
                return
        try:
            await context.bot.send_chat_action(q.message.chat_id, ChatAction.UPLOAD_VOICE)
        except Exception:
            pass

        wav = workdir / "audio.wav"
        await _extract_audio(src, wav)

        await _edit(q, "🎧 <b>2/3 · العزل القوي…</b>\n<i>يفصل الكلام عن الموسيقى بدقة أعلى</i>", parse_mode="HTML")
        prog = {"pct": 0.0}
        task = __import__("asyncio").ensure_future(_strong_vocals(wav, workdir, prog))
        last = 0.0
        while not task.done():
            await __import__("asyncio").sleep(2)
            if time.time() - last < 5:
                continue
            last = time.time()
            pct = float(prog.get("pct") or 0) * 100
            await _edit(
                q,
                f"🎧 <b>العزل القوي</b>\n<code>{B.progress_bar(pct)}</code> {pct:.0f}%\n"
                "<i>كل ما طال الوقت كل ما صفا الصوت أكثر</i>",
                parse_mode="HTML",
            )
        vocals = await task

        await _edit(q, "📤 <b>3/3 · جاري الإرسال…</b>", parse_mode="HTML")
        if _is_video(job):
            out = workdir / "strong.mp4"
            await __import__("asyncio").get_running_loop().run_in_executor(
                None,
                lambda: B.run_ffmpeg([
                    "-y", "-i", str(src), "-i", str(vocals),
                    "-map", "0:v:0", "-map", "1:a:0", "-c:v", "copy",
                    "-c:a", "aac", "-b:a", "192k", "-shortest", str(out),
                ], timeout=1800),
            )
            caption = "🎧 <b>بدون موسيقى — العزل القوي</b>"
        else:
            out = workdir / "strong.mp3"
            await __import__("asyncio").get_running_loop().run_in_executor(
                None,
                lambda: B.run_ffmpeg([
                    "-y", "-i", str(vocals), "-c:a", "libmp3lame", "-b:a", "192k", str(out),
                ]),
            )
            caption = "🎧 <b>بدون موسيقى — العزل القوي</b>"

        await _send_result(context, q.message.chat_id, job, out, caption)
        daily, bonus = credits_left(uid)
        if not B.is_admin(uid):
            await context.bot.send_message(
                q.message.chat_id,
                f"✅ تم — باقي لك اليوم: <b>{daily}</b> + رصيد إضافي <b>{bonus}</b>\n"
                "🎁 زيد رصيدك: /credits",
                parse_mode="HTML",
            )
        try:
            await q.delete_message()
        except Exception:
            pass
    except Exception as exc:  # noqa: BLE001
        B.log.exception("strong separation failed")
        await _edit(q, f"❌ <b>فشل العزل القوي</b>\n\n<code>{html.escape(str(exc)[:300])}</code>", parse_mode="HTML")
    finally:
        shutil.rmtree(workdir, ignore_errors=True)


async def do_fast(update: Update, context: ContextTypes.DEFAULT_TYPE, token: str) -> None:
    q = update.callback_query
    uid = q.from_user.id
    job = _job_from_token(token)
    if not job:
        await _edit(q, "⌛️ انتهت صلاحية الملف — أرسله من جديد.")
        return
    if job["uid"] != uid:
        await _edit(q, "⛔ هذا الملف ليس لك.")
        return
    if job.get("duration") and job["duration"] > B.SEP_MAX_MINUTES * 60:
        await _edit(q, f"⏱ الحد {B.SEP_MAX_MINUTES} دقيقة للعزل السريع.")
        return

    workdir = Path(tempfile.mkdtemp(prefix="saveora_fast_"))
    try:
        await _edit(q, "⚡️ <b>جاري العزل السريع…</b>", parse_mode="HTML")
        if job["source"] == "upload":
            src = await _fetch_file(context, job, workdir)
            fake = {
                "path": str(src), "ext": src.suffix.lower(), "duration": job.get("duration") or 0,
                "width": job.get("width"), "height": job.get("height"), "title": job.get("name") or "",
            }
        else:
            fake = {
                "path": job["path"], "ext": job.get("ext") or ".mp4",
                "duration": job.get("duration") or 0, "width": job.get("width"),
                "height": job.get("height"), "title": job.get("name") or "",
            }
        loop = __import__("asyncio").get_running_loop()
        out = await loop.run_in_executor(None, B.build_stripped, fake, workdir, "fast", None)
        await _edit(q, "📤 <b>جاري الإرسال…</b>", parse_mode="HTML")
        await _send_result(context, q.message.chat_id, job, out, "⚡️ <b>بدون موسيقى — العزل السريع</b>")
        try:
            await q.delete_message()
        except Exception:
            pass
    except Exception as exc:  # noqa: BLE001
        B.log.exception("fast separation failed")
        await _edit(q, f"❌ <b>فشل العزل السريع</b>\n\n<code>{html.escape(str(exc)[:300])}</code>", parse_mode="HTML")
    finally:
        shutil.rmtree(workdir, ignore_errors=True)


async def do_stt(update: Update, context: ContextTypes.DEFAULT_TYPE, token: str) -> None:
    import asyncio

    q = update.callback_query
    uid = q.from_user.id
    job = _job_from_token(token)
    if not job:
        await _edit(q, "⌛️ انتهت صلاحية الملف — أرسله من جديد.")
        return
    if job["uid"] != uid:
        await _edit(q, "⛔ هذا الملف ليس لك.")
        return
    if not ai_key():
        await _edit(q, "🧠 <b>التحويل غير مفعّل</b>\nالمالك يضبطه بأمر: <code>/setkey &lt;المفتاح&gt;</code>")
        return
    if job.get("duration") and job["duration"] > MAX_AUDIO_MIN * 60:
        await _edit(q, f"⏱ الحد {MAX_AUDIO_MIN} دقيقة للتحويل. جرّب مقطعاً أقصر.")
        return
    if time.time() - SEEN.get(uid, 0) < 3:
        await _edit(q, "⏳ لحظة… لا تكرر الطلب بسرعة.")
        return
    SEEN[uid] = time.time()

    workdir = Path(tempfile.mkdtemp(prefix="saveora_stt_"))
    try:
        await _edit(q, "📝 <b>1/2 · استخراج الصوت…</b>", parse_mode="HTML")
        if job["source"] == "upload":
            src = await _fetch_file(context, job, workdir)
        else:
            src = Path(job["path"])
        mp3 = workdir / "speech.mp3"
        await asyncio.get_running_loop().run_in_executor(
            None,
            lambda: B.run_ffmpeg([
                "-y", "-i", str(src), "-vn", "-ac", "1", "-ar", "16000",
                "-c:a", "libmp3lame", "-b:a", "40k", str(mp3),
            ], timeout=1200),
        )
        if mp3.stat().st_size > 18 * 1048576:
            await _edit(q, "⏱ المقطع طويل جداً للتحويل — جرّب مقطعاً أقصر من 10 دقائق.")
            return

        await _edit(q, "📝 <b>2/2 · تحويل الكلام إلى نص…</b>\n<i>ثوانٍ قليلة…</i>", parse_mode="HTML")
        text = await asyncio.get_running_loop().run_in_executor(None, transcribe, mp3)
        text = text.strip()
        if not text:
            text = "(لا يوجد كلام واضح)"

        MEMO[token] = {"text": text, "uid": uid, "ts": time.time()}
        head = "📝 <b>الكلام المكتوب</b>\n━━━━━━━━━━━━━━━━━━\n"
        chunks = [text[i : i + 3500] for i in range(0, len(text), 3500)] or [text]
        await q.message.reply_text(head + html.escape(chunks[0]), parse_mode="HTML")
        for extra in chunks[1:]:
            await q.message.reply_text(html.escape(extra), parse_mode="HTML")
        await q.message.reply_text(
            "✅ خلص التحويل. تحب نختصره؟",
            reply_markup=InlineKeyboardMarkup(
                [[InlineKeyboardButton("🧠 لخّصلي الكلام", callback_data=f"ex|sum|{token}")]]
            ),
        )
        try:
            await q.delete_message()
        except Exception:
            pass
    except Exception as exc:  # noqa: BLE001
        B.log.exception("stt failed")
        await _edit(q, f"❌ <b>فشل التحويل</b>\n\n<code>{html.escape(str(exc)[:300])}</code>", parse_mode="HTML")
    finally:
        shutil.rmtree(workdir, ignore_errors=True)


async def do_sum(update: Update, context: ContextTypes.DEFAULT_TYPE, token: str) -> None:
    import asyncio

    q = update.callback_query
    uid = q.from_user.id
    memo = MEMO.get(token)
    if not memo or memo["uid"] != uid:
        await _edit(q, "⌛️ انتهت صلاحية النص — حوّل الملف من جديد.")
        return
    try:
        await q.answer("جاري التلخيص…")
    except Exception:
        pass
    try:
        await q.message.reply_text("🧠 <b>جاري التلخيص…</b>", parse_mode="HTML")
        out = await asyncio.get_running_loop().run_in_executor(None, summarize, memo["text"])
        await q.message.reply_text(
            "🧠 <b>الملخّص</b>\n━━━━━━━━━━━━━━━━━━\n" + html.escape(out[:3900]),
            parse_mode="HTML",
        )
    except Exception as exc:  # noqa: BLE001
        await q.message.reply_text(f"❌ تعذّر التلخيص: <code>{html.escape(str(exc)[:200])}</code>", parse_mode="HTML")


async def _edit(q, text: str, parse_mode: str | None = None, kb=None) -> None:
    try:
        await q.edit_message_text(
            text, parse_mode=parse_mode,
            reply_markup=kb, disable_web_page_preview=True,
        )
    except BadRequest as exc:
        if "not modified" not in str(exc).lower():
            B.log.warning("extras edit: %s", str(exc)[:120])
    except Exception as exc:  # noqa: BLE001
        B.log.warning("extras edit: %s", str(exc)[:120])


# ---------------------------------------------------------------------------
# الموجّه
# ---------------------------------------------------------------------------

async def on_callback(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    q = update.callback_query
    if q is None:
        return
    data = q.data or ""
    parts = data.split("|", 2)
    action = parts[1] if len(parts) > 1 else ""
    token = parts[2] if len(parts) > 2 else ""
    uid = q.from_user.id

    try:
        await q.answer()
    except Exception:
        pass

    if action == "credits":
        txt = credits_text(context, uid, q.from_user.first_name or "")
        link = ref_link(context, uid)
        if link:
            txt += f"\n\n🔗 لينك الدعوة:\n<code>{html.escape(link)}</code>"
        await _edit(q, txt, parse_mode="HTML", kb=credits_keyboard(context, uid))
        return
    if action == "chjoin":
        ch = reward_channel()
        if not ch:
            await _edit(q, "📢 لم تُحدَّد قناة بعد — أبلغ المالك.")
            return
        if channel_claimed(uid):
            await _edit(q, "✅ أخذت هدية القناة من قبل.")
            return
        if await is_channel_member(context, uid):
            _row(uid, q.from_user.first_name or "")
            mark_channel(uid)
            await _edit(q, f"🎉 تم! أُضيف <b>+{CH_BONUS}</b> لرصيدك.\nشوف: /credits", parse_mode="HTML")
        else:
            await _edit(
                q,
                "❌ لسا ما شفتك مشترك بالقناة.\nاشترك أولاً ثم اضغط الزر مرة ثانية.",
                kb=InlineKeyboardMarkup([
                    [InlineKeyboardButton("📢 افتح القناة", url=channel_url(ch))],
                    [InlineKeyboardButton("✅ اشتركت — احسب", callback_data="ex|chjoin")],
                ]),
            )
        return
    if action == "stt":
        await do_stt(update, context, token)
        return
    if action == "sum":
        await do_sum(update, context, token)
        return
    if action == "strong":
        await do_strong(update, context, token)
        return
    if action == "fast":
        await do_fast(update, context, token)
        return


def register(app) -> None:
    app.add_handler(CommandHandler("credits", cmd_credits))
    app.add_handler(CommandHandler("setkey", cmd_setkey))
    app.add_handler(CallbackQueryHandler(on_callback, pattern=r"^ex\|"))
    app.add_handler(
        MessageHandler(
            filters.AUDIO
            | filters.VOICE
            | filters.VIDEO
            | filters.VIDEO_NOTE
            | filters.Document.AUDIO
            | filters.Document.VIDEO,
            on_user_media,
        ),
        group=1,
    )
    B.log.info("✨ الإضافات جاهزة: تحويل كلام + عزل قوي + رصيد (AI=%s)", bool(ai_key()))


async def cmd_setkey(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """المالك فقط: /setkey <المفتاح> — يحفظه ويختبره فوراً."""
    import asyncio

    user = update.effective_user
    if not B.is_admin(user.id):
        return
    args = context.args or []
    if not args:
        k = ai_key()
        state = f"مضبوط ✅ (…{k[-6:]})" if k else "غير مضبوط ❌"
        await update.message.reply_text(
            f"🔑 مفتاح الذكاء الاصطناعي: {state}\n\n"
            "لضبطه أرسل:\n<code>/setkey المفتاح</code>",
            parse_mode="HTML",
        )
        return

    if len(args) >= 2 and args[0].lower() in {"gemini", "google"}:
        args = args[1:]
    key = args[0].strip()
    try:
        await update.message.delete()
    except Exception:
        pass

    notice = await context.bot.send_message(user.id, "🔍 أختبر المفتاح…")
    save_key(key)
    try:
        reply = await asyncio.get_running_loop().run_in_executor(
            None, _gemini_call, [{"text": "قل: جاهز"}], 16
        )
    except Exception as exc:  # noqa: BLE001
        await notice.edit_text(
            f"❌ <b>المفتاح لم يعمل</b>\n<code>{html.escape(str(exc)[:200])}</code>",
            parse_mode="HTML",
        )
        return
    await notice.edit_text(
        "✅ <b>تم تفعيل تحويل الكلام والتلخيص</b>\n"
        f"اختبار الرد: <code>{html.escape(reply[:40])}</code>\n\n"
        "أرسل أي ملف صوت/فيديو وجرّب «📝 تحويل لكلام مكتوب».",
        parse_mode="HTML",
    )
