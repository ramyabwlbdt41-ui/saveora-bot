"""Diagnose: who is polling the tokens, and are updates being consumed?"""

import json
import os
import time
import urllib.error
import urllib.request

GH = os.environ["GH_TOKEN"]
REPO = os.environ["REPO"]
BOT = os.environ["BOT_TOKEN"]
NOVA = os.environ["NOVA_TOKEN"]


def api(path: str, method: str = "GET", payload: dict | None = None):
    data = json.dumps(payload).encode() if payload else None
    req = urllib.request.Request(
        f"https://api.github.com/repos/{REPO}{path}",
        data=data,
        method=method,
        headers={
            "Authorization": f"Bearer {GH}",
            "Accept": "application/vnd.github+json",
            "User-Agent": "diag",
            "Content-Type": "application/json",
        },
    )
    with urllib.request.urlopen(req, timeout=60) as r:
        body = r.read()
        return json.loads(body) if body else {}


def tg(token: str, method: str):
    req = urllib.request.Request(f"https://api.telegram.org/bot{token}/{method}")
    try:
        with urllib.request.urlopen(req, timeout=40) as r:
            return json.loads(r.read())
    except urllib.error.HTTPError as e:
        try:
            return json.loads(e.read())
        except Exception:  # noqa: BLE001
            return {"ok": False, "error_code": e.code}


def whinfo(name: str, token: str) -> None:
    r = tg(token, "getWebhookInfo")
    res = r.get("result") or {}
    print(
        f"[{name}] webhook url={res.get('url')!r} pending={res.get('pending_update_count')} "
        f"last_err={res.get('last_error_message')!r}",
        flush=True,
    )


def poll_probe(name: str, token: str) -> None:
    outs = []
    for _ in range(6):
        r = tg(token, "getUpdates?timeout=1&limit=1")
        if r.get("ok"):
            outs.append(f"OK(n={len(r.get('result') or [])})")
        else:
            outs.append(str(r.get("error_code")))
        time.sleep(1)
    print(f"[{name}] probe: {' '.join(outs)}", flush=True)


print("=== BEFORE ===", flush=True)
whinfo("saveora", BOT)
whinfo("nova", NOVA)
poll_probe("saveora", BOT)
poll_probe("nova", NOVA)

print("=== listing runs ===", flush=True)
for wf in ("bot.yml", "nova.yml"):
    for status in ("in_progress", "pending", "queued"):
        try:
            data = api(f"/actions/workflows/{wf}/runs?status={status}&per_page=20")
        except Exception as exc:  # noqa: BLE001
            print("list err", wf, status, exc, flush=True)
            continue
        for run in data.get("workflow_runs", []):
            print("run", wf, run["id"], status, run["created_at"], flush=True)

print("=== cancelling ===", flush=True)
for wf in ("bot.yml", "nova.yml"):
    for status in ("in_progress", "pending", "queued"):
        try:
            data = api(f"/actions/workflows/{wf}/runs?status={status}&per_page=20")
        except Exception:  # noqa: BLE001
            continue
        for run in data.get("workflow_runs", []):
            print("cancel", wf, run["id"], status, flush=True)
            try:
                api(f"/actions/runs/{run['id']}/cancel", "POST")
            except Exception as exc:  # noqa: BLE001
                print("  cancel err", exc, flush=True)

for i in range(12):
    time.sleep(10)
    left = 0
    for wf in ("bot.yml", "nova.yml"):
        try:
            data = api(f"/actions/workflows/{wf}/runs?status=in_progress&per_page=20")
        except Exception:  # noqa: BLE001
            continue
        left += len(data.get("workflow_runs", []))
    print(f"wait {i}: in_progress={left}", flush=True)
    if left == 0:
        break

print("=== AFTER ===", flush=True)
time.sleep(10)
whinfo("saveora", BOT)
whinfo("nova", NOVA)
poll_probe("saveora", BOT)
poll_probe("nova", NOVA)
print("=== done ===", flush=True)
