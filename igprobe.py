"""Probe #3: find a path to Instagram media that survives a blocked runner IP."""
import json
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

SHORT = "DgSLAxbIT7l"
UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)


def out(*a):
    print(*a, flush=True)


def get(url, ua=UA, extra=None, timeout=30):
    h = {"User-Agent": ua, "Accept": "*/*", "Accept-Language": "en-US,en;q=0.9"}
    if extra:
        h.update(extra)
    req = urllib.request.Request(url, headers=h)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, r.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode("utf-8", "replace")[:200]
    except Exception as e:  # noqa: BLE001
        return 0, f"{type(e).__name__}: {e}"[:200]


def grab(body):
    txt = body.replace("\\u0026", "&").replace("\\/", "/")
    for pat in (
        r'"video_versions":\[\{[^{}]*?"url":"(https:[^"]+?)"',
        r'"video_url":"(https:[^"]+?)"',
        r'<meta property="og:video" content="(https:[^"]+?)"',
        r'"playable_url":"(https:[^"]+?)"',
    ):
        m = re.search(pat, txt)
        if m:
            return m.group(1)[:200]
    return None


def main():
    import yt_dlp

    out("yt-dlp", yt_dlp.version.__version__)
    o = {"quiet": True, "no_warnings": True, "skip_download": True, "socket_timeout": 25, "cachedir": False}
    url = f"https://www.instagram.com/reel/{SHORT}/"

    out("\n== A. 5 attempts from this runner ==")
    ok = 0
    for i in range(5):
        try:
            with yt_dlp.YoutubeDL(o) as ydl:
                ydl.extract_info(url, download=False)
            ok += 1
            out(f"  #{i + 1} OK")
        except Exception as e:  # noqa: BLE001
            out(f"  #{i + 1} FAIL: {str(e)[:110]}")
        time.sleep(2)
    out(f"  -> {ok}/5")

    target = f"https://www.instagram.com/p/{SHORT}/?__a=1&__d=dis"
    out("\n== B. proxies ==")
    proxies = [
        ("allorigins", "https://api.allorigins.win/raw?url=" + urllib.parse.quote(target, safe="")),
        ("codetabs", "https://api.codetabs.com/v1/proxy/?quest=" + urllib.parse.quote(target, safe="")),
        ("jina", "https://r.jina.ai/" + target),
        ("allorigins-embed", "https://api.allorigins.win/raw?url=" + urllib.parse.quote(f"https://www.instagram.com/reel/{SHORT}/embed/captioned/", safe="")),
    ]
    found = None
    for name, purl in proxies:
        code, body = get(purl, timeout=40)
        v = grab(body)
        out(f"  {name}: HTTP {code} len={len(body)} video={'YES' if v else 'no'} {v or ''}")
        if v and not found:
            found = v

    out("\n== C. direct CDN check ==")
    if found:
        req = urllib.request.Request(found, headers={"User-Agent": UA, "Range": "bytes=0-100000"})
        try:
            with urllib.request.urlopen(req, timeout=30) as r:
                data = r.read(4096)
            out(f"  CDN OK bytes={len(data)}")
        except Exception as e:  # noqa: BLE001
            out(f"  CDN FAIL: {type(e).__name__}: {e}")
    else:
        out("  no url to test")

    out("\n== done ==")


if __name__ == "__main__":
    sys.exit(main())
