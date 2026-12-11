"""Probe: how can our GitHub Actions IP reach an Instagram reel?
Run inside Actions, results committed to igprobe.out.
"""
import json
import re
import sys
import urllib.error
import urllib.request

SHORT = "DgSLAxbIT7l"
UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)
UA_MOBILE = (
    "Mozilla/5.0 (iPhone; CPU iPhone OS 17_5 like Mac OS X) AppleWebKit/605.1.15 "
    "(KHTML, like Gecko) Version/17.5 Mobile/15E148 Safari/604.1"
)


def out(*a):
    print(*a, flush=True)


def get(url, ua=UA, extra=None):
    h = {
        "User-Agent": ua,
        "Accept": "text/html,application/xhtml+xml,application/json;q=0.9,*/*;q=0.8",
        "Accept-Language": "en-US,en;q=0.9",
        "Referer": "https://www.instagram.com/",
    }
    if extra:
        h.update(extra)
    req = urllib.request.Request(url, headers=h)
    try:
        with urllib.request.urlopen(req, timeout=25) as r:
            body = r.read()
            return r.status, body.decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode("utf-8", "replace")[:300]
    except Exception as e:  # noqa: BLE001
        return 0, f"{type(e).__name__}: {e}"[:300]


def find_video(html_text):
    """Try to pull a direct mp4 url out of an embed/JSON page."""
    txt = html_text.replace("\\u0026", "&").replace("\\/", "/")
    pats = [
        r'"video_url":"(https:[^"]+?)"',
        r'"video_versions":\[\{[^}]*"url":"(https:[^"]+?)"',
        r'<meta property="og:video" content="(https:[^"]+?)"',
        r'"playable_url":"(https:[^"]+?)"',
    ]
    for p in pats:
        m = re.search(p, txt)
        if m:
            return p, m.group(1)[:160]
    return None, None


def main():
    out("== 1. yt-dlp default ==")
    try:
        import yt_dlp

        out("yt-dlp", yt_dlp.version.__version__)
        o = {"quiet": True, "no_warnings": True, "skip_download": True, "socket_timeout": 25, "cachedir": False}
        with yt_dlp.YoutubeDL(o) as ydl:
            info = ydl.extract_info(f"https://www.instagram.com/reel/{SHORT}/", download=False)
        out("OK:", info.get("id"), info.get("title"), "formats:",
            [(f.get("format_id"), f.get("ext"), f.get("height")) for f in (info.get("formats") or [])][:8])
    except Exception as e:  # noqa: BLE001
        out("FAIL:", type(e).__name__, str(e)[:300])

    out("\n== 2. yt-dlp mobile UA + referer ==")
    try:
        import yt_dlp

        o = {
            "quiet": True, "no_warnings": True, "skip_download": True, "socket_timeout": 25, "cachedir": False,
            "http_headers": {"User-Agent": UA_MOBILE, "Referer": "https://www.instagram.com/"},
        }
        with yt_dlp.YoutubeDL(o) as ydl:
            info = ydl.extract_info(f"https://www.instagram.com/reel/{SHORT}/", download=False)
        out("OK:", info.get("id"), info.get("title"))
    except Exception as e:  # noqa: BLE001
        out("FAIL:", type(e).__name__, str(e)[:300])

    out("\n== 3. embed pages ==")
    for url in (
        f"https://www.instagram.com/reel/{SHORT}/embed/captioned/",
        f"https://www.instagram.com/reel/{SHORT}/embed/",
        f"https://www.instagram.com/p/{SHORT}/embed/captioned/",
    ):
        code, body = get(url)
        pat, vid = find_video(body)
        out(f"{url} -> HTTP {code} len={len(body)} match={pat} url={vid}")
        if code == 200 and len(body) > 1000 and not vid:
            out("   head:", body[:200].replace("\n", " "))

    out("\n== 4. mobile embed ==")
    code, body = get(f"https://www.instagram.com/reel/{SHORT}/embed/captioned/", ua=UA_MOBILE)
    pat, vid = find_video(body)
    out(f"mobile embed -> HTTP {code} len={len(body)} match={pat} url={vid}")

    out("\n== 5. oembed ==")
    code, body = get(f"https://www.instagram.com/api/v1/oembed/?url=https://www.instagram.com/reel/{SHORT}/")
    out(f"oembed -> HTTP {code} {body[:200]}")

    out("\n== done ==")


if __name__ == "__main__":
    sys.exit(main())
