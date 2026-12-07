import json

import pytest

from rink.model import Game, GameStore, HumanDataProtected


@pytest.fixture
def store(tmp_path):
    return GameStore.create(tmp_path / "g", Game(game_id="g1"))


def test_create_writes_game_and_log(store):
    doc = json.loads(store.path.read_text())
    assert doc["schema"] == "rinkreview.game/1"
    assert doc["game_id"] == "g1"
    log = store.log_entries()
    assert len(log) == 1 and log[0]["op"] == "create"


def test_every_mutation_is_logged_with_before_after(store):
    store.set("meta.opponent", "Forest Lake")
    store.add("issues", {"id": "i_001", "kind": "gap", "status": "open"})
    store.update("issues", "i_001", {"status": "fixed"})
    log = store.log_entries()
    assert [e["op"] for e in log] == ["create", "set", "add", "update"]
    assert log[1]["before"] is None and log[1]["after"] == "Forest Lake"
    assert log[3]["before"]["status"] == "open" and log[3]["after"]["status"] == "fixed"
    assert all("ts" in e and "actor" in e for e in log)
    # reloading gives the same doc
    assert GameStore(store.dir).doc == store.doc


def test_engine_cannot_touch_human_constraints(store):
    store.add("tracks.poi.constraints", {"id": "c_0001", "type": "seed", "gt": 12.4, "xy": [1620, 812]}, actor="human")
    with pytest.raises(HumanDataProtected):
        store.update("tracks.poi.constraints", "c_0001", {"gt": 13.0})
    with pytest.raises(HumanDataProtected):
        store.remove("tracks.poi.constraints", "c_0001")
    with pytest.raises(HumanDataProtected):
        store.set("tracks", {"poi": {"constraints": []}})
    # engine may add next to human data
    store.set("tracks.poi.resolved_path", "derived/tracks/poi_resolved.parquet")
    assert store.doc["tracks"]["poi"]["constraints"][0]["gt"] == 12.4


def test_engine_cannot_rewrite_human_tags_events_or_edited_shifts(store):
    store.add("tags", {"id": "t_0001", "gt": 455.2, "code": "gap_control", "rating": "work_on"}, actor="human")
    store.add("events", {"id": "ev_h1", "type": "goal", "gt": 100.0, "source": "human"}, actor="human")
    store.add("shifts", {"id": "sh_01", "gt_on": 10, "gt_off": 50, "status": "auto"})
    store.update("shifts", "sh_01", {"status": "edited", "gt_off": 52}, actor="human")
    for coll, iid in (("tags", "t_0001"), ("events", "ev_h1"), ("shifts", "sh_01")):
        with pytest.raises(HumanDataProtected):
            store.remove(coll, iid)
    with pytest.raises(HumanDataProtected):
        store.set("shifts", [])
    # auto shifts are the engine's to replace
    store.add("shifts", {"id": "sh_02", "gt_on": 60, "gt_off": 90})
    store.remove("shifts", "sh_02")


def test_undo_reverts_and_logs(store):
    store.add("tags", {"id": "t_0001", "gt": 1.0, "code": "compete"}, actor="human")
    store.update("tags", "t_0001", {"rating": "good"}, actor="human")
    store.set("meta.notes", "hello", actor="human")
    store.undo()
    assert store.doc["meta"]["notes"] == ""
    store.undo()
    assert store.doc["tags"][0].get("rating") is None
    store.undo()
    assert store.doc["tags"] == []
    assert store.undo() is None
    assert [e["op"] for e in store.log_entries()].count("undo") == 3


def test_engine_cannot_undo_human_edit(store):
    store.set("meta.notes", "x", actor="human")
    with pytest.raises(HumanDataProtected):
        store.undo(actor="engine")


def test_invalid_mutation_is_rejected_and_not_written(store):
    before = store.path.read_text()
    with pytest.raises(Exception):
        store.add("shifts", {"id": "sh_x", "gt_on": "not a number", "gt_off": 3})
    assert store.path.read_text() == before


def test_sync_helpers():
    g = Game(game_id="x", sync={"map": [{"source": "pano_1", "offset": 0.0}, {"source": "trk_1", "offset": -6.88}]})
    assert g.gt_from_source("trk_1", 592.0) == pytest.approx(585.12)
    assert g.source_t_from_gt("trk_1", 600.0) == pytest.approx(606.88)
    g.sync.human_override = {"trk_1": -7.0}
    assert g.gt_from_source("trk_1", 10.0) == pytest.approx(3.0)
