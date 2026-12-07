"""``rink doctor``: check the environment and report measured timings."""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

from . import paths


@dataclass
class Check:
    name: str
    ok: bool
    detail: str
    required: bool = True


def _version(cmd: list[str]) -> str:
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=20)
        return (r.stdout or r.stderr).splitlines()[0] if (r.stdout or r.stderr) else ""
    except Exception as e:  # noqa: BLE001
        return f"error: {e}"


def kinovea_exe() -> Path | None:
    env = os.environ.get("KINOVEA_EXE")
    if env:
        return Path(env)
    root = paths.repo_root() / "kinovea-rink"
    for cand in root.glob("Kinovea/bin/*/Kinovea.exe"):
        return cand
    for cand in root.glob("**/bin/x64/Release/Kinovea.exe"):
        return cand
    return None


def run_checks() -> list[Check]:
    from .ingest.proxy import nvenc_works

    out: list[Check] = []
    v = sys.version_info
    out.append(Check("python 3.11", (v.major, v.minor) == (3, 11), sys.version.split()[0]))
    for b in ("ffmpeg", "ffprobe"):
        p = shutil.which(b)
        out.append(Check(b, p is not None, _version([p, "-version"]) if p else "not on PATH"))
    if shutil.which("ffmpeg"):
        ok = nvenc_works()
        out.append(Check("h264_nvenc", ok, "encodes" if ok else "missing or failing; proxies fall back to libx264 (slow)"))
    try:
        import torch  # type: ignore

        cuda = torch.cuda.is_available()
        out.append(Check("torch cuda", cuda, f"torch {torch.__version__}, "
                         + (torch.cuda.get_device_name(0) if cuda else "no CUDA device"), required=False))
    except ImportError:
        out.append(Check("torch cuda", False, "torch not installed (needed from M3; scripts\\setup.ps1 -Gpu)", required=False))
    k = kinovea_exe()
    out.append(Check("kinovea", bool(k and k.exists()), str(k) if k else "not built yet (M0)", required=False))
    root = paths.repo_root()
    out.append(Check("repo layout", (root / "rinks").is_dir() and (root / "config").is_dir(), str(root)))
    g = paths.games_dir()
    g.mkdir(parents=True, exist_ok=True)
    free = shutil.disk_usage(g).free / 1e9
    out.append(Check("disk free", free > 20, f"{free:.0f} GB free at {g}"))
    return out


BUDGET_S = {"ingest": 15 * 60, "scoreboard": 5 * 60, "track": 45 * 60, "followcam": 10 * 60}


def bench_report() -> list[dict]:
    rows = []
    for gdir in sorted(paths.games_dir().glob("*")):
        d = gdir / "derived"
        for stage, fname, key in (("ingest", "timings_ingest.json", "total"),
                                  ("scoreboard", "timings_scoreboard.json", "seconds")):
            f = d / fname
            if f.exists():
                s = json.loads(f.read_text()).get(key)
                rows.append({"game": gdir.name, "stage": stage, "seconds": s, "budget": BUDGET_S[stage],
                             "within": s is not None and s <= BUDGET_S[stage]})
    return rows
