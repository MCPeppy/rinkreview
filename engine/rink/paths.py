"""Where things live. Repo root = nearest parent with rinks/ and config/, or $RINK_HOME."""
from __future__ import annotations

import os
import sys
from pathlib import Path


def _is_root(p: Path) -> bool:
    return (p / "rinks").is_dir() and (p / "config").is_dir()


def repo_root() -> Path:
    env = os.environ.get("RINK_HOME")
    if env:
        return Path(env)
    cands = [Path.cwd(), *Path.cwd().parents]
    if getattr(sys, "frozen", False):  # RinkReview.exe: look beside/above the exe (e.g. repo\dist\)
        exe = Path(sys.executable).resolve()
        cands = [*exe.parents, *cands]
    cands += [Path(__file__).resolve().parents[2], Path.home() / "source" / "rinkreview"]
    for p in cands:
        if _is_root(p):
            return p
    return Path.cwd()


def games_dir() -> Path:
    return repo_root() / "games"


def game_dir(game_id: str) -> Path:
    return games_dir() / game_id


def rink_file(rink_id: str) -> Path:
    return repo_root() / "rinks" / f"{rink_id}.json"
