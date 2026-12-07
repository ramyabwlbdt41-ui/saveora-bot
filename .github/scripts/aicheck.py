import json
import os
import urllib.error
import urllib.request

CANDIDATES = [
    "AI_KEY",
    "NOVA_AI_KEY",
    "AIBOT_AI_KEY",
    "GEMINI_KEY",
    "GEMINI_API_KEY",
    "GOOGLE_API_KEY",
    "NOVA_KEY",
    "AIKEY",
    "AI_TOKEN",
    "OPENAI_KEY",
]
found = {}
for name in CANDIDATES:
    val = os.getenv(f"SEC_{name}", "") or ""
    found[name] = len(val)
    print(f"{name:16s} len={len(val)}")

key = ""
for name in CANDIDATES:
    val = os.getenv(f"SEC_{name}", "") or ""
    if val:
        key = val
        print("USING:", name)
        break

print("BOT_TOKEN len:", len(os.getenv("SEC_BOT_TOKEN", "") or ""))
print("NOVA_BOT_TOKEN len:", len(os.getenv("SEC_NOVA_BOT_TOKEN", "") or ""))

if not key:
    raise SystemExit("NO KEY FOUND")

for model in ("gemini-3.1-flash-lite", "gemini-3.5-flash", "gemini-3.6-flash", "gemini-3.8-flash"):
    body = {"contents": [{"parts": [{"text": "قل: جاهز"}]}], "generationConfig": {"maxOutputTokens": 20}}
    url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent?key={key}"
    req = urllib.request.Request(url, data=json.dumps(body).encode(), headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=90) as r:
            data = json.loads(r.read())
        print(model, "OK ->", data["candidates"][0]["content"]["parts"][0]["text"][:60])
        break
    except urllib.error.HTTPError as exc:
        print(model, "HTTP", exc.code, exc.read().decode()[:100])
    except Exception as exc:  # noqa: BLE001
        print(model, "ERR", type(exc).__name__, str(exc)[:100])
