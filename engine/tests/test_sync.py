import numpy as np
import pytest

from conftest import RATE, bursty_audio, needs_ffmpeg, write_av
from rink.sync import audio_xcorr as ax

OFFSET = -6.88  # reference game chunk 1: pano_t = tracked_t - 6.88 s  ->  gt = tracked_t - 6.88


def _env(x, rate=RATE):
    # resample-free: build the envelope straight from the 8 kHz test signal
    return ax.envelope(x, rate=rate)


def test_estimate_lag_recovers_known_offset_from_arrays():
    base = bursty_audio(200, seed=1)
    lead = 20.0  # base time of pano t=0
    pano = base[int(lead * RATE):]
    trk = base[int((lead + OFFSET) * RATE):]          # tracked t=0 is 6.88 s earlier in base time
    trk = trk + np.random.default_rng(2).normal(0, 0.02, len(trk)).astype(np.float32)
    s, win, max_lag = 60.0, 60.0, 30.0
    a = _env(pano[int(s * RATE): int((s + win) * RATE)])
    b0 = s - max_lag
    b = _env(trk[int(b0 * RATE): int((b0 + win + 2 * max_lag) * RATE)])
    est = ax.estimate_lag(a, s, b, b0)
    assert est.lag == pytest.approx(OFFSET, abs=0.02)
    assert est.peak_ratio > 8


def test_combine_requires_agreement():
    ests = [ax.LagEstimate(-6.88, 20, 0), ax.LagEstimate(-6.90, 18, 100), ax.LagEstimate(-6.86, 15, 200)]
    r = ax.combine(ests)
    assert r.agreed and r.lag == pytest.approx(-6.88)
    r2 = ax.combine(ests[:2] + [ax.LagEstimate(-3.0, 15, 200)])
    assert not r2.agreed
    with pytest.raises(ax.SyncError):
        ax.combine([ax.LagEstimate(1.0, 1.5, 0)])


def test_window_starts_spread():
    ws = ax.window_starts(1801.0, 120, 3)
    assert len(ws) == 3 and ws[0] >= 0 and ws[-1] + 120 <= 1801


@needs_ffmpeg
def test_sync_pair_on_encoded_files_6_88(tmp_path):
    """The spec's fixture: offset 6.88 s +- 0.10 recovered through ffmpeg decode + AAC."""
    base = bursty_audio(150, seed=7)
    lead = 15.0
    pano = base[int(lead * RATE): int((lead + 120) * RATE)]
    trk = base[int((lead + OFFSET) * RATE): int((lead + OFFSET + 120) * RATE)]
    rng = np.random.default_rng(3)
    trk = (trk + rng.normal(0, 0.02, len(trk))).astype(np.float32) * 0.7   # different mic level + noise
    pa = write_av(tmp_path / "pano.mp4", pano, (64, 32))
    tr = write_av(tmp_path / "trk.mp4", trk, (64, 36))
    res = ax.sync_pair(pa, 120.0, tr, 120.0, win=25.0, max_lag=15.0, n_windows=3, first=10.0)
    assert res.agreed
    assert res.lag == pytest.approx(OFFSET, abs=0.10)
    assert res.confidence > 5
    # check the sign convention end to end: gt = tracked_t + offset
    assert 592.0 + res.lag == pytest.approx(585.12, abs=0.10)


@needs_ffmpeg
def test_measure_seam_overlap_and_contiguous(tmp_path):
    base = bursty_audio(80, seed=11)
    c1 = base[: 40 * RATE]
    c2 = base[int(28.5 * RATE): int(68.5 * RATE)]  # chunk 2 starts 11.5 s before chunk 1 ends
    p1 = write_av(tmp_path / "c1.mp4", c1, (64, 32))
    p2 = write_av(tmp_path / "c2.mp4", c2, (64, 32))
    seam = ax.measure_seam(p1, 40.0, p2)
    assert seam["method"] == "audio_xcorr_overlap"
    assert seam["start_in_prev"] == pytest.approx(28.5, abs=0.05)
    assert seam["gap"] == pytest.approx(-11.5, abs=0.05)
    c3 = bursty_audio(20, seed=99)   # unrelated audio: no overlap to find
    p3 = write_av(tmp_path / "c3.mp4", c3, (64, 32))
    seam2 = ax.measure_seam(p1, 40.0, p3)
    assert seam2["method"] == "assumed_contiguous" and seam2["confidence"] == 0.0
