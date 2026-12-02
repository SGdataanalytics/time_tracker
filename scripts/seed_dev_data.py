"""
Seed the local development database with synthetic, clearly-fake time
entries.

This script is for local development only. It never touches the
production database (which lives at /var/lib/time-tracker/time_tracker.sqlite
under the separate `time-tracker` service account and is not reachable
from this machine's regular development environment).

Why this exists: once real data is migrated to production, the
development database (instance/time_tracker_dev.sqlite, see
app/__init__.py) should hold only synthetic test data -- never a copy of
real personal time-tracking data -- so development/testing never
depends on, or risks exposing, real data.

Safety properties:
- Every seeded entry's description is prefixed "[DEMO]" so synthetic
  data is always visually distinguishable from anything real that might
  later be entered by hand during development.
- Idempotent: running this script multiple times does not duplicate
  entries -- it checks for an existing marker entry first and exits
  without changes if demo data is already present, unless --force is
  given to wipe and re-seed only the demo rows (never touches non-demo
  rows).
- Only ever writes to the database path resolved by the app's own
  configuration (DATABASE_PATH env var, or the instance/ dev default) --
  it reuses `create_app()` rather than hard-coding a path itself.

Usage:
    .venv/bin/python scripts/seed_dev_data.py
    .venv/bin/python scripts/seed_dev_data.py --force
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app import create_app, db  # noqa: E402

DEMO_MARKER = "[DEMO]"

DEMO_ENTRIES = [
    dict(
        entry_date="2026-11-24",
        duration_minutes=45,
        category="Networking / Communication",
        subcategory="LinkedIn",
        description=f"{DEMO_MARKER} LinkedIn outreach to prospects",
        start_time="09:00",
        end_time=None,
    ),
    dict(
        entry_date="2026-11-24",
        duration_minutes=120,
        category="Development",
        subcategory="time_tracker",
        description=f"{DEMO_MARKER} Worked on the entry form",
        start_time="10:00",
        end_time=None,
    ),
    dict(
        entry_date="2026-11-25",
        duration_minutes=30,
        category="Administration",
        subcategory="Invoicing",
        description=f"{DEMO_MARKER} Sent invoices",
        start_time=None,
        end_time=None,
    ),
    dict(
        entry_date="2026-11-26",
        duration_minutes=90,
        category="Research / Learning",
        subcategory="AI / Local models",
        description=f"{DEMO_MARKER} Reading about Ollama and Qwen",
        start_time="14:00",
        end_time=None,
    ),
    dict(
        entry_date="2026-11-27",
        duration_minutes=60,
        category="Meetings",
        subcategory="Client",
        description=f"{DEMO_MARKER} Weekly client check-in",
        start_time="11:00",
        end_time="12:00",
    ),
]


def _demo_entries_exist() -> bool:
    all_entries = db.get_all_entries()
    return any(
        (row["description"] or "").startswith(DEMO_MARKER) for row in all_entries
    )


def _delete_demo_entries() -> int:
    conn = db.get_db()
    cursor = conn.execute(
        "DELETE FROM time_entries WHERE description LIKE ?",
        (f"{DEMO_MARKER}%",),
    )
    conn.commit()
    return cursor.rowcount


def seed(force: bool = False) -> int:
    """Insert demo entries; returns the number of entries inserted."""
    if _demo_entries_exist():
        if not force:
            print(
                "Demo entries already present -- nothing to do "
                "(use --force to remove and re-seed only demo rows)."
            )
            return 0
        removed = _delete_demo_entries()
        print(f"Removed {removed} existing demo entries (--force).")

    for entry in DEMO_ENTRIES:
        db.add_entry(**entry)

    print(f"Inserted {len(DEMO_ENTRIES)} synthetic demo entries.")
    return len(DEMO_ENTRIES)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--force",
        action="store_true",
        help="Remove existing [DEMO]-marked entries and re-insert fresh ones.",
    )
    args = parser.parse_args(argv)

    app = create_app()
    with app.app_context():
        seed(force=args.force)

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
