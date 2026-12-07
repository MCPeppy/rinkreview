"""RinkReview desktop window (tkinter). Built into RinkReview.exe by scripts/build-exe.ps1.

Everything runs locally: the window calls the same engine steps as the ``rink`` CLI.
Long steps run on a worker thread; their progress lines go to the log at the bottom.
"""
from __future__ import annotations

import os
import queue
import subprocess
import sys
import threading
import traceback
from pathlib import Path
from typing import Callable, Optional

# Windowed exe: no console. Keep ffmpeg from flashing a console window per call,
# and give print/logging somewhere to write.
if os.name == "nt":
    _CREATE_NO_WINDOW = 0x08000000
    _Popen = subprocess.Popen

    class _QuietPopen(_Popen):  # type: ignore[misc, valid-type]
        def __init__(self, *a, **kw):
            if "creationflags" not in kw:
                kw["creationflags"] = _CREATE_NO_WINDOW
            super().__init__(*a, **kw)

    subprocess.Popen = _QuietPopen  # type: ignore[misc]
for _name in ("stdout", "stderr"):
    if getattr(sys, _name) is None:
        setattr(sys, _name, open(os.devnull, "w"))

import tkinter as tk  # noqa: E402
from tkinter import filedialog, messagebox, simpledialog, ttk  # noqa: E402

from . import paths, ui_model  # noqa: E402
from .model.editlog import GameStore  # noqa: E402

TITLE = "RinkReview"


class App(tk.Tk):
    def __init__(self) -> None:
        super().__init__()
        self.title(TITLE)
        self.geometry("1180x760")
        self.minsize(900, 600)
        self.q: "queue.Queue[tuple[str, object]]" = queue.Queue()
        self.busy = False
        self.selected: Optional[Path] = None
        self._build()
        self.refresh_games()
        self.after(100, self._pump)

    # ---- layout -------------------------------------------------------------
    def _build(self) -> None:
        style = ttk.Style(self)
        if "vista" in style.theme_names():
            style.theme_use("vista")
        style.configure("Big.TButton", padding=(10, 6))
        style.configure("H.TLabel", font=("Segoe UI", 13, "bold"))

        top = ttk.Frame(self, padding=(10, 8))
        top.pack(fill="x")
        ttk.Label(top, text="RinkReview", style="H.TLabel").pack(side="left")
        ttk.Label(top, text=f"   {paths.repo_root()}", foreground="#666").pack(side="left")
        ttk.Button(top, text="Check setup", command=self.on_doctor).pack(side="right", padx=4)
        ttk.Button(top, text="Refresh", command=self.refresh_games).pack(side="right", padx=4)
        ttk.Button(top, text="New game…", style="Big.TButton", command=self.on_new_game).pack(side="right", padx=4)

        body = ttk.PanedWindow(self, orient="horizontal")
        body.pack(fill="both", expand=True, padx=10)

        # games list
        left = ttk.Frame(body)
        ttk.Label(left, text="Games").pack(anchor="w")
        self.games = ttk.Treeview(left, columns=("date", "final", "issues"), show="tree headings", height=20)
        self.games.heading("#0", text="Game")
        self.games.heading("date", text="Date")
        self.games.heading("final", text="Final")
        self.games.heading("issues", text="Issues")
        self.games.column("#0", width=230)
        for c, w in (("date", 90), ("final", 55), ("issues", 50)):
            self.games.column(c, width=w, anchor="center")
        self.games.pack(fill="both", expand=True)
        self.games.bind("<<TreeviewSelect>>", lambda _e: self.on_select())
        body.add(left, weight=1)

        # game detail
        right = ttk.Frame(body, padding=(10, 0, 0, 0))
        self.action_buttons = []
        for row in ((("Open in Kinovea", self.on_kinovea), ("Read scoreboard", self.on_scoreboard),
                     ("Open folder", self.on_open_folder)),
                    (("Re-sync", self.on_sync), ("Rebuild videos", self.on_proxies),
                     ("Adjust tracked sync…", self.on_override), ("Undo last change", self.on_undo))):
            acts = ttk.Frame(right)
            acts.pack(fill="x", pady=(0, 4))
            for text, cmd in row:
                b = ttk.Button(acts, text=text, command=cmd)
                b.pack(side="left", padx=(0, 4))
                self.action_buttons.append(b)

        jump = ttk.Frame(right)
        jump.pack(fill="x", pady=(0, 6))
        ttk.Label(jump, text="Find a moment:").pack(side="left")
        self.jump_var = tk.StringVar()
        e = ttk.Entry(jump, textvariable=self.jump_var, width=14)
        e.pack(side="left", padx=4)
        e.bind("<Return>", lambda _e: self.on_lookup())
        ttk.Button(jump, text="Go", command=self.on_lookup).pack(side="left")
        ttk.Label(jump, text="  e.g. P2 4:31  or game time 23:15", foreground="#666").pack(side="left")
        self.jump_out = ttk.Label(right, text="", foreground="#0a5")
        self.jump_out.pack(anchor="w", pady=(0, 6))

        tabs = ttk.Notebook(right)
        tabs.pack(fill="both", expand=True)
        self.summary = ttk.Frame(tabs, padding=8)
        tabs.add(self.summary, text="Summary")
        self.events = self._table(tabs, ("Game time", "Clock", "Event", "Detail"), (90, 90, 160, 300))
        tabs.add(self.events.master, text="Goals & periods")
        self.issues = self._table(tabs, ("Id", "Kind", "Game time", "What"), (60, 90, 90, 420))
        tabs.add(self.issues.master, text="Issues")
        body.add(right, weight=3)

        # log + progress
        bottom = ttk.Frame(self, padding=(10, 6))
        bottom.pack(fill="both")
        bar = ttk.Frame(bottom)
        bar.pack(fill="x")
        self.status = ttk.Label(bar, text="Ready")
        self.status.pack(side="left")
        self.progress = ttk.Progressbar(bar, mode="indeterminate", length=200)
        self.progress.pack(side="right")
        self.log = tk.Text(bottom, height=9, wrap="word", font=("Consolas", 9), state="disabled",
                           background="#fafafa")
        self.log.pack(fill="both", expand=True, pady=(4, 0))
        self._set_actions_enabled(False)

    def _table(self, parent, cols, widths) -> ttk.Treeview:
        f = ttk.Frame(parent)
        t = ttk.Treeview(f, columns=cols, show="headings")
        for c, w in zip(cols, widths):
            t.heading(c, text=c)
            t.column(c, width=w, anchor="w")
        sb = ttk.Scrollbar(f, orient="vertical", command=t.yview)
        t.configure(yscrollcommand=sb.set)
        t.pack(side="left", fill="both", expand=True)
        sb.pack(side="right", fill="y")
        return t

    # ---- helpers --------------------------------------------------------------
    def say(self, msg: str) -> None:
        self.q.put(("log", msg))

    def _append_log(self, msg: str) -> None:
        self.log.configure(state="normal")
        self.log.insert("end", msg.rstrip() + "\n")
        self.log.see("end")
        self.log.configure(state="disabled")

    def _pump(self) -> None:
        try:
            while True:
                kind, val = self.q.get_nowait()
                if kind == "log":
                    self._append_log(str(val))
                elif kind == "done":
                    self._job_finished(*val)  # type: ignore[misc]
        except queue.Empty:
            pass
        self.after(100, self._pump)

    def _set_actions_enabled(self, on: bool) -> None:
        for b in self.action_buttons:
            b.state(["!disabled"] if on else ["disabled"])

    def run_job(self, label: str, fn: Callable[[], object], refresh_to: Optional[str] = None) -> None:
        if self.busy:
            messagebox.showinfo(TITLE, "Something is already running. Wait for it to finish.")
            return
        self.busy = True
        self.status.configure(text=f"{label}…")
        self.progress.start(12)
        self._set_actions_enabled(False)
        self.say(f"— {label} —")

        def work() -> None:
            err = None
            try:
                fn()
            except Exception as e:  # noqa: BLE001
                err = f"{type(e).__name__}: {e}"
                self.say(traceback.format_exc())
            self.q.put(("done", (label, err, refresh_to)))

        threading.Thread(target=work, daemon=True).start()

    def _job_finished(self, label: str, err: Optional[str], refresh_to: Optional[str]) -> None:
        self.busy = False
        self.progress.stop()
        self.status.configure(text=f"{label}: failed" if err else f"{label}: done")
        if err:
            messagebox.showerror(TITLE, f"{label} failed.\n\n{err}")
        self.refresh_games(select=refresh_to)

    def store(self) -> Optional[GameStore]:
        if not self.selected:
            messagebox.showinfo(TITLE, "Pick a game on the left first.")
            return None
        return GameStore(self.selected)

    # ---- games list / detail ---------------------------------------------------------
    def refresh_games(self, select: Optional[str] = None) -> None:
        keep = select or (self.selected.name if self.selected else None)
        self.games.delete(*self.games.get_children())
        rows = ui_model.list_games()
        for r in rows:
            self.games.insert("", "end", iid=str(r.dir), text=r.game_id,
                              values=(r.date or "", r.final or "", r.open_issues or ""))
        target = next((str(r.dir) for r in rows if r.dir.name == keep), str(rows[0].dir) if rows else None)
        if target:
            self.games.selection_set(target)
            self.games.see(target)
        else:
            self.selected = None
            self._show(None)

    def on_select(self) -> None:
        sel = self.games.selection()
        if not sel:
            return
        self.selected = Path(sel[0])
        try:
            self._show(GameStore(self.selected).doc)
        except Exception as e:  # noqa: BLE001
            self._append_log(f"could not open {self.selected}: {e}")
            self._show(None)

    def _show(self, doc: Optional[dict]) -> None:
        for w in self.summary.winfo_children():
            w.destroy()
        self.events.delete(*self.events.get_children())
        self.issues.delete(*self.issues.get_children())
        self.jump_out.configure(text="")
        self._set_actions_enabled(doc is not None and not self.busy)
        if doc is None:
            ttk.Label(self.summary, text="No game selected. Click “New game…” and pick a folder with the LiveBarn "
                                         "videos.", wraplength=600).grid(sticky="w")
            return
        for i, (k, v) in enumerate(ui_model.status_lines(doc)):
            ttk.Label(self.summary, text=k, foreground="#555").grid(row=i, column=0, sticky="nw", padx=(0, 12), pady=2)
            ttk.Label(self.summary, text=v, wraplength=620).grid(row=i, column=1, sticky="w", pady=2)
        for r in ui_model.event_rows(doc):
            self.events.insert("", "end", values=r)
        for r in ui_model.issue_rows(doc):
            self.issues.insert("", "end", values=r)

    # ---- actions --------------------------------------------------------------------
    def on_new_game(self) -> None:
        start = Path.home() / "Videos" / "Hockey"
        folder = filedialog.askdirectory(title="Folder with the game's LiveBarn videos",
                                         initialdir=str(start if start.exists() else Path.home()))
        if not folder:
            return
        from .pipeline import _date_from_name, _rink_from_name

        mp4s = sorted(p.name for p in Path(folder).glob("*.mp4"))
        if not mp4s:
            messagebox.showerror(TITLE, "That folder has no .mp4 files.")
            return
        suggestion = f"{_date_from_name(mp4s[0]) or 'game'}_{_rink_from_name(mp4s[0]) or 'rink'}"
        gid = simpledialog.askstring(TITLE, f"Name for this game ({len(mp4s)} videos found):",
                                     initialvalue=suggestion, parent=self)
        if not gid:
            return
        gid = gid.strip().replace(" ", "_")
        if (paths.game_dir(gid) / "game.json").exists():
            messagebox.showerror(TITLE, f"A game named {gid} already exists.")
            return
        from .pipeline import ingest

        self.run_job(f"Ingest {gid} (about 15–20 min)", lambda: ingest(folder, gid, progress=self.say), refresh_to=gid)

    def on_scoreboard(self) -> None:
        st = self.store()
        if st:
            from .pipeline import scoreboard

            def go():
                tl = scoreboard(st, progress=self.say)
                self.say(f"{len(tl.samples)} readings, {len(tl.events)} events")
            self.run_job("Read scoreboard", go)

    def on_sync(self) -> None:
        st = self.store()
        if st:
            from .pipeline import sync

            self.run_job("Re-sync", lambda: sync(st, progress=self.say))

    def on_proxies(self) -> None:
        st = self.store()
        if st and messagebox.askyesno(TITLE, "Rebuild both review videos? This takes about 15 minutes."):
            from .pipeline import build_proxies

            self.run_job("Rebuild videos", lambda: build_proxies(st, progress=self.say))

    def on_override(self) -> None:
        st = self.store()
        if not st:
            return
        cur = {e["source"]: e["offset"] for e in st.doc.get("sync", {}).get("map", [])}
        cur.update(st.doc.get("sync", {}).get("human_override") or {})
        trk = [s for s in cur if s.startswith("trk_")]
        if not trk:
            messagebox.showinfo(TITLE, "This game has no tracked video synced yet.")
            return
        src = trk[0] if len(trk) == 1 else simpledialog.askstring(TITLE, f"Which one? {', '.join(trk)}", parent=self)
        if src not in cur:
            return
        val = simpledialog.askfloat(TITLE, f"Offset for {src} in seconds (now {cur[src]:+.3f}).\n"
                                    "More negative = tracked video moves earlier.", initialvalue=cur[src], parent=self)
        if val is None:
            return
        ov = dict(st.doc.get("sync", {}).get("human_override") or {})
        ov[src] = val
        st.set("sync.human_override", ov, actor="human")
        self._append_log(f"{src} sync set to {val:+.3f} s (undo with “Undo last change”)")
        self.on_select()

    def on_undo(self) -> None:
        st = self.store()
        if not st:
            return
        e = st.undo()
        self._append_log("nothing to undo" if e is None else f"undid change #{e['seq']} ({e['op']} {e['path']})")
        self.on_select()

    def on_kinovea(self) -> None:
        if not self.selected:
            return
        try:
            cmd = ui_model.kinovea_command(self.selected)
        except FileNotFoundError as e:
            messagebox.showerror(TITLE, str(e))
            return
        self._append_log("opening Kinovea: " + " ".join(cmd))
        subprocess.Popen(cmd, cwd=str(Path(cmd[0]).parent))

    def on_open_folder(self) -> None:
        if self.selected:
            ui_model.open_folder(self.selected)

    def on_lookup(self) -> None:
        st = self.store()
        if not st:
            return
        try:
            self.jump_out.configure(text=ui_model.lookup(st.doc, self.jump_var.get()), foreground="#0a5")
        except Exception as e:  # noqa: BLE001
            self.jump_out.configure(text=f"Couldn't read that: {e}", foreground="#c00")

    def on_doctor(self) -> None:
        from .doctor import run_checks

        def go():
            for c in run_checks():
                self.say(f"[{'OK' if c.ok else ('FAIL' if c.required else 'warn')}] {c.name}: {c.detail}")
        self.run_job("Check setup", go)


def main() -> None:
    App().mainloop()


if __name__ == "__main__":
    main()
