"""Conversions between game time (gt), source time and proxy time."""
from __future__ import annotations

from typing import Optional

from .ingest.proxy import proxy_t_to_source, source_to_proxy_t
from .model.game import Game


def proxy_for(game: Game, feed: str):
    return next((p for p in game.proxies if p.feed == feed), None)


def gt_from_proxy(game: Game, feed: str, proxy_t: float) -> float:
    p = proxy_for(game, feed)
    segs = [s.model_dump() for s in p.segments]
    sid, st = proxy_t_to_source(segs, proxy_t)
    return game.gt_from_source(sid, st)


def proxy_t_from_gt(game: Game, feed: str, gt: float) -> Optional[float]:
    p = proxy_for(game, feed)
    for s in p.segments:
        st = game.source_t_from_gt(s.source, gt)
        pt = source_to_proxy_t([s.model_dump()], s.source, st)
        if pt is not None:
            return pt
    return None


def source_at_gt(game: Game, feed: str, gt: float) -> Optional[tuple[str, float]]:
    """Which chunk of ``feed`` covers ``gt``, and the time inside it."""
    for s in sorted((s for s in game.sources if s.feed == feed), key=lambda s: s.chunk):
        st = game.source_t_from_gt(s.id, gt)
        if 0.0 <= st <= s.duration:
            return s.id, st
    return None
