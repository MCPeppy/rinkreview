"""Remux and proxy building (SPEC §7.1 steps 3-4). Source files are only ever read."""
from __future__ import annotations

import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

NVENC = "h264_nvenc"


class FFmpegError(RuntimeError):
    pass


def ffmpeg_bin() -> str:
    b = shutil.which("ffmpeg")
    if not b:
        raise FFmpegError("ffmpeg not found on PATH (run scripts/setup.ps1)")
    return b


def has_encoder(name: str) -> bool:
    r = subprocess.run([ffmpeg_bin(), "-hide_banner", "-encoders"], capture_output=True, text=True)
    return any(line.split()[1:2] == [name] for line in r.stdout.splitlines() if line.strip())


def nvenc_works() -> bool:
    """Listing isn't enough (driver/GPU may be missing): encode one tiny frame."""
    if not has_encoder(NVENC):
        return False
    r = subprocess.run([ffmpeg_bin(), "-v", "error", "-f", "lavfi", "-i", "color=size=256x256:rate=30:d=0.1",
                        "-c:v", NVENC, "-f", "null", "-"], capture_output=True)
    return r.returncode == 0


def run(cmd: list[str]) -> None:
    r = subprocess.run(cmd, capture_output=True, text=True)
    if r.returncode != 0:
        raise FFmpegError(f"ffmpeg failed ({r.returncode}): {' '.join(cmd)}\n{r.stderr[-2000:]}")


def _same_file(a: Path, b: Path) -> bool:
    try:
        return a.resolve() == b.resolve()
    except OSError:
        return False


def remux_cmd(src: Path, dst: Path) -> list[str]:
    """Copy video+audio with regenerated timestamps; drop the amf0 data track (mp4 can't carry it)."""
    if _same_file(src, dst):
        raise FFmpegError("refusing to overwrite a source video")
    return [ffmpeg_bin(), "-y", "-v", "error", "-nostdin", "-fflags", "+genpts+igndts", "-i", str(src),
            "-map", "0:v:0", "-map", "0:a:0?", "-c", "copy", "-avoid_negative_ts", "make_zero",
            "-movflags", "+faststart", str(dst)]


@dataclass
class ProxyInput:
    path: Path
    source_id: str
    source_in: float = 0.0           # seconds trimmed from the chunk start (overlap with the previous chunk)
    duration: Optional[float] = None  # seconds used from source_in
    media_v0: float = 0.0             # first video pts in the file; source_t = media_t - media_v0


def encoder_args(encoder: str, cq: int, gop: int) -> list[str]:
    if encoder == NVENC:
        return ["-c:v", NVENC, "-preset", "p5", "-rc", "vbr", "-cq", str(cq), "-b:v", "0",
                "-g", str(gop), "-keyint_min", str(gop), "-forced-idr", "1", "-no-scenecut", "1",
                "-bf", "0", "-pix_fmt", "yuv420p"]
    if encoder == "libx264":
        return ["-c:v", "libx264", "-preset", "veryfast", "-crf", str(cq), "-g", str(gop), "-keyint_min", str(gop),
                "-sc_threshold", "0", "-bf", "0", "-pix_fmt", "yuv420p"]
    raise ValueError(f"unsupported encoder {encoder}")


def proxy_cmd(inputs: list[ProxyInput], dst: Path, *, fps: int = 30, gop: int = 30, cq: int = 21,
              encoder: str = NVENC, size: Optional[tuple[int, int]] = None, with_audio: bool = True,
              hwaccel: bool = False) -> list[str]:
    """Concatenate chunks into one constant-fps, 1 s GOP, faststart proxy."""
    cmd = [ffmpeg_bin(), "-y", "-v", "error", "-nostdin"]
    for p in inputs:
        if hwaccel:
            cmd += ["-hwaccel", "cuda"]
        # Trim on absolute stream timestamps so audio and video are cut at the same source instant
        # (the remux has audio starting before the first video frame).
        cmd += ["-copyts", "-i", str(p.path)]
    parts, labels = [], []
    scale = f",scale={size[0]}:{size[1]}" if size else ""
    for i, p in enumerate(inputs):
        t0 = p.media_v0 + p.source_in
        end = f":end={t0 + p.duration:.4f}" if p.duration is not None else ""
        parts.append(f"[{i}:v:0]trim=start={t0:.4f}{end},setpts=PTS-STARTPTS,fps={fps}{scale}[v{i}]")
        labels.append(f"[v{i}]")
        if with_audio:
            parts.append(f"[{i}:a:0]atrim=start={t0:.4f}{end},asetpts=PTS-STARTPTS,aresample=async=1[a{i}]")
            labels.append(f"[a{i}]")
    n = len(inputs)
    # concat starts each segment where the previous one's longest stream ended, so a video
    # segment a frame shorter than its audio leaves a one-frame hole at the seam. A second fps
    # pass after concat fills it (duplicates the last frame) and keeps the proxy truly constant-fps.
    parts.append("".join(labels) + f"concat=n={n}:v=1:a={1 if with_audio else 0}" + ("[vc][a]" if with_audio else "[vc]"))
    parts.append(f"[vc]fps={fps}[v]")
    cmd += ["-filter_complex", ";".join(parts), "-map", "[v]"]
    if with_audio:
        cmd += ["-map", "[a]", "-c:a", "aac", "-b:a", "128k"]
    cmd += encoder_args(encoder, cq, gop)
    cmd += ["-movflags", "+faststart", str(dst)]
    return cmd


def plan_segments(chunks: list[tuple[str, Path, float]], seams: list[dict]) -> tuple[list[ProxyInput], list[dict]]:
    """Turn chunks ``(source_id, path, duration)`` and measured seams into proxy inputs and segments.

    ``seams[i]`` describes chunk i+1 relative to chunk i (``start_in_prev``). An
    overlap is trimmed from the start of the later chunk. A gap is left as is:
    the proxy timeline then skips it, and ``segments`` keep the exact mapping.
    """
    inputs, segs = [], []
    proxy_t = 0.0
    for i, (sid, path, dur) in enumerate(chunks):
        trim = 0.0
        if i > 0:
            prev_dur = chunks[i - 1][2]
            overlap = prev_dur - float(seams[i - 1]["start_in_prev"])
            trim = max(0.0, overlap)
        use = max(0.0, dur - trim)
        inputs.append(ProxyInput(path=path, source_id=sid, source_in=trim, duration=use))
        segs.append({"source": sid, "source_in": round(trim, 4), "proxy_start": round(proxy_t, 4),
                     "duration": round(use, 4)})
        proxy_t += use
    return inputs, segs


def proxy_t_to_source(segments: list[dict], proxy_t: float) -> tuple[str, float]:
    for s in segments:
        if s["proxy_start"] <= proxy_t < s["proxy_start"] + s["duration"] + 1e-9:
            return s["source"], s["source_in"] + (proxy_t - s["proxy_start"])
    last = segments[-1]
    return last["source"], last["source_in"] + (proxy_t - last["proxy_start"])


def source_to_proxy_t(segments: list[dict], source_id: str, source_t: float) -> Optional[float]:
    for s in segments:
        if s["source"] == source_id and s["source_in"] - 1e-9 <= source_t <= s["source_in"] + s["duration"] + 1e-9:
            return s["proxy_start"] + (source_t - s["source_in"])
    return None
