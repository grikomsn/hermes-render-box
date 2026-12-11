from __future__ import annotations

import importlib.util
import sqlite3
import tempfile
import unittest
import zipfile
from pathlib import Path


def load_state_sync():
    module_path = Path(__file__).resolve().parents[1] / "scripts" / "state-sync.py"
    spec = importlib.util.spec_from_file_location("state_sync", module_path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


ss = load_state_sync()


class ArchiveTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.home = self.root / "home"
        self.home.mkdir()

    def tearDown(self):
        self._tmp.cleanup()

    def _write(self, rel: str, text: str = "x") -> None:
        p = self.home / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text)

    def test_round_trip_with_exclusions_and_live_wal_db(self):
        self._write(".env", "KEY=1")
        self._write("config.yaml", "a: 1")
        self._write("memories/MEMORY.md", "remember")
        self._write("skills/mine/SKILL.md", "skill")
        self._write("logs/agent.log")            # root logs/ excluded
        self._write("checkpoints/abc/x")         # excluded anywhere
        self._write("skills/mine/node_modules/m.js")
        self._write("gateway.pid")
        self._write("kanban/.dispatcher.lock")
        db = sqlite3.connect(self.home / "state.db")
        db.execute("PRAGMA journal_mode=WAL")
        db.execute("CREATE TABLE t (v TEXT)")
        db.execute("INSERT INTO t VALUES ('committed')")
        db.commit()  # left open: data may live only in the -wal file

        zip_path = self.root / "out.zip"
        count, errors = ss.build_archive(self.home, zip_path)
        db.close()
        self.assertEqual(errors, [])
        names = set(zipfile.ZipFile(zip_path).namelist())
        self.assertEqual(names, {".env", "config.yaml", "memories/MEMORY.md",
                                 "skills/mine/SKILL.md", "state.db"})
        self.assertEqual(count, 5)

        restored = self.root / "restored"
        restored.mkdir()
        self.assertEqual(ss.safe_extract(zip_path, restored), 5)
        rows = sqlite3.connect(restored / "state.db").execute("SELECT v FROM t").fetchall()
        self.assertEqual(rows, [("committed",)])
        self.assertEqual((restored / ".env").stat().st_mode & 0o777, 0o600)

    def test_extract_refuses_path_traversal(self):
        zip_path = self.root / "evil.zip"
        with zipfile.ZipFile(zip_path, "w") as zf:
            zf.writestr("../escape.txt", "nope")
        with self.assertRaises(ValueError):
            ss.safe_extract(zip_path, self.home)
        self.assertFalse((self.root / "escape.txt").exists())


class ConfigTests(unittest.TestCase):
    def test_no_bucket_means_disabled(self):
        import os
        saved = {k: os.environ.pop(k) for k in list(os.environ) if k.startswith("STATE_S3_")}
        try:
            self.assertIsNone(ss.s3_config())
        finally:
            os.environ.update(saved)


if __name__ == "__main__":
    unittest.main()
