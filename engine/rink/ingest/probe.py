"""ffprobe wrappers: feed classification, chunk grouping, amf0 timestamp parsing.

Feed type comes from resolution, never from the filename (SPEC §2).
"""
from __future__ import annotations

import hashlib
import json
import re
import shutil
import struct
import subprocess
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

PANO_SIZE = (3840, 1536)
TRACKED_SIZE = (1920, 1080)

_FILENAME_TS = re.compile(r"(\d{4}-\d{2}-\d{2}T\d{6})")


class ProbeError(RuntimeError):
    pass


def ffprobe_bin() -> str:
    b = shutil.which("ffprobe")
    if not b:
        raise ProbeError("ffprobe not found on PATH (run scripts/setup.ps1)")
    return b


def classify(width: int, height: int, sizes: Optional[dict[str, tuple[int, int]]] = None) -> Optional[str]:
    sizes = sizes or {"pano": PANO_SIZE, "tracked": TRACKED_SIZE}
    for feed, (w, h) in sizes.items():
        if (width, height) == (w, h):
            return feed
    return None


@dataclass
class ProbeResult:
    path: Path
    width: int
    height: int
    fps: float
    duration: float
    has_audio: bool
    audio_rate: Optional[int]
    data_streams: list[int] = field(default_factory=list)
    data_handlers: list[str] = field(default_factory=list)
    creation_time: Optional[str] = None
    feed: Optional[str] = None
    video_start: float = 0.0   # pts of the first video frame; source_t = media_t - video_start

    @property
    def order_key(self) -> str:
        """Sort key for chunk order. Filename timestamps are wrong for *sync* but fine for *ordering*."""
        m = _FILENAME_TS.search(self.path.name)
        return m.group(1) if m else (self.creation_time or self.path.name)


def _rate(s: str) -> float:
    if not s or s == "0/0":
        return 0.0
    if "/" in s:
        n, d = s.split("/")
        return float(n) / float(d) if float(d) else 0.0
    return float(s)


def probe(path: str | Path) -> ProbeResult:
    path = Path(path)
    cmd = [ffprobe_bin(), "-v", "error", "-print_format", "json", "-show_format", "-show_streams", str(path)]
    r = subprocess.run(cmd, capture_output=True, text=True)
    if r.returncode != 0:
        raise ProbeError(f"ffprobe failed on {path}: {r.stderr.strip()}")
    info = json.loads(r.stdout)
    v = next((s for s in info["streams"] if s.get("codec_type") == "video"), None)
    if v is None:
        raise ProbeError(f"no video stream in {path}")
    a = next((s for s in info["streams"] if s.get("codec_type") == "audio"), None)
    data = [s for s in info["streams"] if s.get("codec_type") == "data"]
    fmt = info.get("format", {})
    # Media duration = longest audio/video stream. The container duration also covers the amf0
    # data track, which on LiveBarn tracked files runs ~0.7 s past the last frame and would make
    # chunk seams look like overlaps.
    av = [float(s["duration"]) for s in (v, a) if s is not None and s.get("duration") not in (None, "N/A")]
    dur = max(av) if av else float(fmt.get("duration") or 0.0)
    res = ProbeResult(
        path=path,
        width=int(v["width"]),
        height=int(v["height"]),
        fps=_rate(v.get("avg_frame_rate") or v.get("r_frame_rate") or "0"),
        duration=dur,
        has_audio=a is not None,
        audio_rate=int(a["sample_rate"]) if a and a.get("sample_rate") else None,
        data_streams=[int(s["index"]) for s in data],
        data_handlers=[(s.get("tags") or {}).get("handler_name", "") for s in data],
        creation_time=(fmt.get("tags") or {}).get("creation_time"),
        video_start=float(v.get("start_time") or 0.0),
    )
    res.feed = classify(res.width, res.height)
    return res


def sha1_head(path: str | Path, nbytes: int = 1 << 20) -> str:
    h = hashlib.sha1()
    with open(path, "rb") as f:
        h.update(f.read(nbytes))
    return h.hexdigest()


def group_chunks(results: list[ProbeResult]) -> dict[str, list[ProbeResult]]:
    """Group by feed and sort each feed's chunks into recording order."""
    out: dict[str, list[ProbeResult]] = {}
    for r in results:
        if r.feed is None:
            continue
        out.setdefault(r.feed, []).append(r)
    for feed in out:
        out[feed].sort(key=lambda r: r.order_key)
    return out


# ---- amf0 data track (diagnostics only; never used for sync) ------------

_JSON_TS = re.compile(rb'"timestamp"\s*:\s*"?(\d{10,16})')
_AMF_KEY = b"\x00\x09timestamp"  # AMF0 object key: u16 length 9 + "timestamp"


def parse_amf0_timestamps(payload: bytes) -> list[float]:
    """Extract ``timestamp`` values (epoch ms) from one amf0 packet payload.

    Handles both a JSON string payload and a native AMF0 object/ECMA array
    where ``timestamp`` is a number (0x00 + f64 BE) or string (0x02 + u16 len).
    """
    vals: list[float] = [float(m.group(1)) for m in _JSON_TS.finditer(payload)]
    i = payload.find(_AMF_KEY)
    while i != -1:
        j = i + len(_AMF_KEY)
        if j < len(payload):
            t = payload[j]
            if t == 0x00 and j + 9 <= len(payload):
                vals.append(struct.unpack(">d", payload[j + 1:j + 9])[0])
            elif t == 0x02 and j + 3 <= len(payload):
                n = struct.unpack(">H", payload[j + 1:j + 3])[0]
                s = payload[j + 3:j + 3 + n]
                if s.strip().isdigit():
                    vals.append(float(s))
        i = payload.find(_AMF_KEY, j)
    # de-dup while keeping order
    seen, out = set(), []
    for v in vals:
        if v not in seen:
            seen.add(v)
            out.append(v)
    return out


def _parse_hexdump(text: str) -> bytes:
    """Parse ffprobe -show_data hexdump lines like '00000000: 0200 0a6f ...  ..text..'."""
    out = bytearray()
    for line in text.splitlines():
        line = line.strip()
        if ":" not in line:
            continue
        head, rest = line.split(":", 1)
        if not re.fullmatch(r"[0-9a-fA-F]{8}", head.strip()):
            continue
        hexpart = rest.lstrip(" ").split("  ")[0]  # hex groups end at the double space before ASCII
        out += bytes.fromhex("".join(hexpart.split()))
    return bytes(out)


def amf0_timeline(path: str | Path, max_packets: Optional[int] = None) -> list[dict]:
    """Return ``[{pts_time, timestamp_ms}]`` from the file's data stream(s)."""
    cmd = [ffprobe_bin(), "-v", "error", "-select_streams", "d", "-show_packets", "-show_data",
           "-print_format", "json", str(path)]
    r = subprocess.run(cmd, capture_output=True, text=True)
    if r.returncode != 0:
        raise ProbeError(r.stderr.strip())
    pkts = json.loads(r.stdout or "{}").get("packets", [])
    out = []
    for p in pkts[: max_packets or None]:
        payload = _parse_hexdump(p.get("data", ""))
        for ts in parse_amf0_timestamps(payload):
            out.append({"pts_time": float(p.get("pts_time") or p.get("dts_time") or 0.0), "timestamp_ms": ts})
    return out
