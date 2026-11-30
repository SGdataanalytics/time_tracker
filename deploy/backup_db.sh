#!/bin/sh
# Create a timestamped, consistent backup copy of the time_tracker SQLite
# database before switching to permanent (systemd/Gunicorn) operation, or
# at any other time you want a safety copy.
#
# Why "sqlite3 .backup" instead of plain `cp`:
# - If a writer happens to be mid-transaction, a plain file copy could
#   capture a partially-written/corrupt state.
# - SQLite's own `.backup` command uses the database's backup API, which
#   produces a consistent snapshot even if the file is open/in use, and
#   is the officially recommended way to copy a live SQLite database.
#
# This script is read-only with respect to the live database: it never
# deletes, truncates, or modifies instance/time_tracker.sqlite.
#
# Usage:
#   deploy/backup_db.sh
#
# Produces:
#   instance/backups/time_tracker_YYYYmmdd_HHMMSS.sqlite

set -eu

PROJECT_DIR="$(cd "$(dirname "$0")/.." && pwd)"
DB_PATH="${PROJECT_DIR}/instance/time_tracker.sqlite"
BACKUP_DIR="${PROJECT_DIR}/instance/backups"
TIMESTAMP="$(date +%Y%m%d_%H%M%S)"
BACKUP_PATH="${BACKUP_DIR}/time_tracker_${TIMESTAMP}.sqlite"

if [ ! -f "$DB_PATH" ]; then
    echo "No database found at ${DB_PATH} -- nothing to back up." >&2
    exit 1
fi

mkdir -p "$BACKUP_DIR"

if command -v sqlite3 >/dev/null 2>&1; then
    sqlite3 "$DB_PATH" ".backup '${BACKUP_PATH}'"
else
    # Fall back to Python's built-in sqlite3 module (same backup API)
    # if the sqlite3 CLI tool isn't installed on this machine.
    "${PROJECT_DIR}/.venv/bin/python" -c "
import sqlite3
src = sqlite3.connect('${DB_PATH}')
dst = sqlite3.connect('${BACKUP_PATH}')
with dst:
    src.backup(dst)
src.close()
dst.close()
"
fi

echo "Backup written to: ${BACKUP_PATH}"
