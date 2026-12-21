from __future__ import annotations

import json
import logging
import threading
import time
from datetime import timedelta
from typing import Any

from .config import Config, parse_usernames
from .db import Database, iso, now_iso, utcnow
from .dedupe import choose_best, is_better, normalize_for_match, similarity
from .parser import (
    ParsedPost,
    PreviewError,
    bootstrap_channel,
    fetch_page,
    fetch_posts,
    parse_page,
    validate_channel,
)
from .publisher import Publisher
from .rewriter import Rewriter
from .ads import detect_ad
from .sanitize import (
    strip_all_channel_phrases,
    strip_channel_phrases,
    strip_news_clutter,
    strip_source_signature,
)
from .telegram import TelegramAPI, TelegramError

log = logging.getLogger(__name__)


class NewsBot:
    def __init__(self, config: Config):
        self.config = config
        self._main_db = Database(config.db_path)
        self._local = threading.local()
        self.api = TelegramAPI(config.bot_token)
        self.rewriter = Rewriter(config)
        self.publisher = Publisher(config, self.api)
        self.pending_state: dict[int, str] = {}
        self.next_fetch: dict[str, float] = {}
        self.last_alert: dict[str, float] = {}

    @property
    def db(self) -> Database:
        """Return a per-thread SQLite connection (updates run in their own thread)."""
        if threading.current_thread() is threading.main_thread():
            return self._main_db
        db = getattr(self._local, "db", None)
        if db is None:
            db = Database(self.config.db_path)
            db.initialize()
            self._local.db = db
        return db

    # ------------------------------------------------------------------- startup
    def run(self) -> None:
        self.db.initialize()
        self.db.seed_channels(self.config.seed_channels)
        if self.db.kv_get("paused") == "1":
            removed = self.db.discard_pending_posts()
            if removed:
                log.info("Paused: discarded %d leftover pending post(s)", removed)

        try:
            me = self.api.get_me()
            log.info("Bot started: @%s (%s)", me.get("username"), me.get("id"))
        except Exception as exc:  # noqa: BLE001 - keep the service alive on startup network errors
            log.warning("getMe failed at startup: %s", exc)
            me = {"id": 0, "username": "?"}

        try:
            chat = self.api.get_chat(self.config.target_channel)
            member = (
                self.api.get_chat_member(self.config.target_channel, int(me["id"]))
                if me.get("id")
                else {}
            )
            log.info(
                "Target: %s (%s), bot status=%s, can_post=%s",
                chat.get("title"),
                chat.get("username"),
                member.get("status"),
                member.get("can_post_messages"),
            )
            if member and (
                member.get("status") != "administrator"
                or not member.get("can_post_messages")
            ):
                log.warning("Bot may not be able to post to the target channel")
        except Exception as exc:  # noqa: BLE001 - never crash the whole bot on target check
            log.warning(
                "Could not verify target channel %s: %s",
                self.config.target_channel,
                exc,
            )

        self.bootstrap_channels()
        counts = self.db.counts()
        log.info(
            "Running. dry_run=%s channels=%d rewrite_providers=%s paused=%s pending=%d",
            self.config.dry_run,
            len(self.db.list_channels(enabled_only=True)),
            self.rewriter.providers or ["template"],
            self.db.kv_get("paused") == "1",
            counts.get("pending", 0),
        )

        # Commands and buttons must stay responsive even while a slow rewrite
        # or media upload is in progress, so poll Telegram in its own thread.
        threading.Thread(
            target=self._updates_loop, name="updates", daemon=True
        ).start()

        try:
            while True:
                self._safe(self.fetch_due_channels, "fetch_due_channels")
                self._safe(self.process_due_posts, "process_due_posts")
                time.sleep(1)
        except KeyboardInterrupt:
            log.info("Stopping on KeyboardInterrupt")
        finally:
            self.db.close()

    def _updates_loop(self) -> None:
        while True:
            try:
                self.process_updates()
            except TelegramError as exc:
                # Transient network resets happen on GitHub runners; retry quietly.
                log.warning("Update polling interrupted: %s", exc)
                time.sleep(2)
            except Exception:  # noqa: BLE001 - keep polling through any error
                log.exception("Unhandled error in process_updates")
                time.sleep(2)

    def _safe(self, func: Any, name: str) -> None:
        try:
            func()
        except Exception:  # noqa: BLE001 - the service must keep running
            log.exception("Unhandled error in %s", name)

    def bootstrap_channels(self) -> None:
        for channel in self.db.list_channels(enabled_only=True):
            username = channel["username"]
            if int(channel["last_seen_id"] or 0) > 0:
                self.next_fetch[username] = time.monotonic() + self.config.poll_interval_seconds
                continue
            try:
                latest, title, _ = bootstrap_channel(username)
                self.db.update_channel(
                    username,
                    title=title,
                    last_seen_id=latest,
                    last_fetch_at=now_iso(),
                    clear_error=True,
                )
                log.info("Bootstrapped %s at message %s (%s)", username, latest, title)
            except Exception as exc:  # noqa: BLE001
                self.db.update_channel(username, last_error=str(exc))
                log.warning("Could not bootstrap %s: %s", username, exc)
            self.next_fetch[username] = time.monotonic() + self.config.poll_interval_seconds

    # ------------------------------------------------------------------ fetching
    def fetch_due_channels(self) -> None:
        # While paused: stop receiving altogether; nothing new is stored.
        if self.db.kv_get("paused") == "1":
            return
        monotonic_now = time.monotonic()
        for channel in self.db.list_channels(enabled_only=True):
            username = channel["username"]
            if monotonic_now < self.next_fetch.get(username, 0):
                continue
            self.next_fetch[username] = monotonic_now + self.config.poll_interval_seconds
            last_seen = int(channel["last_seen_id"] or 0)
            if last_seen <= 0:
                try:
                    latest, title, _ = bootstrap_channel(username)
                    self.db.update_channel(
                        username,
                        title=title,
                        last_seen_id=latest,
                        last_fetch_at=now_iso(),
                        clear_error=True,
                    )
                except Exception as exc:  # noqa: BLE001
                    self.db.update_channel(username, last_error=str(exc))
                    log.warning("Bootstrap failed for %s: %s", username, exc)
                continue

            try:
                posts, latest_id = fetch_posts(
                    username,
                    last_seen,
                    max_pages=self.config.fetch_max_pages,
                )
            except Exception as exc:  # noqa: BLE001
                self.db.update_channel(username, last_error=str(exc), last_fetch_at=now_iso())
                log.warning("Fetch failed for %s: %s", username, exc)
                continue

            for post in posts:
                try:
                    self.store_post(post, channel)
                except Exception:  # noqa: BLE001 - one bad post must not stop the others
                    log.exception(
                        "Could not store %s/%s", post.channel, post.message_id
                    )

            self.db.update_channel(
                username,
                last_seen_id=latest_id or last_seen,
                last_fetch_at=now_iso(),
                clear_error=True,
            )
            if posts:
                log.info("Fetched %d new post(s) from %s", len(posts), username)

    def channel_names(self) -> set[str]:
        return {c["username"] for c in self.db.list_channels()}

    def store_post(self, post: ParsedPost, channel: dict[str, Any]) -> None:
        publish_after = iso(
            utcnow() + timedelta(seconds=self.config.publish_grace_seconds)
        )
        text = strip_channel_phrases(post.text, post.channel)
        text = strip_source_signature(text, self.channel_names())
        ad_reason = detect_ad(text) or detect_ad(post.text)
        if ad_reason:
            log.info(
                "Skipped advertisement %s/%s (%s)",
                post.channel,
                post.message_id,
                ad_reason,
            )
            return
        text = strip_news_clutter(text) or text
        post_id = self.db.insert_post(
            channel=post.channel,
            message_id=post.message_id,
            event_time=post.event_time,
            text=text,
            media=post.media,
            url=post.url,
            normalized=normalize_for_match(text),
            publish_after=publish_after,
        )
        if post_id is None:
            return
        log.info("Stored %s/%s id=%s", post.channel, post.message_id, post_id)
        self.dedupe_post(post_id)

    def dedupe_post(self, post_id: int) -> None:
        post = self.db.get_post(post_id)
        if not post:
            return
        if len((post.get("text") or "").strip()) < 20:
            return

        since = iso(utcnow() - timedelta(hours=self.config.dedup_window_hours))
        # Compare only against live posts (pending/sent). Duplicate rows are
        # never used as leaders: chaining through them could drag in stale
        # posts from outside the window and swallow unrelated news.
        recent = self.db.get_recent_posts(
            since, exclude_id=post_id, statuses=("pending", "sent")
        )
        priorities = {
            c["username"]: int(c["priority"] or 0)
            for c in self.db.list_channels()
        }
        post["priority"] = priorities.get(post["channel"], 0)

        matches: list[dict[str, Any]] = []
        for candidate in recent:
            score = similarity(post["text"], candidate["text"])
            if score >= self.config.dedup_threshold:
                candidate["priority"] = priorities.get(candidate["channel"], 0)
                matches.append(candidate)

        if not matches:
            return

        best = choose_best(matches)
        if not best:
            return
        best_score = similarity(post["text"], best["text"])

        if best.get("status") != "sent" and is_better(post, best):
            self.db.promote_leader(post_id, best["id"])
            log.info(
                "New post %s replaced duplicate leader %s (score %.2f)",
                post_id,
                best["id"],
                best_score,
            )
        else:
            self.db.set_duplicate(post_id, best["id"])
            log.info(
                "Post %s marked duplicate of %s (score %.2f)",
                post_id,
                best["id"],
                best_score,
            )

    # ----------------------------------------------------------------- publishing
    CHANNEL_RECENT_LIMIT = 12
    CHANNEL_RECENT_TTL = 20.0

    def _channel_recent_texts(self) -> list[str]:
        """Latest posts visible on the target channel (oldest to newest)."""
        target = (self.config.target_channel or "").strip().lstrip("@")
        if not target:
            return []
        now = time.monotonic()
        cached = getattr(self, "_channel_recent_cache", None)
        if cached is not None and now - cached[0] < self.CHANNEL_RECENT_TTL:
            return list(cached[1])
        texts: list[str] = []
        try:
            html = fetch_page(target)
            posts = parse_page(html, target) or []
            texts = [
                (p.text or "").strip() for p in posts if (p.text or "").strip()
            ][-self.CHANNEL_RECENT_LIMIT :]
        except Exception as exc:  # noqa: BLE001 - fall back to our DB history
            log.debug("Could not read target channel history: %s", exc)
            texts = []
        self._channel_recent_cache = (now, list(texts))
        return texts

    def recent_published_texts(self) -> list[str]:
        """What was recently published on our channel, for dedupe context.

        The target channel itself is the source of truth so posts made by
        admins or other tools are seen too; very recent DB rewrites are
        merged in because a just-published post may not appear on the public
        preview page immediately.
        """
        now = utcnow()
        recent_since = iso(now - timedelta(hours=self.config.dedup_window_hours))
        recent_posts = self.db.get_recent_posts(recent_since, statuses=("sent",))[
            -12:
        ]
        db_texts = [
            (item.get("rewrite") or item.get("text") or "").strip()
            for item in recent_posts
        ]
        channel_texts = self._channel_recent_texts()
        if not channel_texts:
            return [text for text in db_texts if text]
        result = list(channel_texts)
        known = {normalize_for_match(text)[:140] for text in result}
        fresh_cutoff = iso(now - timedelta(seconds=120))
        for item, text in zip(recent_posts, db_texts):
            if not text or (item.get("updated_at") or "") < fresh_cutoff:
                continue
            key = normalize_for_match(text)[:140]
            if key and key not in known:
                result.append(text)
                known.add(key)
        return result[-self.CHANNEL_RECENT_LIMIT :]

    def process_due_posts(self) -> None:
        if self.db.kv_get("paused") == "1":
            return

        # Strict FIFO: always process the earliest pending story first. If it
        # is still in the dedupe grace window or waiting for a retry, stop and
        # wait for it instead of letting newer posts overtake it.
        for _ in range(10):
            if self.db.kv_get("paused") == "1":
                return
            post = self.db.get_next_pending_post()
            if not post:
                return
            now = now_iso()
            if (post.get("publish_after") or "") > now:
                return
            next_attempt = post.get("next_attempt_at")
            if next_attempt and next_attempt > now:
                return

            if post.get("rewrite") is None:
                # Clean posts queued before clutter/branding stripping existed.
                stored = post.get("text") or ""
                clean_text = strip_news_clutter(
                    strip_all_channel_phrases(stored)
                )
                if clean_text and clean_text != stored:
                    self.db.set_text(post["id"], clean_text)
                    post["text"] = clean_text
                    stored = clean_text

            if post.get("rewrite") is None and detect_ad(post.get("text") or ""):
                # Defensive check for posts queued before ad filtering existed.
                self.db.skip_post(post["id"], "advertisement")
                log.info(
                    "Skipped queued advertisement %s/%s",
                    post["channel"],
                    post["message_id"],
                )
                continue

            if post.get("rewrite") is None:
                waits = int(post.get("rewrite_waits") or 0)
                max_waits = 3 if getattr(self.rewriter, "keyless", True) else 4
                recent_texts = self.recent_published_texts()
                result = self.rewriter.rewrite(
                    post.get("text") or "",
                    allow_defer=waits < max_waits,
                    recent=recent_texts,
                )
                if result.status == "duplicate":
                    self.db.skip_post(post["id"], "duplicate story")
                    log.info(
                        "Skipped duplicate story %s/%s",
                        post["channel"],
                        post["message_id"],
                    )
                    continue
                if result.status == "deferred":
                    delay = max(1, int(result.retry_after or 30))
                    self.db.defer_post(
                        post["id"], iso(utcnow() + timedelta(seconds=delay))
                    )
                    log.info(
                        "Deferred %s/%s for %ds (free rewrite slot busy)",
                        post["channel"],
                        post["message_id"],
                        delay,
                    )
                    return
                self.db.set_rewrite(post["id"], result.text, result.status)
                post["rewrite"] = result.text
                post["rewrite_status"] = result.status
                if result.status != "ok":
                    log.warning(
                        "Rewrite fallback for %s/%s: %s",
                        post["channel"],
                        post["message_id"],
                        result.status,
                    )

            if post.get("rewrite"):
                cleaned = strip_all_channel_phrases(
                    strip_source_signature(post["rewrite"], self.channel_names())
                )
                if cleaned != post["rewrite"]:
                    self.db.set_rewrite(
                        post["id"], cleaned, post.get("rewrite_status") or "ok"
                    )
                    post["rewrite"] = cleaned

            if self.db.kv_get("paused") == "1":
                return
            try:
                mode = self.publisher.publish(post)
                self.db.mark_sent(post["id"])
                log.info(
                    "Published %s/%s via %s",
                    post["channel"],
                    post["message_id"],
                    mode,
                )
            except TelegramError as exc:
                self.handle_publish_error(post, exc)
                return
            except Exception as exc:  # noqa: BLE001
                self.handle_publish_error(post, exc)
                return

    def handle_publish_error(self, post: dict[str, Any], exc: Exception) -> None:
        attempts = int(post.get("attempts") or 0) + 1
        error_text = str(exc)
        retry_after = getattr(exc, "retry_after", None)
        if retry_after:
            delay = int(retry_after)
        else:
            delay = min(1800, 2 ** min(attempts, 9))

        if attempts >= self.config.max_attempts:
            self.db.mark_failed(post["id"], error_text)
            log.error(
                "Giving up on %s/%s after %d attempts: %s",
                post["channel"],
                post["message_id"],
                attempts,
                error_text,
            )
            self.alert_once(
                f"failed:{post['id']}",
                f"⚠️ فشل نشر {post['channel']}/{post['message_id']} بعد {attempts} محاولات:\n{error_text[:300]}",
            )
            return

        retry_at = utcnow() + timedelta(seconds=delay)
        self.db.schedule_retry(post["id"], error_text, retry_at, attempts)
        log.warning(
            "Publish failed for %s/%s (attempt %d), retrying in %ds: %s",
            post["channel"],
            post["message_id"],
            attempts,
            delay,
            error_text,
        )

    # ------------------------------------------------------------------- updates
    def process_updates(self) -> None:
        offset = int(self.db.kv_get("update_offset", "0") or 0)
        updates = self.api.get_updates(
            offset,
            timeout=3,
            allowed_updates=["message", "callback_query"],
        )
        for update in updates:
            offset = int(update["update_id"]) + 1
            try:
                self.handle_update(update)
            except Exception:  # noqa: BLE001
                log.exception("Could not handle update %s", update.get("update_id"))
        if updates:
            self.db.kv_set("update_offset", str(offset))

    def handle_update(self, update: dict[str, Any]) -> None:
        if "callback_query" in update:
            self.handle_callback(update["callback_query"])
        elif "message" in update:
            self.handle_message(update["message"])

    # ------------------------------------------------------------------- commands
    def is_admin(self, user_id: int) -> bool:
        return user_id in self.config.admin_ids or self.db.is_admin(user_id)

    # ------------------------------------------------------------- pause/resume
    def pause_publishing(self, user_id: int | None = None) -> int:
        """Pause both publishing and fetching; discard waiting posts."""
        self.db.kv_set("paused", "1")
        removed = self.db.discard_pending_posts()
        log.info("Publishing paused by %s; discarded %d pending post(s)", user_id, removed)
        return removed

    def resume_publishing(self, user_id: int | None = None) -> tuple[int, dict[str, int]]:
        """Resume from *now*: discard old backlog and reset channel baselines.

        The paused flag stays set while baselines are refreshed so the main
        loop cannot fetch or publish anything old during the switch.
        """
        self.db.kv_set("paused", "1")
        removed = self.db.discard_pending_posts()
        channels = self.db.list_channels(enabled_only=True)
        baselines: dict[str, int] = {}
        for channel in channels:
            username = channel["username"]
            try:
                latest, title, _ = bootstrap_channel(username)
                self.db.update_channel(
                    username,
                    title=title or channel.get("title") or "",
                    last_seen_id=latest,
                    last_fetch_at=now_iso(),
                    clear_error=True,
                )
                baselines[username] = latest
            except Exception as exc:  # noqa: BLE001 - retry baseline on next fetch
                log.warning("Resume baseline failed for %s: %s", username, exc)
                self.db.update_channel(
                    username,
                    last_seen_id=0,
                    last_fetch_at=now_iso(),
                    last_error=f"resume baseline failed: {exc}",
                )
        self.db.discard_pending_posts()
        self.db.kv_delete("paused")
        self.next_fetch = {c["username"]: 0.0 for c in channels}
        log.info(
            "Publishing resumed by %s; discarded=%d baselines=%d/%d",
            user_id,
            removed,
            len(baselines),
            len(channels),
        )
        return removed, baselines

    def handle_message(self, message: dict[str, Any]) -> None:
        chat = message.get("chat", {})
        chat_id = chat.get("id")
        user = message.get("from", {})
        user_id = user.get("id")
        text = (message.get("text") or "").strip()
        if not chat_id or not user_id:
            return
        # Channel direct-message chats require a topic id when replying and
        # are not used for bot control; only handle private chats with the bot.
        if chat.get("type") != "private":
            return
        awaiting_admin = self.pending_state.get(user_id) == "awaiting_admin"
        if not text and not awaiting_admin:
            return

        if not self.config.admin_ids and not self.db.list_admins():
            if self.config.claim_code:
                parts = text.split(maxsplit=1)
                supplied = parts[1].strip() if len(parts) > 1 else ""
                if supplied != self.config.claim_code:
                    self.api.send_message(
                        chat_id,
                        "لتفعيل البوت أرسل:\n"
                        "/start رمز-التفعيل\n\n"
                        "الرمز موجود في ملف .env عند صاحب البوت.",
                    )
                    return
            self.db.add_admin(user_id)
            self.config.admin_ids.add(user_id)
            log.info("Registered first admin: %s", user_id)

        if not self.is_admin(user_id):
            self.api.send_message(
                str(chat_id),
                "هذا البوت خاص بإدارة القناة.\nإذا كنت المسؤول، تواصل مع مالك البوت.",
            )
            return

        if self.pending_state.get(user_id) == "awaiting_admin":
            forwarded_id = self._forwarded_user_id(message)
            if forwarded_id:
                self.pending_state.pop(user_id, None)
                self.add_admin_by_id(chat_id, forwarded_id)
                return
            if not text:
                self.api.send_message(
                    chat_id,
                    "ابعت ID رقمي أو @username، أو حوّل رسالة من الشخص المطلوب.",
                )
                return
            if not text.startswith("/"):
                self.pending_state.pop(user_id, None)
                self.add_admin_from_text(chat_id, text)
                return
            self.pending_state.pop(user_id, None)

        if self.pending_state.get(user_id) == "awaiting_channel" and not text.startswith("/"):
            self.pending_state.pop(user_id, None)
            self.add_channel_from_text(chat_id, text)
            return

        command, _, argument = text.partition(" ")
        command = command.split("@", 1)[0].lower()
        log.info("Command %s from %s", command, user_id)

        if command == "/start":
            self.send_main_menu(chat_id)
        elif command == "/addchannel":
            if argument.strip():
                self.add_channel_from_text(chat_id, argument)
            else:
                self.pending_state[user_id] = "awaiting_channel"
                self.api.send_message(
                    chat_id,
                    "ابعت رابط القناة العامة أو اسمها الآن.\nمثال:\n`https://t.me/asmailpress`",
                )
        elif command == "/channels":
            self.send_channel_list(chat_id)
        elif command == "/admins":
            self.send_admin_list(chat_id)
        elif command == "/status":
            self.send_status(chat_id)
        elif command == "/pause":
            self.pause_publishing(user_id)
            self.api.send_message(
                chat_id,
                "⏸ تم إيقاف النشر والاستقبال مؤقتًا.\n"
                "لن يخزن البوت أي أخبار جديدة أثناء الإيقاف.",
            )
        elif command == "/resume":
            removed, baselines = self.resume_publishing(user_id)
            missing = len(self.db.list_channels(enabled_only=True)) - len(baselines)
            message_text = (
                "▶️ تم تشغيل النشر من جديد.\n"
                "تم تجاهل الأخبار القديمة، ولن يُنشر إلا ما يصل من الآن."
            )
            if missing:
                message_text += (
                    f"\n⚠️ تعذر تحديث بداية {missing} قناة وسيُعاد ضبطها تلقائيًا."
                )
            self.api.send_message(chat_id, message_text)
        elif command == "/test":
            self.send_test_post(chat_id)
        elif command == "/help":
            self.api.send_message(
                chat_id,
                "الأوامر:\n"
                "/start — لوحة التحكم\n"
                "/addchannel — إضافة قناة\n"
                "/channels — القنوات\n"
                "/admins — المشرفون\n"
                "/status — الحالة\n"
                "/test — اختبار إرسال آخر خبر لك فقط\n"
                "/pause — إيقاف النشر\n"
                "/resume — تشغيل النشر",
            )
        else:
            self.send_main_menu(chat_id)

    def send_main_menu(self, chat_id: int) -> None:
        keyboard = {
            "inline_keyboard": [
                [{"text": "➕ إضافة قناة", "callback_data": "add"}],
                [{"text": "📋 القنوات", "callback_data": "list"}],
                [{"text": "👤 المشرفون", "callback_data": "admins"}],
                [{"text": "📊 الحالة", "callback_data": "status"}],
                [{"text": "🧪 اختبار الوسائط (لك فقط)", "callback_data": "test"}],
                [
                    {"text": "⏸ إيقاف النشر", "callback_data": "pause"},
                    {"text": "▶️ تشغيل", "callback_data": "resume"},
                ],
            ]
        }
        self.api.send_message(
            chat_id,
            "لوحة تحكم بوت الأخبار\n"
            f"الوضع: {'تجريبي (لا ينشر)' if self.config.dry_run else 'نشر مباشر'}\n"
            f"القناة الهدف: {self.config.target_channel}",
            reply_markup=keyboard,
        )

    def handle_callback(self, callback: dict[str, Any]) -> None:
        callback_id = callback.get("id")
        user = callback.get("from", {})
        user_id = user.get("id")
        message = callback.get("message", {})
        chat_id = message.get("chat", {}).get("id")
        message_id = message.get("message_id")
        data = (callback.get("data") or "").strip()

        if callback_id:
            try:
                self.api.answer_callback_query(callback_id)
            except TelegramError as exc:
                log.warning("Could not answer callback query: %s", exc)
        if not chat_id or not user_id:
            return
        log.info("Callback %s from %s", data, user_id)
        if not self.is_admin(user_id):
            self.api.send_message(chat_id, "غير مصرح.")
            return

        if data == "add":
            self.pending_state[user_id] = "awaiting_channel"
            self.api.send_message(
                chat_id,
                "ابعت رابط القناة العامة أو اسمها الآن.\nمثال:\n`https://t.me/asmailpress`",
            )
        elif data == "list":
            self.send_channel_list(chat_id, message_id)
        elif data.startswith("del:"):
            username = data.split(":", 1)[1]
            self.db.remove_channel(username)
            self.next_fetch.pop(username, None)
            self.send_channel_list(chat_id, message_id)
        elif data == "admins":
            self.send_admin_list(chat_id, message_id)
        elif data == "addadmin":
            self.pending_state[user_id] = "awaiting_admin"
            self.api.send_message(
                chat_id,
                "ابعت ID رقمي للمشرف الجديد أو @username،\n"
                "أو حوّل لي أي رسالة من الشخص المطلوب.",
            )
        elif data.startswith("rmadmin:"):
            raw_id = data.split(":", 1)[1].strip()
            try:
                target_id = int(raw_id)
            except ValueError:
                return
            if target_id in self.config.admin_ids:
                self.api.send_message(
                    chat_id,
                    f"المشرف {target_id} أساسي من إعدادات البوت ولا يمكن إزالته من هنا.",
                )
                return
            if target_id == user_id:
                self.api.send_message(chat_id, "لا يمكنك إزالة نفسك من المشرفين.")
                return
            self.db.remove_admin(target_id)
            self.send_admin_list(chat_id, message_id)
        elif data == "status":
            self.send_status(chat_id, message_id)
        elif data == "test":
            self.send_test_post(chat_id)
        elif data == "pause":
            self.pause_publishing(user_id)
            self.api.send_message(
                chat_id,
                "⏸ تم إيقاف النشر والاستقبال مؤقتًا.\n"
                "لن يخزن البوت أي أخبار جديدة أثناء الإيقاف.",
            )
        elif data == "resume":
            removed, baselines = self.resume_publishing(user_id)
            missing = len(self.db.list_channels(enabled_only=True)) - len(baselines)
            message_text = (
                "▶️ تم تشغيل النشر من جديد.\n"
                "تم تجاهل الأخبار القديمة، ولن يُنشر إلا ما يصل من الآن."
            )
            if missing:
                message_text += (
                    f"\n⚠️ تعذر تحديث بداية {missing} قناة وسيُعاد ضبطها تلقائيًا."
                )
            self.api.send_message(chat_id, message_text)
        elif data == "menu":
            self.send_main_menu(chat_id)

    def add_channel_from_text(self, chat_id: int, raw: str) -> None:
        usernames = parse_usernames(raw)
        if not usernames:
            self.api.send_message(
                chat_id,
                "ما قدرت أقرأ اسم القناة. ابعت رابطًا مثل:\n`https://t.me/asmailpress`",
            )
            return
        username = usernames[0]
        if self.db.get_channel(username):
            self.api.send_message(chat_id, f"القناة @{username} مضافة أصلًا.")
            return

        self.api.send_message(chat_id, f"جاري فحص @{username} ...")
        try:
            title = validate_channel(username)
            latest, title, _ = bootstrap_channel(username)
            self.db.add_channel(username, title=title)
            self.db.update_channel(
                username,
                title=title,
                last_seen_id=latest,
                last_fetch_at=now_iso(),
                clear_error=True,
            )
        except PreviewError as exc:
            self.api.send_message(
                chat_id,
                f"ما قدرت أضيف @{username}:\n{exc}\n\n"
                "تأكد إنها قناة عامة وفيها Web Preview.",
            )
            return
        except Exception as exc:  # noqa: BLE001
            log.exception("Could not add channel %s", username)
            self.api.send_message(chat_id, f"خطأ أثناء إضافة @{username}: {exc}")
            return

        self.next_fetch[username] = time.monotonic() + self.config.poll_interval_seconds
        self.api.send_message(
            chat_id,
            f"✅ تمت إضافة @{username}\n"
            f"الاسم: {title}\n"
            f"آخر رسالة مرصودة: {latest}\n"
            "لن تُنشر الأخبار القديمة، وستبدأ المراقبة من الآن.",
        )

    def send_channel_list(self, chat_id: int, message_id: int | None = None) -> None:
        channels = self.db.list_channels()
        if not channels:
            text = "ما في قنوات مضافة."
            keyboard = {"inline_keyboard": [[{"text": "➕ إضافة قناة", "callback_data": "add"}]]}
        else:
            lines = ["📋 القنوات المراقبة:"]
            keyboard_rows = []
            for channel in channels:
                state = "✅" if channel["enabled"] else "⏸"
                lines.append(
                    f"{state} @{channel['username']} — {channel['title'] or 'بدون اسم'}\n"
                    f"   آخر ID: {channel['last_seen_id']} | "
                    f"آخر فحص: {channel['last_fetch_at'] or '—'}"
                )
                if channel["last_error"]:
                    lines.append(f"   ⚠️ {channel['last_error'][:120]}")
                keyboard_rows.append(
                    [
                        {
                            "text": f"❌ حذف @{channel['username']}",
                            "callback_data": f"del:{channel['username']}",
                        }
                    ]
                )
            keyboard_rows.append([{"text": "➕ إضافة قناة", "callback_data": "add"}])
            keyboard_rows.append([{"text": "🔙 رجوع", "callback_data": "menu"}])
            text = "\n".join(lines)
            keyboard = {"inline_keyboard": keyboard_rows}

        if message_id:
            try:
                self.api.edit_message_text(chat_id, message_id, text, reply_markup=keyboard)
                return
            except TelegramError:
                pass
        self.api.send_message(chat_id, text, reply_markup=keyboard)

    @staticmethod
    def _forwarded_user_id(message: dict[str, Any]) -> int | None:
        fwd = message.get("forward_from")
        if isinstance(fwd, dict) and fwd.get("id"):
            try:
                return int(fwd["id"])
            except (TypeError, ValueError):
                pass
        origin = message.get("forward_origin")
        if isinstance(origin, dict):
            sender = origin.get("sender_user")
            if isinstance(sender, dict) and sender.get("id"):
                try:
                    return int(sender["id"])
                except (TypeError, ValueError):
                    pass
        return None

    def add_admin_by_id(self, chat_id: int, target_id: int) -> None:
        target_id = int(target_id)
        if self.is_admin(target_id):
            self.api.send_message(
                chat_id, f"المشرف {target_id} مضاف أصلًا."
            )
            return
        self.db.add_admin(target_id)
        log.info("Admin %s added by bot admin", target_id)
        self.api.send_message(
            chat_id,
            f"✅ تمت إضافة المشرف {target_id}.\n"
            "صار يقدر يتحكم بالبوت من حسابه.",
        )

    def add_admin_from_text(self, chat_id: int, raw: str) -> None:
        value = raw.strip()
        if value.isdigit():
            self.add_admin_by_id(chat_id, int(value))
            return
        username = (
            value.replace("https://", "")
            .replace("http://", "")
            .replace("t.me/", "")
            .replace("telegram.me/", "")
            .strip()
            .strip("/")
            .lstrip("@")
        )
        if not username or not all(ch.isalnum() or ch == "_" for ch in username):
            self.api.send_message(
                chat_id,
                "ما قدرت أقرأ المعرف. ابعت ID رقمي أو @username، أو حوّل رسالة من الشخص.",
            )
            return
        try:
            chat = self.api.call("getChat", {"chat_id": f"@{username}"})
            target_id = int(chat["id"])
        except Exception as exc:  # noqa: BLE001
            self.api.send_message(
                chat_id,
                f"ما قدرت ألاقي @{username}: {str(exc)[:150]}\n"
                "جرّب ترسل ID رقمي أو تحوّل رسالة من الشخص.",
            )
            return
        self.add_admin_by_id(chat_id, target_id)

    def send_admin_list(
        self, chat_id: int, message_id: int | None = None
    ) -> None:
        fixed_admins = sorted(self.config.admin_ids)
        db_admins = [
            admin_id
            for admin_id in sorted(self.db.list_admins())
            if admin_id not in self.config.admin_ids
        ]
        lines = ["👤 المشرفون على البوت:"]
        if not fixed_admins and not db_admins:
            lines.append("ما في مشرفين مضافين.")
        for admin_id in fixed_admins:
            lines.append(f"• {admin_id} — أساسي (من الإعدادات)")
        for admin_id in db_admins:
            lines.append(f"• {admin_id}")
        lines.append("")
        lines.append("للإضافة: ID رقمي أو @username أو تحويل رسالة من الشخص.")
        keyboard_rows = [
            [{"text": f"❌ إزالة {admin_id}", "callback_data": f"rmadmin:{admin_id}"}]
            for admin_id in db_admins
        ]
        keyboard_rows.append(
            [{"text": "➕ إضافة مشرف", "callback_data": "addadmin"}]
        )
        keyboard_rows.append([{"text": "🔙 رجوع", "callback_data": "menu"}])
        keyboard = {"inline_keyboard": keyboard_rows}
        text = "\n".join(lines)
        if message_id:
            try:
                self.api.edit_message_text(chat_id, message_id, text, reply_markup=keyboard)
                return
            except TelegramError:
                pass
        self.api.send_message(chat_id, text, reply_markup=keyboard)

    def send_status(self, chat_id: int, message_id: int | None = None) -> None:
        counts = self.db.counts()
        channels = self.db.list_channels()
        paused = self.db.kv_get("paused") == "1"
        lines = [
            "📊 حالة البوت",
            f"الوضع: {'متوقف مؤقتًا (لا نشر ولا استقبال)' if paused else 'يعمل'}",
            f"النشر: {'تجريبي' if self.config.dry_run else 'مباشر'}",
            f"القناة الهدف: {self.config.target_channel}",
            f"القنوات: {len(channels)}",
            "",
            "الطابور:",
            f"⏳ بانتظار النشر: {counts.get('pending', 0)}",
            f"✅ منشور: {counts.get('sent', 0)}",
            f"♻️ مكرر: {counts.get('duplicate', 0)}",
            f"⏹ ملغى: {counts.get('discarded', 0)}",
            f"❌ فشل: {counts.get('failed', 0)}",
        ]
        errors = self.db.recent_errors(3)
        if errors:
            lines.append("\nآخر الأخطاء:")
            for error in errors:
                lines.append(
                    f"• {error['channel']}/{error['message_id']}: "
                    f"{(error['last_error'] or '')[:100]}"
                )
        text = "\n".join(lines)
        keyboard = {
            "inline_keyboard": [
                [
                    {"text": "⏸ إيقاف", "callback_data": "pause"},
                    {"text": "▶️ تشغيل", "callback_data": "resume"},
                ],
                [{"text": "🔙 رجوع", "callback_data": "menu"}],
            ]
        }
        if message_id:
            try:
                self.api.edit_message_text(chat_id, message_id, text, reply_markup=keyboard)
                return
            except TelegramError:
                pass
        self.api.send_message(chat_id, text, reply_markup=keyboard)

    def send_test_post(self, chat_id: int) -> None:
        post = self.db.get_latest_post()
        if not post:
            self.api.send_message(chat_id, "ما في منشورات بعد. انتظر أول خبر.")
            return
        if not post.get("rewrite"):
            result = self.rewriter.rewrite(post.get("text") or "", allow_defer=False)
            self.db.set_rewrite(post["id"], result.text, result.status)
            post["rewrite"] = result.text
            post["rewrite_status"] = result.status
        try:
            mode = self.publisher.publish(post, chat_id=str(chat_id), force=True)
            self.api.send_message(
                chat_id,
                f"✅ اختبار الإرسال تم ({mode}).\n"
                "هذه الرسالة وصلتك أنت فقط، ولم تُنشر في القناة.",
            )
        except Exception as exc:  # noqa: BLE001 - report to admin, keep running
            log.exception("Test publish failed")
            self.api.send_message(chat_id, f"❌ فشل الاختبار:\n{str(exc)[:500]}")

    def alert_once(self, key: str, text: str, cooldown: int = 300) -> None:
        now = time.monotonic()
        if now - self.last_alert.get(key, 0) < cooldown:
            return
        self.last_alert[key] = now
        admins = set(self.config.admin_ids) | set(self.db.list_admins())
        for admin_id in admins:
            try:
                self.api.send_message(str(admin_id), text)
            except Exception:  # noqa: BLE001
                log.debug("Could not alert admin %s", admin_id, exc_info=True)
