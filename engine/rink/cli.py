"""``rink`` command line."""
from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Optional

import typer

from . import paths
from .model.editlog import GameStore

app = typer.Typer(add_completion=False, help="RinkReview engine", no_args_is_help=True)


def _store(game: str) -> GameStore:
    d = Path(game)
    if not (d / "game.json").exists():
        d = paths.game_dir(game)
    if not (d / "game.json").exists():
        raise typer.BadParameter(f"no game.json for {game!r} (looked in {d})")
    return GameStore(d)


def _echo(msg: str) -> None:
    typer.echo(msg)


@app.callback()
def _main(verbose: bool = typer.Option(False, "--verbose", "-v")) -> None:
    logging.basicConfig(level=logging.DEBUG if verbose else logging.WARNING, format="%(levelname)s %(message)s")


@app.command()
def doctor(bench: bool = typer.Option(False, "--bench", help="Show measured stage timings against the budget")) -> None:
    """Check ffmpeg/NVENC, CUDA, Kinovea and the repo layout."""
    from .doctor import bench_report, run_checks

    bad = 0
    for c in run_checks():
        mark = "OK  " if c.ok else ("FAIL" if c.required else "warn")
        bad += (not c.ok) and c.required
        typer.echo(f"[{mark}] {c.name:12s} {c.detail}")
    if bench:
        rows = bench_report()
        if not rows:
            typer.echo("no timings yet (run rink ingest / rink scoreboard first)")
        for r in rows:
            typer.echo(f"{r['game']:32s} {r['stage']:11s} {r['seconds']:>7} s  budget {r['budget']} s  "
                       f"{'ok' if r['within'] else 'OVER'}")
    raise typer.Exit(1 if bad else 0)


@app.command()
def ingest(src_folder: Path = typer.Argument(..., exists=True, file_okay=False),
           game_id: Optional[str] = typer.Option(None, "--game-id"),
           rink_id: Optional[str] = typer.Option(None, "--rink-id"),
           encoder: str = typer.Option("auto", help="auto | h264_nvenc | libx264"),
           no_proxies: bool = typer.Option(False, "--no-proxies"),
           no_sync: bool = typer.Option(False, "--no-sync")) -> None:
    """Probe, remux, sync and build proxies for one game folder. Source files are never modified."""
    from .pipeline import ingest as run

    st = run(src_folder, game_id, encoder=encoder, proxies=not no_proxies, do_sync=not no_sync,
             rink_id=rink_id, progress=_echo)
    _print_sync(st)


def _print_sync(st: GameStore) -> None:
    for e in st.doc.get("sync", {}).get("map", []):
        typer.echo(f"  {e['source']:7s} offset {e['offset']:+9.3f} s  conf {e.get('confidence')}  {e.get('method')}")
    for s in st.doc.get("sync", {}).get("seams", []):
        typer.echo(f"  seam {s.get('from')}->{s.get('to')}: gap {s.get('gap'):+.3f} s ({s.get('method')})")
    for i in st.doc.get("issues", []):
        if i["status"] == "open":
            typer.echo(f"  ISSUE {i['id']} {i['kind']}: {i.get('detail', {}).get('msg', '')}")


@app.command()
def sync(game: str) -> None:
    """(Re)compute audio sync offsets for a game."""
    from .pipeline import sync as run

    st = _store(game)
    run(st, progress=_echo)
    _print_sync(st)


@app.command("sync-override")
def sync_override(game: str, source: str, offset: float) -> None:
    """Set a human sync offset for one source (gt = source_t + offset)."""
    st = _store(game)
    ov = dict(st.doc.get("sync", {}).get("human_override") or {})
    ov[source] = offset
    st.set("sync.human_override", ov, actor="human")
    typer.echo(f"{source}: offset overridden to {offset:+.3f} s")


@app.command()
def proxies(game: str, encoder: str = typer.Option("auto")) -> None:
    """Rebuild the scrub proxies."""
    from .pipeline import build_proxies

    build_proxies(_store(game), encoder=encoder, progress=_echo)


@app.command()
def scoreboard(game: str, hwaccel: bool = typer.Option(False, help="Decode with CUDA"),
               limit: Optional[float] = typer.Option(None, help="Only read the first N seconds of each chunk")) -> None:
    """Read the scoreboard at 1 Hz into clock[] and goal/period events."""
    from .pipeline import scoreboard as run

    tl = run(_store(game), progress=_echo, hwaccel=hwaccel, limit_s=limit)
    typer.echo(f"{len(tl.samples)} samples, {tl.rejected} rejected reads, {len(tl.events)} events")
    for e in tl.events:
        typer.echo(f"  {e['gt']:8.1f}  {e['type']:16s} {e['detail']}")


@app.command("scoreboard-calibrate")
def scoreboard_calibrate(game: str, t: float = typer.Option(600.0, help="pano_1 time to grab"),
                         assign: Optional[str] = typer.Option(None, help='e.g. "clock=_,2,3,4 period=6 home=0,1 away=7"')) -> None:
    """Find scoreboard digit boxes on a pano frame and store them in the rink file."""
    from .pipeline import _media, load_rink
    from .scoreboard import calibrate as cal
    from .scoreboard.reader import format_clock

    st = _store(game)
    rink, _ = load_rink(st)
    src = next(s for s in st.doc["sources"] if s["id"] == "pano_1")
    roi = cal.grab_roi(_media(st, src), t, tuple(rink["scoreboard"]["roi"]))
    boxes = cal.find_digit_boxes(roi)
    out = st.dir / "derived" / "scoreboard_calib"
    cal.write_debug(out, roi, boxes)
    typer.echo(f"{len(boxes)} candidate digit boxes (see {out / 'overlay.png'}):")
    for i, b in enumerate(boxes):
        typer.echo(f"  {i:2d}: x={b[0]} y={b[1]} w={b[2]} h={b[3]}")
    if assign:
        from . import paths

        rpath = paths.repo_root() / st.doc["calibration_ref"]
        rink = cal.save_fields(rpath, cal.parse_assign(assign, boxes))
        r = cal.check(roi, rink)
        typer.echo(f"saved to {rpath}. Reads: P{r.period} "
                   f"{format_clock(r.clock_s) if r.clock_s is not None else '?'} {r.home}-{r.away} (conf {r.conf:.2f})")


@app.command()
def clock(game: str, gt: Optional[float] = typer.Option(None), at: Optional[str] = typer.Option(None, help="e.g. 'P2 4:31'")) -> None:
    """Look up game clock at a gt, or the gt of a game-clock reading."""
    from .scoreboard.reader import clock_from_gt, gt_from_clock, parse_period_clock

    samples = _store(game).doc.get("clock", [])
    if gt is not None:
        typer.echo(json.dumps(clock_from_gt(samples, gt)))
    if at:
        p, c = parse_period_clock(at)
        typer.echo(json.dumps({"period": p, "clock": c, "gt": gt_from_clock(samples, p, c)}))


@app.command()
def ui() -> None:
    """Open the RinkReview desktop window."""
    from .gui import main

    main()


@app.command()
def undo(game: str) -> None:
    """Undo the last change to game.json (logged)."""
    e = _store(game).undo()
    typer.echo("nothing to undo" if e is None else f"undid #{e['seq']} {e['op']} {e['path']} {e.get('id') or ''}")


if __name__ == "__main__":
    app()
