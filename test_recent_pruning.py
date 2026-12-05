"""Verify Recent Tracks prunes completed tasks missing from the output directory."""
import json
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

# Ensure we can import engine without touching real storage during Engine.__init__
with mock.patch("threading.Thread"):
    import engine as engine_mod


class RecentPruningTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.storage_dir = self.root / "storage"
        self.export_dir = self.root / "GoogleDriveExport"
        self.storage_dir.mkdir(parents=True)
        self.export_dir.mkdir(parents=True)

        self.storage_patch = mock.patch.object(engine_mod, "STORAGE_DIR", self.storage_dir)
        self.export_patch = mock.patch.object(engine_mod, "GOOGLE_DRIVE_EXPORT_DIR", self.export_dir)
        self.storage_patch.start()
        self.export_patch.start()

    def tearDown(self):
        self.storage_patch.stop()
        self.export_patch.stop()
        self.tmp.cleanup()

    def _make_engine(self):
        with mock.patch.object(threading, "Thread"):
            return engine_mod.Engine()

    def _write_task(self, task_id, title, status="completed", exported_files=None, stems=None, instrument="piano"):
        task_dir = self.storage_dir / task_id
        task_dir.mkdir(parents=True, exist_ok=True)
        stems = stems if stems is not None else {"cover": "cover.mp3"}
        for fname in stems.values():
            (task_dir / fname).write_bytes(b"mp3")
        meta = {
            "id": task_id,
            "title": title,
            "source_type": "url",
            "mode": "cover",
            "instrument": instrument,
            "status": status,
            "progress_percent": 100 if status == "completed" else 30,
            "progress_msg": "Done" if status == "completed" else "Working",
            "error_msg": "",
            "stems": stems,
            "exported_files": exported_files if exported_files is not None else [],
            "created_at": 1000.0,
        }
        (task_dir / "meta.json").write_text(json.dumps(meta))
        return task_dir

    def test_startup_prunes_completed_task_missing_from_output_dir(self):
        exported = self.export_dir / "Existing Song (Acoustic Grand Piano Cover).mp3"
        exported.write_bytes(b"audio")

        keep_dir = self._write_task("keep1111", "Existing Song", exported_files=[str(exported)])
        stale_dir = self._write_task(
            "stale222",
            "Deleted Song",
            exported_files=[str(self.export_dir / "Deleted Song (Acoustic Grand Piano Cover).mp3")],
        )
        active_dir = self._write_task("work3333", "In Progress Song", status="processing", stems={"original": "original.mp3"})

        eng = self._make_engine()
        recent_ids = [t["id"] for t in eng.get_recent_tasks()]

        self.assertIn("keep1111", recent_ids)
        self.assertIn("work3333", recent_ids)
        self.assertNotIn("stale222", recent_ids)
        self.assertTrue(keep_dir.exists())
        self.assertTrue(active_dir.exists())
        self.assertFalse(stale_dir.exists())

    def test_get_recent_prunes_after_external_delete(self):
        exported = self.export_dir / "Live Song (Acoustic Grand Piano Cover).mp3"
        exported.write_bytes(b"audio")
        task_dir = self._write_task("live4444", "Live Song", exported_files=[str(exported)])

        eng = self._make_engine()
        self.assertEqual([t["id"] for t in eng.get_recent_tasks()], ["live4444"])

        # User deletes file from output directory while server is running
        exported.unlink()

        self.assertEqual(eng.get_recent_tasks(), [])
        self.assertFalse(task_dir.exists())

    def test_legacy_task_without_exported_files_checks_output_dir(self):
        present = self.export_dir / "Legacy Present (Acoustic Grand Piano Cover).mp3"
        present.write_bytes(b"audio")

        self._write_task("leg11111", "Legacy Present", exported_files=[])
        stale_dir = self._write_task("leg22222", "Legacy Gone", exported_files=[])

        eng = self._make_engine()
        recent_ids = [t["id"] for t in eng.get_recent_tasks()]

        self.assertEqual(recent_ids, ["leg11111"])
        self.assertFalse(stale_dir.exists())

    def test_keeps_completed_task_if_output_dir_unmounted(self):
        self.export_dir.rmdir()
        self._write_task(
            "keep9999",
            "Offline Drive Song",
            exported_files=[str(self.export_dir / "Offline Drive Song (Acoustic Grand Piano Cover).mp3")],
        )

        eng = self._make_engine()
        self.assertEqual([t["id"] for t in eng.get_recent_tasks()], ["keep9999"])


if __name__ == "__main__":
    unittest.main()
