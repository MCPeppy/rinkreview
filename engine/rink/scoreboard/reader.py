"""Scoreboard reading (SPEC §7.3).

Pipeline: crop the per-rink ROI -> binarize -> classify each digit box as a
seven-segment glyph -> raw reading per frame -> smooth the 1 Hz series
(monotonic clock within a period, persistent score/period changes) -> ``clock[]``
and ``events[]``.

Digit classification is template matching in segment space: each digit box is
reduced to the fill ratio of its 7 segments and matched to the 10 ideal
patterns. If a rink has learned pixel templates (``templates_path``: npz with
arrays ``d0..d9``), those are used by normalized cross-correlation instead.
An OCR fallback (PARSeq/Tesseract) is not wired in yet; see docs/CHANGELOG.md.

Digit boxes live in ``rinks/<rink_id>.json`` under ``scoreboard.fields`` as
``[x, y, w, h]`` in pixels relative to the ROI. Clock boxes are
``[M10, M1, S10, S1]``; a blank leading digit reads as 0.
"""
from __future__ import annotations

import re
import shutil
import subprocess
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterable, Iterator, Optional

import numpy as np

# Segment order: a b c d e f g
#   aaa
#  f   b
#   ggg
#  e   c
#   ddd
SEGMENTS: dict[int, tuple[int, ...]] = {
    0: (1, 1, 1, 1, 1, 1, 0),
    1: (0, 1, 1, 0, 0, 0, 0),
    2: (1, 1, 0, 1, 1, 0, 1),
    3: (1, 1, 1, 1, 0, 0, 1),
    4: (0, 1, 1, 0, 0, 1, 1),
    5: (1, 0, 1, 1, 0, 1, 1),
    6: (1, 0, 1, 1, 1, 1, 1),
    7: (1, 1, 1, 0, 0, 0, 0),
    8: (1, 1, 1, 1, 1, 1, 1),
    9: (1, 1, 1, 1, 0, 1, 1),
}
# Common alternate glyphs: 9 without the bottom bar (Chisago Lakes Main draws it this way),
# 6 without the top bar, 7 with the upper-left bar.
VARIANTS: tuple[tuple[int, tuple[int, ...]], ...] = (
    (9, (1, 1, 1, 0, 0, 1, 1)),
    (6, (0, 0, 1, 1, 1, 1, 1)),
    (7, (1, 1, 1, 0, 0, 1, 0)),
)
_DIGITS = [d for d in range(10)] + [d for d, _ in VARIANTS]
_PATTERNS = np.array([SEGMENTS[d] for d in range(10)] + [p for _, p in VARIANTS], dtype=np.float32)

# Sample regions per segment, as (x0, y0, x1, y1) fractions of the digit box. The side strips
# are ~28% wide so a thin stroke on a small digit (a 4 px "1" in a 9 px cell) still lands inside.
_REGIONS = {
    "a": (0.25, 0.00, 0.75, 0.12),
    "b": (0.72, 0.12, 1.00, 0.42),
    "c": (0.72, 0.58, 1.00, 0.88),
    "d": (0.25, 0.88, 0.75, 1.00),
    "e": (0.00, 0.58, 0.28, 0.88),
    "f": (0.00, 0.12, 0.28, 0.42),
    "g": (0.25, 0.44, 0.75, 0.56),
}


# ---- binarization ---------------------------------------------------------

def binarize(roi_bgr: np.ndarray) -> np.ndarray:
    """Lit LED pixels -> 1. Uses the max channel (LEDs are red/amber/white) and Otsu."""
    import cv2

    v = roi_bgr.max(axis=2) if roi_bgr.ndim == 3 else roi_bgr
    v = cv2.GaussianBlur(v.astype(np.uint8), (3, 3), 0)
    otsu, _ = cv2.threshold(v, 0, 1, cv2.THRESH_BINARY + cv2.THRESH_OTSU)
    # Lit LEDs are the brightest thing on the board. On a real board Otsu alone also lights the
    # painted lettering ("HOME", "PERIOD") and the frame around the clock, which merge into digits.
    thr = max(float(otsu), 0.75 * float(np.percentile(v, 99.5)))
    return (v > thr).astype(np.uint8)


def _shear(img: np.ndarray, skew: float) -> np.ndarray:
    """Undo italic digits: shift row y by skew * (h - y)."""
    if not skew:
        return img
    import cv2

    h, w = img.shape[:2]
    m = np.float32([[1, skew, -skew * h], [0, 1, 0]])
    return cv2.warpAffine(img, m, (w, h), flags=cv2.INTER_NEAREST)


# ---- digit classification -------------------------------------------------

@dataclass
class DigitRead:
    digit: Optional[int]  # None = blank
    conf: float


def segment_fill(box: np.ndarray) -> np.ndarray:
    h, w = box.shape[:2]
    out = np.zeros(7, dtype=np.float32)
    for i, (x0, y0, x1, y1) in enumerate(_REGIONS.values()):
        r = box[int(y0 * h): max(int(y1 * h), int(y0 * h) + 1), int(x0 * w): max(int(x1 * w), int(x0 * w) + 1)]
        out[i] = float(r.mean()) if r.size else 0.0
    return out


def classify_segments(fill: np.ndarray, blank_max: float = 0.12) -> DigitRead:
    if fill.max() < blank_max:
        return DigitRead(None, float(1.0 - fill.max() / blank_max * 0.5))
    soft = np.clip((fill - 0.15) / 0.5, 0.0, 1.0)  # a segment 65%+ lit counts as fully on
    d = np.abs(_PATTERNS - soft[None, :]).sum(axis=1)  # L1 distance to each ideal pattern
    order = np.argsort(d, kind="stable")
    best_digit = _DIGITS[order[0]]
    best = d[order[0]]
    # runner-up = the closest pattern of a *different* digit (variants of the same digit don't compete)
    second = next(d[i] for i in order[1:] if _DIGITS[i] != best_digit)
    # margin-based confidence: 1 when the runner-up is far, 0 when tied
    conf = float(np.clip(second - best, 0.0, 1.0)) * float(np.clip(1.0 - best / 2.0, 0.0, 1.0))
    return DigitRead(int(best_digit), conf)


class PixelTemplates:
    """Optional learned templates (mean binarized crop per digit)."""

    def __init__(self, templates: dict[int, np.ndarray]):
        self.t = {d: self._norm(t.astype(np.float32)) for d, t in templates.items()}
        self.shape = next(iter(templates.values())).shape

    @staticmethod
    def _norm(x: np.ndarray) -> np.ndarray:
        x = x - x.mean()
        n = np.linalg.norm(x)
        return x / n if n else x

    @classmethod
    def load(cls, path: str | Path) -> "PixelTemplates":
        z = np.load(path)
        return cls({int(k[1:]): z[k] for k in z.files if re.fullmatch(r"d\d", k)})

    def classify(self, box: np.ndarray, blank_max: float = 0.05) -> DigitRead:
        import cv2

        if box.mean() < blank_max:
            return DigitRead(None, 0.9)
        b = self._norm(cv2.resize(box.astype(np.float32), self.shape[::-1], interpolation=cv2.INTER_AREA))
        scores = sorted(((float((b * t).sum()), d) for d, t in self.t.items()), reverse=True)
        (s1, d1), (s2, _) = scores[0], scores[1]
        return DigitRead(d1, float(np.clip((s1 - s2) * 4, 0, 1) * np.clip(s1, 0, 1)))


# ---- one frame --------------------------------------------------------------

@dataclass
class Reading:
    period: Optional[int]
    clock_s: Optional[float]
    home: Optional[int]
    away: Optional[int]
    conf: float


@dataclass
class ScoreboardLayout:
    roi: tuple[int, int, int, int]                # x0, y0, x1, y1 in frame px
    fields: dict[str, list[list[int]]]            # name -> [[x, y, w, h], ...] relative to ROI
    skew: float = 0.0
    templates: Optional[PixelTemplates] = None

    @classmethod
    def from_rink(cls, rink: dict, base_dir: Optional[Path] = None) -> "ScoreboardLayout":
        sb = rink["scoreboard"]
        tp = sb.get("templates_path")
        templates = None
        if tp:
            p = Path(tp) if base_dir is None else Path(base_dir) / tp
            if p.exists():
                templates = PixelTemplates.load(p)
        return cls(roi=tuple(sb["roi"]), fields=sb.get("fields", {}), skew=float(sb.get("skew", 0.0)),
                   templates=templates)

    @property
    def ready(self) -> bool:
        return all(self.fields.get(k) for k in ("clock",))


def _read_number(bin_roi: np.ndarray, boxes: list[list[int]], layout: ScoreboardLayout) -> tuple[Optional[int], float, list[Optional[int]]]:
    digits: list[Optional[int]] = []
    confs: list[float] = []
    for x, y, w, h in boxes:
        box = _shear(bin_roi[y:y + h, x:x + w], layout.skew)
        r = layout.templates.classify(box) if layout.templates else classify_segments(segment_fill(box))
        digits.append(r.digit)
        confs.append(r.conf)
    if not digits or all(d is None for d in digits):
        return None, min(confs) if confs else 0.0, digits
    val = 0
    for d in digits:
        val = val * 10 + (d or 0)
    return val, min(confs), digits


def read_frame(roi_bgr: np.ndarray, layout: ScoreboardLayout) -> Reading:
    """Read one already-cropped ROI image."""
    b = binarize(roi_bgr)
    confs = []
    clock_s = None
    if layout.fields.get("clock"):
        cb = layout.fields["clock"]
        if len(cb) != 4:
            raise ValueError("clock field needs 4 digit boxes [M10, M1, S10, S1]")
        _, c, digits = _read_number(b, cb, layout)
        confs.append(c)
        if all(d is not None for d in digits[1:]):
            m = (digits[0] or 0) * 10 + digits[1]
            s = digits[2] * 10 + digits[3]
            clock_s = float(m * 60 + s) if s < 60 else None
    vals = {}
    for name in ("period", "home", "away"):
        if layout.fields.get(name):
            v, c, _ = _read_number(b, layout.fields[name], layout)
            vals[name] = v
            confs.append(c)
    return Reading(period=vals.get("period"), clock_s=clock_s, home=vals.get("home"), away=vals.get("away"),
                   conf=float(min(confs)) if confs else 0.0)


def iter_roi_frames(video: str | Path, roi: tuple[int, int, int, int], fps: float = 1.0,
                    hwaccel: bool = False) -> Iterator[tuple[float, np.ndarray]]:
    """Yield ``(video_t, roi_bgr)`` at ``fps`` using ffmpeg's crop+fps filters."""
    ff = shutil.which("ffmpeg")
    if not ff:
        raise RuntimeError("ffmpeg not found on PATH")
    x0, y0, x1, y1 = roi
    w, h = x1 - x0, y1 - y0
    cmd = [ff, "-v", "error", "-nostdin"]
    if hwaccel:
        cmd += ["-hwaccel", "cuda"]
    # Convert to bgr24 *before* cropping: cropping yuv420p rounds odd sizes/offsets down to even
    # (a 173 px ROI comes out 172 px), and the fixed-size reads below would then drift a row per frame.
    # fps=N fills output slot i with the *last* input frame in [i-0.5, i+0.5)/N, i.e. ~0.45 s late at
    # 1 Hz. Shifting pts by just under half a slot makes slot i the last frame at or before i/N, so
    # the yielded time matches the frame shown (within one source frame).
    shift = 0.49 / fps
    cmd += ["-i", str(video), "-vf", f"setpts=PTS+{shift:.4f}/TB,fps={fps},format=bgr24,crop={w}:{h}:{x0}:{y0}",
            "-f", "rawvideo", "-pix_fmt", "bgr24", "-"]
    p = subprocess.Popen(cmd, stdout=subprocess.PIPE)
    n = w * h * 3
    i = 0
    try:
        while True:
            buf = p.stdout.read(n)
            if len(buf) < n:
                break
            yield i / fps, np.frombuffer(buf, np.uint8).reshape(h, w, 3)
            i += 1
    finally:
        p.stdout.close()
        p.wait()


# ---- clock strings ------------------------------------------------------------

def parse_clock(s: str) -> float:
    s = s.strip()
    m = re.fullmatch(r"(\d{1,2}):(\d{2})(?:\.(\d))?", s)
    if m:
        return int(m.group(1)) * 60 + int(m.group(2)) + (int(m.group(3)) / 10 if m.group(3) else 0.0)
    m = re.fullmatch(r"(\d{1,2})\.(\d)", s)  # last-minute tenths display "45.3"
    if m:
        return int(m.group(1)) + int(m.group(2)) / 10
    raise ValueError(f"bad clock string {s!r}")


def format_clock(sec: float) -> str:
    sec = max(0.0, sec)
    whole = int(round(sec)) if abs(sec - round(sec)) < 1e-6 else int(np.ceil(sec - 1e-6))
    return f"{whole // 60}:{whole % 60:02d}"


# ---- smoothing ----------------------------------------------------------------

@dataclass
class RawSample:
    gt: float
    period: Optional[int]
    clock_s: Optional[float]
    home: Optional[int]
    away: Optional[int]
    conf: float = 1.0


@dataclass
class Timeline:
    samples: list[dict] = field(default_factory=list)   # game.json clock[] entries
    events: list[dict] = field(default_factory=list)    # game.json events[] entries
    rejected: int = 0


def _persistent_value(values: list[Optional[int]], i: int, n: int) -> bool:
    """True if values[i..i+n) are all equal (and not None)."""
    v = values[i]
    if v is None or i + n > len(values):
        return False
    return all(values[j] == v for j in range(i, i + n))


def smooth(raw: list[RawSample], *, min_conf: float = 0.2, period_persist: int = 5, score_persist: int = 3,
           clock_tol: float = 1.0, clock_confirm: int = 2) -> Timeline:
    raw = sorted(raw, key=lambda r: r.gt)
    for r in raw:
        if r.conf < min_conf:
            r.period = r.clock_s = r.home = r.away = None
    tl = Timeline()
    ev_n = 0

    def event(kind: str, gt: float, **detail) -> None:
        nonlocal ev_n
        ev_n += 1
        tl.events.append({"id": f"ev_{ev_n:02d}", "type": kind, "gt": round(gt, 2), "source": "scoreboard",
                          "by": "engine", "detail": detail})

    # 1. period: accept a change only when it persists, and never go backwards.
    periods = [r.period for r in raw]
    cur_p: Optional[int] = None
    per: list[Optional[int]] = []
    for i, p in enumerate(periods):
        if p is not None and p != cur_p and (cur_p is None or p > cur_p) and _persistent_value(periods, i, period_persist):
            cur_p = p
        per.append(cur_p)

    # 2. clock: sequential filter, monotonic non-increasing within a period.
    clock: list[Optional[float]] = [None] * len(raw)
    last: Optional[tuple[float, float]] = None  # (gt, clock_s)
    last_p: Optional[int] = None

    def consistent(prev: tuple[float, float], gt: float, c: float) -> bool:
        dt = gt - prev[0]
        return c <= prev[1] + clock_tol and c >= prev[1] - dt - clock_tol

    for i, r in enumerate(raw):
        if per[i] != last_p:
            last, last_p = None, per[i]
        c = r.clock_s
        if c is None:
            continue
        if last is not None and consistent(last, r.gt, c):
            clock[i] = c
            last = (r.gt, c)
            continue
        # jump (or first reading of the period): needs the next readings to agree with it
        ahead = [(raw[j].gt, raw[j].clock_s) for j in range(i + 1, len(raw))
                 if raw[j].clock_s is not None and per[j] == per[i]][:clock_confirm]
        ok = len(ahead) == clock_confirm
        prev = (r.gt, c)
        for g2, c2 in ahead:
            if not consistent(prev, g2, c2):
                ok = False
                break
            prev = (g2, c2)
        if ok:
            clock[i] = c
            last = (r.gt, c)
        else:
            tl.rejected += 1

    # 3. scores: persistent, non-decreasing (a persistent decrease is a scorekeeper correction).
    score = {"home": None, "away": None}
    for team in ("home", "away"):
        vals = [getattr(r, team) for r in raw]
        cur = None
        out = []
        for i, v in enumerate(vals):
            if v is not None and v != cur:
                need = score_persist if (cur is None or v > cur) else score_persist * 3
                if _persistent_value(vals, i, need):
                    if cur is not None and v > cur:
                        event("goal", raw[i].gt, team=team, period=per[i])
                    elif cur is not None and v < cur:
                        event("score_correction", raw[i].gt, team=team, period=per[i])
                    cur = v
            out.append(cur)
        score[team] = out

    # Fill in score totals on goal events, and the clock at the event.
    for e in tl.events:
        i = next(k for k, r in enumerate(raw) if round(r.gt, 2) == e["gt"])
        e["detail"].update(home=score["home"][i], away=score["away"][i],
                           clock=format_clock(clock[i]) if clock[i] is not None else None)

    # 4. period boundaries from the smoothed clock.
    for p in sorted({p for p in per if p is not None}):
        idx = [i for i in range(len(raw)) if per[i] == p and clock[i] is not None]
        if not idx:
            continue
        start = next((a for a, b in zip(idx, idx[1:]) if clock[b] < clock[a]), None)
        if start is not None:
            # interpolate where the clock started running between start and the next accepted read
            nxt = idx[idx.index(start) + 1]
            drop = clock[start] - clock[nxt]
            span = raw[nxt].gt - raw[start].gt
            gt0 = raw[nxt].gt - min(span, drop) if drop > 0 else raw[start].gt
            event("period_start", gt0, period=p, clock=format_clock(clock[start]))
        end = next((i for i in idx if clock[i] == 0), idx[-1])
        event("period_end", raw[end].gt, period=p, clock=format_clock(clock[end]))

    tl.events.sort(key=lambda e: e["gt"])
    for k, e in enumerate(tl.events, 1):
        e["id"] = f"ev_{k:02d}"

    for i, r in enumerate(raw):
        tl.samples.append({"gt": round(r.gt, 3), "period": per[i],
                           "clock": format_clock(clock[i]) if clock[i] is not None else None,
                           "clock_s": clock[i], "home": score["home"][i], "away": score["away"][i],
                           "conf": round(float(r.conf), 3)})
    return tl


# ---- lookups --------------------------------------------------------------------

def _valid(samples: Iterable[dict]) -> list[dict]:
    out = []
    for s in samples:
        cs = s.get("clock_s")
        if cs is None and s.get("clock"):
            cs = parse_clock(s["clock"])
        if cs is not None and s.get("period") is not None:
            out.append({**s, "clock_s": float(cs)})
    return sorted(out, key=lambda s: s["gt"])


def clock_from_gt(samples: list[dict], gt: float) -> Optional[dict]:
    """Return ``{period, clock, clock_s}`` at ``gt``, interpolating while the clock runs."""
    v = _valid(samples)
    prev = [s for s in v if s["gt"] <= gt]
    if not prev:
        return None
    a = prev[-1]
    after = [s for s in v if s["gt"] > gt]
    cs = a["clock_s"]
    if after and after[0]["period"] == a["period"]:
        b = after[0]
        if b["clock_s"] < a["clock_s"]:
            rate = min(1.0, (a["clock_s"] - b["clock_s"]) / (b["gt"] - a["gt"]))
            cs = a["clock_s"] - rate * (gt - a["gt"])
    return {"period": a["period"], "clock_s": round(cs, 2), "clock": format_clock(cs)}


def gt_from_clock(samples: list[dict], period: int, clock: str | float) -> Optional[float]:
    """First ``gt`` at which period ``period`` shows ``clock`` (e.g. ``"4:31"``)."""
    target = parse_clock(clock) if isinstance(clock, str) else float(clock)
    v = [s for s in _valid(samples) if s["period"] == period]
    for a, b in zip(v, v[1:]):
        if a["clock_s"] == target:
            return a["gt"]
        if a["clock_s"] > target >= b["clock_s"]:
            frac = (a["clock_s"] - target) / (a["clock_s"] - b["clock_s"])
            return round(a["gt"] + frac * (b["gt"] - a["gt"]), 3)
    if v and v[-1]["clock_s"] == target:
        return v[-1]["gt"]
    return None


def parse_period_clock(text: str) -> tuple[int, str]:
    """``"P2 4:31"`` -> ``(2, "4:31")`` (game-clock jump syntax from §7.10)."""
    m = re.fullmatch(r"\s*[Pp]?(\d)\s+(\d{1,2}:\d{2}(?:\.\d)?)\s*", text)
    if not m:
        raise ValueError(f"expected e.g. 'P2 4:31', got {text!r}")
    return int(m.group(1)), m.group(2)
