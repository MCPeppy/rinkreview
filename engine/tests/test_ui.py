import json
import os
import shutil

import pytest

from rink import ui_model
from rink.model import Game, GameStore


@pytest.fixture
def game(tmp_path, monkeypatch):
    root = tmp_path / "repo"
    for d in ("rinks", "config", "games"):
        (root / d).mkdir(parents=True)
    monkeypatch.setenv("RINK_HOME", str(root))
    g = Game(game_id="2026-12-06_chisago_main", meta={"date": "2026-12-06", "rink_id": "chisago_lakes_main"},
             sources=[{"id": "pano_1", "feed": "pano", "chunk": 1, "path": "x.mp4", "duration": 1801.37},
                      {"id": "trk_1", "feed": "tracked", "chunk": 1, "path": "y.mp4", "duration": 1801.0}],
             sync={"map": [{"source": "pano_1", "offset": 0.0}, {"source": "trk_1", "offset": -6.93, "confidence": 19.8}]},
             proxies=[{"feed": "pano", "path": "derived/proxies/pano_full.mp4", "gt_start": 0.0, "duration": 1801.37,
                       "segments": [{"source": "pano_1", "source_in": 0, "proxy_start": 0, "duration": 1801.37}]},
                      {"feed": "tracked", "path": "derived/proxies/trk_full.mp4", "gt_start": -6.93, "duration": 1801.0,
                       "segments": [{"source": "trk_1", "source_in": 0, "proxy_start": 0, "duration": 1801.0}]}],
             clock=[{"gt": 599.0, "period": 1, "clock": "7:10", "clock_s": 430, "home": 1, "away": 1},
                    {"gt": 600.0, "period": 1, "clock": "7:09", "clock_s": 429, "home": 1, "away": 1},
                    {"gt": 601.0, "period": 1, "clock": "7:08", "clock_s": 428, "home": 1, "away": 1}],
             events=[{"id": "ev_sb01", "type": "goal", "gt": 599.5, "detail": {"team": "away", "home": 1, "away": 1}}],
             issues=[{"id": "i_001", "kind": "sync", "gt_from": 1801, "gt_to": 1801, "detail": {"msg": "seam assumed"}}])
    st = GameStore.create(root / "games" / g.game_id, g)
    (root / "games" / "_old").mkdir()
    return st


def test_list_and_summary(game):
    rows = ui_model.list_games()
    assert [r.game_id for r in rows] == ["2026-12-06_chisago_main"]  # "_old" skipped
    assert rows[0].final == "1–1" and rows[0].open_issues == 1
    lines = dict(ui_model.status_lines(game.doc))
    assert lines["Sync trk_1"].startswith("-6.930 s")
    assert "final 1–1" in lines["Scoreboard"]


def test_event_and_issue_rows(game):
    ev = ui_model.event_rows(game.doc)
    assert ev[0][0] == "9:59" and ev[0][1].startswith("P1") and "Goal away" in ev[0][2] and ev[0][3] == "1–1"
    assert ui_model.issue_rows(game.doc)[0][1] == "sync"


def test_lookup(game):
    out = ui_model.lookup(game.doc, "P1 7:09")
    assert "game time 10:00" in out and "pano video at 10:00" in out and "tracked video at 10:06" in out
    out2 = ui_model.lookup(game.doc, "10:00")
    assert "P1 7:09" in out2
    assert "not found" in ui_model.lookup(game.doc, "P3 1:00")


def test_kinovea_command(game, tmp_path, monkeypatch):
    exe = tmp_path / "Kinovea.exe"
    exe.write_text("")
    monkeypatch.setenv("KINOVEA_EXE", str(exe))
    with pytest.raises(FileNotFoundError):
        ui_model.kinovea_command(game.dir)
    p = game.dir / "derived" / "proxies"
    p.mkdir(parents=True)
    (p / "pano_full.mp4").write_text("")
    (p / "trk_full.mp4").write_text("")
    cmd = ui_model.kinovea_command(game.dir)
    assert cmd[1] == "-video" and cmd[3] == "-video2"


@pytest.mark.skipif(not os.environ.get("DISPLAY"), reason="needs a display (run under xvfb-run)")
def test_window_opens_and_shows_game(game):
    from rink.gui import App

    app = App()
    app.update()
    assert app.games.get_children()
    app.on_select()
    app.jump_var.set("P1 7:09")
    app.on_lookup()
    assert "10:00" in app.jump_out.cget("text")
    app.on_undo()  # undoing with only a create entry is a no-op
    app.destroy()
