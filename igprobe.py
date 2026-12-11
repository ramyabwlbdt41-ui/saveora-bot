"""Probe #2: how flaky is Instagram from a runner, and is there an API fallback?"""
import json
import re
import sys
import time
import urllib.error
import urllib.request

SHORT = "DgSLAxbIT7l"
MEDIA_ID = "4040340247284891365_10609308008"
UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)
UA_MOBILE = (
    "Mozilla/5.0 (iPhone; CPU iPhone OS 17_5 like Mac OS X) AppleWebKit/605.1.15 "
    "(KHTML, like Gecko) Version/17.5 Mobile/15E148 Safari/604.1"
)
APP_ID = "936619743392459"


def out(*a):
    print(*a, flush=True)


def get(url, ua=UA, extra=None):
    h = {"User-Agent": ua, "Accept": "*/*", "Accept-Language": "en-US,en;q=0.9",
         "Referer": "https://www.instagram.com/"}
    if extra:
        h.update(extra)
    req = urllib.request.Request(url, headers=h)
    try:
        with urllib.request.urlopen(req, timeout=25) as r:
            return r.status, r.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode("utf-8", "replace")[:300]
    except Exception as e:  # noqa: BLE001
        return 0, f"{type(e).__name__}: {e}"[:300]


def main():
    import yt_dlp

    out("yt-dlp", yt_dlp.version.__version__)
    o = {"quiet": True, "no_warnings": True, "skip_download": True, "socket_timeout": 25, "cachedir": False}

    out("\n== A. 4 sequential probes (same runner/IP) ==")
    for i in range(4):
        t0 = time.time()
        try:
            with yt_dlp.YoutubeDL(o) as ydl:
                info = ydl.extract_info(f"https://www.instagram.com/reel/{SHORT}/", download=False)
            out(f"  #{i + 1} OK in {time.time() - t0:.1f}s: {info.get('id')}")
        except Exception as e:  # noqa: BLE001
            out(f"  #{i + 1} FAIL in {time.time() - t0:.1f}s: {type(e).__name__}: {str(e)[:120]}")
        time.sleep(2)

    out("\n== B. i.instagram.com media info (app id header) ==")
    code, body = get(
        f"https://i.instagram.com/api/v1/media/{MEDIA_ID}/info/",
        ua=UA_MOBILE,
        extra={
            "X-IG-App-ID": APP_ID,
            "Accept": "*/*",
            "X-Requested-With": "XMLHttpRequest",
            "Origin": "https://www.instagram.com",
        },
    )
    out(f"  HTTP {code} len={len(body)}")
    if code == 200:
        try:
            d = json.loads(body)
            items = d.get("items") or []
            it = items[0] if items else {}
            vs = it.get("video_versions") or []
            out("  items:", len(items), "video_versions:", len(vs))
            if vs:
                out("  best:", vs[0].get("width"), "x", vs[0].get("height"), vs[0].get("url", "")[:120])
        except Exception as e:  # noqa: BLE001
            out("  parse fail:", e, body[:200])
    else:
        out("  body:", body[:200])

    out("\n== C. www api/v1 media info ==")
    code, body = get(f"https://www.instagram.com/api/v1/media/{MEDIA_ID}/info/", ua=UA_MOBILE,
                     extra={"X-IG-App-ID": APP_ID})
    out(f"  HTTP {code} len={len(body)} body={body[:160]}")

    out("\n== D. embed html: where is video_url? ==")
    code, body = get(f"https://www.instagram.com/reel/{SHORT}/embed/captioned/")
    out(f"  HTTP {code} len={len(body)} video_url occurrences={body.count('video_url')}")
    for m in list(re.finditer(r"video_url", body))[:2]:
        out("  ...", body[max(0, m.start() - 80):m.start() + 160].replace("\n", " "))

    out("\n== done ==")


if __name__ == "__main__":
    sys.exit(main())
