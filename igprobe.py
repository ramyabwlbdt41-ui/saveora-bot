"""Probe #4: does TLS impersonation (curl_cffi) beat the 429?"""
import sys
import time

SHORT = "DgSLAxbIT7l"
URL = f"https://www.instagram.com/reel/{SHORT}/"


def out(*a):
    print(*a, flush=True)


def run(label, opts, tries=5, gap=2.0):
    import yt_dlp

    base = {"quiet": True, "no_warnings": True, "skip_download": True, "socket_timeout": 25, "cachedir": False}
    base.update(opts)
    ok = 0
    for i in range(tries):
        t0 = time.time()
        try:
            with yt_dlp.YoutubeDL(base) as ydl:
                ydl.extract_info(URL, download=False)
            ok += 1
            out(f"  {label} #{i + 1} OK {time.time() - t0:.1f}s")
        except Exception as e:  # noqa: BLE001
            out(f"  {label} #{i + 1} FAIL {time.time() - t0:.1f}s: {str(e)[:90]}")
        time.sleep(gap)
    out(f"  -> {label}: {ok}/{tries}")
    return ok


def main():
    import yt_dlp

    out("yt-dlp", yt_dlp.version.__version__)
    try:
        import curl_cffi  # noqa: F401

        out("curl_cffi", curl_cffi.__version__)
        has_cffi = True
    except Exception as e:  # noqa: BLE001
        out("curl_cffi missing:", e)
        has_cffi = False

    out("\n== A. plain ==")
    run("plain", {}, 4, 2)

    if has_cffi:
        out("\n== B. impersonate chrome ==")
        run("chrome", {"impersonate": "chrome"}, 4, 2)

        out("\n== C. impersonate safari, 3s gap ==")
        run("safari", {"impersonate": "safari"}, 3, 3)

    out("\n== done ==")


if __name__ == "__main__":
    sys.exit(main())
