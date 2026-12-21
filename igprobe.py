"""Probe: Instagram from a runner, Dec 21."""
import sys
import time
import urllib.error
import urllib.request

SHORT = "DgSLAxbIT7l"
URL = f"https://www.instagram.com/reel/{SHORT}/"
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36")


def out(*a):
    print(*a, flush=True)


def raw_get(url, ua=UA):
    req = urllib.request.Request(url, headers={"User-Agent": ua, "Accept": "text/html"})
    try:
        with urllib.request.urlopen(req, timeout=25) as r:
            return r.status, len(r.read())
    except urllib.error.HTTPError as e:
        return e.code, e.read()[:120]
    except Exception as e:  # noqa: BLE001
        return 0, f"{type(e).__name__}: {e}"[:120]


def attempt(label, opts, tries, gap):
    import yt_dlp

    base = {"quiet": True, "no_warnings": True, "skip_download": True, "socket_timeout": 20, "cachedir": False}
    base.update(opts)
    for i in range(tries):
        t0 = time.time()
        try:
            with yt_dlp.YoutubeDL(base) as ydl:
                info = ydl.extract_info(URL, download=False)
            out(f"  {label} #{i + 1} OK {time.time() - t0:.1f}s formats={len(info.get('formats') or [])}")
        except Exception as e:  # noqa: BLE001
            out(f"  {label} #{i + 1} FAIL {time.time() - t0:.1f}s {type(e).__name__}: {str(e)[:150]}")
        if i < tries - 1:
            time.sleep(gap)


def main():
    import yt_dlp

    out("yt-dlp", yt_dlp.version.__version__)

    out("\n== raw page fetch ==")
    for i in range(3):
        code, info = raw_get(URL)
        out(f"  try {i + 1}: HTTP {code} {info if isinstance(info, (bytes, str)) else ''}")
        time.sleep(1)

    out("\n== yt-dlp plain (3 tries, 3s gap) ==")
    attempt("plain", {}, 3, 3)

    out("\n== yt-dlp with app_id extractor-arg ==")
    attempt("appid", {"extractor_args": {"instagram": {"app_id": ["936619743392459"]}}}, 2, 3)

    out("\n== yt-dlp impersonate error detail ==")
    try:
        with yt_dlp.YoutubeDL({"quiet": True, "no_warnings": True, "skip_download": True,
                               "impersonate": "chrome", "cachedir": False}) as ydl:
            ydl.extract_info(URL, download=False)
        out("  impersonate OK")
    except Exception as e:  # noqa: BLE001
        out("  impersonate FAIL:", type(e).__name__, repr(str(e))[:200], "| cause:", repr(getattr(e, "exc_info", None))[:150])

    out("\n== done ==")


if __name__ == "__main__":
    sys.exit(main())
