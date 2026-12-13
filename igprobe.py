"""Probe #5: Google Translate proxy + what allorigins really returns."""
import json
import re
import sys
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


def get(url, timeout=40):
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "*/*"})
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
            return m.group(1)[:220]
    return None


def main():
    tests = {
        "translate HTML reel": f"https://www-instagram-com.translate.goog/reel/{SHORT}/?_x_tr_sl=auto&_x_tr_tl=en&_x_tr_hl=en",
        "translate JSON reel": f"https://www-instagram-com.translate.goog/reel/{SHORT}/?__a=1&__d=dis&_x_tr_sl=auto&_x_tr_tl=en&_x_tr_hl=en",
        "translate HTML p": f"https://www-instagram-com.translate.goog/p/{SHORT}/?_x_tr_sl=auto&_x_tr_tl=en&_x_tr_hl=en",
        "allorigins JSON": "https://api.allorigins.win/raw?url=" + urllib.parse.quote(
            f"https://www.instagram.com/p/{SHORT}/?__a=1&__d=dis", safe=""),
    }
    found = None
    for name, url in tests.items():
        code, body = get(url)
        v = grab(body)
        out(f"{name}: HTTP {code} len={len(body)} video={'YES' if v else 'no'}")
        if code == 200 and len(body) < 3000:
            out("   body:", body[:400].replace("\n", " "))
        if v:
            out("   url:", v)
            found = found or v

    out("\n== CDN download from runner ==")
    if found:
        req = urllib.request.Request(found, headers={"User-Agent": UA, "Range": "bytes=0-262143"})
        try:
            with urllib.request.urlopen(req, timeout=40) as r:
                data = r.read()
            out(f"  OK bytes={len(data)} type={r.headers.get('Content-Type')}")
        except Exception as e:  # noqa: BLE001
            out(f"  FAIL: {type(e).__name__}: {e}")
    else:
        out("  nothing to download")

    out("\n== done ==")


if __name__ == "__main__":
    sys.exit(main())
