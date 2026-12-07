"""High-level steps behind the CLI: ingest, sync, scoreboard."""
from __future__ import annotations

import json
import logging
import re
import time
from pathlib import Path
from typing import Callable, Optional

from . import paths
from .ingest import probe as probe_mod
from .ingest import proxy as proxy_mod
from .model.editlog import GameStore
from .model.game import Game, Meta, Source
from .scoreboard import reader as sb
from .sync import audio_xcorr as ax

log = logging.getLogger("rink")

Progress = Callable[[str], None]


def _say(progress: Optional[Progress], msg: str) -> None:
    log.info(msg)
    if progress:
        progress(msg)


def _date_from_name(name: str) -> Optional[str]:
    m = re.search(r"(\d{4}-\d{2}-\d{2})T\d{6}", name)
    return m.group(1) if m else None


def _rink_from_name(name: str) -> Optional[str]:
    m = re.match(r"(.+?)_\d{4}-\d{2}-\d{2}T\d{6}", name)
    if not m:
        return None
    s = m.group(1).lower()
    s = re.sub(r"_arena|_rink", "", s)  # Chisago_Lakes_Arena_Main_Rink -> chisago_lakes_main
    return s


# ---- ingest -------------------------------------------------------------------

def ingest(src_folder: str | Path, game_id: Optional[str] = None, *, games_root: Optional[Path] = None,
           encoder: str = "auto", proxies: bool = True, do_sync: bool = True, rink_id: Optional[str] = None,
           progress: Optional[Progress] = None) -> GameStore:
    src = Path(src_folder)
    files = sorted(p for p in src.iterdir() if p.suffix.lower() == ".mp4" and p.is_file())
    if not files:
        raise FileNotFoundError(f"no .mp4 files in {src}")
    t0 = time.monotonic()
    timings: dict[str, float] = {}

    _say(progress, f"probing {len(files)} files")
    results = []
    for f in files:
        r = probe_mod.probe(f)
        if r.feed is None:
            _say(progress, f"skip {f.name}: {r.width}x{r.height} is neither pano nor tracked")
            continue
        results.append(r)
    groups = probe_mod.group_chunks(results)
    if "pano" not in groups:
        raise ValueError("no pano (3840x1536) file found; game time is defined on pano chunk 1")

    first = groups["pano"][0].path.name
    game_id = game_id or f"{_date_from_name(first) or 'game'}_{_rink_from_name(first) or 'rink'}"
    gdir = (games_root or paths.games_dir()) / game_id
    sources = []
    for feed, rs in groups.items():
        prefix = "pano" if feed == "pano" else "trk"
        for k, r in enumerate(rs, 1):
            sources.append(Source(id=f"{prefix}_{k}", feed=feed, chunk=k, path=str(r.path.resolve()),
                                  duration=round(r.duration, 3), width=r.width, height=r.height,
                                  fps=round(r.fps, 3), sha1_head=probe_mod.sha1_head(r.path)))
    rid = rink_id or _rink_from_name(first)
    game = Game(game_id=game_id, meta=Meta(date=_date_from_name(first), rink_id=rid),
                sources=sources, calibration_ref=f"rinks/{rid}.json" if rid else None)
    store = GameStore.create(gdir, game)
    timings["probe"] = time.monotonic() - t0

    # diagnostics: amf0 timestamps (logged only, never used for sync)
    _say(progress, "reading amf0 data tracks (diagnostics only)")
    diag = {"amf0": {}, "probe": {}}
    for s, r in zip(sources, [r for rs in groups.values() for r in rs]):
        diag["probe"][s.id] = {"width": r.width, "height": r.height, "fps": r.fps, "duration": r.duration,
                               "audio_rate": r.audio_rate, "data_handlers": r.data_handlers}
        if r.data_streams:
            try:
                tl = probe_mod.amf0_timeline(r.path)
                diag["amf0"][s.id] = {"count": len(tl), "first": tl[0] if tl else None, "last": tl[-1] if tl else None}
            except probe_mod.ProbeError as e:
                diag["amf0"][s.id] = {"error": str(e)}
    (gdir / "derived").mkdir(parents=True, exist_ok=True)
    (gdir / "derived" / "diagnostics.json").write_text(json.dumps(diag, indent=2))

    # remux
    t1 = time.monotonic()
    rdir = gdir / "derived" / "remux"
    rdir.mkdir(parents=True, exist_ok=True)
    for s in sources:
        dst = rdir / f"{s.id}.mp4"
        _say(progress, f"remux {s.id}")
        proxy_mod.run(proxy_mod.remux_cmd(Path(s.path), dst))
        i = next(i for i, x in enumerate(store.doc["sources"]) if x["id"] == s.id)
        v0 = probe_mod.probe(dst).video_start
        store.set(f"sources.{i}", {**store.doc["sources"][i], "remux_path": str(dst.relative_to(gdir)).replace("\\", "/"),
                                    "remux_v0": round(v0, 6)})
    timings["remux"] = time.monotonic() - t1

    if do_sync:
        t2 = time.monotonic()
        sync(store, progress=progress)
        timings["sync"] = time.monotonic() - t2

    if proxies:
        t3 = time.monotonic()
        build_proxies(store, encoder=encoder, progress=progress)
        timings["proxies"] = time.monotonic() - t3

    timings["total"] = time.monotonic() - t0
    (gdir / "derived" / "timings_ingest.json").write_text(json.dumps({k: round(v, 1) for k, v in timings.items()}, indent=2))
    _say(progress, f"ingest done in {timings['total']:.0f} s -> {gdir}")
    return store


def _media(store: GameStore, src: dict) -> Path:
    """Prefer the remuxed copy (clean timestamps) for analysis."""
    if src.get("remux_path"):
        p = store.dir / src["remux_path"]
        if p.exists():
            return p
    return Path(src["path"])


def _v0(store: GameStore, src: dict) -> float:
    """First video pts of the media file used for analysis (media_t = source_t + v0).

    Remuxing with regenerated timestamps drops the mp4 edit list, which exposes the
    AAC priming: audio starts at 0 and video at ~0.128 s. All analysis times are
    converted back to source time (first video frame = 0) with this.
    """
    if src.get("remux_path") and (store.dir / src["remux_path"]).exists():
        return float(src.get("remux_v0") or 0.0)
    return 0.0


# ---- sync ---------------------------------------------------------------------

def sync(store: GameStore, *, progress: Optional[Progress] = None, win: float = 120.0, max_lag: float = 30.0) -> dict:
    """Compute offsets for every source. pano_1 = 0 by definition."""
    srcs = store.doc["sources"]
    pano = sorted((s for s in srcs if s["feed"] == "pano"), key=lambda s: s["chunk"])
    trk = sorted((s for s in srcs if s["feed"] == "tracked"), key=lambda s: s["chunk"])
    entries: list[dict] = []
    seams: list[dict] = []
    issues: list[dict] = []

    off = 0.0
    for k, p in enumerate(pano):
        if k == 0:
            entries.append({"source": p["id"], "offset": 0.0, "confidence": 1.0, "method": "definition"})
            continue
        prev = pano[k - 1]
        _say(progress, f"measuring seam {prev['id']} -> {p['id']}")
        seam = ax.measure_seam(_media(store, prev), prev["duration"] + _v0(store, prev), _media(store, p))
        if seam["method"] != "assumed_contiguous":
            # media -> source time: chunk2 source 0 is media v0_2; chunk1 source = media - v0_1
            seam["start_in_prev"] = round(seam["start_in_prev"] + _v0(store, p) - _v0(store, prev), 4)
            seam["gap"] = round(seam["start_in_prev"] - prev["duration"], 4)
        seam.update({"feed": "pano", "from": prev["id"], "to": p["id"]})
        seams.append(seam)
        off = off + seam["start_in_prev"]
        entries.append({"source": p["id"], "offset": round(off, 4), "confidence": seam["confidence"],
                        "method": seam["method"]})
        if seam["confidence"] == 0:
            issues.append({"kind": "sync", "gt_from": round(off, 2), "gt_to": round(off, 2),
                           "detail": {"msg": f"seam {prev['id']}->{p['id']} assumed contiguous; confirm with scoreboard"}})

    pano_by_chunk = {p["chunk"]: p for p in pano}
    pano_off = {e["source"]: e["offset"] for e in entries}
    for t in trk:
        p = pano_by_chunk.get(t["chunk"])
        if p is None:
            issues.append({"kind": "sync", "gt_from": 0, "gt_to": 0, "detail": {"msg": f"no pano chunk for {t['id']}"}})
            continue
        _say(progress, f"audio sync {p['id']} <-> {t['id']}")
        try:
            res = ax.sync_pair(_media(store, p), p["duration"], _media(store, t), t["duration"], win=win, max_lag=max_lag)
        except ax.SyncError as e:
            issues.append({"kind": "sync", "gt_from": pano_off[p["id"]], "gt_to": pano_off[p["id"]],
                           "detail": {"msg": f"{t['id']}: {e}"}})
            continue
        lag = res.lag - _v0(store, p) + _v0(store, t)   # media lag -> source lag
        e = {"source": t["id"], "offset": round(pano_off[p["id"]] + lag, 4), "confidence": round(res.confidence, 2),
             "method": "audio_xcorr", "verified_by": None, "windows": res.windows}
        entries.append(e)
        if not res.agreed:
            issues.append({"kind": "sync", "gt_from": pano_off[p["id"]], "gt_to": pano_off[p["id"]] + p["duration"],
                           "detail": {"msg": f"{t['id']}: windows disagree by more than 0.1 s", "windows": res.windows}})

    # tracked seams follow from the independent offsets
    for a, b in zip(trk, trk[1:]):
        oa = next((e["offset"] for e in entries if e["source"] == a["id"]), None)
        ob = next((e["offset"] for e in entries if e["source"] == b["id"]), None)
        if oa is not None and ob is not None:
            seams.append({"feed": "tracked", "from": a["id"], "to": b["id"], "start_in_prev": round(ob - oa, 4),
                          "gap": round(ob - oa - a["duration"], 4), "method": "from_offsets"})

    sync_doc = {**store.doc.get("sync", {}), "method": "audio_xcorr", "map": entries, "seams": seams}
    store.set("sync", sync_doc)
    _replace_engine_issues(store, "sync", issues)
    return sync_doc


def _replace_engine_issues(store: GameStore, kind: str, new: list[dict]) -> None:
    for it in [i for i in store.doc.get("issues", []) if i["kind"] == kind and i.get("status") == "open"]:
        store.remove("issues", it["id"])
    for it in new:
        store.add("issues", {"id": store.next_id("issues", "i_", 3), "status": "open", **it})


# ---- proxies ------------------------------------------------------------------

def build_proxies(store: GameStore, *, encoder: str = "auto", progress: Optional[Progress] = None) -> list[dict]:
    if encoder == "auto":
        encoder = proxy_mod.NVENC if proxy_mod.nvenc_works() else "libx264"
        _say(progress, f"proxy encoder: {encoder}")
    pdir = store.dir / "derived" / "proxies"
    pdir.mkdir(parents=True, exist_ok=True)
    seams = store.doc.get("sync", {}).get("seams", [])
    offsets = {e["source"]: e["offset"] for e in store.doc.get("sync", {}).get("map", [])}
    out = []
    jobs = []
    for feed, name in (("pano", "pano_full.mp4"), ("tracked", "trk_full.mp4")):
        chunks = sorted((s for s in store.doc["sources"] if s["feed"] == feed), key=lambda s: s["chunk"])
        if not chunks:
            continue
        fseams = []
        for a, b in zip(chunks, chunks[1:]):
            sm = next((s for s in seams if s.get("from") == a["id"] and s.get("to") == b["id"]), None)
            fseams.append(sm or {"start_in_prev": a["duration"]})
        inputs, segs = proxy_mod.plan_segments([(c["id"], _media(store, c), c["duration"]) for c in chunks], fseams)
        for inp, c in zip(inputs, chunks):
            inp.media_v0 = _v0(store, c)
        dst = pdir / name
        _say(progress, f"building {name} ({len(inputs)} chunks, {encoder})")
        jobs.append((feed, name, chunks, segs, dst, proxy_mod.proxy_cmd(inputs, dst, encoder=encoder, with_audio=True)))
    # Encoding is NVENC-bound; the RTX 4080 SUPER has two NVENC engines, so build the feeds in parallel.
    from concurrent.futures import ThreadPoolExecutor

    with ThreadPoolExecutor(max_workers=max(1, len(jobs))) as ex:
        list(ex.map(lambda j: proxy_mod.run(j[5]), jobs))
    for feed, name, chunks, segs, dst, _cmd in jobs:
        pr = probe_mod.probe(dst)
        expected = sum(s["duration"] for s in segs)
        frame = 1.0 / 30
        entry = {"feed": feed, "path": str(dst.relative_to(store.dir)).replace("\\", "/"),
                 "gt_start": offsets.get(chunks[0]["id"], 0.0), "segments": segs, "fps": 30.0,
                 "width": pr.width, "height": pr.height, "duration": round(pr.duration, 3),
                 "duration_error": round(pr.duration - expected, 3), "encoder": encoder}
        if abs(pr.duration - expected) > frame + 0.05:
            _replace_engine_issues(store, "proxy", [{"kind": "proxy", "gt_from": 0, "gt_to": 0, "detail": {
                "msg": f"{name}: duration {pr.duration:.3f} s vs expected {expected:.3f} s"}}])
        out.append(entry)
    store.set("proxies", out)
    return out


# ---- scoreboard -----------------------------------------------------------------

def load_rink(store: GameStore) -> tuple[dict, Path]:
    ref = store.doc.get("calibration_ref")
    if not ref:
        raise FileNotFoundError("game has no calibration_ref (rink id)")
    p = paths.repo_root() / ref
    if not p.exists():
        raise FileNotFoundError(f"rink file {p} not found")
    return json.loads(p.read_text(encoding="utf-8")), p.parent


def scoreboard(store: GameStore, *, fps: float = 1.0, progress: Optional[Progress] = None,
               hwaccel: bool = False, limit_s: Optional[float] = None) -> sb.Timeline:
    rink, rdir = load_rink(store)
    layout = sb.ScoreboardLayout.from_rink(rink, rdir)
    if not layout.ready:
        raise ValueError("scoreboard digit boxes are not calibrated yet (rinks/<id>.json scoreboard.fields)")
    game = store.game
    raw: list[sb.RawSample] = []
    t0 = time.monotonic()
    pano = sorted((s for s in game.sources if s.feed == "pano"), key=lambda s: s.chunk)
    for s in pano:
        media = _media(store, s.model_dump())
        _say(progress, f"scoreboard {s.id}")
        for t, img in sb.iter_roi_frames(media, layout.roi, fps=fps, hwaccel=hwaccel):
            if limit_s is not None and t > limit_s:
                break
            r = sb.read_frame(img, layout)
            raw.append(sb.RawSample(gt=game.gt_from_source(s.id, t), period=r.period, clock_s=r.clock_s,
                                    home=r.home, away=r.away, conf=r.conf))
    tl = sb.smooth(raw)
    store.set("clock", tl.samples)
    keep = [e for e in store.doc.get("events", []) if not (e.get("source") == "scoreboard" and e.get("by") != "human")]
    for e in [e for e in store.doc.get("events", []) if e not in keep]:
        store.remove("events", e["id"])
    for n, e in enumerate(tl.events, 1):
        store.add("events", {**e, "id": f"ev_sb{n:02d}"})
    (store.dir / "derived").mkdir(exist_ok=True)
    (store.dir / "derived" / "timings_scoreboard.json").write_text(
        json.dumps({"seconds": round(time.monotonic() - t0, 1), "samples": len(raw), "rejected": tl.rejected}))
    return tl
