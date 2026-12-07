"""Find the digit boxes on a scoreboard ROI (one-time per rink).

``rink scoreboard-calibrate <game> --t 600`` grabs the ROI from the pano at that
time, finds digit-shaped blobs, writes ``derived/scoreboard_calib/`` (crop,
binarized image, numbered overlay, candidates.json) and prints the candidates.
Then ``--assign "clock=2,3,4,5 period=6 home=0,1 away=7"`` stores the chosen
boxes in ``rinks/<rink_id>.json`` and reads the frame back as a check.
Everything stays on this machine.
"""
from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path
from typing import Optional

import numpy as np

from .reader import ScoreboardLayout, binarize, read_frame


def grab_roi(video: str | Path, t: float, roi: tuple[int, int, int, int]) -> np.ndarray:
    import cv2

    ff = shutil.which("ffmpeg")
    x0, y0, x1, y1 = roi
    cmd = [ff, "-v", "error", "-nostdin", "-ss", f"{t:.3f}", "-i", str(video), "-frames:v", "1",
           "-vf", f"format=bgr24,crop={x1 - x0}:{y1 - y0}:{x0}:{y0}",
           "-f", "image2pipe", "-vcodec", "png", "-"]  # bgr24 before crop: exact size (see iter_roi_frames)
    r = subprocess.run(cmd, capture_output=True)
    if r.returncode != 0 or not r.stdout:
        raise RuntimeError(f"could not grab frame at {t}s: {r.stderr.decode(errors='replace')}")
    return cv2.imdecode(np.frombuffer(r.stdout, np.uint8), cv2.IMREAD_COLOR)


def find_digit_boxes(roi_bgr: np.ndarray, min_h_frac: float = 0.08, max_aspect: float = 1.2,
                     digit_aspect: float = 0.45) -> list[list[int]]:
    """Blobs of lit segments merged into digit-sized boxes, sorted top-to-bottom, left-to-right."""
    import cv2

    b = binarize(roi_bgr)
    h = b.shape[0]
    # merge a digit's separate segments: close small gaps, mostly vertically (kept small so the
    # clock colon doesn't bridge two digits)
    k = max(2, h // 60)
    m = cv2.morphologyEx(b, cv2.MORPH_CLOSE, cv2.getStructuringElement(cv2.MORPH_RECT, (k, k * 2)))
    n, _, stats, _ = cv2.connectedComponentsWithStats(m, connectivity=8)
    boxes = []
    for i in range(1, n):
        x, y, w, hh, area = stats[i]
        # w < 3: one-pixel slivers (board edges, glare lines), never a segment
        if hh < h * min_h_frac or w > hh * max_aspect or w < 3 or area < 10:
            continue
        # a lone "1" is narrow: widen it to the typical digit width later
        boxes.append([int(x), int(y), int(w), int(hh)])
    if not boxes:
        return []
    # A glyph's blob only spans its lit segments, so grow every box to its full digit cell.
    # Fields can differ in size (a small period digit), so cells are sized from blobs of
    # similar height, never from the whole board. Widths are right-aligned: the right segments
    # b/c are lit in every digit but 5/6.
    # A lone "1" (narrow blob) only spans b+c, ~78% of the cell height with no a/d: size it
    # from a wider digit up to 1.4x its height, else from that ratio, and center it vertically.
    one_ratio = 0.78
    wide = [bx[:] for bx in boxes if bx[2] >= 0.35 * bx[3]]
    out = []
    for x, y, w, hh in boxes:
        if w >= 0.35 * hh:
            refs = [r for r in wide if 0.85 * hh <= r[3] <= 1.18 * hh]
            H = max(r[3] for r in refs)
            W = max(r[2] for r in refs)
            if hh < H:  # e.g. a "7" or "4" without the bottom segment: align with the nearest full digit's top
                y = min((r for r in refs if r[3] == H), key=lambda r: abs(r[0] - x))[1]
        else:
            refs = [r for r in wide if hh <= r[3] <= 1.4 * hh]
            if refs:
                ref = max(refs, key=lambda r: r[3])
                H, W = ref[3], ref[2]
            else:
                H = int(round(hh / one_ratio))
                W = int(round(digit_aspect * H))
            y = max(0, int(round(y + hh / 2 - H / 2)))
        W = max(W, w)
        out.append([max(0, x + w - W), y, W, H])
    # order: rows top-to-bottom, then left-to-right
    rows: list[list[list[int]]] = []
    for bx in sorted(out, key=lambda b_: b_[1] + b_[3] / 2):
        for row in rows:
            r0 = row[0]
            if abs((r0[1] + r0[3] / 2) - (bx[1] + bx[3] / 2)) < 0.5 * min(r0[3], bx[3]):
                row.append(bx)
                break
        else:
            rows.append([bx])
    return [bx for row in rows for bx in sorted(row, key=lambda b_: b_[0])]


def write_debug(out_dir: Path, roi_bgr: np.ndarray, boxes: list[list[int]]) -> None:
    import cv2

    out_dir.mkdir(parents=True, exist_ok=True)
    cv2.imwrite(str(out_dir / "roi.png"), roi_bgr)
    cv2.imwrite(str(out_dir / "binary.png"), binarize(roi_bgr) * 255)
    ov = roi_bgr.copy()
    for i, (x, y, w, h) in enumerate(boxes):
        cv2.rectangle(ov, (x, y), (x + w, y + h), (0, 255, 0), 1)
        cv2.putText(ov, str(i), (x, max(10, y - 2)), cv2.FONT_HERSHEY_SIMPLEX, 0.4, (0, 255, 255), 1)
    scale = max(1, 600 // max(1, roi_bgr.shape[1]))
    cv2.imwrite(str(out_dir / "overlay.png"), cv2.resize(ov, None, fx=scale, fy=scale, interpolation=cv2.INTER_NEAREST))
    (out_dir / "candidates.json").write_text(json.dumps(boxes))


def parse_assign(text: str, boxes: list[list[int]]) -> dict[str, list[list[int]]]:
    """``"clock=_,2,3,4 period=6 home=0,1 away=7"`` -> fields. ``_`` = a blank leading-digit slot
    (box cloned one digit-width left of the next box)."""
    fields: dict[str, list[list[int]]] = {}
    for part in text.split():
        name, ids = part.split("=", 1)
        seq = ids.split(",")
        out: list[Optional[list[int]]] = [None if s == "_" else list(boxes[int(s)]) for s in seq]
        for i in range(len(out) - 1, -1, -1):
            if out[i] is None:
                nxt = next(b for b in out[i + 1:] if b is not None)
                gap = nxt[2] + max(2, nxt[2] // 5)
                out[i] = [nxt[0] - gap, nxt[1], nxt[2], nxt[3]]
        fields[name] = out  # type: ignore[assignment]
    return fields


def save_fields(rink_path: Path, fields: dict[str, list[list[int]]]) -> dict:
    rink = json.loads(rink_path.read_text(encoding="utf-8"))
    rink["scoreboard"].setdefault("fields", {}).update(fields)
    rink["scoreboard"].pop("_todo", None)
    rink_path.write_text(json.dumps(rink, indent=2) + "\n", encoding="utf-8")
    return rink


def check(roi_bgr: np.ndarray, rink: dict):
    return read_frame(roi_bgr, ScoreboardLayout.from_rink(rink))
