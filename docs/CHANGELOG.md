# Changelog

## 2026-12-07: desktop window (RinkReview.exe)

- `rink.gui` (tkinter) + `rink.ui_model`: games list, New game… (pick the LiveBarn folder → ingest), Read
  scoreboard, Re-sync, Rebuild videos, Adjust tracked sync (human override, undoable), Undo last change,
  Open in Kinovea (pano + tracked proxies), Open folder, Check setup, and "Find a moment" (`P2 4:31` or a
  game time → period clock and position in each review video). Long steps run in the background with a log.
- `scripts/build-exe.ps1` builds `dist\RinkReview\RinkReview.exe` with PyInstaller and adds a Desktop shortcut.
  The exe finds the repo it sits in, so keep it inside the repo folder. Also `uv run rink ui`.

## 2026-12-07: M0 setup + M1 run on Shockwave

Reference game `2026-12-06_chisago_main`: `pytest -m reference` 6/6 pass, unit tests 40 pass, `rink doctor` clean.

| Stage | Measured | Budget |
|---|---|---|
| Ingest + proxies | 994 s (16.6 min): probe 0.3, remux 6.8, sync 1.4, proxies 981.9 | ≤ 15 min (over by ~1.6 min) |
| Scoreboard (2 chunks, 1 Hz) | 75 s | ≤ 5 min |

- Sync: `trk_1` −6.930 s (3 windows agree within 1.3 ms, peak/mean 27.5), `trk_2` +1793.338 s.
  Tracked seam −0.006 s. Pano seam still "assumed contiguous" (peak 4.95); the clock was stopped at
  6:03 across it, so the scoreboard can't confirm it either.
- Scoreboard: P1 7:09 1–1 at gt 600; three 12:00 periods; 15 goals, final 5–10 (guest reaches 10).

Fixes:
- `probe`: media duration = longest audio/video stream. The container duration includes the amf0 data
  track (tracked files: +0.73 s), which made the tracked seam look like a 0.645 s overlap and
  mis-trimmed `trk_2` (segment mapping off by ~0.73 s).
- Proxies: `fps` again after `concat` (a segment one frame shorter than its audio left a one-frame hole
  at the seam); pano and tracked proxies encode in parallel (two NVENC engines): 1443 s → 982 s.
- Scoreboard crop: convert to bgr24 *before* cropping. Cropping yuv420p rounds the odd 173 px ROI to
  172 px, so the fixed-size raw reads drifted a row per frame (garbage reads in a 172 s cycle).
- Scoreboard sampling: `fps=1` hands slot i the last frame in [i−0.5, i+0.5), so samples were ~0.45 s
  late; pts are shifted so slot i is the frame at/before i.
- Scoreboard reading: bright-floor binarization (Otsu alone lit the lettering and clock frame);
  box finder sizes cells per digit size (lone "1" blobs grown from a wider digit or the 0.78 ratio);
  glyph variants (this board's 9 has no bottom bar, plus 6 without top, 7 with f); slightly wider side
  sampling strips for small digits. Rink file: clock `_,7,0,9`, two-digit home/away, period box nudged 2 px.
- `setup.ps1`: picks the VS install with the .NET 4.8 targeting pack (VS 18 Build Tools won `-latest`);
  fetches Kinovea's pinned FFmpeg dependency (upstream `Refs\get-dependencies.ps1` URL + SHA256, extracted
  with Windows `tar`, no 7-Zip); restores packages.config NuGet packages. Kinovea builds:
  `kinovea-rink\Kinovea\bin\x64\Release\Kinovea.exe`. The vswhere C++/CLI check is a false negative here.

Findings:
- Sources are VFR: nominal 30 fps with ~1 frame in 6 missing (~25 fps average). Proxies at 30 fps CFR fill them.
- SPEC §2's pano chunk 2 duration (1801.49 s) is 1799.90 s on disk.
- Pre-game: the board shows a warm-up clock, so `period_start` P1 lands at gt 6 (clock 1:21); P1 really
  starts near gt ~190.
- Last-minute display isn't read: P2/P3 `period_end` are stamped at clock 1:00 and reads drop under a
  minute (likely a seconds.tenths format). Needs an alternate layout for the clock field.
- `pano_full.mp4` is 7.1 GB, `trk_full.mp4` 3.6 GB.
- `uv sync` (setup without `-Gpu`) removes the pip-installed CUDA torch; rerun with `-Gpu`.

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
