"""
Backup / verify / restore helper for the time_tracker SQLite database.

Uses only Python's built-in `sqlite3` module (no `sqlite3` CLI tool is
installed on the target server, and none is required).

Why the backup API instead of a plain file copy:
- If a writer happens to be mid-transaction, a plain file copy could
  capture a partially-written/corrupt state.
- `sqlite3.Connection.backup()` uses SQLite's own online backup API,
  which produces a consistent snapshot even while the source file is
  open/in use elsewhere, and is the officially recommended way to copy
  a live SQLite database.

Safety properties enforced here:
- The source database is always opened read-only (`mode=ro`); this
  script never writes to, locks for writing, or modifies the database
  it is backing up / restoring from.
- `umask 077` is set before any file or directory is created, so backup
  files, restored files, and the backup directory are never
  group/world-readable.
- **Backup creation is concurrency-safe**: the in-progress copy is
  written to a uniquely-named temporary file (`tempfile.mkstemp()`, not
  a name derived only from the timestamp), so two backup runs started
  in the same second never collide while writing. Publication to the
  final filename uses `os.link()` (a hard link), which atomically fails
  with `FileExistsError` if the final name already exists -- there is
  no window between "check if it exists" and "create it" in which a
  concurrent run could race past the check, unlike a plain rename.
  Existing backups are therefore never silently overwritten, even under
  concurrent invocation.
- A backup is only `PRAGMA integrity_check`-verified, then published,
  after the copy completes. An incomplete or corrupt backup is
  therefore never left under its final filename -- if verification
  fails, the temp file is removed and the command exits non-zero.
- **Restore is also temp-file-based and non-destructive**: the backup
  is first copied into a uniquely-named temporary file *in the
  destination's own directory* and verified there. Only once that
  verification succeeds is anything done to the existing destination
  file. If a destination file already exists, it is preserved (renamed
  aside, never deleted) rather than overwritten in place, and any
  SQLite rollback-journal/WAL/SHM sidecar files next to it are moved
  alongside it so the preserved copy stays internally consistent.
  Publishing the verified new file is then a single atomic rename.
- `restore` refuses to overwrite an existing destination file unless
  `--force` is passed, and refuses to restore from a backup that fails
  its own integrity check.

Usage:
    python3 deploy/backup_db.py backup  <source_db> <backup_dir>
    python3 deploy/backup_db.py verify  <db_path>
    python3 deploy/backup_db.py restore <backup_path> <dest_db> [--force]

See deploy/README.md for the full operational context (production
paths, migration steps, rollback). This script has no dependencies
beyond the Python standard library, so it can be run with any `python3`
(no project virtual environment required), including via `sudo -u
time-tracker python3 deploy/backup_db.py ...`.
"""

from __future__ import annotations

import argparse
import os
import sqlite3
import sys
import tempfile
from datetime import datetime
from pathlib import Path

# Suffixes SQLite may create next to a database file depending on
# journal mode: the classic rollback journal, and the WAL mode's
# write-ahead log + shared-memory index. A database file can have any
# (or none) of these present; all must travel together with it when a
# live database is preserved/moved, or stale ones could otherwise be
# picked up by SQLite and misapplied against an unrelated file.
_SQLITE_SIDECAR_SUFFIXES = ("-journal", "-wal", "-shm")


class BackupError(Exception):
    """Raised for any backup/verify/restore failure that should abort."""


def _open_readonly(db_path: Path) -> sqlite3.Connection:
    """Open an existing SQLite file strictly read-only.

    Uses the `file:` URI form with `mode=ro` so SQLite itself refuses to
    create a missing file or to write to the one that exists -- unlike
    a bare `sqlite3.connect(path)`, which silently creates an empty file
    if the path doesn't exist yet.
    """
    if not db_path.is_file():
        raise BackupError(f"No database file found at {db_path}")
    uri = f"file:{db_path.resolve()}?mode=ro"
    return sqlite3.connect(uri, uri=True)


def verify_integrity(db_path: Path) -> bool:
    """Return True if `PRAGMA integrity_check` reports "ok", else False.

    Opens the database read-only; never modifies it. Used both as the
    standalone `verify` command and internally by `create_backup()` and
    `restore_backup()` before trusting a file.
    """
    conn = _open_readonly(db_path)
    try:
        # A file that isn't a valid SQLite database at all (e.g.
        # corrupted beyond recognition, or not a database file to begin
        # with) makes PRAGMA integrity_check itself raise
        # sqlite3.DatabaseError, rather than returning a normal
        # "not ok" row. Treat that the same as a failed integrity check
        # -- the backup/restore is simply never trustworthy -- instead
        # of letting the exception escape to the caller.
        try:
            row = conn.execute("PRAGMA integrity_check").fetchone()
        except sqlite3.DatabaseError:
            return False
    finally:
        conn.close()
    return row is not None and row[0] == "ok"


def create_backup(
    source_db: Path, backup_dir: Path, timestamp: str | None = None
) -> Path:
    """Create a verified, timestamped backup of `source_db` under `backup_dir`.

    Returns the path to the finished backup file. Raises BackupError on
    any failure (missing source, existing target, failed integrity
    check). Never modifies `source_db`.

    Concurrency-safe: the in-progress copy is written to a uniquely
    generated temporary filename (tempfile.mkstemp(), not a name derived
    only from the timestamp), and published via os.link() -- a hard
    link, which atomically fails with FileExistsError if the final name
    already exists. Two backup invocations racing to create a backup
    with the same timestamp therefore never corrupt each other's output
    or silently overwrite one another; at most one wins the final name,
    and the other's temp file is cleaned up.
    """
    source_db = Path(source_db)
    backup_dir = Path(backup_dir)

    # umask 077 before creating anything: any directory or file created
    # from this point on defaults to owner-only permissions (0700/0600),
    # even before the explicit chmod calls below.
    os.umask(0o077)

    if not source_db.is_file():
        raise BackupError(f"No database found at {source_db} -- nothing to back up.")

    backup_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    # mkdir's mode is only applied when the directory is actually
    # created; make sure it ends up owner-only even if it already
    # existed with looser permissions from an earlier run.
    os.chmod(backup_dir, 0o700)

    timestamp = timestamp or datetime.now().strftime("%Y%m%d_%H%M%S")
    final_path = backup_dir / f"time_tracker_{timestamp}.sqlite"

    # Overwrite protection: never silently clobber an existing backup.
    # (This early check gives a fast, clear error in the common case; the
    # os.link() publication step below is what actually makes the
    # guarantee airtight against a concurrent run.)
    if final_path.exists():
        raise BackupError(
            f"Backup target already exists: {final_path} -- refusing to "
            "overwrite. Remove it explicitly first if you really intend "
            "to replace it."
        )

    # A uniquely-named temp file in the same directory (so the later
    # os.link()/rename stays on one filesystem). mkstemp() creates the
    # file atomically with mode 0600 and guarantees the name is not
    # already in use, so concurrent backup runs never collide here.
    temp_fd, temp_name = tempfile.mkstemp(
        prefix=f"time_tracker_{timestamp}.", suffix=".sqlite.tmp", dir=backup_dir
    )
    os.close(temp_fd)
    temp_path = Path(temp_name)

    try:
        src_conn = _open_readonly(source_db)
        try:
            dst_conn = sqlite3.connect(str(temp_path))
            try:
                with dst_conn:
                    src_conn.backup(dst_conn)
            finally:
                dst_conn.close()
        finally:
            src_conn.close()

        if not verify_integrity(temp_path):
            raise BackupError(
                "Backup failed PRAGMA integrity_check -- the incomplete/"
                f"corrupt temporary file was discarded. No file was "
                f"written to {final_path}."
            )

        # Publish via a hard link rather than os.rename(): os.link()
        # raises FileExistsError if final_path already exists, with no
        # race window -- unlike checking .exists() and then renaming,
        # which leaves a gap another process could win in between. This
        # makes "never overwrite an existing backup" an atomic
        # guarantee, not just a best-effort check-then-act.
        try:
            os.link(temp_path, final_path)
        except FileExistsError:
            raise BackupError(
                f"Backup target already exists: {final_path} -- refusing "
                "to overwrite (another backup run may have just created "
                "it)."
            )
    finally:
        # Always clean up the temp file -- it was only ever meant to be
        # transient, whether publication succeeded (link leaves a second
        # name pointing at the same data; this unlinks the temp one) or
        # failed (nothing valid was ever published).
        temp_path.unlink(missing_ok=True)

    return final_path


def _sqlite_sidecar_paths(db_path: Path) -> list[Path]:
    """Return the rollback-journal/WAL/SHM sidecar paths next to `db_path`.

    Only returns paths that actually exist. These files must travel
    together with their database file whenever it is moved/preserved,
    or a stale sidecar could later be misapplied by SQLite against an
    unrelated file at the same path.
    """
    return [
        Path(str(db_path) + suffix)
        for suffix in _SQLITE_SIDECAR_SUFFIXES
        if Path(str(db_path) + suffix).exists()
    ]


def _move_with_sidecars(src: Path, dst: Path) -> None:
    """Move `src` to `dst`, moving any existing SQLite sidecar files too."""
    for sidecar in _sqlite_sidecar_paths(src):
        os.rename(sidecar, Path(str(dst) + sidecar.name[len(str(src.name)):]))
    os.rename(src, dst)


def restore_backup(backup_path: Path, dest_db: Path, force: bool = False) -> Path:
    """Restore `backup_path` to `dest_db` using the SQLite backup API.

    Refuses to run if `backup_path` fails its own integrity check, and
    refuses to overwrite an existing `dest_db` unless `force=True`. Used
    both for the one-time dev->production migration (dest does not yet
    exist) and for later disaster recovery (dest exists and is being
    deliberately replaced).

    Non-destructive by construction:
    - The restored copy is built entirely in a uniquely-named temporary
      file *in dest_db's own directory* and `PRAGMA integrity_check`-
      verified there, before anything touches an existing `dest_db`.
    - If `dest_db` already exists, it is never deleted or overwritten in
      place: it is renamed aside to `<name>.pre-restore-<timestamp>`
      (together with any `-journal`/`-wal`/`-shm` sidecar files, moved
      alongside it so the preserved copy stays internally consistent),
      and only then is the newly verified file published in its place
      with a single atomic rename. If anything fails before that final
      rename, the original `dest_db` is left exactly where it was.
    - The caller (e.g. deploy/README.md's documented procedure) is
      expected to stop the service accessing `dest_db` before calling
      this, so nothing is writing to it mid-restore.
    """
    backup_path = Path(backup_path)
    dest_db = Path(dest_db)

    if not verify_integrity(backup_path):
        raise BackupError(
            f"Refusing to restore: {backup_path} failed PRAGMA "
            "integrity_check. The backup may be incomplete or corrupt."
        )

    if dest_db.exists() and not force:
        raise BackupError(
            f"Destination already exists: {dest_db}. Restoring would "
            "replace existing data. Re-run with --force only after "
            "explicit approval, and only once you are sure (e.g. the "
            "live file is confirmed corrupted/lost)."
        )

    os.umask(0o077)
    dest_db.parent.mkdir(parents=True, exist_ok=True, mode=0o700)

    # Build the restored copy in a uniquely-named temp file in the same
    # directory as dest_db (so the final publish step is a same-
    # filesystem rename, and therefore atomic). Nothing about the
    # existing dest_db is touched yet.
    temp_fd, temp_name = tempfile.mkstemp(
        prefix=f"{dest_db.name}.restoring.", suffix=".tmp", dir=dest_db.parent
    )
    os.close(temp_fd)
    # sqlite3.connect() refuses to open a file that already exists but
    # isn't a valid SQLite database (mkstemp's empty file qualifies as
    # valid/empty, but to be safe and explicit, remove it first and let
    # the backup API create it fresh).
    os.unlink(temp_name)
    temp_path = Path(temp_name)

    try:
        src_conn = _open_readonly(backup_path)
        try:
            dst_conn = sqlite3.connect(str(temp_path))
            try:
                with dst_conn:
                    src_conn.backup(dst_conn)
            finally:
                dst_conn.close()
        finally:
            src_conn.close()

        os.chmod(temp_path, 0o600)

        if not verify_integrity(temp_path):
            raise BackupError(
                f"Restored copy failed PRAGMA integrity_check -- {dest_db} "
                "was NOT touched. Investigate the source backup before "
                "retrying."
            )

        # Only now, with a fully verified replacement ready, do anything
        # happen to an existing dest_db -- and even then it is preserved
        # (renamed aside with its sidecar files), never deleted.
        if dest_db.exists():
            preserved_path = Path(
                f"{dest_db}.pre-restore-{datetime.now().strftime('%Y%m%d_%H%M%S')}"
            )
            _move_with_sidecars(dest_db, preserved_path)

        # Clean up any leftover sidecar files at the destination path
        # itself (e.g. a WAL file from a previous crash with no main
        # file, or left behind by the rename above not matching every
        # suffix) so the newly published file starts with a clean slate.
        for sidecar in _sqlite_sidecar_paths(dest_db):
            sidecar.unlink(missing_ok=True)

        os.rename(temp_path, dest_db)
    finally:
        temp_path.unlink(missing_ok=True)

    if not verify_integrity(dest_db):
        raise BackupError(
            f"Published file {dest_db} failed PRAGMA integrity_check "
            "immediately after restore. Do not use it; investigate."
        )

    return dest_db


def _main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)

    p_backup = sub.add_parser("backup", help="Create a verified backup.")
    p_backup.add_argument("source_db", type=Path)
    p_backup.add_argument("backup_dir", type=Path)

    p_verify = sub.add_parser("verify", help="Run PRAGMA integrity_check.")
    p_verify.add_argument("db_path", type=Path)

    p_restore = sub.add_parser(
        "restore", help="Restore a backup to a destination path."
    )
    p_restore.add_argument("backup_path", type=Path)
    p_restore.add_argument("dest_db", type=Path)
    p_restore.add_argument(
        "--force",
        action="store_true",
        help="Allow overwriting an existing destination file.",
    )

    args = parser.parse_args(argv)

    try:
        if args.command == "backup":
            result = create_backup(args.source_db, args.backup_dir)
            print(f"Backup written to: {result}")
        elif args.command == "verify":
            ok = verify_integrity(args.db_path)
            print("ok" if ok else "FAILED integrity_check")
            if not ok:
                return 1
        elif args.command == "restore":
            result = restore_backup(args.backup_path, args.dest_db, force=args.force)
            print(f"Restored to: {result}")
    except BackupError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1

    return 0


if __name__ == "__main__":
    raise SystemExit(_main())
