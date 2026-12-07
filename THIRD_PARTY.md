# Third-party components

Checked 2026-12-07 from each project's published license. Re-verify at install time when adding or upgrading (SPEC §10).

| Component | Used for | License | Notes |
|---|---|---|---|
| numpy | arrays | BSD-3-Clause | |
| scipy | FFT cross-correlation | BSD-3-Clause | |
| pydantic | game.json models | MIT | |
| typer | CLI | MIT | |
| PyYAML | tags.yaml | MIT | |
| opencv-python-headless | scoreboard image ops | Apache-2.0 (wheel bundles LGPL FFmpeg) | |
| pytest | tests (dev only) | MIT | |
| ffmpeg / ffprobe (Gyan full build) | probe, remux, proxies, audio decode | GPL-3.0 build | Separate executable called as a subprocess, not linked |
| Kinovea | review UI (fork in kinovea-rink/) | GPL-2.0 | Separate process; engine talks to it via files/HTTP only |
| tkinter (Python stdlib) | desktop window | PSF / Tcl-Tk BSD-style | |
| PyInstaller (build tool only) | packs RinkReview.exe | GPL-2.0 with bootloader exception | Exe may be used/shared under any terms; not imported by the engine |
| torch (planned, M3) | detection/tracking | BSD-3-Clause | optional `gpu` extra |

Not yet added, planned per SPEC §10: RF-DETR (Apache-2.0), ByteTrack (MIT), SAM 2 (Apache-2.0), supervision (MIT), PARSeq (Apache-2.0).
No Ultralytics/YOLO (AGPL-3.0) without Michael's sign-off.
