"""The only way to change ``game.json``.

Every mutation goes through :class:`GameStore`, which validates the result,
writes ``game.json`` atomically and appends one line per change to
``edit_log.jsonl`` (who, what, before, after). Undo is the inverse of the last
not-yet-undone entry and is itself logged.

Human data (constraints, focus items, anything with ``by: human``, shifts whose
status is ``confirmed``/``edited``) can only be changed by a human actor. The
engine may add next to it, never rewrite or delete it.
"""
from __future__ import annotations

import copy
import datetime as _dt
import json
import os
from pathlib import Path
from typing import Any, Iterable

from .game import Game, migrate

HUMAN = "human"

# Collections where every item is user data, whoever wrote it.
_ALL_HUMAN = ("tracks.poi.constraints", "focus")


class HumanDataProtected(PermissionError):
    pass


def _jsonable(o: Any) -> Any:
    """json default: numpy scalars/arrays and paths."""
    if hasattr(o, "item") and callable(o.item) and getattr(o, "shape", None) == ():
        return o.item()
    if hasattr(o, "tolist"):
        return o.tolist()
    if isinstance(o, os.PathLike):
        return os.fspath(o)
    raise TypeError(f"Object of type {type(o).__name__} is not JSON serializable")


def _now() -> str:
    return _dt.datetime.now(_dt.timezone.utc).isoformat(timespec="milliseconds")


def _split(path: str) -> list[str]:
    return [p for p in path.split(".") if p]


def _get(doc: Any, path: str) -> Any:
    cur = doc
    for p in _split(path):
        cur = cur[int(p)] if isinstance(cur, list) else cur[p]
    return cur


def _set(doc: Any, path: str, value: Any) -> None:
    parts = _split(path)
    cur = doc
    for p in parts[:-1]:
        cur = cur[int(p)] if isinstance(cur, list) else cur.setdefault(p, {})
    last = parts[-1]
    if isinstance(cur, list):
        cur[int(last)] = value
    else:
        cur[last] = value


def _is_human(item: Any, collection: str) -> bool:
    if not isinstance(item, dict):
        return False
    if any(collection == c or collection.endswith("." + c) for c in _ALL_HUMAN):
        return True
    if collection == "focus":
        return True
    if item.get("by") == HUMAN:
        return True
    if collection == "shifts" and item.get("status") in ("confirmed", "edited"):
        return True
    return False


def _human_items(doc: dict, roots: Iterable[str]) -> dict[tuple[str, str], Any]:
    """Map (collection, key) -> item for every human-owned item under ``roots``."""
    out: dict[tuple[str, str], Any] = {}

    def walk(node: Any, path: str) -> None:
        if isinstance(node, list):
            for i, it in enumerate(node):
                if _is_human(it, path):
                    key = str(it.get("id") or it.get("item") or i)
                    out[(path, key)] = it
            return
        if isinstance(node, dict):
            for k, v in node.items():
                walk(v, f"{path}.{k}" if path else k)

    for r in roots:
        try:
            walk(_get(doc, r) if r else doc, r)
        except (KeyError, IndexError, ValueError):
            pass
    return out


class GameStore:
    """Load, mutate and save one game folder (``games/<game_id>/``)."""

    def __init__(self, game_dir: str | Path):
        self.dir = Path(game_dir)
        self.path = self.dir / "game.json"
        self.log_path = self.dir / "edit_log.jsonl"
        self.doc: dict[str, Any] = {}
        if self.path.exists():
            self.doc = migrate(json.loads(self.path.read_text(encoding="utf-8")))
            Game.model_validate(self.doc)

    # ---- construction -------------------------------------------------
    @classmethod
    def create(cls, game_dir: str | Path, game: Game, actor: str = "engine") -> "GameStore":
        d = Path(game_dir)
        d.mkdir(parents=True, exist_ok=True)
        if (d / "game.json").exists():
            raise FileExistsError(d / "game.json")
        st = cls(d)
        st.doc = game.to_json_dict()
        st._write()
        st._log({"actor": actor, "op": "create", "path": "", "before": None, "after": st.doc})
        return st

    @property
    def game(self) -> Game:
        return Game.model_validate(self.doc)

    # ---- mutations ----------------------------------------------------
    def set(self, path: str, value: Any, actor: str = "engine") -> None:
        before = copy.deepcopy(self._try_get(path))
        self._commit(actor, "set", path, None, before, value, lambda d: _set(d, path, copy.deepcopy(value)))

    def add(self, collection: str, item: dict, actor: str = "engine") -> None:
        if actor == HUMAN and "by" not in item and collection in ("tags", "events"):
            item = {**item, "by": HUMAN}
        iid = item.get("id")
        coll = self._try_get(collection)
        if coll is not None and iid is not None and any(isinstance(x, dict) and x.get("id") == iid for x in coll):
            raise KeyError(f"{collection} already has id {iid!r}")

        def fn(d: dict) -> None:
            c = self._try_get(collection, d)
            if c is None:
                _set(d, collection, [])
                c = _get(d, collection)
            c.append(copy.deepcopy(item))

        self._commit(actor, "add", collection, iid, None, item, fn)

    def update(self, collection: str, item_id: str, changes: dict, actor: str = "engine") -> None:
        idx, before = self._find(collection, item_id)
        after = {**before, **changes}
        self._commit(actor, "update", collection, item_id, before, after,
                     lambda d: _get(d, collection).__setitem__(idx, copy.deepcopy(after)))

    def remove(self, collection: str, item_id: str, actor: str = "engine") -> None:
        idx, before = self._find(collection, item_id)
        self._commit(actor, "remove", collection, item_id, before, None, lambda d: _get(d, collection).pop(idx))

    def next_id(self, collection: str, prefix: str, width: int = 4) -> str:
        used = {x.get("id") for x in (self._try_get(collection) or []) if isinstance(x, dict)}
        n = len(used) + 1
        while f"{prefix}{n:0{width}d}" in used:
            n += 1
        return f"{prefix}{n:0{width}d}"

    # ---- undo ---------------------------------------------------------
    def log_entries(self) -> list[dict]:
        if not self.log_path.exists():
            return []
        return [json.loads(l) for l in self.log_path.read_text(encoding="utf-8").splitlines() if l.strip()]

    def undo(self, actor: str = HUMAN) -> dict | None:
        """Undo the most recent change that hasn't been undone. Returns the entry undone."""
        entries = self.log_entries()
        undone = {e["undoes"] for e in entries if e.get("op") == "undo"}
        for e in reversed(entries):
            if e["op"] in ("undo", "create") or e["seq"] in undone:
                continue
            # A human change can only be undone by a human.
            if actor != HUMAN and e["actor"] == HUMAN:
                raise HumanDataProtected("engine cannot undo a human edit")
            op, path, iid = e["op"], e["path"], e.get("id")
            d = copy.deepcopy(self.doc)
            if op == "set":
                _set(d, path, copy.deepcopy(e["before"]))
            elif op == "add":
                c = _get(d, path)
                pos = next(i for i, x in enumerate(c) if (x.get("id") if isinstance(x, dict) else None) == iid) \
                    if iid is not None else len(c) - 1
                c.pop(pos)
            elif op == "update":
                c = _get(d, path)
                pos = next(i for i, x in enumerate(c) if x.get("id") == iid)
                c[pos] = copy.deepcopy(e["before"])
            elif op == "remove":
                _get(d, path).append(copy.deepcopy(e["before"]))
            Game.model_validate(d)
            self.doc = d
            self._write()
            self._log({"actor": actor, "op": "undo", "undoes": e["seq"], "path": path, "id": iid,
                       "before": e.get("after"), "after": e.get("before")})
            return e
        return None

    # ---- internals ----------------------------------------------------
    def _try_get(self, path: str, doc: dict | None = None) -> Any:
        try:
            return _get(self.doc if doc is None else doc, path)
        except (KeyError, IndexError, ValueError, TypeError):
            return None

    def _find(self, collection: str, item_id: str) -> tuple[int, dict]:
        for i, x in enumerate(self._try_get(collection) or []):
            if isinstance(x, dict) and x.get("id") == item_id:
                return i, copy.deepcopy(x)
        raise KeyError(f"{collection}: no item {item_id!r}")

    def _commit(self, actor, op, path, iid, before, after, fn) -> None:
        d = copy.deepcopy(self.doc)
        fn(d)
        d = json.loads(json.dumps(d, default=_jsonable))
        if actor != HUMAN:
            # Check the whole touched subtree, so replacing a parent object can't drop human data.
            root = _split(path)[0] if path else ""
            old = _human_items(self.doc, [root])
            new = _human_items(d, [root])
            for k, v in old.items():
                if new.get(k) != v:
                    raise HumanDataProtected(f"{actor} may not change human data at {k[0]} [{k[1]}]")
        Game.model_validate(d)
        self.doc = d
        self._write()
        self._log({"actor": actor, "op": op, "path": path, "id": iid, "before": before, "after": after})

    def _write(self) -> None:
        self.dir.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(self.doc, indent=2, ensure_ascii=False, default=_jsonable) + "\n", encoding="utf-8")
        os.replace(tmp, self.path)

    def _log(self, entry: dict) -> None:
        seq = len(self.log_entries()) + 1
        entry = {"seq": seq, "ts": _now(), **entry}
        with self.log_path.open("a", encoding="utf-8") as f:
            f.write(json.dumps(entry, ensure_ascii=False, default=_jsonable) + "\n")
