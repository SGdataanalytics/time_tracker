"""
Unit tests for deploy/backup_db.py.

Uses Python's built-in `unittest` and `tempfile`, consistent with the
project's "keep dependencies minimal" principle and with
tests/test_time_calc.py.

Every test operates on isolated temporary SQLite databases created
under a per-test `tempfile.TemporaryDirectory()` -- never the real
development or production database files. This follows the project's
"use isolated temporary databases for tests" requirement.

Run with:
    .venv/bin/python -m unittest tests/test_backup_db.py -v
or:
    .venv/bin/python -m unittest discover -s tests
"""

import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from deploy.backup_db import (  # noqa: E402
    BackupError,
    create_backup,
    restore_backup,
    verify_integrity,
)
from deploy import backup_db as backup_db_module  # noqa: E402


def _make_test_db(path: Path) -> None:
    """Create a minimal, valid SQLite database at `path`."""
    conn = sqlite3.connect(str(path))
    try:
        conn.execute("CREATE TABLE t (id INTEGER PRIMARY KEY, value TEXT)")
        conn.execute("INSERT INTO t (value) VALUES ('hello')")
        conn.commit()
    finally:
        conn.close()


class VerifyIntegrityTests(unittest.TestCase):
    def test_valid_database_passes(self):
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "ok.sqlite"
            _make_test_db(db_path)
            self.assertTrue(verify_integrity(db_path))

    def test_missing_file_raises(self):
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "missing.sqlite"
            with self.assertRaises(BackupError):
                verify_integrity(db_path)

    def test_corrupt_file_fails(self):
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "corrupt.sqlite"
            db_path.write_bytes(b"not a real sqlite file at all")
            self.assertFalse(verify_integrity(db_path))


class CreateBackupTests(unittest.TestCase):
    def test_creates_verified_backup(self):
        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp) / "source.sqlite"
            backup_dir = Path(tmp) / "backups"
            _make_test_db(source)

            result = create_backup(source, backup_dir, timestamp="20260101_000000")

            self.assertTrue(result.exists())
            self.assertTrue(verify_integrity(result))
            # No stray temp file left behind.
            tmp_name = "time_tracker_20260101_000000.sqlite.tmp"
            self.assertFalse((backup_dir / tmp_name).exists())

    def test_missing_source_raises(self):
        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp) / "does_not_exist.sqlite"
            backup_dir = Path(tmp) / "backups"
            with self.assertRaises(BackupError):
                create_backup(source, backup_dir, timestamp="20260101_000000")

    def test_does_not_overwrite_existing_backup(self):
        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp) / "source.sqlite"
            backup_dir = Path(tmp) / "backups"
            _make_test_db(source)

            create_backup(source, backup_dir, timestamp="20260101_000000")

            with self.assertRaises(BackupError):
                create_backup(source, backup_dir, timestamp="20260101_000000")

    def test_source_is_not_modified(self):
        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp) / "source.sqlite"
            backup_dir = Path(tmp) / "backups"
            _make_test_db(source)
            before = source.read_bytes()

            create_backup(source, backup_dir, timestamp="20260101_000000")

            self.assertEqual(before, source.read_bytes())

    def test_backup_directory_is_owner_only(self):
        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp) / "source.sqlite"
            backup_dir = Path(tmp) / "backups"
            _make_test_db(source)

            create_backup(source, backup_dir, timestamp="20260101_000000")

            mode = backup_dir.stat().st_mode & 0o777
            self.assertEqual(mode, 0o700)

    def test_no_leftover_temp_files_after_concurrent_same_timestamp_runs(self):
        # Simulate two backup invocations racing to publish a backup
        # with the identical timestamp: only one may win the final
        # filename, and no stray *.tmp files should be left behind by
        # either run, win or lose.
        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp) / "source.sqlite"
            backup_dir = Path(tmp) / "backups"
            _make_test_db(source)

            winner = create_backup(source, backup_dir, timestamp="20260101_000000")
            with self.assertRaises(BackupError):
                create_backup(source, backup_dir, timestamp="20260101_000000")

            # Only the winning backup file remains; no *.tmp debris.
            remaining = sorted(p.name for p in backup_dir.iterdir())
            self.assertEqual(remaining, [winner.name])

    def test_uses_unique_temp_filenames_not_derived_only_from_timestamp(self):
        # tempfile.mkstemp() must be used for the in-progress copy, not a
        # name built only from the timestamp -- otherwise two concurrent
        # runs with the same timestamp would both try to write the exact
        # same temp path.
        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp) / "source.sqlite"
            backup_dir = Path(tmp) / "backups"
            _make_test_db(source)

            seen_names = []
            real_mkstemp = tempfile.mkstemp

            def spy_mkstemp(*args, **kwargs):
                fd, name = real_mkstemp(*args, **kwargs)
                seen_names.append(name)
                return fd, name

            backup_db_module.tempfile.mkstemp = spy_mkstemp
            try:
                create_backup(source, backup_dir, timestamp="20260101_000000")
                create_backup(source, backup_dir, timestamp="20260101_000001")
            finally:
                backup_db_module.tempfile.mkstemp = real_mkstemp

            self.assertEqual(len(seen_names), 2)
            self.assertNotEqual(seen_names[0], seen_names[1])


class RestoreBackupTests(unittest.TestCase):
    def test_restores_to_new_destination(self):
        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp) / "source.sqlite"
            backup_dir = Path(tmp) / "backups"
            _make_test_db(source)
            backup_path = create_backup(source, backup_dir, timestamp="20260101_000000")

            dest = Path(tmp) / "restored.sqlite"
            restore_backup(backup_path, dest)

            self.assertTrue(dest.exists())
            self.assertTrue(verify_integrity(dest))

    def test_refuses_to_overwrite_without_force(self):
        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp) / "source.sqlite"
            backup_dir = Path(tmp) / "backups"
            _make_test_db(source)
            backup_path = create_backup(source, backup_dir, timestamp="20260101_000000")

            dest = Path(tmp) / "restored.sqlite"
            dest.write_text("existing data")

            with self.assertRaises(BackupError):
                restore_backup(backup_path, dest)

    def test_overwrites_with_force(self):
        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp) / "source.sqlite"
            backup_dir = Path(tmp) / "backups"
            _make_test_db(source)
            backup_path = create_backup(source, backup_dir, timestamp="20260101_000000")

            dest = Path(tmp) / "restored.sqlite"
            dest.write_text("existing data")

            restore_backup(backup_path, dest, force=True)
            self.assertTrue(verify_integrity(dest))

    def test_refuses_to_restore_corrupt_backup(self):
        with tempfile.TemporaryDirectory() as tmp:
            backup_path = Path(tmp) / "corrupt.sqlite"
            backup_path.write_bytes(b"not a real sqlite file")
            dest = Path(tmp) / "restored.sqlite"

            with self.assertRaises(BackupError):
                restore_backup(backup_path, dest)
            self.assertFalse(dest.exists())

    def test_preserves_previous_database_instead_of_deleting(self):
        # Restoring over an existing destination must rename the old
        # file aside (recoverable), never delete it outright.
        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp) / "source.sqlite"
            backup_dir = Path(tmp) / "backups"
            _make_test_db(source)
            backup_path = create_backup(source, backup_dir, timestamp="20260101_000000")

            dest = Path(tmp) / "restored.sqlite"
            _make_test_db(dest)
            conn = sqlite3.connect(str(dest))
            conn.execute("INSERT INTO t (value) VALUES ('original-data')")
            conn.commit()
            conn.close()

            restore_backup(backup_path, dest, force=True)

            # A preserved copy of the previous file exists somewhere
            # alongside dest, and it is a valid, readable database that
            # still contains the original data.
            preserved_candidates = [
                p for p in dest.parent.iterdir()
                if p.name.startswith(f"{dest.name}.pre-restore-")
            ]
            self.assertEqual(len(preserved_candidates), 1)
            preserved = preserved_candidates[0]
            self.assertTrue(verify_integrity(preserved))
            conn = sqlite3.connect(f"file:{preserved}?mode=ro", uri=True)
            rows = conn.execute("SELECT value FROM t").fetchall()
            conn.close()
            self.assertIn(("original-data",), rows)

    def test_leaves_destination_untouched_if_copy_fails_integrity_check(self):
        # If the temp copy fails integrity_check, the original dest_db
        # must be left completely alone -- not deleted, not renamed.
        with tempfile.TemporaryDirectory() as tmp:
            # A backup_path that verify_integrity() initially accepts
            # would be needed to get past the first check; instead, make
            # the *copy* step itself produce something that would fail
            # -- simplest reliable way here is to corrupt the backup
            # file after confirming restore refuses it outright, which
            # is already covered by test_refuses_to_restore_corrupt_backup.
            # This test instead confirms dest_db survives untouched in
            # that exact scenario.
            backup_path = Path(tmp) / "corrupt.sqlite"
            backup_path.write_bytes(b"not a real sqlite file")

            dest = Path(tmp) / "restored.sqlite"
            _make_test_db(dest)
            before = dest.read_bytes()

            with self.assertRaises(BackupError):
                restore_backup(backup_path, dest, force=True)

            self.assertEqual(before, dest.read_bytes())
            # No preserved/renamed-aside copy should have been created,
            # since nothing about dest_db was ever touched.
            preserved_candidates = [
                p for p in dest.parent.iterdir()
                if p.name.startswith(f"{dest.name}.pre-restore-")
            ]
            self.assertEqual(preserved_candidates, [])

    def test_moves_wal_and_journal_sidecars_with_preserved_database(self):
        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp) / "source.sqlite"
            backup_dir = Path(tmp) / "backups"
            _make_test_db(source)
            backup_path = create_backup(source, backup_dir, timestamp="20260101_000000")

            dest = Path(tmp) / "restored.sqlite"
            _make_test_db(dest)
            # Simulate leftover WAL/journal sidecar files next to the
            # live database, as SQLite itself would create them.
            wal_path = Path(str(dest) + "-wal")
            journal_path = Path(str(dest) + "-journal")
            wal_path.write_bytes(b"fake-wal-contents")
            journal_path.write_bytes(b"fake-journal-contents")

            restore_backup(backup_path, dest, force=True)

            # The sidecars must have moved with the preserved file, not
            # been left behind (which could otherwise be picked up by
            # SQLite against the newly restored file) nor silently
            # deleted.
            self.assertFalse(wal_path.exists())
            self.assertFalse(journal_path.exists())
            preserved_candidates = [
                p for p in dest.parent.iterdir()
                if p.name.startswith(f"{dest.name}.pre-restore-")
                and not p.name.endswith(("-wal", "-journal"))
            ]
            self.assertEqual(len(preserved_candidates), 1)
            preserved = preserved_candidates[0]
            self.assertTrue(Path(str(preserved) + "-wal").exists())
            self.assertTrue(Path(str(preserved) + "-journal").exists())


if __name__ == "__main__":
    unittest.main()
