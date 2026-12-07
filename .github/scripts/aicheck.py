import json
import os
import urllib.error
import urllib.request

key = os.getenv("AI_KEY", "")
print("AI_KEY len:", len(key), "prefix:", key[:6] if key else "-")
if not key:
    raise SystemExit("NO KEY")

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
        print(model, "HTTP", exc.code, exc.read().decode()[:120])
    except Exception as exc:  # noqa: BLE001
        print(model, "ERR", type(exc).__name__, str(exc)[:120])
