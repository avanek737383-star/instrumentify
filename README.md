# instrumentify

Private backup of Instrumentify on the Mac (`~/src/instrumentify`). A
local web app that identifies and tracks instruments in audio —
monophonic vocal/instrument tracking with harmonic overtone suppression
and cover-mix tooling.

## Files

- `engine.py` — the analysis engine
- `server.py` — the local web service
- `launch.py` / `run.sh` — launchers
- `static/index.html` — the web UI
- `scripts/` — helper scripts (cover stats, portfolio stats sync)
- `test_cover_mix.py`, `test_recent_pruning.py` — tests

## NOT in this repo (by design)

- `venv/`, `__pycache__/` — Python environments and caches.
- `storage/` — runtime storage; it lives only on the Mac.
- `icon.png`, favicon/icon images — binary artifacts (the snapshot push
  is text-only).
- `*.bak-*` — dated backup copies of the code files.

## Audit note

All files were scanned for embedded credentials before pushing
(Dec 5, 2026): none found — the app is local-only and uses no API keys
or tokens. The live folder on the Mac remains the source of truth; this
repo is a safety copy, not a deploy source.
