# CLAUDE.md — RinkReview

Read `SPEC.md` before doing anything. Work milestone by milestone (§8) and don't start the next milestone until the current one's acceptance tests pass.

## Ground rules
- `game.json` is the single source of truth. Everything in `games/*/derived/` must be regenerable by `rink rebuild`.
- **Never rewrite or delete human data:** constraints, human-sourced tags/events, shift edits, focus items. The engine reads them; it does not "fix" them.
- Every mutation of `game.json` goes through `rink.model` and appends to `edit_log.jsonl`.
- Never modify source videos. Read them, remux and proxy into `derived/`.
- Local only: no network calls at runtime, no telemetry, no cloud models. The footage shows minors.
- Kinovea fork: new code goes in `kinovea-rink/Kinovea.ScreenManager/Rink/`. Keep edits to upstream files minimal and marked `// RINK:` so rebases stay easy.
- Don't hand-write the KVA schema. Match the golden KVA files saved from real Kinovea (`engine/tests/fixtures/golden/*.kva`) and the serializers in `Kinovea.ScreenManager/Metadata/Serialization/`.
- Check every new dependency's license, add it to `THIRD_PARTY.md`, and get sign-off before using anything AGPL/GPL-3 in the engine.

## Environment
- Windows 11 x64, RTX 4080 SUPER 16 GB, 32 GB RAM. PowerShell scripts in `scripts/`.
- Python 3.11 via `uv`. Torch with CUDA. ffmpeg build with `h264_nvenc`.
- Kinovea: Visual Studio 2022 with .NET Framework 4.8 targeting pack and C++/CLI. Solution `kinovea-rink/Kinovea.VS2019.sln`.

## Commands
```
uv run rink doctor [--bench]
uv run rink ingest "C:\Users\Micha\Videos\Hockey\NR SQC 120626" --game-id 2026-12-06_chisago_main
uv run rink calibrate chisago_lakes_main
uv run rink seed <game> ; uv run rink track <game> ; uv run rink shifts <game>
uv run rink kva <game> ; uv run rink sync-back <game> <file.kva>
uv run rink followcam <game> ; uv run rink publish <game> ; uv run rink rebuild <game>
uv run rink serve                       # 127.0.0.1:8765
uv run pytest engine/tests
scripts\launch-review.ps1 <game>
```

## Reference fixtures (from SPEC §2)
- Chunk 1 sync: gt = tracked_t + 6.88 s (± 0.10). Filename timestamps are wrong for sync; don't use them.
- Pano t=600.0 → scoreboard P1 7:09, 1–1. Tracked t=592.0 → 7:23.
- Feed type by resolution: 3840×1536 = pano, 1920×1080 = tracked.
- Cut short test clips (≤ 20 s) from the reference game into `engine/tests/fixtures/`. Never commit the full videos.

## Definition of done (per milestone)
Acceptance tests in SPEC pass. `rink doctor` is clean. Short notes added to `docs/CHANGELOG.md`, including measured timings against the §8 performance budget.
