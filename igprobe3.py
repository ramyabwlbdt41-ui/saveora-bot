"""Probe #3: is Instagram 429 IP-wide or caused by our request pattern?
Tests (each bounded):
  A. one plain yt-dlp request (fresh runner IP)
  B. yt-dlp with --impersonate (curl_cffi TLS fingerprint)
  C. plain HTML page: look for og:video / scontent
  D. embed page: content signals
  E. second yt-dlp single request after 25s cooldown
"""
import json
import re
import sys
import time
import urllib.error
import urllib.request

SHORT = "DgSLAxbIT7l"
UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)


def out(*a):
    print(*a, flush=True)


def get(url, ua=UA, extra=None):
    h = {"User-Agent": ua, "Accept": "text/html,application/xhtml+xml,*/*;q=0.8",
         "Accept-Language": "en-US,en;q=0.9"}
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


def ydl_try(label, extra_opts=None):
    import yt_dlp

    o = {"quiet": True, "no_warnings": True, "skip_download": True,
         "socket_timeout": 25, "cachedir": False}
    if extra_opts:
        o.update(extra_opts)
    t0 = time.time()
    try:
        with yt_dlp.YoutubeDL(o) as ydl:
            info = ydl.extract_info(f"https://www.instagram.com/reel/{SHORT}/", download=False)
        fmts = [(f.get("format_id"), f.get("ext")) for f in (info.get("formats") or [])][:4]
        out(f"  {label}: OK {time.time() - t0:.1f}s id={info.get('id')} formats={fmts}")
        return True
    except Exception as e:  # noqa: BLE001
        out(f"  {label}: FAIL {time.time() - t0:.1f}s {type(e).__name__}: {str(e)[:160]}")
        return False


def main():
    out("== A. plain yt-dlp (1 request, fresh IP) ==")
    a = ydl_try("plain")

    out("\n== B. yt-dlp with impersonate (needs curl_cffi) ==")
    try:
        import curl_cffi  # noqa: F401

        out("  curl_cffi:", curl_cffi.__version__)
        ydl_try("impersonate chrome", {"impersonate": "chrome"})
    except Exception as e:  # noqa: BLE001
        out("  curl_cffi missing:", e)

    out("\n== C. plain page html ==")
    code, body = get(f"https://www.instagram.com/reel/{SHORT}/")
    out(f"  HTTP {code} len={len(body)} og:video={'og:video' in body} scontent={body.count('scontent')} "
        f"video_url={body.count('video_url')} login={('Log in' in body) or ('login' in body[:5000].lower())}")
    m = re.search(r'<meta property="og:video" content="([^"]+)"', body)
    out("  og:video:", (m.group(1)[:140] if m else None))

    out("\n== D. embed captioned ==")
    code, body = get(f"https://www.instagram.com/reel/{SHORT}/embed/captioned/")
    out(f"  HTTP {code} len={len(body)} scontent={body.count('scontent')} "
        f"contextJSON={body.count('contextJSON')} shortcode_media={body.count('shortcode_media')} "
        f"video_url={body.count('video_url')} video_tag={body.count('<video')}")
    idx = body.find("contextJSON")
    if idx >= 0:
        out("  ctx head:", body[idx:idx + 240].replace("\n", " "))

    out("\n== E. one more plain yt-dlp after 25s ==")
    time.sleep(25)
    ydl_try("plain-2")

    out("\n== done ==")


if __name__ == "__main__":
    sys.exit(main())
