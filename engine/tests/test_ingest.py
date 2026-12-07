"""End-to-end ingest on synthetic LiveBarn-shaped files (real resolutions, flat video, game-like audio)."""
import json
import subprocess

import numpy as np
import pytest

from conftest import RATE, bursty_audio, needs_ffmpeg, write_av
from rink import pipeline, timebase
from rink.ingest import probe as probe_mod

pytestmark = needs_ffmpeg

CH = 40.0          # chunk length (real: ~1801 s)
OVERLAP = 12.0     # pano chunk 2 starts 12 s before chunk 1 ends
TRK = -6.88        # gt = tracked_t - 6.88


@pytest.fixture(scope="module")
def game_folder(tmp_path_factory):
    d = tmp_path_factory.mktemp("NR SQC 120626")
    base = bursty_audio(120, seed=5)
    lead = 10.0  # base time of pano chunk 1 t=0
    rng = np.random.default_rng(9)

    def cut(t0, dur, noisy=False):
        x = base[int(t0 * RATE): int((t0 + dur) * RATE)].copy()
        if noisy:
            x = (x + rng.normal(0, 0.02, len(x))).astype(np.float32) * 0.8
        return x

    p2_start = lead + CH - OVERLAP
    # Filenames deliberately carry the "wrong" +8 s tracked timestamps, like the real files.
    write_av(d / "Chisago_Lakes_Arena_Main_Rink_2026-12-06T165945.mp4", cut(lead, CH), (3840, 1536))
    write_av(d / "Chisago_Lakes_Arena_Main_Rink_2026-12-06T165953.mp4", cut(lead + TRK, CH, True), (1920, 1080))
    write_av(d / "Chisago_Lakes_Arena_Main_Rink_2026-12-06T172946.mp4", cut(p2_start, CH), (3840, 1536))
    write_av(d / "Chisago_Lakes_Arena_Main_Rink_2026-12-06T172954.mp4", cut(p2_start + TRK, CH, True), (1920, 1080))
    return d


@pytest.fixture(scope="module")
def ingested(game_folder, tmp_path_factory):
    games = tmp_path_factory.mktemp("games")
    before = {p.name: p.stat().st_mtime_ns for p in game_folder.iterdir()}
    st = pipeline.ingest(game_folder, "2026-12-06_chisago_main", games_root=games, encoder="libx264")
    after = {p.name: p.stat().st_mtime_ns for p in game_folder.iterdir()}
    return st, before, after


def test_sources_classified_by_resolution(ingested):
    st, *_ = ingested
    feeds = {s["id"]: (s["feed"], s["chunk"]) for s in st.doc["sources"]}
    assert feeds == {"pano_1": ("pano", 1), "pano_2": ("pano", 2), "trk_1": ("tracked", 1), "trk_2": ("tracked", 2)}
    assert st.doc["meta"]["rink_id"] == "chisago_lakes_main"
    assert st.doc["calibration_ref"] == "rinks/chisago_lakes_main.json"


def test_source_files_untouched(ingested):
    _, before, after = ingested
    assert before == after


def test_sync_offsets(ingested):
    st, *_ = ingested
    off = {e["source"]: e["offset"] for e in st.doc["sync"]["map"]}
    assert off["pano_1"] == 0.0
    assert off["trk_1"] == pytest.approx(TRK, abs=0.10)          # the 6.88 s fixture
    assert off["pano_2"] == pytest.approx(CH - OVERLAP, abs=0.05)
    assert off["trk_2"] == pytest.approx(CH - OVERLAP + TRK, abs=0.10)  # computed independently
    seam = next(s for s in st.doc["sync"]["seams"] if s["feed"] == "pano")
    assert seam["gap"] == pytest.approx(-OVERLAP, abs=0.05)


def test_proxies_match_sources_plus_seam(ingested):
    st, *_ = ingested
    by = {p["feed"]: p for p in st.doc["proxies"]}
    pano = by["pano"]
    assert (pano["width"], pano["height"]) == (3840, 1536)
    expected = 2 * CH - OVERLAP
    assert pano["duration"] == pytest.approx(expected, abs=1 / 30 + 0.05)
    assert pano["segments"][1]["source_in"] == pytest.approx(OVERLAP, abs=0.05)
    # keyframe every 30 frames, constant 30 fps
    out = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-skip_frame", "nokey", "-show_entries",
                          "frame=pts_time", "-of", "csv=p=0", str(st.dir / pano["path"])], capture_output=True, text=True).stdout
    keys = [float(x.strip(",")) for x in out.split() if x.strip(",")]
    gaps = np.diff(keys)
    assert np.allclose(gaps, 1.0, atol=0.04), gaps[:10]
    pr = probe_mod.probe(st.dir / pano["path"])
    assert pr.fps == pytest.approx(30.0)


def test_timebase_round_trip(ingested):
    st, *_ = ingested
    g = st.game
    # a gt inside pano chunk 2 maps to the proxy and back
    gt = 50.0
    pt = timebase.proxy_t_from_gt(g, "pano", gt)
    assert timebase.gt_from_proxy(g, "pano", pt) == pytest.approx(gt)
    assert timebase.source_at_gt(g, "pano", gt)[0] == "pano_2"
    assert timebase.source_at_gt(g, "tracked", 0.5)[0] == "trk_1"


def test_edit_log_and_diagnostics(ingested):
    st, *_ = ingested
    ops = [e["op"] for e in st.log_entries()]
    assert ops[0] == "create" and "set" in ops
    assert (st.dir / "derived" / "diagnostics.json").exists()
    t = json.loads((st.dir / "derived" / "timings_ingest.json").read_text())
    assert t["total"] > 0
