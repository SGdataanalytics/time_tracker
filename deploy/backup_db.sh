#!/bin/sh
# Thin wrapper around deploy/backup_db.py's "backup" command, defaulting
# to the production database/backup locations. See deploy/backup_db.py
# for the full implementation and safety properties (read-only source,
# SQLite backup API, integrity_check, overwrite protection, umask 077).
#
# The sqlite3 CLI tool is not installed on this server, so the actual
# backup logic uses Python's built-in sqlite3 module exclusively (no
# shell-level `sqlite3 .backup` fallback).
#
# Usage:
#   deploy/backup_db.sh [source_db] [backup_dir]
#
# With no arguments, defaults to the production paths:
#   source_db:  /var/lib/time-tracker/time_tracker.sqlite
#   backup_dir: /var/backups/time-tracker
#
# Produces:
#   <backup_dir>/time_tracker_YYYYmmdd_HHMMSS.sqlite

set -eu

PROJECT_DIR="$(cd "$(dirname "$0")/.." && pwd)"
SOURCE_DB="${1:-/var/lib/time-tracker/time_tracker.sqlite}"
BACKUP_DIR="${2:-/var/backups/time-tracker}"

# Prefer the venv colocated with this script's checkout/release (each
# production release has its own virtual environment under
# <release>/.venv -- see deploy/README.md); fall back to plain python3
# if none is found (e.g. a bare dev checkout without .venv yet).
if [ -x "${PROJECT_DIR}/.venv/bin/python" ]; then
    PYTHON="${PROJECT_DIR}/.venv/bin/python"
else
    PYTHON="python3"
fi

exec "$PYTHON" "${PROJECT_DIR}/deploy/backup_db.py" backup "$SOURCE_DB" "$BACKUP_DIR"
