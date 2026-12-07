"""rink scoreboard on a small synthetic pano video with a seven-segment board."""
import json
import subprocess

import pytest

from conftest import needs_ffmpeg
from rink import pipeline
from rink.model import Game, GameStore
from test_scoreboard import LAYOUT_FIELDS, render

pytestmark = needs_ffmpeg


def test_scoreboard_step_writes_clock_and_events(tmp_path, monkeypatch):
    import cv2

    home = tmp_path / "repo"
    (home / "rinks").mkdir(parents=True)
    (home / "config").mkdir()
    rink = {"rink_id": "test_rink", "scoreboard": {"roi": [40, 20, 338, 130], "fields": LAYOUT_FIELDS}}
    (home / "rinks" / "test_rink.json").write_text(json.dumps(rink))
    monkeypatch.setenv("RINK_HOME", str(home))

    # 1 frame per second: clock 7:20 counting down, home goal at the 5th second
    fr = tmp_path / "frames"
    fr.mkdir()
    for i in range(30):
        canvas = (cv2.cvtColor((render(1, 440 - i, 2 if i >= 5 else 1, 1)), cv2.COLOR_BGR2BGRA))
        big = __import__("numpy").full((180, 400, 3), 18, "uint8")
        big[20:130, 40:338] = canvas[:, :, :3]
        cv2.imwrite(str(fr / f"f{i:03d}.png"), big)
    vid = tmp_path / "pano.mp4"
    subprocess.run(["ffmpeg", "-y", "-v", "error", "-framerate", "1", "-i", str(fr / "f%03d.png"), "-r", "30",
                    "-c:v", "libx264", "-preset", "ultrafast", "-crf", "10", "-pix_fmt", "yuv444p", str(vid)], check=True)

    g = Game(game_id="sb", calibration_ref="rinks/test_rink.json",
             sources=[{"id": "pano_1", "feed": "pano", "chunk": 1, "path": str(vid), "duration": 30.0}],
             sync={"map": [{"source": "pano_1", "offset": 0.0}]})
    st = GameStore.create(tmp_path / "games" / "sb", g)
    st.add("events", {"id": "ev_h1", "type": "penalty", "gt": 3.0, "source": "human"}, actor="human")
    tl = pipeline.scoreboard(st)
    c = {s["gt"]: s for s in st.doc["clock"]}
    assert c[10.0]["clock"] == "7:10" and c[10.0]["home"] == 2 and c[10.0]["period"] == 1
    goals = [e for e in st.doc["events"] if e["type"] == "goal"]
    assert len(goals) == 1 and goals[0]["gt"] == pytest.approx(5.0, abs=1.0)
    assert any(e["id"] == "ev_h1" for e in st.doc["events"])  # human event kept
    # re-running replaces engine events, keeps human ones
    pipeline.scoreboard(st)
    assert len([e for e in st.doc["events"] if e["type"] == "goal"]) == 1
    assert any(e["id"] == "ev_h1" for e in st.doc["events"])
