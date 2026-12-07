import shutil
import subprocess
from pathlib import Path

import numpy as np
import pytest

HAVE_FFMPEG = shutil.which("ffmpeg") is not None and shutil.which("ffprobe") is not None
needs_ffmpeg = pytest.mark.skipif(not HAVE_FFMPEG, reason="ffmpeg/ffprobe not on PATH")

RATE = 8000


def bursty_audio(seconds: float, seed: int = 0, rate: int = RATE) -> np.ndarray:
    """Crowd-like noise with random loud events (puck hits, whistles, cheers)."""
    rng = np.random.default_rng(seed)
    n = int(seconds * rate)
    x = rng.normal(0, 0.03, n)
    t = 0.0
    while t < seconds:
        t += rng.exponential(0.6)
        i = int(t * rate)
        ln = int(rng.uniform(0.02, 0.4) * rate)
        amp = rng.uniform(0.1, 0.6)
        if i + ln < n:
            env = np.exp(-np.linspace(0, rng.uniform(2, 8), ln))
            x[i:i + ln] += amp * env * rng.normal(0, 1, ln)
    return np.clip(x, -1, 1).astype(np.float32)


def write_av(path: Path, audio: np.ndarray, size: tuple[int, int], rate: int = RATE, fps: int = 30) -> Path:
    """Encode a tiny-content mp4 (flat color video + AAC audio)."""
    raw = path.with_suffix(".pcm")
    (audio * 32767).astype("<i2").tofile(raw)
    dur = len(audio) / rate
    cmd = ["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i", f"color=c=gray:size={size[0]}x{size[1]}:rate={fps}:d={dur:.3f}",
           "-f", "s16le", "-ar", str(rate), "-ac", "1", "-i", str(raw), "-shortest",
           "-c:v", "libx264", "-preset", "ultrafast", "-g", "30", "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "64k", str(path)]
    subprocess.run(cmd, check=True)
    raw.unlink()
    return path
