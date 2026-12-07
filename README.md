# RinkReview

Youth-hockey video review: a Python `rink` engine that pre-processes LiveBarn game video, plus a Kinovea fork for
correction, tagging and review. Read `SPEC.md` and `CLAUDE.md` first. Footage shows minors: everything runs locally.

```
powershell -ExecutionPolicy Bypass -File scripts\setup.ps1          # M0 (add -Kinovea to build Kinovea, -Gpu for torch)
uv run rink doctor
uv run rink ingest "C:\Users\Micha\Videos\Hockey\NR SQC 120626" --game-id 2026-12-06_chisago_main
uv run rink scoreboard-calibrate 2026-12-06_chisago_main --t 600   # once per rink
uv run rink scoreboard 2026-12-06_chisago_main
uv run rink clock 2026-12-06_chisago_main --gt 600
uv run pytest engine/tests
```

Status: see `docs/CHANGELOG.md`.
