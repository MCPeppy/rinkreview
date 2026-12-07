"""Where things live. Repo root = nearest parent with rinks/ and config/, or $RINK_HOME."""
from __future__ import annotations

import os
from pathlib import Path


def repo_root() -> Path:
    env = os.environ.get("RINK_HOME")
    if env:
        return Path(env)
    for p in [Path.cwd(), *Path.cwd().parents, Path(__file__).resolve().parents[2]]:
        if (p / "rinks").is_dir() and (p / "config").is_dir():
            return p
    return Path.cwd()


def games_dir() -> Path:
    return repo_root() / "games"


def game_dir(game_id: str) -> Path:
    return games_dir() / game_id


def rink_file(rink_id: str) -> Path:
    return repo_root() / "rinks" / f"{rink_id}.json"
