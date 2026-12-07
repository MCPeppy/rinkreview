"""Audio-envelope cross-correlation sync (SPEC §7.2).

Convention everywhere: ``gt = source_t + offset``. For two sources A (reference,
already on gt) and B, ``offset_B = offset_A + lag`` where ``lag = A_t - B_t`` for
the same instant. On the reference game, chunk 1: pano_t = tracked_t - 6.88 s,
so the tracked offset is **-6.88 s**.

Envelope: mono 4 kHz, |x|, mean over 10 ms bins (100 Hz), log-compressed and
high-passed (1 s moving mean removed) so crowd noise level drifts don't bias it.
"""
from __future__ import annotations

import shutil
import subprocess
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

import numpy as np
from scipy import signal

AUDIO_RATE = 4000
ENV_RATE = 100  # 10 ms bins


class SyncError(RuntimeError):
    pass


# ---- audio I/O ----------------------------------------------------------

def decode_audio(path: str | Path, start: float, duration: float, rate: int = AUDIO_RATE) -> np.ndarray:
    """Decode a mono float32 window via ffmpeg. Returns fewer samples if the file ends early."""
    ff = shutil.which("ffmpeg")
    if not ff:
        raise SyncError("ffmpeg not found on PATH")
    start = max(0.0, start)
    # Seek coarsely on input, then trim exactly on the stream's own timestamps (-copyts + atrim).
    # A plain input -ss lands on the earliest stream's start, which is off by the AAC priming
    # (~0.13 s) on remuxed files whose video starts later than the audio.
    pre = max(0.0, start - 5.0)
    # Shift so `start` is t=0, then pad any leading gap (the decoder drops AAC priming, so the
    # first samples can begin a little after 0) instead of letting the window slide earlier.
    af = (f"atrim=start={start:.4f}:end={start + duration:.4f},asetpts=PTS-{start:.4f}/TB,"
          f"aresample=async=1:first_pts=0")
    cmd = [ff, "-v", "error", "-nostdin", "-ss", f"{pre:.3f}", "-copyts", "-i", str(path),
           "-vn", "-af", af, "-ac", "1", "-ar", str(rate), "-f", "s16le", "-"]
    r = subprocess.run(cmd, capture_output=True)
    if r.returncode != 0:
        raise SyncError(f"ffmpeg audio decode failed for {path}: {r.stderr.decode(errors='replace').strip()}")
    return np.frombuffer(r.stdout, dtype="<i2").astype(np.float32) / 32768.0


def envelope(x: np.ndarray, rate: int = AUDIO_RATE, env_rate: int = ENV_RATE) -> np.ndarray:
    hop = rate // env_rate
    n = len(x) // hop
    if n == 0:
        return np.zeros(0, dtype=np.float32)
    e = np.abs(x[: n * hop]).reshape(n, hop).mean(axis=1)
    e = np.log1p(e * 100.0)
    k = env_rate  # 1 s moving mean
    if n > k:
        e = e - np.convolve(e, np.ones(k) / k, mode="same")
    s = e.std()
    return ((e - e.mean()) / s if s > 0 else e - e.mean()).astype(np.float32)


# ---- core estimate --------------------------------------------------------

@dataclass
class LagEstimate:
    lag: float          # seconds; A_t - B_t for the same instant
    peak_ratio: float   # peak / mean(|corr|)
    window_start: float # A_t of the window start


def estimate_lag(env_a: np.ndarray, a_t0: float, env_b: np.ndarray, b_t0: float,
                 env_rate: int = ENV_RATE) -> LagEstimate:
    """Find where window ``env_a`` (starting at A time ``a_t0``) sits inside the longer ``env_b``.

    ``env_b`` starts at B time ``b_t0`` and must be longer than ``env_a``.
    """
    if len(env_b) <= len(env_a) or len(env_a) < env_rate:
        raise SyncError("search window too short for cross-correlation")
    c = signal.correlate(env_b, env_a, mode="valid", method="fft")
    k = int(np.argmax(c))
    # parabolic sub-bin refinement
    frac = 0.0
    if 0 < k < len(c) - 1:
        y0, y1, y2 = c[k - 1], c[k], c[k + 1]
        den = y0 - 2 * y1 + y2
        if den != 0:
            frac = float(0.5 * (y0 - y2) / den)
    b_match = b_t0 + (k + frac) / env_rate       # B time that matches a_t0
    mean_abs = float(np.mean(np.abs(c))) or 1e-9
    return LagEstimate(lag=float(a_t0 - b_match), peak_ratio=float(c[k] / mean_abs), window_start=a_t0)


@dataclass
class SyncResult:
    lag: float
    confidence: float
    agreed: bool
    windows: list[dict] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return self.agreed


def combine(estimates: list[LagEstimate], tol: float = 0.10, min_ratio: float = 8.0) -> SyncResult:
    """Median lag over windows; require every good window to agree within ``tol``."""
    good = [e for e in estimates if e.peak_ratio >= min_ratio]
    wins = [{"start": round(e.window_start, 3), "lag": round(e.lag, 4), "peak_ratio": round(e.peak_ratio, 2),
             "used": e in good} for e in estimates]
    if not good:
        raise SyncError(f"no window produced a usable correlation peak (ratios: {[w['peak_ratio'] for w in wins]})")
    lags = np.array([e.lag for e in good])
    med = float(np.median(lags))
    agreed = len(good) >= min(3, len(estimates)) and bool(np.all(np.abs(lags - med) <= tol))
    conf = float(np.median([e.peak_ratio for e in good]))
    return SyncResult(lag=med, confidence=conf, agreed=agreed, windows=wins)


def window_starts(duration: float, win: float, n: int = 3, first: float = 300.0) -> list[float]:
    """Spread ``n`` windows across a chunk, starting at ``first`` s when it fits."""
    lo = min(first, max(0.0, duration * 0.1))
    hi = max(lo, duration - win - min(60.0, duration * 0.1))
    if n == 1 or hi <= lo:
        return [lo]
    return [float(x) for x in np.linspace(lo, hi, n)]


def sync_pair(path_a: str | Path, dur_a: float, path_b: str | Path, dur_b: float, *,
              win: float = 120.0, max_lag: float = 30.0, n_windows: int = 3,
              guess: float = 0.0, first: float = 300.0, tol: float = 0.10) -> SyncResult:
    """Lag ``A_t - B_t`` between two overlapping recordings of the same game.

    ``guess`` centres the search (B window = A window - guess ± max_lag).
    """
    win = min(win, max(5.0, dur_a / (n_windows + 1)))
    ests: list[LagEstimate] = []
    for s in window_starts(dur_a, win, n_windows, first):
        a = envelope(decode_audio(path_a, s, win))
        b_start = max(0.0, s - guess - max_lag)
        b_len = min(win + 2 * max_lag, dur_b - b_start)
        if b_len <= win:
            continue
        b = envelope(decode_audio(path_b, b_start, b_len))
        try:
            ests.append(estimate_lag(a, s, b, b_start))
        except SyncError:
            continue
    return combine(ests, tol=tol)


def measure_seam(path_1: str | Path, dur_1: float, path_2: str | Path, *, probe_at: float = 0.5,
                 probe_win: float = 8.0, search: float = 40.0, min_ratio: float = 8.0) -> dict:
    """Where does chunk 2's t=0 fall on chunk 1's timeline? (same feed, consecutive chunks; media times)

    Works when the chunks overlap by more than ``probe_at + probe_win`` seconds.
    Otherwise the seam is reported as assumed-contiguous with confidence 0 so
    the scoreboard check (clock continuity across the seam) can confirm it.
    Returns ``{"start_in_prev": X, "gap": X - dur_1, ...}``.
    """
    a = envelope(decode_audio(path_2, probe_at, probe_win))
    b_start = max(0.0, dur_1 - search)
    b = envelope(decode_audio(path_1, b_start, dur_1 - b_start + 1.0))
    try:
        est = estimate_lag(a, probe_at, b, b_start)
    except SyncError:
        est = None
    if est is None or est.peak_ratio < min_ratio:
        return {"start_in_prev": dur_1, "gap": 0.0, "method": "assumed_contiguous", "confidence": 0.0,
                "peak_ratio": None if est is None else round(est.peak_ratio, 2)}
    x = -est.lag  # chunk2 t=0  <->  chunk1 t = x
    return {"start_in_prev": round(x, 4), "gap": round(x - dur_1, 4), "method": "audio_xcorr_overlap",
            "confidence": round(est.peak_ratio, 2)}


def verify_with_clock(clock_a: Optional[float], clock_b: Optional[float], tol: float = 1.0) -> Optional[bool]:
    """Scoreboard check: clock seconds read on both feeds at matched gt must agree within ``tol``."""
    if clock_a is None or clock_b is None:
        return None
    return abs(clock_a - clock_b) <= tol
