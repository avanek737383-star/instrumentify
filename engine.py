import os
import sys
import json
import time
import uuid
import shutil
import logging
import threading
import subprocess
from pathlib import Path
from typing import Dict, Any, Optional, List
from urllib.parse import urlparse, parse_qs, urlencode, urlunparse

import mido
import yt_dlp
import numpy as np
import librosa
import soundfile as sf

# Suppress harmless optional-backend and coremltools version warnings during import
_root_logger = logging.getLogger()
_coreml_deps_logger = logging.getLogger("coremltools._deps")
_prev_root_level = _root_logger.level
_prev_coreml_level = _coreml_deps_logger.level
_root_logger.setLevel(logging.ERROR)
_coreml_deps_logger.setLevel(logging.ERROR)
try:
    from basic_pitch.inference import predict
finally:
    _root_logger.setLevel(_prev_root_level)
    _coreml_deps_logger.setLevel(_prev_coreml_level)

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
logger = logging.getLogger("instrumentify")

BASE_DIR = Path(__file__).resolve().parent
STORAGE_DIR = BASE_DIR / "storage"
STORAGE_DIR.mkdir(parents=True, exist_ok=True)

GOOGLE_DRIVE_EXPORT_DIR = Path("/Users/avanek/Library/CloudStorage/GoogleDrive-avanek2005@gmail.com/My Drive/06. Music Auditing/Instrumentalized")

DEMUCS_BIN = Path("/Users/avanek/Swingin_Sheet_Music_Videos/venv/bin/demucs")
BASIC_PITCH_BIN = Path("/Users/avanek/Swingin_Sheet_Music_Videos/venv/bin/basic-pitch")
FLUIDSYNTH_BIN = shutil.which("fluidsynth") or "/opt/homebrew/bin/fluidsynth"
SOUNDFONT_PATH = Path("/Users/avanek/ai-music-generator/soundfonts/FluidR3_GM.sf2")

FFMPEG_BIN = "/opt/homebrew/bin/ffmpeg"
if not Path(FFMPEG_BIN).exists():
    FFMPEG_BIN = shutil.which("ffmpeg") or "ffmpeg"

INSTRUMENTS: Dict[str, Dict[str, Any]] = {
    "piano": {
        "name": "Acoustic Grand Piano",
        "program": 0,
        "icon": "🎹",
        "filter": "volume=1.05,highpass=f=50,lowpass=f=12000,equalizer=f=3200:t=q:w=1.5:g=1.5"
    },
    "bagpipes": {
        "name": "Highland Bagpipes",
        "program": 109,
        "icon": "🏴󠁧󠁢󠁳󠁣󠁴󠁿",
        "filter": "volume=1.0,highpass=f=120,lowpass=f=8000"
    },
    "bassoon": {
        "name": "Bassoon",
        "program": 70,
        "icon": "🪵",
        "filter": "volume=1.05,highpass=f=60,lowpass=f=7500"
    },
    "saxophone": {
        "name": "Alto Saxophone",
        "program": 65,
        "icon": "🎷",
        "filter": "volume=1.05,highpass=f=100,lowpass=f=8500,equalizer=f=2200:t=q:w=1.2:g=2.0"
    },
    "electric_guitar": {
        "name": "Electric Guitar (Overdrive)",
        "program": 29,
        "icon": "🎸",
        "filter": "volume=1.05,highpass=f=90,lowpass=f=4600,equalizer=f=2400:t=q:w=1.4:g=2.2,equalizer=f=450:t=q:w=1.2:g=1.8"
    },
    "clean_guitar": {
        "name": "Electric Guitar (Clean)",
        "program": 27,
        "icon": "🎸",
        "filter": "volume=1.05,highpass=f=80,lowpass=f=7000,equalizer=f=2500:t=q:w=1.2:g=1.5"
    },
    "acoustic_guitar": {
        "name": "Acoustic Guitar",
        "program": 24,
        "icon": "🪕",
        "filter": "volume=1.05,highpass=f=80,lowpass=f=10000,equalizer=f=3000:t=q:w=1.3:g=1.8"
    },
    "violin": {
        "name": "Violin / Strings",
        "program": 40,
        "icon": "🎻",
        "filter": "volume=1.05,highpass=f=120,lowpass=f=9000"
    },
    "flute": {
        "name": "Flute",
        "program": 73,
        "icon": "🪈",
        "filter": "volume=1.05,highpass=f=150,lowpass=f=9500"
    },
    "trumpet": {
        "name": "Trumpet",
        "program": 56,
        "icon": "🎺",
        "filter": "volume=1.05,highpass=f=120,lowpass=f=8000,equalizer=f=2000:t=q:w=1.2:g=1.8"
    },
    "electric_piano": {
        "name": "Electric Rhodes Piano",
        "program": 4,
        "icon": "⚡",
        "filter": "volume=1.05,highpass=f=60,lowpass=f=10000"
    },
    "synth_lead": {
        "name": "Analog Synth Lead",
        "program": 80,
        "icon": "🎛️",
        "filter": "volume=1.0,highpass=f=80,lowpass=f=9000,equalizer=f=1800:t=q:w=1.2:g=1.5"
    },
}


def clean_backing_vocals(backing_path: Path, output_dir: Path) -> Path:
    """Re-separate the accompaniment to catch residual backing singers/reverb."""
    subprocess.run([
        str(DEMUCS_BIN), "-d", "mps", "-n", "htdemucs_ft",
        "--two-stems", "vocals", "--shifts", "2", "--overlap", "0.25",
        "-o", str(output_dir), str(backing_path)
    ], check=True)
    cleaned = output_dir / "htdemucs_ft" / backing_path.stem / "no_vocals.wav"
    if not cleaned.exists():
        raise RuntimeError("Residual vocal cleanup did not produce a backing track")
    return cleaned


def cover_mix_filter(lead_path: Path, inst_filter: str) -> str:
    """Set lead level from active phrases and gently duck the backing under it."""
    audio, sr = sf.read(str(lead_path), dtype="float32", always_2d=True)
    hop = max(1, int(sr * 0.05))
    levels = np.array([np.sqrt(np.mean(audio[i:i + hop] ** 2))
                       for i in range(0, len(audio), hop)])
    active = levels[levels > max(0.001, float(levels.max(initial=0)) * 0.1)]
    phrase_rms = float(np.median(active)) if len(active) else 0.12
    peak = float(np.max(np.abs(audio), initial=0))
    gain = min(8.0, 0.12 / max(phrase_rms, 1e-6), 0.72 / max(peak, 1e-6))
    return (
        f"[1:a]volume={gain:.6f},{inst_filter},"
        "acompressor=threshold=0.18:ratio=2:attack=10:release=120:makeup=1,"
        "apad,asplit=2[lead][key];"
        "[0:a]volume=0.8[bg];"
        "[bg][key]sidechaincompress=threshold=0.04:ratio=3:attack=15:release=220:"
        "knee=4:makeup=1[ducked];"
        "[ducked][lead]amix=inputs=2:duration=first:dropout_transition=0:normalize=0,"
        "alimiter=limit=0.96:attack=5:release=80:level=0:latency=1"
    )


def clean_url(url: str) -> str:
    """Strip playlist and tracking parameters from YouTube URLs."""
    try:
        u = urlparse(url.strip())
        if "youtube.com" in u.netloc and "/watch" in u.path:
            qs = parse_qs(u.query)
            if "v" in qs:
                return urlunparse((u.scheme, u.netloc, u.path, "", urlencode({"v": qs["v"][0]}), ""))
        elif "youtu.be" in u.netloc:
            path = u.path.strip("/")
            return f"https://www.youtube.com/watch?v={path}"
    except Exception:
        pass
    return url.strip()


def safe_export_title(title: str, task_id: str) -> str:
    """Sanitize a track title for safe export filenames."""
    safe_title = "".join(c for c in title if c.isalnum() or c in (" ", "-", "_", "(", ")", ".")).strip()
    return safe_title or f"Track_{task_id}"


def move_to_trash(path: Path) -> bool:
    """Moves a file or folder safely to macOS Trash."""
    if not path.exists():
        return False
    try:
        escaped = str(path).replace('"', '\\"')
        res = subprocess.run(
            ["osascript", "-e", f'tell application "Finder" to delete POSIX file "{escaped}"'],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            check=False
        )
        if res.returncode == 0:
            return True
    except Exception:
        pass
    
    try:
        trash_dir = Path.home() / ".Trash"
        if trash_dir.exists():
            dest = trash_dir / path.name
            if dest.exists():
                dest = trash_dir / f"{path.stem}_{int(time.time())}{path.suffix}"
            shutil.move(str(path), str(dest))
            return True
    except Exception as e:
        logger.error(f"Fallback trash error for {path}: {e}")
    return False


def extract_and_clean_vocal_melody(vocals_wav_path: Path, clean_midi_path: Path, program_num: int) -> int:
    """
    High-Fidelity Neural Predominant Vocal Melody Transcription & Monophonic Lead Extraction:
    1. Acoustic Energy Conditioning & Pre-flight:
       Loads isolated vocal audio (WAV) via librosa and computes RMS energy profile.
    2. Predominant Vocal Melody Transcription:
       Runs Basic Pitch neural inference with `melodia_trick=True` for salient vocal line extraction.
       Uses musical vocal thresholds (onset_threshold=0.42, frame_threshold=0.27) to preserve natural
       consonant attacks on the beat without timing delay.
    3. Acoustic Energy Gate (Silence Hallucination & Intro Bleed Elimination):
       Validates every candidate note event against actual vocal acoustic energy (RMS >= -42.0 dB).
       Discards silence hallucinations and intro/interlude Demucs bleed (e.g. harsh intro chords).
    4. Anti-Stutter & Vibrato Debounce:
       Merges consecutive note hits of the exact same pitch within a 130ms window, turning vibrato fluttering
       into smooth, soaring sustained notes.
    5. Strictly Monophonic Lead Construction & Harmonic Overtone Suppression:
       Filters out vocal overtones (+4, +5, +7, +12, +14, +16, +19, +24 semitones) relative to the fundamental.
       Prevents rapid pitch oscillation (voice crack squeaks) and ensures zero overlapping notes.
       Enforces smooth legato transitions without leaving micro-fragments (< 60ms).
    6. Outro Chant & Dynamic Phrasing:
       Prunes isolated ghost notes while accurately preserving rhythmic staccato vocal punches and outro chants ('oh-oh-oh').
    7. Formats Clean General MIDI File:
       Applies proper program change, velocity scaled musically (68-112), and accurate delta timing.
    """
    logger.info(f"Extracting vocal melody from {vocals_wav_path} with Basic Pitch & acoustic validation...")

    # 1. Load vocals for acoustic validation
    y, sr = librosa.load(str(vocals_wav_path), sr=22050)

    # 2. Run Basic Pitch with refined thresholds
    model_output, midi_data, raw_events = predict(
        str(vocals_wav_path),
        onset_threshold=0.42,
        frame_threshold=0.27,
        minimum_note_length=80,
        minimum_frequency=80,
        maximum_frequency=1200,
        melodia_trick=True
    )

    # 3. Filter notes that lack acoustic vocal energy (rms < -42dB)
    valid_events = []
    for start, end, pitch, amp, _ in raw_events:
        start_s = float(start)
        end_s = float(end)
        i_start = int(start_s * sr)
        i_end = int(end_s * sr)
        if i_end <= i_start:
            continue
        chunk = y[i_start:i_end]
        if len(chunk) == 0:
            continue
        rms = np.sqrt(np.mean(chunk**2))
        rms_db = 20 * np.log10(max(rms, 1e-6))
        if rms_db > -42.0:
            valid_events.append({
                'start': start_s, 'end': end_s, 'dur': end_s - start_s,
                'note': int(pitch), 'amp': float(amp), 'rms_db': rms_db
            })

    valid_events.sort(key=lambda e: (e['start'], -e['amp']))

    # 4. Debounce same pitch within 130ms (anti-stutter on vibrato)
    debounced = []
    for e in valid_events:
        if not debounced:
            debounced.append(dict(e))
            continue
        last = debounced[-1]
        if e['note'] == last['note'] and (e['start'] - last['end']) <= 0.13:
            last['end'] = max(last['end'], e['end'])
            last['dur'] = last['end'] - last['start']
            last['amp'] = max(last['amp'], e['amp'])
        else:
            debounced.append(dict(e))

    # 5. Monophonic Lead Construction & Harmonic Overtone Suppression
    HARMONICS = {4, 5, 7, 12, 14, 16, 19, 24}
    monophonic = []
    for e in debounced:
        # Drop rogue squeaks above note 79 (G5) in male/pop vocals unless sustained and very high amp
        if e['note'] > 79 and (e['amp'] < 0.70 or e['dur'] < 0.20):
            continue

        if not monophonic:
            monophonic.append(dict(e))
            continue

        prev = monophonic[-1]
        if e['start'] >= prev['end']:
            monophonic.append(dict(e))
            continue

        # Overlapping:
        p_diff = abs(e['note'] - prev['note'])

        # Harmonic overtone checks
        if p_diff in HARMONICS:
            if e['note'] > prev['note']:
                # Higher overtone (e.g. +7, +12, +19)
                if e['amp'] < prev['amp'] * 1.30 or e['dur'] < 0.20:
                    continue
            else:
                # Prev was overtone, e is fundamental
                if prev['amp'] < e['amp'] * 1.30 or prev['dur'] < 0.16:
                    monophonic.pop()
                    if monophonic:
                        prev = monophonic[-1]
                    else:
                        monophonic.append(dict(e))
                        continue

        # Clean legato transition
        if e['start'] < prev['end']:
            if (e['start'] - prev['start']) <= 0.06 and e['amp'] > prev['amp']:
                monophonic[-1] = dict(e)
                continue

            if e['dur'] < 0.09 and prev['dur'] > 0.20 and e['amp'] <= prev['amp']:
                continue

            if e['start'] > prev['start']:
                prev['end'] = e['start']
                prev['dur'] = prev['end'] - prev['start']
                if prev['dur'] < 0.06:
                    monophonic.pop()
                monophonic.append(dict(e))

    # 6. Strictly Monophonic Non-overlapping Guarantee
    final_melody = []
    for n in monophonic:
        if not final_melody:
            final_melody.append(dict(n))
            continue
        last = final_melody[-1]
        if n['note'] == last['note'] and (n['start'] - last['end']) <= 0.12:
            last['end'] = max(last['end'], n['end'])
            last['dur'] = last['end'] - last['start']
        elif n['start'] < last['end']:
            last['end'] = n['start']
            last['dur'] = last['end'] - last['start']
            if last['dur'] >= 0.06:
                final_melody.append(dict(n))
        else:
            final_melody.append(dict(n))

    # 7. Prune isolated micro-notes (< 140ms with > 1.2s silence before and after)
    pruned = []
    for i, n in enumerate(final_melody):
        prev_end = final_melody[i-1]['end'] if i > 0 else 0
        next_start = final_melody[i+1]['start'] if i < len(final_melody)-1 else 999999
        gap_before = n['start'] - prev_end
        gap_after = next_start - n['end']

        if n['dur'] < 0.14 and gap_before > 1.2 and gap_after > 1.2:
            continue
        if n['start'] < 15.0 and (gap_before > 0.8 or gap_after > 0.8):
            continue
        pruned.append(n)

    # 8. Build clean MIDI file
    ticks_per_beat = 480
    tempo = 500000  # 120 bpm default
    ticks_per_sec = ticks_per_beat / (tempo / 1e6)

    clean_mid = mido.MidiFile(ticks_per_beat=ticks_per_beat)
    new_track = mido.MidiTrack()
    clean_mid.tracks.append(new_track)
    new_track.append(mido.Message("program_change", program=program_num, time=0))

    events = []
    for n in pruned:
        st_tick = int(n['start'] * ticks_per_sec)
        end_tick = int(n['end'] * ticks_per_sec)
        vel = min(112, max(68, int(50 + n['amp'] * 70)))
        events.append((st_tick, "note_on", n['note'], vel))
        events.append((end_tick, "note_off", n['note'], 0))

    events.sort(key=lambda x: (x[0], 0 if x[1] == "note_off" else 1))

    last_tick = 0
    for tick, evt_type, note_num, vel in events:
        delta = max(0, tick - last_tick)
        last_tick = tick
        if evt_type == "note_on":
            new_track.append(mido.Message("note_on", note=note_num, velocity=vel, time=delta))
        else:
            new_track.append(mido.Message("note_off", note=note_num, velocity=0, time=delta))

    clean_mid.save(str(clean_midi_path))
    logger.info(f"Generated clean monophonic vocal melody MIDI: {clean_midi_path} with {len(pruned)} notes")
    return len(pruned)


def clean_vocal_midi(raw_midi_path: Path, clean_midi_path: Path, program_num: int):
    """Compatibility wrapper for cleaning raw Basic Pitch MIDI files."""
    mid = mido.MidiFile(str(raw_midi_path))
    ticks_per_beat = mid.ticks_per_beat or 480
    tempo = 500000
    for track in mid.tracks:
        for msg in track:
            if msg.type == "set_tempo":
                tempo = msg.tempo
                break
    ms_per_tick = (tempo / 1000.0) / ticks_per_beat

    raw_notes = []
    for track in mid.tracks:
        curr_tick = 0
        active_notes = {}
        for msg in track:
            curr_tick += msg.time
            if msg.type == "note_on" and msg.velocity > 0:
                if msg.velocity >= 25 and (36 <= msg.note <= 85):
                    active_notes[msg.note] = (curr_tick, msg.velocity)
            elif msg.type == "note_off" or (msg.type == "note_on" and msg.velocity == 0):
                if msg.note in active_notes:
                    start_tick, vel = active_notes.pop(msg.note)
                    raw_notes.append({
                        "start": (start_tick * ms_per_tick) / 1000.0,
                        "end": (curr_tick * ms_per_tick) / 1000.0,
                        "dur": ((curr_tick - start_tick) * ms_per_tick) / 1000.0,
                        "note": msg.note,
                        "amp": vel / 127.0
                    })

    raw_notes.sort(key=lambda n: (n["start"], -n["amp"]))

    # Debounce same pitch
    debounced = []
    for e in raw_notes:
        if not debounced:
            debounced.append(dict(e))
            continue
        last = debounced[-1]
        if e['note'] == last['note'] and (e['start'] - last['end']) <= 0.13:
            last['end'] = max(last['end'], e['end'])
            last['dur'] = last['end'] - last['start']
            last['amp'] = max(last['amp'], e['amp'])
        else:
            debounced.append(dict(e))

    HARMONICS = {4, 5, 7, 12, 14, 16, 19, 24}
    monophonic = []
    for e in debounced:
        if e['note'] > 79 and e['amp'] < 0.70:
            continue
        if not monophonic:
            monophonic.append(dict(e))
            continue
        prev = monophonic[-1]
        if e['start'] >= prev['end']:
            monophonic.append(dict(e))
            continue
        p_diff = abs(e['note'] - prev['note'])
        if p_diff in HARMONICS:
            if e['note'] > prev['note']:
                if e['amp'] < prev['amp'] * 1.30 or e['dur'] < 0.20:
                    continue
            else:
                if prev['amp'] < e['amp'] * 1.30 or prev['dur'] < 0.16:
                    monophonic.pop()
                    if monophonic:
                        prev = monophonic[-1]
                    else:
                        monophonic.append(dict(e))
                        continue
        if e['start'] < prev['end']:
            if (e['start'] - prev['start']) <= 0.06 and e['amp'] > prev['amp']:
                monophonic[-1] = dict(e)
                continue
            if e['dur'] < 0.09 and prev['dur'] > 0.20 and e['amp'] <= prev['amp']:
                continue
            if e['start'] > prev['start']:
                prev['end'] = e['start']
                prev['dur'] = prev['end'] - prev['start']
                if prev['dur'] < 0.06:
                    monophonic.pop()
                monophonic.append(dict(e))

    clean_mid = mido.MidiFile(ticks_per_beat=ticks_per_beat)
    new_track = mido.MidiTrack()
    clean_mid.tracks.append(new_track)
    new_track.append(mido.Message("program_change", program=program_num, time=0))
    ticks_per_sec = ticks_per_beat / (tempo / 1e6)

    events = []
    for n in monophonic:
        st_tick = int(n['start'] * ticks_per_sec)
        end_tick = int(n['end'] * ticks_per_sec)
        vel = min(112, max(68, int(50 + n['amp'] * 70)))
        events.append((st_tick, "note_on", n['note'], vel))
        events.append((end_tick, "note_off", n['note'], 0))
    events.sort(key=lambda x: (x[0], 0 if x[1] == "note_off" else 1))

    last_tick = 0
    for tick, evt_type, note_num, vel in events:
        delta = max(0, tick - last_tick)
        last_tick = tick
        if evt_type == "note_on":
            new_track.append(mido.Message("note_on", note=note_num, velocity=vel, time=delta))
        else:
            new_track.append(mido.Message("note_off", note=note_num, velocity=0, time=delta))
    clean_mid.save(str(clean_midi_path))


class SeparationTask:
    def __init__(
        self,
        task_id: str,
        title: str,
        source_type: str,
        mode: str = "cover",
        instrument: str = "piano"
    ):
        self.id = task_id
        self.title = title
        self.source_type = source_type  # "upload" or "url"
        self.mode = mode  # "cover" (instrumental cover) or "instrumental" (backing track only)
        self.instrument = instrument if instrument in INSTRUMENTS else "piano"
        self.status = "pending"  # pending, downloading, processing, completed, error
        self.progress_percent = 0
        self.progress_msg = "Task queued..."
        self.error_msg = ""
        self.stems: Dict[str, str] = {}  # stem_name -> filename
        self.exported_files: List[str] = []
        self.created_at = time.time()
        self.task_dir = STORAGE_DIR / task_id
        self.task_dir.mkdir(parents=True, exist_ok=True)

    def to_dict(self) -> Dict[str, Any]:
        inst_info = INSTRUMENTS.get(self.instrument, INSTRUMENTS["piano"])
        return {
            "id": self.id,
            "title": self.title,
            "source_type": self.source_type,
            "mode": self.mode,
            "instrument": self.instrument,
            "instrument_name": inst_info["name"],
            "instrument_icon": inst_info["icon"],
            "status": self.status,
            "progress_percent": self.progress_percent,
            "progress_msg": self.progress_msg,
            "error_msg": self.error_msg,
            "stems": self.stems,
            "exported_files": self.exported_files,
            "created_at": self.created_at,
        }

    def save_meta(self):
        meta_file = self.task_dir / "meta.json"
        try:
            with open(meta_file, "w") as f:
                json.dump(self.to_dict(), f, indent=2)
        except Exception as e:
            logger.error(f"Failed to save meta for {self.id}: {e}")

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "SeparationTask":
        task = cls(
            task_id=data["id"],
            title=data.get("title", "Untitled Track"),
            source_type=data.get("source_type", "upload"),
            mode=data.get("mode", "cover"),
            instrument=data.get("instrument", "piano"),
        )
        task.status = data.get("status", "completed")
        task.progress_percent = data.get("progress_percent", 100)
        task.progress_msg = data.get("progress_msg", "Completed")
        task.error_msg = data.get("error_msg", "")
        task.stems = data.get("stems", {})
        task.exported_files = data.get("exported_files", [])
        task.created_at = data.get("created_at", time.time())
        return task


class Engine:
    def __init__(self):
        self.tasks: Dict[str, SeparationTask] = {}
        self.queue: List[str] = []
        self.lock = threading.Lock()
        self.worker_thread = threading.Thread(target=self._process_queue, daemon=True)
        self._load_existing_tasks()
        self.worker_thread.start()

    def _is_task_output_present(self, task: SeparationTask) -> bool:
        """Return False if a task's storage dir or completed export is missing on disk."""
        if not task.task_dir.exists():
            return False

        if task.status != "completed":
            return True

        if task.stems and not any((task.task_dir / fname).exists() for fname in task.stems.values()):
            return False

        if GOOGLE_DRIVE_EXPORT_DIR.exists() and GOOGLE_DRIVE_EXPORT_DIR.is_dir():
            if task.exported_files:
                return any(Path(f).exists() for f in task.exported_files)

            safe_title = safe_export_title(task.title, task.id)
            inst_data = INSTRUMENTS.get(task.instrument, INSTRUMENTS["piano"])
            expected_candidates = [
                GOOGLE_DRIVE_EXPORT_DIR / f"{safe_title} ({inst_data['name']} Cover).mp3",
                GOOGLE_DRIVE_EXPORT_DIR / f"{safe_title} (Instrumental Backing).mp3",
            ]
            if any(p.exists() for p in expected_candidates):
                return True
            return any(
                p.is_file() and safe_title in p.name
                for p in GOOGLE_DRIVE_EXPORT_DIR.iterdir()
            )

        return True

    def _load_existing_tasks(self):
        for task_path in STORAGE_DIR.iterdir():
            if task_path.is_dir():
                meta_file = task_path / "meta.json"
                if meta_file.exists():
                    try:
                        with open(meta_file, "r") as f:
                            data = json.load(f)
                            task = SeparationTask.from_dict(data)
                    except Exception as e:
                        logger.warning(f"Could not load task {task_path.name}: {e}")
                        continue

                    if not self._is_task_output_present(task):
                        logger.info(
                            f"Pruning stale task {task.id} ({task.title}): output missing from output directory"
                        )
                        shutil.rmtree(str(task_path), ignore_errors=True)
                        continue

                    self.tasks[task.id] = task

    def create_task(
        self,
        title: str,
        source_type: str,
        mode: str = "cover",
        instrument: str = "piano"
    ) -> SeparationTask:
        task_id = str(uuid.uuid4())[:8]
        task = SeparationTask(task_id, title, source_type, mode, instrument)
        with self.lock:
            self.tasks[task_id] = task
            self.queue.append(task_id)
            task.save_meta()
        return task

    def get_task(self, task_id: str) -> Optional[SeparationTask]:
        return self.tasks.get(task_id)

    def get_recent_tasks(self) -> List[Dict[str, Any]]:
        with self.lock:
            snapshot = list(self.tasks.items())

        stale_tasks = [
            (task_id, task)
            for task_id, task in snapshot
            if not self._is_task_output_present(task)
        ]

        if stale_tasks:
            with self.lock:
                for task_id, task in stale_tasks:
                    if self.tasks.get(task_id) is task and task_id not in self.queue:
                        self.tasks.pop(task_id, None)
            for _, task in stale_tasks:
                logger.info(
                    f"Pruning stale task {task.id} ({task.title}): output missing from output directory"
                )
                if task.task_dir.exists():
                    shutil.rmtree(str(task.task_dir), ignore_errors=True)

        with self.lock:
            sorted_tasks = sorted(self.tasks.values(), key=lambda t: t.created_at, reverse=True)
            return [t.to_dict() for t in sorted_tasks[:25]]

    def delete_task(self, task_id: str) -> bool:
        with self.lock:
            task = self.tasks.pop(task_id, None)
            if task_id in self.queue:
                self.queue.remove(task_id)

        target_dir = task.task_dir if task else (STORAGE_DIR / task_id)
        if target_dir.exists():
            try:
                shutil.rmtree(str(target_dir), ignore_errors=True)
                logger.info(f"Deleted task storage: {target_dir}")
                return True
            except Exception as e:
                logger.error(f"Failed to delete task dir {target_dir}: {e}")
        return task is not None

    def trash_task(self, task_id: str) -> Dict[str, Any]:
        with self.lock:
            task = self.tasks.pop(task_id, None)
            if task_id in self.queue:
                self.queue.remove(task_id)

        trashed = []
        # 1. Trash exported files in Google Drive
        if task and hasattr(task, "exported_files"):
            for f_str in task.exported_files:
                p = Path(f_str)
                if p.exists() and move_to_trash(p):
                    trashed.append(str(p))

        # Also search Google Drive for any matching title
        if task and task.title:
            safe_title = safe_export_title(task.title, task.id)
            if safe_title and GOOGLE_DRIVE_EXPORT_DIR.exists():
                for p in GOOGLE_DRIVE_EXPORT_DIR.iterdir():
                    if p.is_file() and safe_title in p.name and str(p) not in trashed:
                        if move_to_trash(p):
                            trashed.append(str(p))

        # 2. Trash local task storage directory
        target_dir = task.task_dir if task else (STORAGE_DIR / task_id)
        if target_dir.exists():
            if move_to_trash(target_dir):
                trashed.append(str(target_dir))
            else:
                shutil.rmtree(str(target_dir), ignore_errors=True)

        logger.info(f"Trashed task {task_id} and files: {trashed}")
        return {"status": "ok", "trashed": trashed}

    def _process_queue(self):
        while True:
            task_id = None
            with self.lock:
                if self.queue:
                    task_id = self.queue.pop(0)

            if not task_id:
                time.sleep(0.5)
                continue

            task = self.tasks.get(task_id)
            if not task:
                continue

            try:
                self._run_task(task)
            except Exception as e:
                logger.exception(f"Error processing task {task.id}: {e}")
                task.status = "error"
                task.error_msg = str(e)
                task.progress_msg = f"Failed: {e}"
                task.save_meta()

    def _run_task(self, task: SeparationTask):
        input_audio = task.task_dir / "input.wav"

        # 1. Download if URL
        if task.source_type == "url":
            url_file = task.task_dir / "source_url.txt"
            if not url_file.exists():
                raise RuntimeError("Source URL missing")
            with open(url_file, "r") as f:
                raw_url = f.read().strip()

            target_url = clean_url(raw_url)
            logger.info(f"Target download URL: {target_url}")

            task.status = "downloading"
            task.progress_percent = 5
            task.progress_msg = "Fetching audio from link..."
            task.save_meta()

            out_template = str(task.task_dir / "dl_audio.%(ext)s")

            def ytdl_progress_hook(d):
                if d.get("status") == "downloading":
                    total = d.get("total_bytes") or d.get("total_bytes_estimate") or 0
                    downloaded = d.get("downloaded_bytes") or 0
                    if total > 0:
                        pct = int(downloaded / total * 15)
                        task.progress_percent = 5 + pct
                        task.progress_msg = f"Downloading audio ({int(downloaded/total*100)}%)..."
                        task.save_meta()
                elif d.get("status") == "finished":
                    task.progress_percent = 20
                    task.progress_msg = "Extracting lossless audio..."
                    task.save_meta()

            ydl_opts = {
                "format": "bestaudio/best",
                "postprocessors": [{
                    "key": "FFmpegExtractAudio",
                    "preferredcodec": "wav",
                }],
                "outtmpl": out_template,
                "noplaylist": True,
                "quiet": True,
                "remote_components": ["ejs:github"],
                "progress_hooks": [ytdl_progress_hook],
            }

            with yt_dlp.YoutubeDL(ydl_opts) as ydl:
                info = ydl.extract_info(target_url, download=True)
                title = info.get("title")
                if title:
                    task.title = title

            dl_wav = task.task_dir / "dl_audio.wav"
            if not dl_wav.exists():
                candidates = list(task.task_dir.glob("dl_audio.*"))
                if not candidates:
                    raise RuntimeError("Failed to locate downloaded audio file")
                subprocess.run([
                    FFMPEG_BIN, "-y", "-i", str(candidates[0]),
                    "-ar", "44100", "-ac", "2", str(input_audio)
                ], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            else:
                shutil.move(str(dl_wav), str(input_audio))

            # Immediately delete any raw downloaded dl_audio.* files
            for f in task.task_dir.glob("dl_audio.*"):
                try:
                    f.unlink()
                except Exception:
                    pass
        else:
            # Uploaded file conversion to high-quality wav if needed
            uploaded_raw = task.task_dir / "input_raw"
            if uploaded_raw.exists():
                subprocess.run([
                    FFMPEG_BIN, "-y", "-i", str(uploaded_raw),
                    "-ar", "44100", "-ac", "2", str(input_audio)
                ], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                try:
                    uploaded_raw.unlink()
                except Exception:
                    pass

        if not input_audio.exists():
            raise RuntimeError("Input audio file not found")

        # Encode reference original.mp3
        orig_mp3 = task.task_dir / "original.mp3"
        subprocess.run([
            FFMPEG_BIN, "-y", "-i", str(input_audio),
            "-c:a", "libmp3lame", "-b:a", "320k", str(orig_mp3)
        ], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        task.stems["original"] = "original.mp3"

        # 2. Run Demucs Separation with Fine-Tuned Model and Equivariant Shifts (Anti-Bleed)
        task.status = "processing"
        task.progress_percent = 25
        task.progress_msg = "Separating vocals with fine-tuned HTDemucs-FT (Anti-bleed 2x shifts)..."
        task.save_meta()

        demucs_out = task.task_dir / "demucs_out"
        demucs_out.mkdir(parents=True, exist_ok=True)

        # First separation pass; a second pass below targets residual vocals in the backing.
        model_name = "htdemucs_ft"
        cmd = [
            str(DEMUCS_BIN),
            "-d", "mps",
            "-n", model_name,
            "--two-stems", "vocals",
            "--shifts", "2",
            "--overlap", "0.25",
            "-o", str(demucs_out),
            str(input_audio),
        ]

        logger.info(f"Running Demucs: {' '.join(cmd)}")
        process = subprocess.Popen(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            bufsize=1
        )

        for line in iter(process.stdout.readline, ""):
            line_str = line.strip()
            if "%" in line_str:
                try:
                    percent_part = line_str.split("%")[0].strip().split()[-1]
                    p_val = int(float(percent_part))
                    task.progress_percent = 25 + int(p_val * 0.40)
                    task.progress_msg = f"Demucs separating on Metal MPS ({p_val}%)..."
                    task.save_meta()
                except Exception:
                    pass

        process.wait()
        if process.returncode != 0:
            raise RuntimeError(f"Demucs separation process returned code {process.returncode}")

        # Locate separated WAV files
        model_subfolder = demucs_out / model_name
        if not model_subfolder.exists():
            folders = [d for d in demucs_out.iterdir() if d.is_dir()]
            if not folders:
                raise RuntimeError("Demucs did not output expected folder")
            model_subfolder = folders[0]

        stem_folders = list(model_subfolder.glob("*"))
        if not stem_folders:
            raise RuntimeError("Demucs did not output expected folder")
        track_folder = stem_folders[0]

        vocals_wav = track_folder / "vocals.wav"
        no_vocals_wav = track_folder / "no_vocals.wav"

        if not no_vocals_wav.exists() or not vocals_wav.exists():
            raise RuntimeError("Separated stems not found in Demucs output")

        task.progress_percent = 66
        task.progress_msg = "Cleaning residual backing vocals and vocal reverb..."
        task.save_meta()
        no_vocals_wav = clean_backing_vocals(no_vocals_wav, demucs_out / "residual_cleanup")

        # Create pristine 320k MP3 backing track
        inst_mp3 = task.task_dir / "instrumental.mp3"
        subprocess.run([
            FFMPEG_BIN, "-y", "-i", str(no_vocals_wav),
            "-c:a", "libmp3lame", "-b:a", "320k", str(inst_mp3)
        ], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        task.stems["instrumental"] = "instrumental.mp3"

        # Create pristine 320k MP3 isolated vocals
        vocals_mp3 = task.task_dir / "vocals.mp3"
        subprocess.run([
            FFMPEG_BIN, "-y", "-i", str(vocals_wav),
            "-c:a", "libmp3lame", "-b:a", "320k", str(vocals_mp3)
        ], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        task.stems["vocals"] = "vocals.mp3"

        # 3. Mode: Instrumental Cover (Replace Singer's Vocal Melody with Instrument)
        if task.mode == "cover":
            task.progress_percent = 70
            task.progress_msg = "Transcribing vocal melody with Basic Pitch & acoustic validation..."
            task.save_meta()

            clean_midi = task.task_dir / "melody.mid"
            inst_data = INSTRUMENTS.get(task.instrument, INSTRUMENTS["piano"])
            prog_num = inst_data["program"]

            # Transcribe vocal melody with neural predominant pitch tracking, acoustic validation,
            # and harmonic overtone suppression
            extract_and_clean_vocal_melody(vocals_wav, clean_midi, prog_num)
            task.stems["midi"] = "melody.mid"

            # 4. Synthesize Lead Instrument with FluidSynth & FluidR3 SoundFont
            task.progress_percent = 82
            task.progress_msg = f"Synthesizing {inst_data['name']} melody with FluidR3..."
            task.save_meta()

            synth_lead_wav = task.task_dir / "melody_lead.wav"
            synth_cmd = [
                FLUIDSYNTH_BIN,
                "-ni", "-r", "44100",
                "-g", "0.48",
                "-R", "1",
                "-C", "1",
                "-F", str(synth_lead_wav),
                str(SOUNDFONT_PATH),
                str(clean_midi)
            ]
            logger.info(f"Running FluidSynth: {' '.join(synth_cmd)}")
            subprocess.run(synth_cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=True)

            # Encode solo melody lead MP3
            lead_mp3 = task.task_dir / "melody_lead.mp3"
            subprocess.run([
                FFMPEG_BIN, "-y", "-i", str(synth_lead_wav),
                "-c:a", "libmp3lame", "-b:a", "320k", str(lead_mp3)
            ], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            task.stems["melody_lead"] = "melody_lead.mp3"

            # 5. Master Final Instrumental Cover Mixdown
            task.progress_percent = 92
            task.progress_msg = f"Mixing {inst_data['name']} lead into backing track..."
            task.save_meta()

            cover_mp3 = task.task_dir / "cover.mp3"
            inst_filter = inst_data.get("filter", "volume=1.05")
            mix_cmd = [
                FFMPEG_BIN, "-y",
                "-i", str(no_vocals_wav),
                "-i", str(synth_lead_wav),
                "-filter_complex",
                cover_mix_filter(synth_lead_wav, inst_filter),
                "-c:a", "libmp3lame",
                "-b:a", "320k",
                str(cover_mp3)
            ]
            subprocess.run(mix_cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=True)
            task.stems["cover"] = "cover.mp3"

            # Cleanup heavy intermediate WAVs
            try:
                if synth_lead_wav.exists():
                    synth_lead_wav.unlink()
            except Exception:
                pass

        # Cleanup demucs directory, downloaded files, and intermediate wavs
        try:
            shutil.rmtree(str(demucs_out), ignore_errors=True)
            for pattern in ("dl_audio.*", "input.*", "input_raw", "source_url.txt", "original.*", "vocals_gated.*"):
                for f in task.task_dir.glob(pattern):
                    try:
                        f.unlink()
                    except Exception:
                        pass
            task.stems.pop("original", None)
        except Exception:
            pass

        # Automatically save generation to Google Drive Instrumentalized folder
        try:
            GOOGLE_DRIVE_EXPORT_DIR.mkdir(parents=True, exist_ok=True)
            safe_title = safe_export_title(task.title, task.id)

            inst_data = INSTRUMENTS.get(task.instrument, INSTRUMENTS["piano"])
            if "cover" in task.stems:
                dest_file = GOOGLE_DRIVE_EXPORT_DIR / f"{safe_title} ({inst_data['name']} Cover).mp3"
                shutil.copy2(str(task.task_dir / task.stems["cover"]), str(dest_file))
                task.exported_files.append(str(dest_file))
                logger.info(f"Automatically saved generation to Google Drive: {dest_file}")
            elif "instrumental" in task.stems:
                dest_file = GOOGLE_DRIVE_EXPORT_DIR / f"{safe_title} (Instrumental Backing).mp3"
                shutil.copy2(str(task.task_dir / task.stems["instrumental"]), str(dest_file))
                task.exported_files.append(str(dest_file))
                logger.info(f"Automatically saved generation to Google Drive: {dest_file}")
        except Exception as e:
            logger.error(f"Failed to auto-save to Google Drive: {e}")

        task.status = "completed"
        task.progress_percent = 100
        task.progress_msg = "Instrumental cover complete! Saved to Google Drive."
        task.save_meta()
        logger.info(f"Task {task.id} completed successfully. Stems: {list(task.stems.keys())}")


# Singleton instance
engine = Engine()
