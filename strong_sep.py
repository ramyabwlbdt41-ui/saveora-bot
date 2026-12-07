"""
عزل قوي للكلام عن الموسيقى — numpy فقط (بدون نماذج، بدون GPU، بدون تنزيل أوزان).

أقوى من fast_sep.py بمراحل:
  1) دقة ترددية أعلى (N_FFT=4096 بدل 1024).
  2) تقدير خلفية موسيقية أذكى (أدنى قيمة في نوافذ + وسيط زمني طويل).
  3) قناع Wiener أُسّي (p=2) بدل الخطّي → إخماد أعمق للموسيقى.
  4) فصل توافقي/إيقاعي (HPSS): يكبّر الكلام التوافقي ويخفض الإيقاع.
  5) استغلال الستيريو: الكلام عادة في المنتصف → إضعاف الأدوات الجانبية.
  6) تقييد نطاق الكلام 110–8000 هرتز + تنعيم القناع + تمريرة تلميع ثانية.

الاستخدام:
    python strong_sep.py in.wav out.wav
"""

from __future__ import annotations

import sys
import wave
from pathlib import Path

import numpy as np

SR = 44100
N_FFT = 4096
HOP = 1024

BLOCK_SEC = 10.0
OVERLAP_SEC = 0.8

MED_SEC = 1.8          # نافذة الوسيط لتقدير الموسيقى المستمرة
GROUP = 8              # تجميع الإطارات لتسريع الوسيط
OVER_SUB = 1.45        # قوة إخماد الخلفية
MASK_FLOOR = 0.02      # أرضية القناع (0 = إخماد تام، أعلى = أثر موسيقى)
HPSS_FRAMES = 9        # نافذة الفصل التوافقي (زمن)
HPSS_BINS = 9          # نافذة الفصل الإيقاعي (تردد)


# ---------------------------------------------------------------------------
# WAV
# ---------------------------------------------------------------------------

def _hann(n: int) -> np.ndarray:
    return (0.5 - 0.5 * np.cos(2.0 * np.pi * np.arange(n) / n)).astype(np.float32)


def read_wav(path: Path) -> tuple[np.ndarray, int]:
    with wave.open(str(path), "rb") as w:
        ch, sw, sr = w.getnchannels(), w.getsampwidth(), w.getframerate()
        raw = w.readframes(w.getnframes())
    if sw == 2:
        data = np.frombuffer(raw, dtype="<i2").astype(np.float32) / 32768.0
    elif sw == 4:
        data = np.frombuffer(raw, dtype="<i4").astype(np.float32) / 2147483648.0
    elif sw == 1:
        data = (np.frombuffer(raw, dtype=np.uint8).astype(np.float32) - 128.0) / 128.0
    else:
        raise RuntimeError("عرض عيّنة غير مدعوم")
    data = data.reshape(-1, ch).T
    if ch == 1:
        data = np.vstack([data, data])
    elif ch > 2:
        data = data[:2]
    return np.ascontiguousarray(data, dtype=np.float32), sr


def write_wav(path: Path, data: np.ndarray, sr: int) -> None:
    data = np.clip(data, -1.0, 1.0)
    pcm = (data.T.reshape(-1) * 32767.0).astype("<i2")
    with wave.open(str(path), "wb") as w:
        w.setnchannels(data.shape[0])
        w.setsampwidth(2)
        w.setframerate(sr)
        w.writeframes(pcm.tobytes())


def resample_linear(x: np.ndarray, sr_in: int, sr_out: int) -> np.ndarray:
    if sr_in == sr_out:
        return x
    n_out = int(round(x.shape[-1] * sr_out / sr_in))
    idx = np.linspace(0, x.shape[-1] - 1, n_out, dtype=np.float64)
    lo = np.floor(idx).astype(np.int64)
    hi = np.minimum(lo + 1, x.shape[-1] - 1)
    frac = (idx - lo).astype(np.float32)
    return (x[:, lo] * (1 - frac) + x[:, hi] * frac).astype(np.float32)


# ---------------------------------------------------------------------------
# STFT
# ---------------------------------------------------------------------------

def _frames(x: np.ndarray, win: np.ndarray) -> np.ndarray:
    """x: (ch, N) → إطارات (ch, T, N_FFT)."""
    pad = N_FFT // 2
    xp = np.pad(x, ((0, 0), (pad, pad)), mode="reflect")
    view = np.lib.stride_tricks.sliding_window_view(xp, N_FFT, axis=-1)[:, ::HOP, :]
    return np.ascontiguousarray(view * win)


def _istft(frames: np.ndarray, length: int) -> np.ndarray:
    win = _hann(N_FFT)
    n_ch, n_frames = frames.shape[0], frames.shape[1]
    total = (n_frames - 1) * HOP + N_FFT
    out = np.zeros((n_ch, total), dtype=np.float32)
    wsum = np.zeros(total, dtype=np.float32)
    win_sq = win * win
    block = frames * win[None, None, :]
    for i in range(n_frames):
        a = i * HOP
        out[:, a : a + N_FFT] += block[:, i, :]
        wsum[a : a + N_FFT] += win_sq
    out /= np.maximum(wsum, 1e-8)
    pad = N_FFT // 2
    return out[:, pad : pad + length]


def _band_limit() -> np.ndarray:
    freqs = np.fft.rfftfreq(N_FFT, 1.0 / SR)
    band = np.ones_like(freqs, dtype=np.float32)
    low = freqs < 110
    band[low] = np.clip(freqs[low] / 110.0, 0.05, 1.0)
    high = freqs > 8000
    band[high] = np.clip((12000.0 - freqs[high]) / 4000.0, 0.08, 1.0)
    return band.astype(np.float32)


def _median_time(mag: np.ndarray, span: int) -> np.ndarray:
    """وسيط على المحور الزمني (بكفاءة عبر تجميع)."""
    bins, t_len = mag.shape
    span = max(3, span | 1)
    if t_len < span:
        return np.repeat(np.median(mag, axis=1, keepdims=True), t_len, axis=1)
    pad = span // 2
    padded = np.pad(mag, ((0, 0), (pad, pad)), mode="edge")
    view = np.lib.stride_tricks.sliding_window_view(padded, span, axis=1)
    return np.median(view, axis=-1).astype(np.float32)


def _coarse_floor(mag: np.ndarray) -> np.ndarray:
    """تقدير الموسيقى المستمرة: أدنى قيمة في نوافذ صغيرة ثم وسيط طويل."""
    bins, t_len = mag.shape
    g = int(max(1, min(GROUP, t_len)))
    n_g = max(1, t_len // g)
    coarse = mag[:, : n_g * g].reshape(bins, n_g, g).min(axis=2)
    span = max(3, int(round(MED_SEC * SR / HOP / g)) | 1)
    coarse = _median_time(coarse, span)
    floor = np.repeat(coarse, g, axis=1)
    if floor.shape[1] < t_len:
        floor = np.concatenate(
            [floor, np.repeat(coarse[:, -1:], t_len - floor.shape[1], axis=1)], axis=1
        )
    return floor[:, :t_len].astype(np.float32)


def _median_freq(mag: np.ndarray, span: int) -> np.ndarray:
    span = max(3, span | 1)
    pad = span // 2
    padded = np.pad(mag, ((pad, pad), (0, 0)), mode="edge")
    view = np.lib.stride_tricks.sliding_window_view(padded, span, axis=0)
    return np.median(view, axis=-1).astype(np.float32)


def _smooth(mask: np.ndarray) -> np.ndarray:
    bins, t_len = mask.shape
    padded = np.pad(mask, ((1, 1), (0, 0)), mode="edge")
    mask = (padded[:-2] + padded[1:-1] + padded[2:]) / 3.0
    k = 5
    padded = np.pad(mask, ((0, 0), (k // 2, k // 2)), mode="edge")
    acc = np.zeros_like(mask)
    for i in range(k):
        acc += padded[:, i : i + t_len]
    return acc / k


def _process_block(seg: np.ndarray, win: np.ndarray, band: np.ndarray) -> np.ndarray:
    """seg: (2, n) → كلام مقدّر (2, n)."""
    mid = seg.mean(axis=0, dtype=np.float32)
    side = (seg[0] - seg[1]) * 0.5

    mid_f = _frames(mid[None, :], win)[0]           # (T, N_FFT)
    side_f = _frames(side[None, :], win)[0]
    mid_mag = np.abs(np.fft.rfft(mid_f, axis=-1)).T.astype(np.float32)   # (bins, T)
    side_mag = np.abs(np.fft.rfft(side_f, axis=-1)).T.astype(np.float32)

    floor = _coarse_floor(mid_mag)

    # 1) قناع Wiener أُسّي: إخماد أعمق للخلفية
    p = 2.0
    num = np.power(mid_mag, p)
    den = num + np.power(OVER_SUB * floor, p) + 1e-12
    mask = (num / den).astype(np.float32)

    # 2) فصل توافقي/إيقاعي: الكلام توافقي — الإيقاع يُخفَّض
    harm = _median_time(mid_mag, HPSS_FRAMES)
    perc = _median_freq(mid_mag, HPSS_BINS)
    hp = harm / (harm + perc + 1e-9)
    mask *= 0.55 + 0.45 * np.power(hp, 0.7)

    # 3) تمركز الستيريو: الكلام في المنتصف
    center = mid_mag / (mid_mag + 1.4 * side_mag + 1e-9)
    mask *= 0.45 + 0.55 * center

    # 4) نطاق الكلام + تنعيم + أرضية
    mask = _smooth(mask)
    mask = np.clip(mask * band[:, None], MASK_FLOOR, 1.0)

    # 5) تمريرة تلميع: نُعيد تقدير البقايا ونضغطها
    residual = mid_mag * (1.0 - mask)
    mask = np.clip(mask - 0.35 * residual / (mid_mag + 1e-9), MASK_FLOOR, 1.0)

    sp = np.fft.rfft(_frames(seg, win), axis=-1)      # (2, T, bins)
    sp *= mask.T[None, :, :]
    out = np.fft.irfft(sp, n=N_FFT, axis=-1).astype(np.float32)
    return _istft(out, seg.shape[-1])


def separate(mix: np.ndarray, sr: int = SR, progress=None) -> np.ndarray:
    """mix: (2, N) → كلام مقدّر (2, N). كتل لتقليل الذاكرة."""
    x = mix
    if sr != SR:
        x = resample_linear(x, sr, SR)

    win = _hann(N_FFT)
    band = _band_limit()

    n = x.shape[-1]
    block = max(N_FFT * 8, int(BLOCK_SEC * SR))
    ramp = max(N_FFT, int(OVERLAP_SEC * SR))
    step = max(N_FFT * 4, block - ramp)

    out = np.zeros_like(x)
    wsum = np.zeros(n, dtype=np.float32)

    pos = 0
    done = 0
    while pos < n:
        end = min(n, pos + block)
        seg = x[:, pos:end]
        if seg.shape[-1] < N_FFT * 2:
            seg = np.pad(seg, ((0, 0), (0, N_FFT * 2 - seg.shape[-1])), mode="constant")
        clean = _process_block(seg, win, band)[:, : end - pos]

        w = np.ones(clean.shape[-1], dtype=np.float32)
        r = min(ramp, clean.shape[-1] // 2)
        if r > 0:
            if pos > 0:
                w[:r] = np.linspace(0.0, 1.0, r, dtype=np.float32)
            if end < n:
                w[-r:] = np.linspace(1.0, 0.0, r, dtype=np.float32)
        out[:, pos:end] += clean * w
        wsum[pos:end] += w

        done += 1
        if progress is not None:
            try:
                progress(min(1.0, end / n))
            except Exception:
                pass

        if end >= n:
            break
        pos += step

    out /= np.maximum(wsum, 1e-8)[None, :]
    return out.astype(np.float32)


def main() -> int:
    if len(sys.argv) < 3:
        print("USAGE: strong_sep.py in.wav out.wav", file=sys.stderr)
        return 2
    src, dst = Path(sys.argv[1]), Path(sys.argv[2])
    x, sr = read_wav(src)
    y = separate(x, sr, progress=lambda p: print(f"PROGRESS {p:.2f}", flush=True))
    dst.parent.mkdir(parents=True, exist_ok=True)
    write_wav(dst, y, SR)
    print(f"OK {dst}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
