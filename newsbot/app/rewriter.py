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
from .dedupe import extract_hashtags, extract_links, extract_numbers, similarity
from .sanitize import strip_source_signature

log = logging.getLogger(__name__)

SYSTEM_PROMPT = """أنت محرر أخبار عربي محترف. أعد صياغة النص الذي يصلك بأسلوب إخباري عربي واضح.
قواعد صارمة لا تُخالف:
1. لا تضف أي معلومة جديدة، ولا تحذف أي معلومة موجودة. أعد صياغة كل جملة مع الإبقاء على كل التفاصيل والأوصاف.
2. لا تختصر النص ولا تلخصه، ولا تدمج جملتين إذا كان ذلك يفقد تفصيلًا.
3. لا تغيّر الأسماء، الأرقام، التواريخ، الأماكن، الاقتباسات، أو نسب المصادر.
4. لا تضف رأيًا أو تحليلًا أو تعليقًا.
5. حافظ على الروابط والهاشتاغات كما هي.
6. لا تضع أي رابط قناة أو توقيع أو معرف قناة.
7. لا تبدأ بعبارات مثل "إليك النص" أو "بالتأكيد".
8. أعد النص النهائي فقط، دون أي شرح أو علامات كود.
"""

USER_TEMPLATE = """أعد صياغة الخبر التالي مع الحفاظ الكامل على كل المعلومات والأسماء والأرقام والاقتباسات:

{text}
"""

STRICT_NOTE = (
    "\n\nمهم جدًا: أعد صياغة النص كاملًا جملة بجملة دون اختصار أو حذف أي تفصيل، "
    "وحافظ على طول النص قريبًا من الأصل."
)

QUOTE_RE = re.compile(r'["“”«»](.{3,160}?)["“”«»]')


def _user_prompt(text: str, strict: bool = False) -> str:
    prompt = USER_TEMPLATE.format(text=text)
    return prompt + STRICT_NOTE if strict else prompt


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

    def _build_providers(self) -> list[str]:
        requested = self.config.rewrite_provider
        providers: list[str] = []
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
            providers.append("pollinations")
        return providers

    def rewrite(self, text: str, *, allow_defer: bool = True) -> RewriteResult:
        original = strip_source_signature(text, self.config.seed_channels)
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
            # Gemini/Groq get one normal attempt plus one stricter retry with
            # backoff, handling transient errors and outputs that dropped details.
            attempts = 2 if provider in {"gemini", "groq"} else 1
            for attempt in range(attempts):
                strict = attempt > 0
                try:
                    if provider == "gemini":
                        candidate = self._call_gemini(original, strict=strict)
                    elif provider == "groq":
                        candidate = self._call_groq(original, strict=strict)
                    elif provider == "pollinations":
                        candidate = self._call_pollinations(original, strict=strict)
                    else:
                        break
                    candidate = strip_source_signature(
                        self._clean_output(candidate), self.config.seed_channels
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

        # Better to wait briefly for the free provider than publish copy-pasted
        # text; the worker falls back to the template after 3 waits.
        if allow_defer and saw_rate_limit and "pollinations" in self.providers:
            return RewriteResult(
                "", "deferred", "pollinations", "rate limited", saw_rate_limit
            )

        # Last-resort fallback: never lose the post and never block the queue.
        fallback = self._template_rewrite(original)
        return RewriteResult(
            fallback,
            "fallback_template",
            "template",
            " | ".join(errors)[:1500],
        )

    def _template_rewrite(self, text: str) -> str:
        prefix = self.config.post_prefix or ""
        if prefix and not text.startswith(prefix):
            return f"{prefix}{text}"
        return text

    @staticmethod
    def _clean_output(value: str) -> str:
        value = (value or "").strip()
        value = re.sub(r"^```(?:text|markdown|html)?\s*", "", value, flags=re.IGNORECASE)
        value = re.sub(r"\s*```$", "", value)
        value = re.sub(
            r"^(?:النص(?: النهائي)?|الإجابة|النتيجة)\s*[:：]\s*",
            "",
            value,
            flags=re.IGNORECASE,
        )
        return value.strip().strip('"').strip("«»").strip()

    @staticmethod
    def _validate(original: str, rewritten: str) -> tuple[bool, str]:
        if not rewritten:
            return False, "empty output"
        if len(rewritten) < 15:
            return False, "output too short"

        ratio = len(rewritten) / max(1, len(original))
        if ratio < 0.55:
            return False, f"output too short (ratio {ratio:.2f})"
        if ratio > 2.2:
            return False, f"output too long (ratio {ratio:.2f})"

        original_numbers = extract_numbers(original)
        rewritten_numbers = extract_numbers(rewritten)
        if not original_numbers.issubset(rewritten_numbers):
            missing = sorted(original_numbers - rewritten_numbers)
            return False, f"missing numbers: {missing[:8]}"

        original_tags = extract_hashtags(original)
        rewritten_tags = extract_hashtags(rewritten)
        if not original_tags.issubset(rewritten_tags):
            missing = sorted(original_tags - rewritten_tags)
            return False, f"missing hashtags: {missing[:8]}"

        original_links = extract_links(original)
        rewritten_links = extract_links(rewritten)
        if not original_links.issubset(rewritten_links):
            missing = sorted(original_links - rewritten_links)
            return False, f"missing links: {missing[:3]}"

        for quoted in QUOTE_RE.findall(original):
            quoted = quoted.strip()
            if len(quoted) >= 5 and quoted not in rewritten:
                return False, f"missing quote: {quoted[:60]}"

        if similarity(original, rewritten) < 0.10:
            return False, "semantic similarity too low"

        return True, ""

    def _call_gemini(self, text: str, *, strict: bool = False) -> str:
        url = (
            "https://generativelanguage.googleapis.com/v1beta/models/"
            f"{self.config.gemini_model}:generateContent"
        )
        payload = {
            "contents": [
                {
                    "role": "user",
                    "parts": [
                        {
                            "text": SYSTEM_PROMPT
                            + "\n\n"
                            + _user_prompt(text, strict)
                        }
                    ],
                }
            ],
            "generationConfig": {
                "temperature": 0.25,
                "topP": 0.9,
                "maxOutputTokens": 2048,
            },
        }
        response = requests.post(
            url,
            params={"key": self.config.gemini_api_key},
            json=payload,
            timeout=35,
        )
        if response.status_code >= 400:
            raise RewriteError(f"Gemini HTTP {response.status_code}: {response.text[:300]}")
        data = response.json()
        candidates = data.get("candidates") or []
        if not candidates:
            raise RewriteError(f"Gemini returned no candidates: {json.dumps(data)[:300]}")
        parts = candidates[0].get("content", {}).get("parts") or []
        output = "".join(part.get("text", "") for part in parts).strip()
        if not output:
            raise RewriteError("Gemini returned empty text")
        return output

    def _call_groq(self, text: str, *, strict: bool = False) -> str:
        payload = {
            "model": self.config.groq_model,
            "messages": [
                {"role": "system", "content": SYSTEM_PROMPT},
                {"role": "user", "content": _user_prompt(text, strict)},
            ],
            "temperature": 0.25,
            "max_tokens": 2048,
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

    def _call_pollinations(self, text: str, *, strict: bool = False) -> str:
        # Free public endpoint: one request every ~45s per IP.
        now = time.monotonic()
        wait = self._cooldown_until - now
        if wait > 0:
            raise RateLimited(f"cooldown {wait:.0f}s", math.ceil(wait))

        payload = {
            "model": self.config.pollinations_model,
            "messages": [
                {"role": "system", "content": SYSTEM_PROMPT},
                {"role": "user", "content": _user_prompt(text, strict)},
            ],
            "temperature": 0.3,
            "max_tokens": 2048,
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
