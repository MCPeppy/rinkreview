import numpy as np
import pytest

from rink.scoreboard import reader as sb

DW, DH = 20, 36  # digit box size in the synthetic ROI


def draw_digit(img, x, y, d, color=(40, 60, 255), thick=4):
    """Paint a seven-segment digit (BGR, red LED) into img at x,y."""
    import cv2

    segs = sb.SEGMENTS[d]
    w, h, t = DW, DH, thick
    rects = {
        0: (t, 0, w - t, t), 1: (w - t, t, w, h // 2), 2: (w - t, h // 2, w, h - t), 3: (t, h - t, w - t, h),
        4: (0, h // 2, t, h - t), 5: (0, t, t, h // 2), 6: (t, h // 2 - t // 2, w - t, h // 2 + t // 2),
    }
    for i, on in enumerate(segs):
        if on:
            x0, y0, x1, y1 = rects[i]
            cv2.rectangle(img, (x + x0, y + y0), (x + x1 - 1, y + y1 - 1), color, -1)


LAYOUT_FIELDS = {
    "clock": [[100, 10, DW, DH], [124, 10, DW, DH], [156, 10, DW, DH], [180, 10, DW, DH]],
    "period": [[140, 60, DW, DH]],
    "home": [[20, 60, DW, DH], [44, 60, DW, DH]],
    "away": [[230, 60, DW, DH], [254, 60, DW, DH]],
}


def render(period, clock_s, home, away, noise=0.0, seed=0):
    img = np.full((110, 298, 3), 18, np.uint8)
    m, s = divmod(int(clock_s), 60)
    digits = [m // 10 if m >= 10 else None, m % 10, s // 10, s % 10]
    for (x, y, _, _), d in zip(LAYOUT_FIELDS["clock"], digits):
        if d is not None:
            draw_digit(img, x, y, d)
    draw_digit(img, 140, 60, period)
    for name, v in (("home", home), ("away", away)):
        tens, ones = divmod(v, 10)
        if tens:
            draw_digit(img, *LAYOUT_FIELDS[name][0][:2], tens)
        draw_digit(img, *LAYOUT_FIELDS[name][1][:2], ones)
    if noise:
        rng = np.random.default_rng(seed)
        img = np.clip(img.astype(np.int16) + rng.normal(0, noise, img.shape), 0, 255).astype(np.uint8)
    return img


LAYOUT = sb.ScoreboardLayout(roi=(1718, 265, 2016, 438), fields=LAYOUT_FIELDS)


@pytest.mark.parametrize("d", range(10))
def test_each_digit(d):
    img = render(1, d * 60 + d * 11 % 60, d, d)
    r = sb.read_frame(img, LAYOUT)
    assert r.home == d and r.away == d


def test_reads_reference_frame_p1_709_1_1():
    r = sb.read_frame(render(1, 7 * 60 + 9, 1, 1, noise=12), LAYOUT)
    assert (r.period, r.clock_s, r.home, r.away) == (1, 429.0, 1, 1)
    assert r.conf > 0.3
    assert sb.format_clock(r.clock_s) == "7:09"


def test_reads_two_digit_minutes_and_scores():
    r = sb.read_frame(render(2, 14 * 60 + 58, 10, 3), LAYOUT)
    assert (r.period, sb.format_clock(r.clock_s), r.home, r.away) == (2, "14:58", 10, 3)


def test_parse_and_format_clock():
    assert sb.parse_clock("7:09") == 429
    assert sb.parse_clock("0:45.3") == pytest.approx(45.3)
    assert sb.parse_clock("45.3") == pytest.approx(45.3)
    assert sb.format_clock(429) == "7:09"
    assert sb.parse_period_clock("P2 4:31") == (2, "4:31")


def _game(misreads=True):
    """A synthetic 1 Hz series: P1 from 15:00 with a stoppage, a goal, a period break, P2."""
    raw = []
    gt = 100.0
    clock = 15 * 60.0
    home = away = 0
    # 20 s before the face-off: clock stopped at 15:00
    for _ in range(20):
        raw.append(sb.RawSample(gt, 1, clock, home, away)); gt += 1
    for k in range(300):  # running 5 minutes
        clock -= 1
        if k == 120:
            home = 1
        raw.append(sb.RawSample(gt, 1, clock, home, away)); gt += 1
    for _ in range(30):  # stoppage
        raw.append(sb.RawSample(gt, 1, clock, home, away)); gt += 1
    for k in range(int(clock)):  # run to 0:00
        clock -= 1
        if k == 50:
            away = 1
        raw.append(sb.RawSample(gt, 1, clock, home, away)); gt += 1
    for _ in range(40):  # intermission: P1 0:00 shown
        raw.append(sb.RawSample(gt, 1, 0.0, home, away)); gt += 1
    clock = 15 * 60.0
    for _ in range(15):
        raw.append(sb.RawSample(gt, 2, clock, home, away)); gt += 1
    for _ in range(100):
        clock -= 1
        raw.append(sb.RawSample(gt, 2, clock, home, away)); gt += 1
    if misreads:
        raw[60].clock_s = 8 * 60 + 1   # 8 misread as something wild
        raw[61].home = 7               # one-frame score glitch
        raw[200].period = 3            # one-frame period glitch
        raw[250].clock_s = None        # unreadable
        raw[251].conf = 0.05
    return raw


def test_smooth_rejects_glitches_and_finds_events():
    tl = sb.smooth(_game())
    types = [e["type"] for e in tl.events]
    assert types.count("goal") == 2
    assert types.count("period_start") == 2 and types.count("period_end") >= 1
    goals = [e for e in tl.events if e["type"] == "goal"]
    assert goals[0]["detail"]["team"] == "home" and goals[0]["gt"] == pytest.approx(100 + 20 + 120)
    assert goals[1]["detail"]["home"] == 1 and goals[1]["detail"]["away"] == 1
    assert tl.rejected >= 1
    assert tl.samples[60]["clock"] != "8:01"
    assert tl.samples[61]["home"] == 0
    assert tl.samples[200]["period"] == 1
    # P1 face-off: clock starts running right after gt 119
    p1 = next(e for e in tl.events if e["type"] == "period_start" and e["detail"]["period"] == 1)
    assert p1["gt"] == pytest.approx(119.0, abs=1.0)
    # clock monotonic non-increasing within each period
    for p in (1, 2):
        cs = [s["clock_s"] for s in tl.samples if s["period"] == p and s["clock_s"] is not None]
        assert all(b <= a for a, b in zip(cs, cs[1:]))


def test_lookups_round_trip():
    tl = sb.smooth(_game(misreads=False))
    c = sb.clock_from_gt(tl.samples, 100 + 20 + 50.5)
    assert c["period"] == 1 and c["clock_s"] == pytest.approx(899 - 50.5, abs=0.01)
    g = sb.gt_from_clock(tl.samples, 1, "14:10")
    assert g == pytest.approx(100 + 20 + 49, abs=1.0)
    assert sb.clock_from_gt(tl.samples, g)["clock"] == "14:10"
    # during a stoppage the clock holds
    stop_gt = 100 + 20 + 300 + 10
    assert sb.clock_from_gt(tl.samples, stop_gt)["clock"] == "10:00"
    assert sb.gt_from_clock(tl.samples, 2, "14:00") is not None
    assert sb.gt_from_clock(tl.samples, 3, "1:00") is None


def test_calibrate_finds_boxes_and_assign_round_trips(tmp_path):
    from rink.scoreboard import calibrate as cal

    img = render(1, 7 * 60 + 9, 1, 1, noise=8)
    boxes = cal.find_digit_boxes(img)
    # clock 7 0 9 (blank tens-of-minutes), period 1, home 1, away 1  -> 6 visible digits
    assert len(boxes) == 6
    # row 1 = clock digits left->right, row 2 = home, period, away
    fields = cal.parse_assign("clock=_,0,1,2 home=_,3 period=4 away=_,5", boxes)
    assert len(fields["clock"]) == 4
    layout = sb.ScoreboardLayout(roi=(0, 0, 1, 1), fields=fields)
    r = sb.read_frame(img, layout)
    assert (r.period, sb.format_clock(r.clock_s), r.home, r.away) == (1, "7:09", 1, 1)
    r2 = sb.read_frame(render(2, 12 * 60 + 34, 3, 5), layout)
    assert (r2.period, sb.format_clock(r2.clock_s), r2.home, r2.away) == (2, "12:34", 3, 5)
    cal.write_debug(tmp_path, img, boxes)
    assert (tmp_path / "overlay.png").exists()


def test_odd_roi_frames_do_not_drift(tmp_path):
    """An odd-sized ROI on a yuv420p video must come out exactly w x h, every frame (no row drift)."""
    import shutil
    import subprocess

    from rink.scoreboard import calibrate as cal

    if not shutil.which("ffmpeg"):
        pytest.skip("ffmpeg not on PATH")
    vid = tmp_path / "t.mp4"
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "smptehdbars=s=96x64:r=10:d=6",
                    "-pix_fmt", "yuv420p", "-c:v", "libx264", "-qp", "0", str(vid)], check=True)
    roi = (11, 7, 60, 40)  # 49 x 33, odd offsets and sizes
    frames = list(sb.iter_roi_frames(vid, roi, fps=1.0))
    assert len(frames) >= 5
    for t, img in frames:
        assert img.shape == (33, 49, 3)
    # static source: every frame must be identical (a size mismatch shifts a row per frame)
    assert np.abs(frames[0][1].astype(int) - frames[4][1].astype(int)).mean() < 3
    t4, f4 = frames[4]
    g4 = cal.grab_roi(vid, t4, roi)
    assert g4.shape == f4.shape
    assert np.abs(g4.astype(int) - f4.astype(int)).mean() < 3
