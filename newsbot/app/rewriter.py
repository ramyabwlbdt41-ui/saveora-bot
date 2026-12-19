from __future__ import annotations

import json
import logging
import math
import re
import time
from dataclasses import dataclass
from typing import Any

import requests

from .config import Config
from .dedupe import (
    canonical_numbers,
    normalize_for_match,
    similarity,
)
from .sanitize import (
    strip_all_channel_phrases,
    strip_news_clutter,
    strip_source_signature,
)

log = logging.getLogger(__name__)

# House style of «منصة خانيونس الإخبارية». One elegant, ready-to-publish post.
SYSTEM_PROMPT = """أنت محرر منصة «خانيونس الإخبارية»، وكاتب أسلوبها الخاص.
مهمتك إعادة صياغة الخبر الذي يصلك بصيغة فخمة ومميزة بأسلوب القناة، لا نسخًا حرفيًا ولا نقلًا للجمل كما هي.

قواعد إلزامية:
1) اكتب بعربية فصيحة أنيقة وواثقة، بجمل قصيرة واضحة، بأسلوب صحفي راقٍ وجذاب.
2) ابدأ بعنوان قصير قوي من سطر واحد يلخص الحدث، ثم اترك سطرًا فارغًا ثم متن الخبر.
3) إن كان الخبر الأصلي يحتوي عدة نقاط أو تفاصيل متتابعة، اعرض كل نقطة في سطر مستقل يبدأ بـ «▪️». لا تستخدم النقاط إذا كان الخبر قصيرًا أو يحتوي معلومة واحدة.
4) حافظ حرفيًا على كل الأسماء والأرقام والتواريخ والأماكن والاقتباسات، ولا تغيّر أي رقم أو اسم أو اقتباس.
5) الأمانة أهم من الزخرفة: لا تحذف أي معلومة موجودة في الأصل، ولا تختصر، ولا تضف أي معلومة أو تفصيل أو وصف أو ظرف أو تقدير غير موجود في الأصل حتى لو بدا منطقيًا أو جائزًا. لا تستنتج شيئًا من عندك، وأبقِ الكلمة كما هي إن لم تجد بديلًا أمينًا. أمثلة على إضافات ممنوعة إذا لم ترد في الأصل: «مبانٍ سكنية»، «مربعات سكنية»، «المناطق الشرقية»، «في هذه الأثناء»، «عملية واسعة»، «بجروح متفاوتة»، «إثر استهدافها»، «وسط أنباء».
6) إذا كان الخبر الأصلي قصيرًا (أقل من 150 حرفًا) فلا تكتب عنوانًا منفصلًا ولا نقاطًا؛ أعد جملة واحدة فقط بنفس كلمات الأصل تقريبًا مع تغيير بسيط في التركيب، دون أي كلمة أو تفصيل جديد.
7) احذف أسماء القنوات المصدرية وعباراتها مثل: «متابعة شهاب»، «خاص شهاب»، «مراسل شهاب»، «ترجمة عبرية»، «حدشوت بزمان»، «شبكة قدس».
8) احذف الروابط والهاشتاغات وإيموجيات المصدر؛ لا تضع أي رابط أو هاشتاغ أو إيموجي، ولا تستخدم سوى «▪️» في بداية النقاط.
9) لا تستخدم تنسيق ماركداون ولا النجوم ولا العناوين المنمقة، ولا تكتب «إليك» أو «الخيار الأول» أو أي شرح أو مقدمة أو خاتمة.
10) أعد منشورًا واحدًا فقط جاهزًا للنشر.
"""

STRICT_NOTE = (
    "\n\nمهم جدًا: أعد صياغة النص كاملًا جملة بجملة دون اختيار أو حذف أي تفصيل، "
    "وحافظ على طول النص قريبًا من الأصل، ولا تضف أي معلومة غير موجودة، "
    "وأعد المنشور النهائي فقط."
)

SHORT_NOTE = (
    "\n\nتنبيه: الخبر قصير جدًا؛ أعد جملة واحدة فقط بنفس كلماته تقريبًا، "
    "دون عنوان منفصل ودون نقاط ودون أي كلمة أو وصف أو ظرف أو تفصيل غير موجود في الأصل."
)

# Embellishments that flash-lite tends to invent in short alerts. Rejected
# when the source never mentioned them.
FABRICATION_MARKERS = (
    "في هذه الاثناء",
    "مبان سكنيه",
    "مبان سكنية",
    "مربعات سكنيه",
    "بجروح متفاوته",
    "بجروح متفاوتة",
    "عمليه واسعه",
    "عمليه تدمير واسعه",
    "واسعه النطاق",
    "اضرار جسيمه",
    "المناطق الشرقيه",
    "حاله من الذعر",
    "وسط انباء",
)
SHORT_TEXT_LIMIT = 150

QUOTE_RE = re.compile(r'["“”«»](.{3,160}?)["“”«»]')
SKIP_RE = re.compile(r"^\s*SKIP\b", re.IGNORECASE)
BANNED_OUTPUT_RE = re.compile(
    r"(?:متابعة\s+شهاب|خاص\s+شهاب|مراسل\s+شهاب|شبكة\s+قدس|حدشوت\s+بزمان|"
    r"ترجمة\s+عبرية|qudsn|shehabnews|t\.me/|https?://|#)",
    re.IGNORECASE,
)
RECENT_LIMIT = 12
RECENT_CHARS = 220


def _recent_section(recent: list[str] | None) -> str:
    if not recent:
        return ""
    items = []
    for index, item in enumerate(recent[:RECENT_LIMIT], start=1):
        snippet = re.sub(r"\s+", " ", item or "").strip()[:RECENT_CHARS]
        if snippet:
            items.append(f"{index}) {snippet}")
    if not items:
        return ""
    return "هذه أخبار نُشرت مؤخرًا على قناتنا:\n" + "\n".join(items)


def _user_prompt(text: str, strict: bool = False, recent: list[str] | None = None) -> str:
    short = len((text or "").strip()) < SHORT_TEXT_LIMIT
    recent_section = _recent_section(recent)
    if recent_section:
        # The dedupe check must come before the news and before the rewrite
        # rules, otherwise the model tends to ignore it.
        prompt = (
            "أولًا — فحص التكرار:\n"
            + recent_section
            + "\n\nالخبر الجديد المطلوب معالجته:\n"
            + text
            + "\n\n"
            "إن كان الخبر الجديد يتحدث عن نفس الحادثة الأساسية أو نفس التصريح أو البيان "
            "لأي خبر من الأخبار المنشورة أعلاه (ولو بصياغة مختلفة أو من قناة أخرى)، "
            "فأعد كلمة SKIP فقط دون أي نص آخر.\n"
            "إن كان خبرًا مختلفًا (ولو في نفس المنطقة أو نفس الموضوع أو عن نفس الشخص)، "
            "فأعد صياغته الآن حسب قواعد الأسلوب، دون مقدمة أو شرح."
        )
    else:
        prompt = "الخبر المطلوب صياغته:\n" + text
    if short:
        prompt += SHORT_NOTE
    if strict:
        prompt += STRICT_NOTE
    return prompt


class RewriteError(RuntimeError):
    pass


class RateLimited(RewriteError):
    def __init__(self, message: str, retry_after: int = 45):
        super().__init__(message)
        self.retry_after = max(1, int(retry_after))


@dataclass(slots=True)
class RewriteResult:
    text: str
    status: str
    provider: str = ""
    error: str = ""
    retry_after: int = 0


class Rewriter:
    def __init__(self, config: Config):
        self.config = config
        self.providers = self._build_providers()
        self.keyless = "pollinations" in self.providers and not (
            self.config.gemini_api_key or self.config.groq_api_key
        )
        self._cooldown_until = 0.0
        self._model_cooldown: dict[str, float] = {}
        self.gemini_models = list(self.config.gemini_models or [self.config.gemini_model])

    def _build_providers(self) -> list[str]:
        requested = self.config.rewrite_provider
        providers: list[str] = []
        if requested == "auto":
            if self.config.gemini_api_key:
                providers.append("gemini")
            if self.config.groq_api_key:
                providers.append("groq")
            # Pollinations is only a last resort: its free endpoint is flaky.
            if not providers:
                providers.append("pollinations")
        else:
            if requested in {"auto", "gemini"} and self.config.gemini_api_key:
                providers.append("gemini")
            if requested in {"auto", "groq"} and self.config.groq_api_key:
                providers.append("groq")
            if requested in {"auto", "pollinations"}:
                providers.append("pollinations")
            if requested not in {"auto", "gemini", "groq", "pollinations", "none"}:
                log.warning("Unknown REWRITE_PROVIDER=%s, falling back to auto", requested)
                if self.config.gemini_api_key:
                    providers.append("gemini")
                if self.config.groq_api_key:
                    providers.append("groq")
                if not providers:
                    providers.append("pollinations")
        return providers

    def rewrite(
        self,
        text: str,
        *,
        allow_defer: bool = True,
        recent: list[str] | None = None,
    ) -> RewriteResult:
        original = strip_all_channel_phrases(
            strip_source_signature(text, self.config.seed_channels)
        )
        if not original:
            return RewriteResult(text="", status="empty")

        keyless = self.keyless
        if allow_defer and keyless:
            wait = self._cooldown_until - time.monotonic()
            if wait > 0:
                seconds = max(1, math.ceil(wait))
                log.info("Free rewrite slot busy, deferring %ds", seconds)
                return RewriteResult(
                    "", "deferred", "pollinations", "cooldown", seconds
                )

        errors: list[str] = []
        saw_rate_limit = 0
        for provider in self.providers:
            # Gemini/Groq get one normal attempt plus one stricter retry.
            attempts = 2 if provider in {"gemini", "groq"} else 1
            for attempt in range(attempts):
                strict = attempt > 0
                try:
                    if provider == "gemini":
                        candidate = self._call_gemini(
                            original, strict=strict, recent=recent
                        )
                    elif provider == "groq":
                        candidate = self._call_groq(
                            original, strict=strict, recent=recent
                        )
                    elif provider == "pollinations":
                        candidate = self._call_pollinations(
                            original, strict=strict, recent=recent
                        )
                    else:
                        break
                    cleaned_output = self._clean_output(candidate)
                    if SKIP_RE.match(cleaned_output):
                        return RewriteResult("", "duplicate", provider)
                    candidate = strip_all_channel_phrases(
                        strip_source_signature(
                            cleaned_output, self.config.seed_channels
                        )
                    )
                    ok, reason = self._validate(original, candidate)
                    if ok:
                        return RewriteResult(candidate, "ok", provider)
                    errors.append(f"{provider}: {reason}")
                    log.warning("Rewrite rejected by %s: %s", provider, reason)
                    if attempt + 1 < attempts:
                        log.info("Retrying %s rewrite once with stricter prompt", provider)
                        time.sleep(1)
                        continue
                    break
                except RateLimited as exc:
                    saw_rate_limit = max(saw_rate_limit, exc.retry_after)
                    errors.append(f"{provider}: {exc}")
                    log.info("Rewrite provider %s busy: %s", provider, exc)
                    break
                except Exception as exc:  # noqa: BLE001 - provider failure must not stop the queue
                    errors.append(f"{provider}: {exc}")
                    log.warning("Rewrite provider %s failed: %s", provider, exc)
                    if attempt + 1 < attempts:
                        log.info("Retrying %s rewrite once", provider)
                        time.sleep(1.5)
                        continue
                    break

        # Better to wait briefly for a busy provider than publish copy-pasted
        # text; the worker falls back only after a few deferrals.
        if allow_defer and saw_rate_limit:
            provider = self.providers[0] if self.providers else ""
            return RewriteResult(
                "", "deferred", provider, "rate limited", saw_rate_limit
            )

        # Last-resort fallback: cleaned text, never blocking the queue.
        fallback = self._template_rewrite(original)
        return RewriteResult(
            fallback,
            "fallback_template",
            "template",
            " | ".join(errors)[:1500],
        )

    def _template_rewrite(self, text: str) -> str:
        cleaned = strip_news_clutter(
            strip_all_channel_phrases(
                strip_source_signature(text, self.config.seed_channels)
            )
        )
        return cleaned or (text or "").strip()

    @staticmethod
    def _clean_output(value: str) -> str:
        value = (value or "").strip()
        value = re.sub(r"^```(?:text|markdown|html)?\s*", "", value, flags=re.IGNORECASE)
        value = re.sub(r"\s*```$", "", value)
        value = re.sub(r"^\s*#{1,6}\s*", "", value, flags=re.MULTILINE)
        value = re.sub(r"\*\*(.+?)\*\*", r"\1", value, flags=re.DOTALL)
        value = value.replace("**", "").replace("__", "")
        value = re.sub(
            r"^(?:النص(?: النهائي)?|الإجابة|النتيجة|الصياغة|المنشور)\s*[:：]\s*",
            "",
            value,
            flags=re.IGNORECASE,
        )
        value = re.sub(r"[ \t]+\n", "\n", value)
        value = re.sub(r"\n{3,}", "\n\n", value)
        value = value.strip()
        if len(value) >= 2 and value[0] in "\"“”«" and value[-1] in "\"“”»":
            value = value[1:-1].strip()
        return value

    @staticmethod
    def _validate(original: str, rewritten: str) -> tuple[bool, str]:
        if not rewritten:
            return False, "empty output"
        if len(rewritten) < 15:
            return False, "output too short"

        ratio = len(rewritten) / max(1, len(original))
        min_ratio = 0.45
        max_ratio = 3.5 if len(original) < 160 else 2.2
        if ratio < min_ratio:
            return False, f"output too short (ratio {ratio:.2f})"
        if ratio > max_ratio:
            return False, f"output too long (ratio {ratio:.2f})"

        if BANNED_OUTPUT_RE.search(rewritten):
            return False, "output still has source branding/links/hashtags"

        original_numbers = canonical_numbers(original)
        rewritten_numbers = canonical_numbers(rewritten)
        if not original_numbers.issubset(rewritten_numbers):
            missing = sorted(original_numbers - rewritten_numbers)
            return False, f"missing numbers: {missing[:8]}"

        normalized_rewrite = normalize_for_match(rewritten)
        for quoted in QUOTE_RE.findall(original):
            quoted = quoted.strip()
            if len(quoted) >= 5 and normalize_for_match(quoted) not in normalized_rewrite:
                return False, f"missing quote: {quoted[:60]}"

        # Short alerts have no room for extra details: reject invented ones.
        if len(original) < 220:
            normalized_original = normalize_for_match(original)
            for marker in FABRICATION_MARKERS:
                if marker in normalized_rewrite and marker not in normalized_original:
                    return False, f"invented detail: {marker}"

        if similarity(original, rewritten) > 0.93:
            return False, "output is a copy of the source"

        return True, ""

    def _call_gemini(
        self,
        text: str,
        *,
        strict: bool = False,
        recent: list[str] | None = None,
    ) -> str:
        prompt = SYSTEM_PROMPT + "\n\n" + _user_prompt(text, strict, recent)
        short = len((text or "").strip()) < SHORT_TEXT_LIMIT
        payload: dict[str, Any] = {
            "contents": [{"role": "user", "parts": [{"text": prompt}]}],
            "generationConfig": {
                "temperature": 0.3 if short else 0.55,
                "topP": 0.9,
                "maxOutputTokens": 4096,
            },
        }
        errors: list[str] = []
        rate_limited = ""
        cooling_until: float | None = None
        now = time.monotonic()
        for model in self.gemini_models:
            remaining = self._model_cooldown.get(model, 0.0) - now
            if remaining > 0:
                cooling_until = (
                    remaining if cooling_until is None else min(cooling_until, remaining)
                )
                continue
            url = (
                "https://generativelanguage.googleapis.com/v1beta/models/"
                f"{model}:generateContent"
            )
            try:
                response = requests.post(
                    url,
                    params={"key": self.config.gemini_api_key},
                    json=payload,
                    timeout=45,
                )
            except Exception as exc:  # noqa: BLE001
                errors.append(f"{model}: {exc}")
                continue
            if response.status_code == 429:
                # This model's quota is used up; move on to the next model.
                self._model_cooldown[model] = time.monotonic() + 300
                rate_limited = response.text[:200]
                errors.append(f"{model}: HTTP 429")
                continue
            if response.status_code >= 400:
                errors.append(
                    f"{model}: HTTP {response.status_code}: {response.text[:200]}"
                )
                continue
            try:
                data = response.json()
                candidates = data.get("candidates") or []
                if not candidates:
                    raise RewriteError(
                        f"Gemini returned no candidates: {json.dumps(data)[:200]}"
                    )
                parts = candidates[0].get("content", {}).get("parts") or []
                output = "".join(part.get("text", "") for part in parts).strip()
            except RewriteError as exc:
                errors.append(f"{model}: {exc}")
                continue
            except Exception as exc:  # noqa: BLE001
                errors.append(f"{model}: bad response: {exc}")
                continue
            if not output:
                errors.append(f"{model}: empty text")
                continue
            return output

        if rate_limited:
            raise RateLimited("Gemini quota/rate limit reached", 45)
        if cooling_until is not None and not errors:
            # Every model is in cooldown; wait for the nearest one to free up.
            raise RateLimited(
                "Gemini models cooling down", max(1, math.ceil(cooling_until))
            )
        raise RewriteError("; ".join(errors)[:500] or "no Gemini model available")

    def _call_groq(
        self,
        text: str,
        *,
        strict: bool = False,
        recent: list[str] | None = None,
    ) -> str:
        payload = {
            "model": self.config.groq_model,
            "messages": [
                {"role": "system", "content": SYSTEM_PROMPT},
                {"role": "user", "content": _user_prompt(text, strict, recent)},
            ],
            "temperature": 0.3
            if len((text or "").strip()) < SHORT_TEXT_LIMIT
            else 0.55,
            "max_tokens": 4096,
        }
        response = requests.post(
            "https://api.groq.com/openai/v1/chat/completions",
            headers={
                "Authorization": f"Bearer {self.config.groq_api_key}",
                "Content-Type": "application/json",
            },
            json=payload,
            timeout=75,
        )
        if response.status_code >= 400:
            raise RewriteError(f"Groq HTTP {response.status_code}: {response.text[:300]}")
        data = response.json()
        choices = data.get("choices") or []
        if not choices:
            raise RewriteError(f"Groq returned no choices: {json.dumps(data)[:300]}")
        return (choices[0].get("message", {}).get("content") or "").strip()

    def _call_pollinations(
        self,
        text: str,
        *,
        strict: bool = False,
        recent: list[str] | None = None,
    ) -> str:
        # Free public endpoint: one request every ~45s per IP.
        now = time.monotonic()
        wait = self._cooldown_until - now
        if wait > 0:
            raise RateLimited(f"cooldown {wait:.0f}s", math.ceil(wait))

        payload = {
            "model": self.config.pollinations_model,
            "messages": [
                {"role": "system", "content": SYSTEM_PROMPT},
                {"role": "user", "content": _user_prompt(text, strict, recent)},
            ],
            "temperature": 0.3
            if len((text or "").strip()) < SHORT_TEXT_LIMIT
            else 0.55,
            "max_tokens": 4096,
        }
        try:
            response = requests.post(
                "https://text.pollinations.ai/openai",
                json=payload,
                headers={"User-Agent": "Mozilla/5.0", "Content-Type": "application/json"},
                timeout=75,
            )
        except Exception:
            self._cooldown_until = time.monotonic() + 10
            raise

        body = response.text or ""
        retry_seconds = self.config.pollinations_min_interval
        match = re.search(r"retry after\s+(\d+)\s*s", body, re.IGNORECASE)
        if match:
            retry_seconds = max(1, int(match.group(1)))

        if response.status_code >= 400:
            if response.status_code in {402, 429}:
                self._cooldown_until = time.monotonic() + retry_seconds
                raise RateLimited(
                    f"Pollinations busy (HTTP {response.status_code})", retry_seconds
                )
            # Do not start a local cooldown on configuration/upstream errors:
            # otherwise every following story would be needlessly deferred.
            raise RewriteError(
                f"Pollinations HTTP {response.status_code}: {body[:200]}"
            )
        self._cooldown_until = time.monotonic() + retry_seconds
        data = response.json()
        choices = data.get("choices") or []
        if not choices:
            raise RewriteError(
                f"Pollinations returned no choices: {json.dumps(data)[:300]}"
            )
        return (choices[0].get("message", {}).get("content") or "").strip()
