# Changelog

## 2026-12-07: M1 engine skeleton (built in the cloud, not yet run on Shockwave)

Done and unit-tested on synthetic LiveBarn-shaped files (real resolutions, game-like audio):
- `rink.model`: pydantic `game.json` v1, `GameStore` with append-only `edit_log.jsonl`, undo, and
  human-data protection (engine can't rewrite/delete constraints, focus, `by: human` items, confirmed/edited shifts).
- `rink ingest`: probe, classify by resolution, chunk order, sha1 of first MB, amf0 timestamps to
  `derived/diagnostics.json` (diagnostics only), remux with regenerated timestamps, sync, proxies.
- Proxies: one concatenated proxy per feed, constant 30 fps, keyframe every 30 frames, faststart,
  `h264_nvenc` (libx264 fallback). Chunk overlaps are trimmed; `proxies[].segments` keep the exact
  proxy-time ↔ source-time mapping, so a gap at a seam can't skew `gt`.
- `rink sync`: 4 kHz mono, 10 ms envelope, FFT cross-correlation, 3 windows per chunk pair, median,
  ±0.1 s agreement check, sub-bin peak refinement. Seams measured by correlating across the chunk
  boundary when chunks overlap; otherwise flagged "assumed contiguous" as a `sync` issue.
  Synthetic 6.88 s fixture recovered to within 0.01 s through AAC encode → remux → decode.
- `rink scoreboard`: ROI crop at 1 Hz → seven-segment classification → smoothing (persistent period
  changes, monotonic clock within a period with jump confirmation, persistent score changes) →
  `clock[]`, `goal` / `period_start` / `period_end` events. Human events are kept on re-run.
  `rink clock --gt 600` and `rink clock --at "P2 4:31"` lookups.
- `rink scoreboard-calibrate`: finds digit boxes on a real frame and stores them in `rinks/<id>.json`.
- `rink doctor [--bench]`, `rink undo`, `rink sync-override`.
- `scripts/setup.ps1` (M0), `scripts/launch-review.ps1`.

Findings worth knowing:
- **Sync sign.** With `gt = source_t + offset`, SPEC §2's measurement (pano_t = tracked_t − 6.88)
  means `trk_1.offset = −6.88`. CLAUDE.md's "gt = tracked_t + 6.88" and the `+6.88` in the §5.1
  example have the sign flipped. The scoreboard check agrees with −6.88: tracked 592 → gt 585.12,
  about 15 s before pano 600 (7:09), so ~7:24 ≈ the 7:23 read on the tracked feed.
- **Remux shifts time by the AAC priming.** Regenerating timestamps drops the mp4 edit list, so in the
  remux audio starts at 0 and video at ~0.128 s. Each source stores `remux_v0`; all analysis converts
  back to source time (first video frame = 0), and proxies trim audio and video at the same instant.
  Plain `ffmpeg -ss` on such files lands ~0.13 s off; audio decode uses `-copyts` + `atrim` instead.

Not done yet (M1 exit needs Shockwave):
- Run ingest + scoreboard on the reference game; `engine/tests/test_reference.py` holds the acceptance
  checks (6.88 s, P1 7:09 1–1 at t=600, proxy durations, goals = final score).
- Scoreboard digit boxes for Chisago Lakes Main (`rink scoreboard-calibrate`).
- Period/goal keyframes in KVA: waits on the golden KVA saved from real Kinovea (M0), per CLAUDE.md.
- Tracked-feed scoreboard verification: the tracked camera moves, so there's no fixed ROI. For now the
  check is done through the pano clock.
- Clock-read accuracy on 200 hand-labelled samples; OCR fallback.
- Timings vs the §8 budget: none measured yet (`rink doctor --bench` after the first real run).
