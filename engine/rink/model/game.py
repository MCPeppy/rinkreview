"""Pydantic models for ``game.json`` (schema ``rinkreview.game/1``).

``game.json`` is the single source of truth (SPEC §5.1). All times are game
time ``gt`` in seconds, where pano chunk 1 frame 0 = 0.0, and
``gt = source_t + offset`` for every source in the sync map.

Models allow extra fields so a newer file read by an older engine keeps data it
does not understand instead of silently dropping it.
"""
from __future__ import annotations

from typing import Any, Literal, Optional

from pydantic import BaseModel, ConfigDict, Field

SCHEMA = "rinkreview.game/1"


class _M(BaseModel):
    model_config = ConfigDict(extra="allow", populate_by_name=True)


class Meta(_M):
    date: Optional[str] = None
    rink_id: Optional[str] = None
    opponent: Optional[str] = None
    our_team_color: Optional[str] = None
    notes: str = ""


class Poi(_M):
    label: str = "POI"
    jersey: Optional[str] = None
    team: Optional[Literal["home", "away"]] = None


class Source(_M):
    id: str
    feed: Literal["pano", "tracked"]
    chunk: int
    path: str
    duration: float
    width: Optional[int] = None
    height: Optional[int] = None
    fps: Optional[float] = None
    sha1_head: Optional[str] = None
    remux_path: Optional[str] = None
    remux_v0: float = 0.0  # first video pts in the remux; remux_t = source_t + remux_v0


class ProxySegment(_M):
    """One source chunk inside a concatenated proxy.

    ``proxy_t = proxy_start + (source_t - source_in)`` for source_t in
    ``[source_in, source_in + duration)``.
    """

    source: str
    source_in: float = 0.0
    proxy_start: float
    duration: float


class Proxy(_M):
    feed: Literal["pano", "tracked"]
    path: str
    gt_start: float
    segments: list[ProxySegment] = Field(default_factory=list)
    fps: float = 30.0
    width: Optional[int] = None
    height: Optional[int] = None


class SyncEntry(_M):
    source: str
    offset: float
    confidence: float = 0.0
    method: Optional[str] = None
    verified_by: Optional[str] = None
    windows: list[dict[str, Any]] = Field(default_factory=list)


class Sync(_M):
    method: str = "audio_xcorr"
    map: list[SyncEntry] = Field(default_factory=list)
    seams: list[dict[str, Any]] = Field(default_factory=list)
    human_override: Optional[dict[str, float]] = None  # source id -> offset


class ClockSample(_M):
    gt: float
    period: Optional[int] = None
    clock: Optional[str] = None
    home: Optional[int] = None
    away: Optional[int] = None
    conf: float = 0.0


class Event(_M):
    id: str
    type: str  # goal | period_start | period_end | penalty | ...
    gt: float
    source: str = "scoreboard"
    by: str = "engine"
    detail: dict[str, Any] = Field(default_factory=dict)


class Constraint(_M):
    id: str
    type: Literal["seed", "anchor", "absent", "reject"]
    gt: Optional[float] = None
    gt_from: Optional[float] = None
    gt_to: Optional[float] = None
    xy: Optional[list[float]] = None
    reason: Optional[str] = None
    by: str = "human"
    at: Optional[str] = None


class PoiTrack(_M):
    auto: dict[str, Any] = Field(default_factory=lambda: {"runs": [], "samples_path": None})
    constraints: list[Constraint] = Field(default_factory=list)
    resolved_path: Optional[str] = None


class Shift(_M):
    id: str
    gt_on: float
    gt_off: float
    status: Literal["auto", "confirmed", "edited"] = "auto"
    period: Optional[int] = None


class Tag(_M):
    id: str
    gt: float
    gt_from: Optional[float] = None
    gt_to: Optional[float] = None
    shift: Optional[str] = None
    code: str
    rating: Optional[Literal["good", "work_on", "fav"]] = None
    note: str = ""
    by: str = "human"


class FocusItem(_M):
    item: str
    set_on: Optional[str] = None
    carry_forward: bool = True


class Issue(_M):
    id: str
    kind: str  # low_conf | id_swap | gap | shift_ambiguous | sync | scoreboard
    gt_from: float = 0.0
    gt_to: float = 0.0
    status: Literal["open", "fixed", "ignored"] = "open"
    detail: dict[str, Any] = Field(default_factory=dict)


class Game(_M):
    schema_: str = Field(default=SCHEMA, alias="schema")
    game_id: str
    meta: Meta = Field(default_factory=Meta)
    poi: Poi = Field(default_factory=Poi)
    sources: list[Source] = Field(default_factory=list)
    proxies: list[Proxy] = Field(default_factory=list)
    sync: Sync = Field(default_factory=Sync)
    clock: list[ClockSample] = Field(default_factory=list)
    events: list[Event] = Field(default_factory=list)
    calibration_ref: Optional[str] = None
    tracks: dict[str, PoiTrack] = Field(default_factory=lambda: {"poi": PoiTrack()})
    shifts: list[Shift] = Field(default_factory=list)
    tags: list[Tag] = Field(default_factory=list)
    annotations: dict[str, Any] = Field(default_factory=lambda: {"kva_master": "annotations/master.kva"})
    focus: list[FocusItem] = Field(default_factory=list)
    issues: list[Issue] = Field(default_factory=list)
    edit_log: str = "edit_log.jsonl"

    def to_json_dict(self) -> dict[str, Any]:
        return self.model_dump(mode="json", by_alias=True, exclude_none=False)

    # ---- sync helpers -------------------------------------------------
    def offset_of(self, source_id: str) -> float:
        if self.sync.human_override and source_id in self.sync.human_override:
            return float(self.sync.human_override[source_id])
        for e in self.sync.map:
            if e.source == source_id:
                return e.offset
        raise KeyError(f"no sync offset for source {source_id!r}")

    def gt_from_source(self, source_id: str, source_t: float) -> float:
        return source_t + self.offset_of(source_id)

    def source_t_from_gt(self, source_id: str, gt: float) -> float:
        return gt - self.offset_of(source_id)

    def source(self, source_id: str) -> Source:
        for s in self.sources:
            if s.id == source_id:
                return s
        raise KeyError(source_id)


def migrate(data: dict[str, Any]) -> dict[str, Any]:
    """Bring an older game.json dict up to the current schema. v1 is current."""
    schema = data.get("schema", SCHEMA)
    if schema != SCHEMA:
        raise ValueError(f"unsupported game.json schema {schema!r} (expected {SCHEMA!r})")
    return data
