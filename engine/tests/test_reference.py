"""M1 acceptance on the real reference game. Runs only on Shockwave, after:

    uv run rink ingest "C:\\Users\\Micha\\Videos\\Hockey\\NR SQC 120626" --game-id 2026-12-06_chisago_main
    uv run rink scoreboard 2026-12-06_chisago_main
    $env:RINK_REF_GAME = "games\\2026-12-06_chisago_main"; uv run pytest engine/tests -m reference

Skipped everywhere else. Never copy the reference videos into the repo.
"""
import os
from pathlib import Path

import pytest

from rink.model import GameStore
from rink.scoreboard.reader import clock_from_gt

REF = os.environ.get("RINK_REF_GAME")
pytestmark = [pytest.mark.reference, pytest.mark.skipif(not REF, reason="RINK_REF_GAME not set")]


@pytest.fixture(scope="module")
def game():
    return GameStore(Path(REF))


def test_chunk1_offset_6_88(game):
    off = {e["source"]: e for e in game.doc["sync"]["map"]}
    # SPEC §2: pano_t = tracked_t - 6.88  ->  gt = tracked_t + offset with offset = -6.88
    assert off["trk_1"]["offset"] == pytest.approx(-6.88, abs=0.10)
    assert off["trk_1"]["confidence"] > 8


def test_chunk2_offset_reported(game):
    off = {e["source"]: e for e in game.doc["sync"]["map"]}
    assert "trk_2" in off and "pano_2" in off
    print("chunk 2:", off["pano_2"], off["trk_2"], game.doc["sync"]["seams"])


def test_proxy_durations(game):
    for p in game.doc["proxies"]:
        expected = sum(s["duration"] for s in p["segments"])
        assert abs(p["duration"] - expected) <= 1 / 30 + 0.05, p


def test_scoreboard_p1_709_at_600(game):
    if not game.doc.get("clock"):
        pytest.skip("run `rink scoreboard` first")
    c = clock_from_gt(game.doc["clock"], 600.0)
    s = min(game.doc["clock"], key=lambda s: abs(s["gt"] - 600.0))
    assert c["period"] == 1 and c["clock"] == "7:09"
    assert (s["home"], s["away"]) == (1, 1)


def test_tracked_592_is_7_23_through_sync(game):
    """tracked t=592 read 7:23 by eye; through the sync map that's gt 585.12, which must read ~7:23."""
    if not game.doc.get("clock"):
        pytest.skip("run `rink scoreboard` first")
    off = {e["source"]: e["offset"] for e in game.doc["sync"]["map"]}
    c = clock_from_gt(game.doc["clock"], 592.0 + off["trk_1"])
    assert abs(c["clock_s"] - (7 * 60 + 23)) <= 1.0


def test_goals_match_final_score(game):
    if not game.doc.get("clock"):
        pytest.skip("run `rink scoreboard` first")
    goals = [e for e in game.doc["events"] if e["type"] == "goal"]
    last = [s for s in game.doc["clock"] if s["home"] is not None][-1]
    assert len(goals) == last["home"] + last["away"]
