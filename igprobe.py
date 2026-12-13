"""Probe #6: cobalt public instances / IG mirrors as a fallback path."""
import json
import re
import sys
import urllib.error
import urllib.request

SHORT = "DgSLAxbIT7l"
IG = f"https://www.instagram.com/reel/{SHORT}/"
UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)

INSTANCES = [
    "https://cobalt-api.kwiatekmiki.com",
    "https://cobalt.api.timelessnesses.me",
    "https://cobalt-backend.canine.tools",
    "https://cobalt.255x.ru",
    "https://api.cobalt.tools",
    "https://co.eepy.today",
]


def out(*a):
    print(*a, flush=True)


def post(url, payload, timeout=20):
    data = json.dumps(payload).encode()
    req = urllib.request.Request(
        url, data=data, method="POST",
        headers={"Content-Type": "application/json", "Accept": "application/json",
                 "User-Agent": UA, "Origin": "https://cobalt.tools", "Referer": "https://cobalt.tools/"},
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, r.read().decode("utf-8", "replace")[:400]
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode("utf-8", "replace")[:300]
    except Exception as e:  # noqa: BLE001
        return 0, f"{type(e).__name__}: {e}"[:200]


def get(url, timeout=25):
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "*/*"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, r.read()
    except urllib.error.HTTPError as e:
        return e.code, e.read()[:300]
    except Exception as e:  # noqa: BLE001
        return 0, f"{type(e).__name__}: {e}".encode()


def grab(body):
    txt = body.decode("utf-8", "replace").replace("\\u0026", "&").replace("\\/", "/")
    for pat in (
        r'"video_versions":\[\{[^{}]*?"url":"(https:[^"]+?)"',
        r'"video_url":"(https:[^"]+?)"',
        r'"playable_url":"(https:[^"]+?)"',
        r'<video[^>]+src="(https:[^"]+?\.mp4[^"]*)"',
        r'<source[^>]+src="(https:[^"]+?\.mp4[^"]*)"',
    ):
        m = re.search(pat, txt)
        if m:
            return m.group(1)[:250]
    return None


def main():
    urls = []
    out("== cobalt instances ==")
    for inst in INSTANCES:
        code, body = post(inst, {"url": IG, "videoQuality": "720"})
        txt = body.replace("\n", " ")[:180]
        out(f"{inst}: HTTP {code} {txt}")
        try:
            d = json.loads(body)
            if isinstance(d, dict) and d.get("url"):
                urls.append(("cobalt:" + inst, d["url"]))
        except Exception:  # noqa: BLE001
            pass

    out("\n== mirrors ==")
    for name, url in (
        ("imginn", f"https://imginn.com/p/{SHORT}/"),
        ("picuki", f"https://www.picuki.com/media/{SHORT}"),
        ("dumpor", f"https://dumpor.com/v/{SHORT}"),
        ("igram", f"https://www.igram.world/api/convert?url={IG}"),
    ):
        code, body = get(url)
        v = grab(body)
        out(f"{name}: HTTP {code} len={len(body)} video={'YES' if v else 'no'} {v or ''}")
        if v:
            urls.append((name, v))

    out("\n== direct download ==")
    for name, u in urls[:3]:
        code, data = get(u, timeout=40)
        out(f"{name}: {code} bytes={len(data) if isinstance(data, bytes) else 0} head={bytes(data)[:80]!r}")
        if code == 200 and len(data) > 10000:
            out("  ^^^ WORKS")
            break

    out("\n== done ==")


if __name__ == "__main__":
    sys.exit(main())
