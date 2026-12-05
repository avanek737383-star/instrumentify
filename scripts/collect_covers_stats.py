#!/usr/bin/env python3
"""Instrumentify stats collector.
Prints: <cover_count> <total_seconds> <source label>
Primary source: Google Drive archive "06. Music Auditing/Instrumentalized".
Fallback: local job storage — one finished cover.mp3 per job folder."""
import os
import subprocess
import sys

gd_dir, storage_dir, ffprobe = sys.argv[1], sys.argv[2], sys.argv[3]
AUDIO_EXTS = {".wav", ".mp3", ".flac", ".m4a", ".ogg", ".aac"}


def duration(path):
    try:
        out = subprocess.run(
            [ffprobe, "-v", "error", "-show_entries", "format=duration",
             "-of", "csv=p=0", path],
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True, timeout=30)
        return float(out.stdout.strip())
    except Exception:
        return 0.0


count = 0
total = 0.0
source = ""
gd_files = []
if os.path.isdir(gd_dir):
    try:
        gd_files = [os.path.join(gd_dir, n) for n in sorted(os.listdir(gd_dir))
                    if os.path.splitext(n)[1].lower() in AUDIO_EXTS and not n.startswith(".")]
    except Exception:
        gd_files = []
if gd_files:
    count = len(gd_files)
    total = sum(duration(p) for p in gd_files)
    source = "Google Drive archive"
else:
    try:
        for name in sorted(os.listdir(storage_dir)):
            cover = os.path.join(storage_dir, name, "cover.mp3")
            if os.path.isfile(cover):
                count += 1
                total += duration(cover)
    except Exception:
        pass
    source = "local job storage - Drive unreachable"

print(f"{count} {total:.1f} {source}")
