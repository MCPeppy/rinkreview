# RinkReview — Build Spec

A youth-hockey video review harness: a Python **rink engine** that pre-processes LiveBarn game video after the game, and a **Kinovea fork** where the parent/player fixes tracking, tags shifts, annotates, and plays back.

- **Owner:** Michael
- **Builder:** Claude Code
- **Target machine:** "Shockwave", Windows 11 x64, i9-14900KF, 32 GB RAM, RTX 4080 SUPER 16 GB
- **Status:** v1.0, 2026-12-07

---

## 0. How to read this spec

- §1–3: what we're building and the workflow it has to support. Read these first.
- §4–6: architecture, data model, repo layout. These are binding.
- §7: component specs.
- §8: milestones with acceptance tests. Build in this order and don't skip ahead.
- §9–11: risks, licensing, open questions.

**Rule zero:** `game.json` is the single source of truth. Every other artifact (KVA, follow-cam MP4, playlists, reports) is a derived view and must be regenerable from `game.json` plus the source videos. Human edits are never overwritten by an engine re-run.

---

## 1. Problem and goals

LiveBarn gives us two recordings of every game, each in 30-minute chunks:

| Feed | Resolution | FPS | Bitrate | Camera | Good for |
|---|---|---|---|---|---|
| **Pano** | 3840×1536 | 30 | ~2.4 Mbps | Fixed, fisheye-stitched whole rink, both benches and scoreboard in frame | Position, shifts, scoreboard, follow-cam crop |
| **Tracked** | 1920×1080 | 30 | ~3.3 Mbps | Auto-panning/zooming broadcast view | Close looks, jersey numbers near the camera |

Watching, finding, and annotating one kid's play across 60 minutes in a browser player is slow and painful.

**Goals**

1. Run the engine unattended after the game. It ingests, syncs, indexes by game clock, tracks the player of interest (POI), and detects his shifts.
2. Give the user a fast **correction session**: fix tracking and tags with as few clicks as possible. Errors are expected and treated as a normal part of the workflow.
3. Annotate with telestration (arrows, circles, text, spotlight, zoom). Annotations are non-destructive and resettable.
4. Play back reviews with your son: short playlists that freeze on each annotation.
5. Track development across games: tags, focus items, time on ice.

**Non-goals (v1)**

- Real-time or in-game processing. Everything runs after the game.
- Full-team analytics or tracking every player's identity.
- Cloud hosting, multi-user, or a mobile app.
- Fully automatic identification. A human in the loop is part of the design.

---

## 2. Facts measured from the reference game (use as test fixtures)

Reference game folder: `C:\Users\Micha\Videos\Hockey\NR SQC 120626\`

```
Chisago_Lakes_Arena_Main_Rink_2026-12-06T165945.mp4   pano     chunk 1   1801.37 s  547 MB
Chisago_Lakes_Arena_Main_Rink_2026-12-06T165953.mp4   tracked  chunk 1   1801.00 s  787 MB
Chisago_Lakes_Arena_Main_Rink_2026-12-06T172946.mp4   pano     chunk 2   1801.49 s  556 MB
Chisago_Lakes_Arena_Main_Rink_2026-12-06T172954.mp4   tracked  chunk 2   1800.96 s  748 MB
```

- **Feed type is identified by resolution, not filename.** 3840×1536 is pano and 1920×1080 is tracked.
- **Filename timestamps are not reliable for sync.** Filenames imply the tracked feed starts 8 s after pano. Audio cross-correlation on chunk 1 (120 s window from t=300 s, envelope at 100 Hz) gives a strong peak (peak/mean ≈ 19.8) at **pano_t = tracked_t − 6.88 s**.
- **The scoreboard confirms it.** Pano at t=600.0 s reads **P1 7:09, 1–1**. Tracked at t=592.0 s reads **7:23**. Those are consistent with the −6.88 s offset, and inconsistent with +8 s.
- **Embedded data track.** Each file has an `amf0` data stream (handler `WowzaStreamingEngine`) with `onTimeCoordInfo` / `{"timestamp": <epoch ms>}` payloads every ~2.5 s. Both chunk-1 files report the same first timestamp (`1796597997602` = 2026-12-06 22:59:57.6 UTC), so it can't be the sync source by itself. Parse it and log it for diagnostics only.
- **Containers are Wowza-recorded, branded `f4v`.** ffmpeg reports non-monotonic DTS on the audio. Ingest must regenerate timestamps.
- **Pano geometry.** Strong barrel and stitch distortion. Center-ice skaters are ~70 px tall at native resolution, and jersey numbers are **not** legible. The scoreboard is legible at approximately x 1718–2016, y 265–438 (native pano pixels). Store that as a per-rink ROI and don't hard-code it.
- **Tracked geometry.** Jersey numbers are legible for players near the camera (e.g. #50 readable). The camera pans and zooms, so there's no fixed mapping to the rink.

Probe frames are in `...\NR SQC 120626\_harness_probe\` (pano_full.jpg, pano_crop_native.jpg, tracked.jpg).

---

## 3. The user workflow (design target)

```
GAME DAY                                     AFTER THE GAME (the "desk session")
download 4 files ──► drop in game folder ──► 1. rink ingest      (unattended, ~minutes)
                                             2. rink seed        (≈1 min: click POI at each period's first face-off)
                                             3. rink track       (unattended batch)
                                             4. CORRECT          (interactive, Kinovea + Rink Panel)
                                                 - walk the issue queue: low confidence, suspected ID swaps, gaps
                                                 - re-seed with one click; engine re-tracks only that span
                                                 - confirm/split/merge shifts
                                             5. TAG + ANNOTATE   (interactive)
                                                 - hotkey tags per shift, good/work-on rating
                                                 - telestration; follow-cam view for zoomed review
                                             6. rink publish     (KVA, follow-cam MP4, playlists, game report)
REVIEW WITH SON                              7. Review mode: 3–5 clip playlist, freeze at each annotation, one focus item
```

Correction (step 4) is the core interaction. Optimize clicks per fix, not tracker accuracy alone.

---

## 4. Architecture

```
┌────────────────────────────── Kinovea-Rink (C#, fork of Kinovea) ─────────────────────────────┐
│  Stock: playback, frame-step, zoom, drawings, spotlight, dual-screen sync, KVA load/save      │
│  New:   Rink Panel (issue queue, shift list, tag pad, confidence strip), Follow viewport,     │
│         PiP, auto-sync dual screen, Review mode                                               │
└──────────────┬───────────────────────────────────────────────────────────────────────────────┘
               │  HTTP JSON on 127.0.0.1:8765 (Phase 2+)        │  KVA files on disk (Phase 1)
┌──────────────▼───────────────────────────────────────────────────────────────────────────────┐
│  rink engine (Python 3.11, CLI `rink` + local API `rink serve`)                               │
│  ingest · sync · scoreboard · rinkmap · detect/track · identify · shifts · followcam · kva io │
└──────────────┬───────────────────────────────────────────────────────────────────────────────┘
               │
        games/<game_id>/game.json  (single source of truth)   +   derived/ (regenerable)
```

**Why this split:**

- Kinovea's built-in trackers (template matching and circle) can't hold a youth skater through rotation, occlusion, and crowds over 60 minutes. Heavy computer vision lives in Python on the GPU.
- Kinovea already has an import path for external tracking (`Kinovea.ScreenManager/Importers/TRC/MetadataImporterSports2D.cs` builds `DrawingTrack`s and keyframes from an external file). Use it as the template for our own importer.
- KVA (Kinovea's XML annotation file, `FormatVersion` 2.1) stores keyframes (title, comments, drawings), tracks (`TrackPointList`), spotlights, and chronos. Python can generate KVA directly, which means **Phase 1 needs no C# changes**.
- Engine and UI run as separate processes. That keeps the GPL-2 Kinovea code separate from the ML model licenses (see §10).

---

## 5. Data model

### 5.1 `game.json` (single source of truth)

All times are stored as **game time in seconds** (`gt`), defined as **pano chunk 1, frame 0 = 0.0**. Every source-video time is derived from `gt` through the sync map. Pixel coordinates are native pano pixels unless a field says otherwise.

```jsonc
{
  "schema": "rinkreview.game/1",
  "game_id": "2026-12-06_chisago_main",
  "meta": { "date": "2026-12-06", "rink_id": "chisago_lakes_main", "opponent": null, "our_team_color": null, "notes": "" },
  "poi": { "label": "POI", "jersey": null, "team": "home|away|null" },

  "sources": [
    { "id": "pano_1", "feed": "pano", "chunk": 1, "path": "…165945.mp4", "duration": 1801.369, "sha1_head": "…" },
    { "id": "trk_1",  "feed": "tracked", "chunk": 1, "path": "…165953.mp4", "duration": 1801.003 }
    // …
  ],
  "proxies": [ { "source": "pano_1", "path": "derived/proxies/pano_full.mp4", "gt_start": 0.0 } ],

  "sync": {
    "method": "audio_xcorr",
    "map": [ { "source": "pano_1", "offset": 0.0, "confidence": 1.0 },
             { "source": "trk_1",  "offset": 6.88, "confidence": 19.8, "verified_by": "scoreboard" } ],
    // gt = source_t + offset  (pano_2 / trk_2 offsets come from chunk-boundary correlation)
    "human_override": null
  },

  "clock": [ { "gt": 600.0, "period": 1, "clock": "7:09", "home": 1, "away": 1, "conf": 0.97 } ],   // sampled 1 Hz, smoothed
  "events": [ { "id": "ev_01", "type": "goal|period_start|period_end|penalty", "gt": 0, "source": "scoreboard|human" } ],

  "calibration_ref": "rinks/chisago_lakes_main.json",

  "tracks": {
    "poi": {
      "auto":    { "runs": [ { "run_id": "r_003", "model": "…", "created": "…" } ], "samples_path": "derived/tracks/poi_auto.parquet" },
      "constraints": [                       // HUMAN EDITS — append-only, never rewritten by the engine
        { "id": "c_0001", "type": "seed",    "gt": 12.40, "xy": [1620, 812], "by": "human", "at": "…" },
        { "id": "c_0002", "type": "anchor",  "gt": 431.2, "xy": [2210, 900], "by": "human" },
        { "id": "c_0003", "type": "absent",  "gt_from": 512.0, "gt_to": 588.4, "reason": "bench" },
        { "id": "c_0004", "type": "reject",  "gt_from": 701.3, "gt_to": 704.9, "reason": "id_swap" }
      ],
      "resolved_path": "derived/tracks/poi_resolved.parquet"   // = solve(auto, constraints); regenerable
    }
  },

  "shifts": [ { "id": "sh_07", "gt_on": 431.0, "gt_off": 478.5, "status": "auto|confirmed|edited", "period": 1 } ],

  "tags": [ { "id": "t_0042", "gt": 455.2, "gt_from": 452.0, "gt_to": 458.0, "shift": "sh_07",
              "code": "gap_control", "rating": "good|work_on|fav", "note": "", "by": "human" } ],

  "annotations": { "kva_master": "annotations/master.kva" },   // telestration lives in KVA (Kinovea-native)
  "focus": [ { "item": "stick on ice in D-zone", "set_on": "2026-12-06", "carry_forward": true } ],
  "issues": [ { "id": "i_12", "kind": "low_conf|id_swap|gap|shift_ambiguous", "gt_from": 0, "gt_to": 0, "status": "open|fixed|ignored" } ],
  "edit_log": "edit_log.jsonl"
}
```

**Rules**

- `constraints`, `tags`, `events` with `by: human`, shift edits, and `focus` are **user data**. The engine reads them and never deletes or rewrites them.
- Everything under `derived/` can be deleted and regenerated with `rink rebuild <game>`.
- Every write appends to `edit_log.jsonl` (who, what, before, after). Undo is a replay of that log.
- Bulk per-frame data (detections, tracks) goes in Parquet next to `game.json`, not inline.

### 5.2 `rinks/<rink_id>.json` (per-rink calibration, reused every game)

```jsonc
{
  "rink_id": "chisago_lakes_main", "pano_size": [3840, 1536],
  "landmarks": [ { "name": "center_dot", "px": [0,0], "rink_ft": [100, 42.5] } ],   // ≥ 15 points: dots, line intersections, crease
  "mapping": { "type": "tps", "params_path": "rinks/chisago_lakes_main.tps.npz" },   // thin-plate spline, pano px ↔ rink ft (200×85)
  "polygons": { "ice": [[…]], "bench_home": [[…]], "bench_away": [[…]], "penalty_box": [[…]] },
  "scoreboard": { "roi": [1718, 265, 2016, 438], "layout": "home_clock_guest_v1", "fields": { "clock": [], "period": [], "home": [], "away": [] } },
  "zones": { "blue_line_left_ft": 75, "blue_line_right_ft": 125 }
}
```

Mapping uses a thin-plate spline rather than a single homography, because the stitched pano is non-planar. Record the calibration residual and require < 2 ft median on held-out landmarks.

### 5.3 Tag taxonomy (`config/tags.yaml`, user-editable)

```yaml
- {code: stick_on_ice,  key: "1", label: "Stick on ice"}
- {code: head_up,       key: "2", label: "Head up / shoulder check"}
- {code: gap_control,   key: "3", label: "Gap control"}
- {code: backcheck,     key: "4", label: "Backcheck"}
- {code: net_front,     key: "5", label: "Net-front"}
- {code: breakout_sup,  key: "6", label: "Breakout support"}
- {code: puck_protect,  key: "7", label: "Puck protection"}
- {code: compete,       key: "8", label: "Compete / battle"}
- {code: positioning,   key: "9", label: "Positioning"}
- {code: highlight,     key: "0", label: "Highlight"}
ratings: {good: "G", work_on: "W", fav: "F"}
```

---

## 6. Repo layout

```
rinkreview/
  CLAUDE.md                    # working rules for Claude Code
  SPEC.md                      # this file
  engine/                      # Python package `rink`
    pyproject.toml             # uv-managed; Python 3.11
    rink/
      cli.py                   # Typer CLI: ingest, seed, track, sync-back, publish, rebuild, serve, doctor
      api.py                   # FastAPI on 127.0.0.1:8765 (Phase 2)
      model/game.py            # pydantic models for game.json + schema version/migration
      model/editlog.py
      ingest/probe.py          # ffprobe, feed classification, amf0 timestamp parse
      ingest/proxy.py          # ffmpeg/NVENC proxies, chunk concat, timestamp regen
      sync/audio_xcorr.py
      scoreboard/reader.py     # ROI → digits (seven-seg templates first, OCR fallback) → smoothed clock timeline
      rinkmap/calibrate.py     # landmark clicker + TPS fit
      vision/detect.py         # person detector (tiled on pano)
      vision/track.py          # multi-object tracking (ByteTrack)
      vision/identify.py       # POI association: appearance embedding + SAM 2 propagation + constraint solver
      vision/confidence.py     # per-frame confidence + issue generation
      shifts/detect.py         # polygon state machine + hysteresis
      render/followcam.py      # smoothed virtual camera → MP4
      render/reel.py           # playlist → MP4 with burned-in annotations (Phase 3)
      kva/writer.py            # game.json → KVA
      kva/reader.py            # KVA → constraints/tags/shift edits (Phase 1 round-trip)
      tools/seed_ui.py         # minimal OpenCV/PySide window for seeding and calibration clicks
    tests/
      fixtures/                # short clips cut from the reference game + golden KVA files
  kinovea-rink/                # git submodule: fork of github.com/Kinovea/Kinovea
  config/tags.yaml
  rinks/chisago_lakes_main.json
  games/                       # one folder per game (game.json, edit_log.jsonl, annotations/, derived/)
  scripts/                     # setup.ps1, launch-review.ps1
```

---

## 7. Component specs

### 7.1 Ingest (`rink ingest <src_folder> [--game-id]`)

1. Probe every `*.mp4`. Classify feeds by resolution (3840×1536 = pano, 1920×1080 = tracked). Group chunks by start order.
2. Parse amf0 `timestamp` payloads into `diagnostics.json`. Don't use them for sync.
3. Remux each chunk with regenerated timestamps (`-fflags +genpts`, no re-encode) into `derived/remux/`.
4. **Build proxies** for scrubbing with `h264_nvenc`, constant 30 fps, **keyframe every 30 frames**, `-movflags +faststart`:
   - `pano_full.mp4`: native 3840×1536, CQ ~21. Full resolution is needed for zoom and follow-cam.
   - `trk_full.mp4`: 1920×1080.
   - Concatenate chunks per feed into one full-game proxy. Measure the chunk boundary (gap/overlap) by audio correlation across the seam and record it in `game.json`.
5. Never modify the source files.

**Accept:** ingest of the reference game completes unattended. Frame-step in stock Kinovea on `pano_full.mp4` feels immediate (< 150 ms per step). Proxy durations match the sum of the sources within ±1 frame plus the measured seam.

### 7.2 Sync (`rink sync`)

- Audio envelope cross-correlation, mono at 4 kHz, abs, 10 ms bins, over ≥ 3 windows per chunk pair. Take the median lag and require window agreement within ±0.1 s.
- Verify against the scoreboard: the clock read at matched `gt` on both feeds must agree within ±1 s. Otherwise flag a `sync` issue.
- Supports `human_override` (the user nudges the offset in the UI).

**Accept:** chunk 1 offset = 6.88 ± 0.10 s, verified by scoreboard. The chunk 2 offset is computed independently and reported.

### 7.3 Scoreboard (`rink scoreboard`)

- Crop the ROI from `rinks/*.json`. Seven-segment digit classification by template matching on binarized digits, with an OCR fallback (PARSeq or Tesseract) if templates fail.
- Sample at 1 Hz, then smooth: the clock must be monotonic within a period, stoppages are allowed, period changes are discrete.
- Emit `clock[]`, and emit `events[]` for score changes (goals) and period boundaries.
- Lookup API: `gt_from_clock(period, "4:31")` and `clock_from_gt(gt)`.

**Accept:** pano t=600 → P1 7:09, 1–1. Goals found match the final score. Clock read accuracy ≥ 98% on 200 hand-labeled samples.

### 7.4 Rink calibration (`rink calibrate <rink_id>`), one-time per rink

- `seed_ui` shows a pano frame. The user clicks ≥ 15 named landmarks from a guided list, and draws the ice, bench, and penalty-box polygons and the scoreboard ROI.
- Fit the TPS mapping and report the residual.

**Accept:** median held-out error < 2 ft. A rink-diagram overlay rendered back onto the pano lines up visually.

### 7.5 Detection and tracking (`rink track`)

- **Detector:** person detector on the pano proxy using **tiled inference** (e.g. 3×2 tiles with overlap), restricted to the `ice` polygon plus a bench margin. Default model is **RF-DETR** (Apache-2.0). Avoid Ultralytics/YOLO weights (AGPL-3.0) unless Michael explicitly accepts that license.
- **Multi-object tracker:** ByteTrack (MIT) on detections at full 30 fps. Store all tracklets in `detections.parquet`. Many short tracklets are fine.
- **Team color:** cluster jersey color per tracklet (k=3: home, away, refs) to cut down the POI candidate set.

### 7.6 POI identification (`rink seed`, then `rink track`)

- `rink seed` opens `seed_ui` at the first face-off of each period, found from scoreboard events. The user clicks the POI. Each click is stored as a `seed` constraint.
- **Association:** from each seed, follow tracklets forward and backward. At tracklet breaks, choose the next tracklet by a combined score: appearance embedding similarity, motion continuity, team color, and bench-polygon logic (a player who enters the bench is `absent` until a tracklet leaves the same bench).
- **SAM 2 propagation** (Apache-2.0) as a fallback through crowds: if association confidence is below threshold, run SAM 2 video propagation from the last confident box over a short window (≤ 10 s) to bridge the gap.
- **Constraint solver:** the resolved track must pass through every `seed` and `anchor`, must be empty in `absent` spans, and must exclude `reject` spans. Re-solving after an edit only recomputes the affected span (from the previous to the next constraint).
- **Confidence:** a per-frame score in [0,1]. Generate `issues[]` for (a) confidence < 0.5 for > 1 s, (b) suspected ID swap (appearance discontinuity or position jump > 15 ft in 0.2 s), (c) gaps on ice not explained by a bench polygon, (d) ambiguous shift boundaries.

**Accept (reference game):**
- After seeding (≤ 4 clicks), ≥ 80% of POI on-ice time is auto-tracked with confidence ≥ 0.5.
- The issue queue has ≤ 40 items.
- A single re-seed fixes a 30 s span in ≤ 10 s of compute.
- After a full correction session, the resolved track covers ≥ 98% of on-ice time.

### 7.7 Shifts (`rink shifts`)

- State machine on the resolved POI track: `on_ice` / `bench` / `penalty_box` / `unknown`, with 1.5 s hysteresis.
- A shift is one contiguous `on_ice` span of at least 5 s. Store period, length, and zone time per shift (from rinkmap).
- The user can confirm, split, merge, or drag boundaries. Edited shifts get `status: edited` and are never recomputed.

**Accept:** auto shift boundaries are within ±3 s of hand-marked truth for ≥ 90% of shifts in the reference game.

### 7.8 Follow-cam (`rink followcam`)

- A virtual camera on the pano: a 16:9 crop centered on the POI, using a critically damped spring for smoothing (no jitter). Zoom tightens when the POI is isolated and widens when there's action within ~25 ft. Lead the crop slightly in the direction of motion.
- During `absent` spans, hold a wide shot of the bench or fall back to a full-ice view.
- Output `derived/followcam.mp4` at 1920×1080, frame-aligned to `gt`, plus a `followcam.kva` carrying the same keyframes and tags.

**Accept:** no crop jump > 5% of frame width between consecutive frames. The POI stays inside the central 60% of the crop for ≥ 95% of tracked frames.

### 7.9 KVA I/O (Phase 1 correction path, no C# changes)

**Writer** (`game.json` → KVA, one file per video: pano proxy, tracked proxy, follow-cam):
- Keyframes:
  - `P1 7:09 — GOAL (1–1)` for events.
  - `SH07 ▶ 7:12 (47s)` at each shift start.
  - `#gap_control W` for tags, with the note in comments.
- A POI track as a `DrawingTrack` with `TrackPointList` (pano proxy only).
- A spotlight on the POI at tag keyframes.
- Time units: KVA uses video timestamps. Derive them from `AverageTimeStampsPerFrame` / `FirstTimeStamp` exactly as `MetadataImporterSports2D.cs` does (`timestamp = FirstTimeStamp + frameIndex * AverageTimeStampsPerFrame`).
- **Process:** first save a reference KVA from stock Kinovea on the proxy, with one keyframe, one track, and one spotlight. Commit it as a golden fixture and make the writer's output structurally identical. Don't guess the schema; follow `Metadata/Serialization/MetadataSerializer.cs` and `KeyframeSerializer.cs`.

**Reader / round-trip** (`rink sync-back <game> <file.kva>`). The user edits in stock Kinovea using these conventions, which the reader turns into constraints and tags:

| In Kinovea the user… | Becomes |
|---|---|
| adds a keyframe titled `SEED` with a Cross Mark on the POI | `seed` constraint |
| adds a keyframe titled `ANCHOR` with a Cross Mark | `anchor` constraint |
| adds keyframes `OFF` … `ON` | `absent` span |
| adds keyframes `BAD` … `OK` | `reject` span |
| adds a keyframe titled `#<code> <G\|W\|F>` | tag (note from comments) |
| edits a `SH..` keyframe title to `SH07 SPLIT` / `SH07 MERGE` | shift edit |
| draws arrows/text/etc. on any keyframe | kept as telestration in `annotations/master.kva` |

- **Accept:** a round trip (write → edit in Kinovea → sync-back → rebuild → write) preserves all human edits and telestration with zero loss, verified by a golden test.
- **Launch:** `scripts/launch-review.ps1 <game>` runs `Kinovea.exe -video <pano_full.mp4> -video2 <trk_full.mp4>` (both options exist in `Kinovea.Services/LaunchSettings/CommandLine/CommandLineArgumentManager.cs`). Verify that Kinovea auto-loads a same-named `.kva` beside each video. If it doesn't, document the File → Load annotations step.

### 7.10 Kinovea-Rink fork (Phase 2)

Base: `github.com/Kinovea/Kinovea` (C#, .NET Framework 4.8 WinForms, C++/CLI FFmpeg module, GPL-2.0). Build with Visual Studio 2022 including .NET 4.8 targeting and C++/CLI workloads, opening `Kinovea.VS2019.sln`. Keep the fork rebasable: put new code in new files under `Kinovea.ScreenManager/Rink/`, with minimal hooks into existing classes.

New features:

1. **Rink Panel** (docked in `PlayerScreen`): talks to `rink serve` over HTTP.
   - **Issue queue:** `N`/`P` to jump between issues. Each issue shows its type, span, and a thumbnail.
   - **Confidence strip** under the timeline, colored by confidence, with shift spans and tag ticks.
   - **Click-to-fix:** `S` + click places a seed. `A` + click places an anchor. `O`/`I` sets absent from/to. `X` rejects the current span. Each fix POSTs to the API, the engine re-solves the span, and the panel refreshes the track. Target round trip ≤ 10 s for a 30 s span, with a progress indicator.
   - **Shift list:** click to jump. Buttons to confirm, split at the playhead, or merge with the next shift.
   - **Tag pad:** hotkeys from `tags.yaml`. Press a tag key, then `G`/`W`/`F`. The tag covers the playhead ±3 s by default, and `[` `]` adjust the span.
   - **Game-clock jump:** type `P2 4:31`.
2. **Follow viewport:** a toggle that auto-pans and zooms the main viewport to the resolved POI track, using the same smoothing as the follow-cam. Extend `ViewportManipulator.cs`/`ImageTransform` rather than rewriting them.
3. **PiP:** a full-ice minimap inset with the POI dot while zoomed, either from the rinkmap diagram or a scaled pano.
4. **Auto-sync dual screen:** open pano and tracked with the sync offset from the API applied, so the user never sets sync points by hand.
5. **Review mode:** a playlist from a tag filter (default: 2 `good` + 1 `work_on` + the current focus item, capped at 5 clips). Playback auto-pauses at each annotated keyframe and continues on Space. Full screen with a minimal UI.
6. **Reset:** layer toggles for "Auto overlays", "My annotations", and "Coach notes", plus "Clear view" that hides everything without deleting it.

**Engine API (`rink serve`, 127.0.0.1 only):**

```
GET  /games/{id}                         → game.json summary
GET  /games/{id}/track?from=&to=         → resolved POI samples (gt, x, y, conf)
GET  /games/{id}/issues                  → open issues
POST /games/{id}/constraints             {type, gt|gt_from/gt_to, xy?}   → 202 + job id
GET  /jobs/{job}                          → status/progress
POST /games/{id}/tags   PATCH/DELETE /games/{id}/tags/{tag}
POST /games/{id}/shifts/{sh}:split|merge|confirm
GET  /games/{id}/sync                     PUT /games/{id}/sync   (human override)
GET  /games/{id}/clock?gt=  |  ?period=&clock=
```

### 7.11 Publish and reports (`rink publish`, Phase 3)

- Regenerate all KVAs, the follow-cam, and the playlists.
- **Game report (HTML):**
  - Time on ice in total and per period, shift count and average shift length.
  - Zone time (O/N/D), and a heat map on the rink diagram.
  - Tag counts by code and rating.
  - Progress against focus items.
- **Season view:** the same metrics across all `games/*`, with focus-item trend lines.
- **Reel export:** render a playlist to MP4 with annotations burned in. Use Kinovea's exporter in the fork (`Exporters/Video`) or our own renderer from KVA.

---

## 8. Milestones (build in order; each ends with its acceptance tests green)

| # | Milestone | Scope | Exit criteria |
|---|---|---|---|
| **M0** | Spike and setup | `scripts/setup.ps1` (uv, CUDA check, ffmpeg with NVENC, VS build tools). Build stock Kinovea from source. Open the reference proxies. Save the golden KVA. `rink doctor`. | Kinovea builds and runs from the fork. GPU is visible to torch. Golden KVA committed. |
| **M1** | Ingest + sync + scoreboard | §7.1–7.3. `game.json` v1 with edit log. | §7.1–7.3 accept on the reference game. `launch-review.ps1` opens both feeds with period and goal keyframes. |
| **M2** | Rink calibration | §7.4 for Chisago Lakes Main. | Residual < 2 ft. Overlay check image saved. |
| **M3** | POI tracking + issues + shifts | §7.5–7.7, batch only. | §7.5–7.7 accept, measured against hand labels (label 10 min of the reference game first, using the `seed_ui` labeling mode). |
| **M4** | KVA round-trip correction | §7.9 writer and reader. **First usable version:** the full desk session works in stock Kinovea. | Round-trip golden test passes. Michael completes one real correction session. |
| **M5** | Follow-cam | §7.8 | §7.8 accept. Follow-cam opens in Kinovea with tags. |
| **M6** | Kinovea-Rink panel + API | §7.10 items 1, 4, 6 and the API. | Fix-loop ≤ 10 s. Issue queue and tag pad fully keyboard-driven. |
| **M7** | Follow viewport, PiP, review mode | §7.10 items 2, 3, 5 | Review a 5-clip playlist end to end with no mouse. |
| **M8** | Reports, season view, reels | §7.11 | Report generated for the reference game. Reel MP4 exports. |

**Performance budget (RTX 4080 SUPER, 60-minute game). These are targets to measure, not guarantees:**

| Stage | Target |
|---|---|
| Ingest + proxies | ≤ 15 min |
| Scoreboard | ≤ 5 min |
| Detection + tracking | ≤ 45 min |
| Follow-cam render | ≤ 10 min |

Report measured times in `rink doctor --bench`. If detection blows the budget, first lower the detector input size and detect every 2nd frame with tracker interpolation.

---

## 9. Risks and mitigations

| Risk | Mitigation |
|---|---|
| POI ID swaps in crowds (similar jerseys, 70 px players) | Constraints-first design: seeds, anchors, and rejects plus a span-local re-solve. SAM 2 bridging. Team-color filter. Bench logic. Measure clicks per fix. |
| Kinovea sluggish on 60-minute 4K files | NVENC proxies with 1 s GOP. Fall back to per-period proxies mapped through `gt`. Measure in M0. |
| KVA schema drift or subtle timestamp bugs | Golden files from real Kinovea saves, round-trip tests, timestamps computed exactly as the Sports2D importer does. |
| Scoreboard misreads (glare, LEDs between refreshes) | Monotonic smoothing, confidence, human correction via game-clock events. |
| Pano distortion breaks zone/heat-map math | TPS calibration with a residual gate. Metrics show "approximate". |
| Tracked feed can't be mapped to the rink (moving camera) | Out of scope for v1. Tracked feed is synced viewing only. Stretch: per-frame rink registration for jersey-number confirmation. |
| Other rinks and LiveBarn format changes | Per-rink calibration file. Feed classification by probe. `rink doctor` validates inputs. |
| Kinovea upstream changes | Fork as a submodule. All new code in `Rink/`. Rebase quarterly. |

---

## 10. Licensing

- **Kinovea is GPL-2.0.** Private use on Michael's PC has no obligations. If the fork is ever given to anyone else (other parents, the team), its source must be offered under GPL-2.0.
- The engine is a separate program talking over files and HTTP. Keep it that way; don't link ML code into the fork.
- **Model and library licenses.** Prefer permissive licenses: RF-DETR (Apache-2.0), ByteTrack (MIT), SAM 2 (Apache-2.0), PARSeq (Apache-2.0), supervision (MIT). **Verify each license at install time** and record it in `THIRD_PARTY.md`. Don't use Ultralytics (AGPL-3.0) without sign-off.
- **Privacy.** Footage contains minors. Everything stays local. No cloud APIs, no telemetry, no uploads. Exports are made on explicit user action only.

---

## 11. Open questions for Michael (defaults in brackets; proceed with the default if unanswered)

1. Son's jersey number and team color for this game? [unknown; seed by click only]
2. Proxies: keep them permanently, or delete after review to save disk (~3–5 GB per game)? [keep the last 5 games]
3. Where do games live? [`C:\Users\Micha\Videos\Hockey\<game folder>` as the source; `rinkreview\games\` for game.json and derived files]
4. Tag list: edit `config/tags.yaml` before M4? [use defaults]
5. Will anyone besides Michael use the fork? (Triggers the GPL source-sharing step.) [no]
