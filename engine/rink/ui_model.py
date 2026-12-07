"""Plain-data helpers behind the desktop UI (kept free of tkinter so they're unit-testable)."""
from __future__ import annotations

import json
import os
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

from . import paths
from .scoreboard.reader import clock_from_gt, format_clock, gt_from_clock, parse_period_clock


@dataclass
class GameRow:
    game_id: str
    dir: Path
    date: Optional[str]
    rink: Optional[str]
    final: Optional[str]
    open_issues: int
    has_proxies: bool
    has_clock: bool


def list_games(games_dir: Optional[Path] = None) -> list[GameRow]:
    g = games_dir or paths.games_dir()
    rows = []
    if not g.is_dir():
        return rows
    for d in sorted(g.iterdir(), reverse=True):
        f = d / "game.json"
        if d.name.startswith("_") or not f.exists():
            continue
        try:
            doc = json.loads(f.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        rows.append(GameRow(
            game_id=doc.get("game_id", d.name), dir=d, date=(doc.get("meta") or {}).get("date"),
            rink=(doc.get("meta") or {}).get("rink_id"), final=final_score(doc),
            open_issues=sum(1 for i in doc.get("issues", []) if i.get("status") == "open"),
            has_proxies=bool(doc.get("proxies")), has_clock=bool(doc.get("clock"))))
    return rows


def final_score(doc: dict) -> Optional[str]:
    last = [s for s in doc.get("clock", []) if s.get("home") is not None and s.get("away") is not None]
    return f"{last[-1]['home']}–{last[-1]['away']}" if last else None


def fmt_gt(gt: float) -> str:
    gt = max(0.0, gt)
    h, rem = divmod(int(gt), 3600)
    m, s = divmod(rem, 60)
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m}:{s:02d}"


def status_lines(doc: dict) -> list[tuple[str, str]]:
    """(label, value) pairs for the game's summary panel."""
    meta = doc.get("meta") or {}
    out = [("Game", doc.get("game_id", "")), ("Date", meta.get("date") or "?"), ("Rink", meta.get("rink_id") or "?")]
    srcs = doc.get("sources", [])
    out.append(("Video files", ", ".join(f"{s['id']} ({fmt_gt(s['duration'])})" for s in srcs) or "none"))
    ov = (doc.get("sync") or {}).get("human_override") or {}
    for e in (doc.get("sync") or {}).get("map", []):
        if e["source"] == "pano_1":
            continue
        val = ov.get(e["source"], e["offset"])
        tag = " (your override)" if e["source"] in ov else f"  conf {e.get('confidence')}"
        out.append((f"Sync {e['source']}", f"{val:+.3f} s{tag}"))
    for p in doc.get("proxies", []):
        out.append((f"{p['feed'].title()} proxy", f"{fmt_gt(p.get('duration') or 0)}  {p['path']}"))
    out.append(("Scoreboard", f"{len(doc.get('clock', []))} readings, final {final_score(doc) or '?'}"
                if doc.get("clock") else "not read yet"))
    n_open = sum(1 for i in doc.get("issues", []) if i.get("status") == "open")
    out.append(("Open issues", str(n_open)))
    return out


def event_rows(doc: dict) -> list[tuple[str, str, str, str]]:
    """(game time, period clock, event, detail) for goals and period boundaries."""
    rows = []
    for e in sorted(doc.get("events", []), key=lambda e: e["gt"]):
        d = e.get("detail") or {}
        c = clock_from_gt(doc.get("clock", []), e["gt"]) if doc.get("clock") else None
        pc = f"P{c['period']} {c['clock']}" if c else (f"P{d.get('period')}" if d.get("period") else "")
        if e["type"] == "goal":
            what = f"Goal {d.get('team', '')}"
            detail = f"{d.get('home')}–{d.get('away')}" if d.get("home") is not None else ""
        else:
            what = e["type"].replace("_", " ")
            detail = d.get("msg", "") if isinstance(d.get("msg"), str) else ""
        if e.get("by") == "human":
            what += " (you)"
        rows.append((fmt_gt(e["gt"]), pc, what, detail))
    return rows


def issue_rows(doc: dict) -> list[tuple[str, str, str, str]]:
    return [(i["id"], i["kind"], fmt_gt(i.get("gt_from", 0)), (i.get("detail") or {}).get("msg", ""))
            for i in doc.get("issues", []) if i.get("status") == "open"]


def lookup(doc: dict, text: str) -> str:
    """'P2 4:31' -> game time and proxy times; '600' or '10:00' (game time) -> period clock."""
    from .model.game import Game
    from .timebase import proxy_t_from_gt

    samples = doc.get("clock", [])
    text = text.strip()
    if not text:
        return ""
    game = Game.model_validate(doc)
    if text.upper().startswith("P"):
        p, c = parse_period_clock(text)
        gt = gt_from_clock(samples, p, c)
        if gt is None:
            return f"P{p} {c} not found on the scoreboard"
    else:
        parts = [float(x) for x in text.split(":")]
        gt = 0.0
        for x in parts:
            gt = gt * 60 + x
    out = [f"game time {fmt_gt(gt)} ({gt:.1f} s)"]
    c = clock_from_gt(samples, gt) if samples else None
    if c:
        out.append(f"P{c['period']} {c['clock']}")
    for feed in ("pano", "tracked"):
        if any(p.feed == feed for p in game.proxies):
            pt = proxy_t_from_gt(game, feed, gt)
            if pt is not None:
                out.append(f"{feed} video at {fmt_gt(pt)}")
    return "  ·  ".join(out)


def kinovea_command(doc_dir: Path) -> list[str]:
    from .doctor import kinovea_exe

    exe = kinovea_exe()
    if exe is None or not exe.exists():
        pf = Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "Kinovea" / "Kinovea.exe"
        exe = pf if pf.exists() else None
    if exe is None:
        raise FileNotFoundError("Kinovea.exe not found. Build it with scripts\\setup.ps1 -Kinovea or set KINOVEA_EXE.")
    pano = doc_dir / "derived" / "proxies" / "pano_full.mp4"
    trk = doc_dir / "derived" / "proxies" / "trk_full.mp4"
    if not pano.exists():
        raise FileNotFoundError(f"No pano proxy yet ({pano}). Run Ingest or Rebuild videos first.")
    cmd = [str(exe), "-video", str(pano)]
    if trk.exists():
        cmd += ["-video2", str(trk)]
    return cmd


def open_folder(path: Path) -> None:
    if os.name == "nt":
        os.startfile(str(path))  # type: ignore[attr-defined]
    else:
        subprocess.Popen(["xdg-open", str(path)])
