# Production deployment (Gunicorn + systemd, release-based)

This folder contains the version-controlled **template** files used to
run time_tracker as a permanent, isolated production service on the
Ubuntu server, fully separated from the development repository and
`.venv` at `/home/sg/projects/time_tracker`.

Files here:

- `time-tracker.service` — systemd unit template, hardened with
  `ProtectSystem=strict` and related directives. Copy (not symlink) to
  `/etc/systemd/system/time-tracker.service` to deploy.
- `wait_for_tailscale_ip.sh` — helper script run by systemd before
  Gunicorn starts, to make sure the Tailscale IP actually exists yet.
- `backup_db.py` — the actual backup/verify/restore implementation
  (pure Python, `sqlite3` module only — no `sqlite3` CLI tool is
  installed on this server).
- `backup_db.sh` — thin shell wrapper around `backup_db.py backup`,
  defaulting to the production paths.

This document assumes you have already read the architecture explanation
discussed in chat; it focuses on the exact commands.

---

## 1. Architecture summary

| | Development | Production |
|---|---|---|
| Code | `/home/sg/projects/time_tracker` (`sg`-owned, writable) | `/opt/time-tracker/releases/<commit>/` (root-owned, read-only to `time-tracker`) |
| Active release | n/a | `/opt/time-tracker/current` → symlink to one `releases/<commit>` |
| Virtual env | `/home/sg/projects/time_tracker/.venv` | `/opt/time-tracker/releases/<commit>/.venv` (one **per release**) |
| Database | `instance/time_tracker_dev.sqlite` (synthetic data only) | `/var/lib/time-tracker/time_tracker.sqlite` |
| Backups | n/a (not needed for synthetic dev data) | `/var/backups/time-tracker/` |
| Service account | `sg` | `time-tracker` (system account, no login, no home) |
| Port | 5001 (default), `127.0.0.1` unless `--tailscale` | 5000, Tailscale IP `100.69.126.25` only |
| Session cookie | `time_tracker_dev_session` | `time_tracker_session` |

A **separate virtual environment per release** (`releases/<commit>/.venv`,
not one shared `/opt/time-tracker/.venv`) means rolling back to a
previous commit also rolls back to that commit's exact dependency
versions — not whatever the newest `requirements.txt` happened to
install over it.

---

## 2. Why a few things are done this way

- **Gunicorn** replaces Flask's development server for continuous
  operation: no debugger, no auto-reloader, designed to run unattended.
- **One worker** (`--workers 1`): this is a single-user app backed by
  SQLite, so a single worker process is sufficient and keeps resource
  use minimal.
- **Bind address `100.69.126.25:5000`** — the Tailscale IP. No
  firewall, router, or Tailscale changes are involved; reachability is
  controlled purely by which interface the process binds to.
- **`ExecStartPre=wait_for_tailscale_ip.sh`**: `tailscaled.service`
  being reported "active" by systemd does not guarantee the IP address
  is already bound to the `tailscale0` interface at that instant during
  boot. This script polls (every 2s, up to 60s by default) until
  `100.69.126.25` actually appears on `tailscale0` before Gunicorn is
  started, avoiding a startup failure race. It uses `grep -Fq` (fixed
  string match) rather than plain `grep -q`, since the IP's dots would
  otherwise be interpreted as regex wildcards.
- **`Restart=on-failure` + `RestartSec=10`**: if Gunicorn crashes, or
  the IP-wait script times out, systemd retries after a 10s pause.
- **`StartLimitIntervalSec=600` / `StartLimitBurst=5`** (in `[Unit]`):
  systemd counts restart attempts within a rolling 600-second (10-minute)
  window; a 6th attempt within that same window causes the unit to be
  marked `failed` instead of retried again. With `RestartSec=10`, 5
  attempts actually take about 50 seconds in practice — so in the
  overwhelming majority of real failures, the unit is marked `failed`
  well before the 600-second window elapses. The 600s figure is the
  *counting window* systemd uses, not a promise that it keeps retrying
  for 10 minutes. Once `failed`, `systemctl status time-tracker` and
  `journalctl -u time-tracker` show the real error, and a manual
  `systemctl restart time-tracker` is required after fixing the cause.
- **`EnvironmentFile=/etc/time-tracker/time-tracker.env`**: supplies
  **only `SECRET_KEY`** from a file outside this Git repository,
  created and owned by you (root, mode 600). This file already existed
  before the dev/prod separation work and is intentionally left
  untouched — Cline never creates, reads, or modifies it, and nothing
  new is ever added to it. `DATABASE_PATH` is **not** a secret (it's a
  fixed, non-sensitive filesystem path), so it is set directly in the
  unit file itself via a plain `Environment=` line, version-controlled
  like the rest of `time-tracker.service`.
- **`Environment=TIME_TRACKER_ENV=production`**: tells
  `app/__init__.py` this is the permanent deployment, so it refuses to
  start if `SECRET_KEY` is missing/empty/`"dev"`, **or** if
  `DATABASE_PATH` is not set explicitly (it never silently falls back
  to a path inside the read-only code directory).
- **The database file must already exist.** `app/db.py`'s `get_db()`
  refuses to open a connection — at startup, or later if a connection
  is (re)established, e.g. after a crash/restart — if the configured
  `DATABASE_PATH` file does not already exist, instead of silently
  letting `sqlite3.connect()` auto-create a new, empty file as it
  normally would. This matters specifically because production starts
  from a *migrated* database (section 6), never an empty one: an empty
  auto-created file would look like a "working" app with zero entries,
  silently hiding a wrong path, a failed migration, or an accidentally
  missing/deleted database file instead of failing loudly.
- **systemd hardening** (`NoNewPrivileges`, `ProtectSystem=strict`,
  `ProtectHome`, `PrivateTmp`, `ReadWritePaths=/var/lib/time-tracker`):
  enforces at the OS level — not just by file ownership convention —
  that the `time-tracker` account can only write to its own database
  directory and its own private `/tmp`. `PrivateTmp=true` is what gives
  Gunicorn a writable temporary directory despite `ProtectSystem=strict`
  making the rest of the filesystem read-only; `app/db.py`'s directory
  creation is based on the configured `DATABASE` path's own parent
  directory (`/var/lib/time-tracker`), not on the read-only code
  directory, so Flask never attempts to create a directory inside the
  protected release tree.
- **Releases are never writable by `sg` or `time-tracker`.** Each
  release's virtual environment is built directly at its final path
  under `/opt/time-tracker/releases/<SHA>/.venv` (not built in `/tmp`
  and copied over), so there is never a moment where a "finished" venv
  exists somewhere group/other-writable. Ownership is locked down to
  `root:root` with group/other write bits removed (section 4) *before*
  the release is ever pointed at by `current` or started by the
  service — `time-tracker` (which runs the app) and `sg` (which built
  it) both lose write access to the exact same files at the same time,
  with no window in between where either could still modify them.


## 3. One-time account and directory bootstrap (sudo — run manually)

```bash
sudo useradd --system --no-create-home --shell /usr/sbin/nologin time-tracker

sudo mkdir -p /opt/time-tracker/releases
sudo mkdir -p /var/lib/time-tracker
sudo mkdir -p /var/backups/time-tracker

sudo chown time-tracker:time-tracker /var/lib/time-tracker /var/backups/time-tracker
sudo chmod 750 /var/lib/time-tracker
sudo chmod 700 /var/backups/time-tracker
```

`time-tracker` is a system account with no login shell and no home
directory — the minimum privilege needed to run the service.

---

## 4. Deploying an approved commit

Replace `<SHA>` with the exact commit hash you have explicitly reviewed
and approved for deployment.

### 4.1 Create the release directory at its final path, temporarily writable by `sg` (sudo for the `mkdir`/`chown` only)

The venv is built directly at its final location under
`/opt/time-tracker/releases/<SHA>/.venv` — never in `/tmp` and copied
or moved afterwards. Copying/relocating a venv after the fact risks
baking in absolute paths from the build location (Python venvs embed
their own path in `pyvenv.cfg` and script shebangs) and adds an
unnecessary extra step with no safety benefit. Instead, the directory
is briefly owned by `sg` just long enough to build it, then locked down:

```bash
sudo mkdir -p /opt/time-tracker/releases/<SHA>
sudo chown sg:sg /opt/time-tracker/releases/<SHA>
```

### 4.2 Export the code and build the venv as `sg` — no sudo, no root-run pip

```bash
cd /home/sg/projects/time_tracker
git log --oneline -1 <SHA>                     # confirm it's the approved commit
git archive <SHA> | tar -x -C /opt/time-tracker/releases/<SHA>

python3 -m venv /opt/time-tracker/releases/<SHA>/.venv
/opt/time-tracker/releases/<SHA>/.venv/bin/pip install \
    -r /opt/time-tracker/releases/<SHA>/requirements.txt
```

Everything in this step runs as your own unprivileged `sg` account, no
`sudo` involved — `pip install` (and any build-time code a dependency's
installer runs) never executes as root.

### 4.3 Lock down ownership and permissions before activation (sudo)

```bash
sudo chown -R root:root /opt/time-tracker/releases/<SHA>
sudo chmod -R go-w /opt/time-tracker/releases/<SHA>
```

- `chown -R root:root` removes `sg`'s ownership of the files it just
  built.
- `chmod -R go-w` explicitly strips group and other write permission
  from every file and directory in the release (it does not touch the
  executable bit, so `deploy/backup_db.sh` and
  `deploy/wait_for_tailscale_ip.sh`, whose executable bit came from Git
  via `git archive`, stay executable — see `git ls-files -s deploy/`).
  Combined with `root:root` ownership, this means neither the `sg`
  development account nor the unprivileged `time-tracker` service
  account (which only ever reads from this directory, per
  `ProtectSystem=strict` in the systemd unit, section 2) can write to
  the release at any point from here on — **before** it is ever linked
  to by `current` or started by the service, so there is no window
  during which the "locked" release was actually still writable by
  either account.

This step must complete, successfully, before section 4.5's atomic
switch. If it is skipped or only partially applied, do not proceed to
activate the release.

### 4.4 Back up the database before switching releases

```bash
sudo -u time-tracker /opt/time-tracker/releases/<SHA>/deploy/backup_db.sh
```

(First deployment only: see section 6 for migrating the existing
database before this step makes sense.)

### 4.5 Atomic switch and restart

`ln -sfn` is **not** actually atomic: with `-f`, `ln` first unlinks the
existing `current` symlink and only then creates the new one -- there
is a brief window where `current` does not exist at all. A genuinely
atomic switch creates the new symlink under a fresh temporary name and
then uses `mv` (a single `rename()` syscall) to put it in place of
`current`, so any process resolving `current` at any instant always
sees either the old target or the new one, never neither:

```bash
sudo ln -s /opt/time-tracker/releases/<SHA> /opt/time-tracker/current.new
sudo mv -T /opt/time-tracker/current.new /opt/time-tracker/current

# Only needed the very first time, or if time-tracker.service itself changed:
sudo cp /opt/time-tracker/current/deploy/time-tracker.service \
    /etc/systemd/system/time-tracker.service
sudo systemctl daemon-reload

sudo systemctl restart time-tracker
sudo systemctl status time-tracker
```

(`mv -T` treats `current` as the destination filename itself, rather
than -- if `current` already existed as a directory/symlink-to-directory
-- moving `current.new` *inside* it; since `current` is always a
symlink here, this ensures `mv` performs the intended atomic
rename-over rather than nesting the new symlink inside the old target.)

---

## 5. First-time service installation and enablement

The very first deployment additionally needs the service registered
and enabled (subsequent deployments only need `daemon-reload` +
`restart`, as above, unless the unit file changed):

```bash
sudo cp /opt/time-tracker/current/deploy/time-tracker.service \
    /etc/systemd/system/time-tracker.service
sudo systemctl daemon-reload
sudo systemctl enable time-tracker.service
sudo systemctl start time-tracker.service
```

`enable` makes it start automatically on every future boot; `start`
starts it immediately this time.

### Secret file (already exists; must remain untouched)

```
/etc/time-tracker/time-tracker.env
```

Directory permissions `700`, file permissions `600`, both root-owned,
containing **only**:

```
SECRET_KEY=<your-generated-secret>
```

`DATABASE_PATH` is deliberately **not** in this file — it is not a
secret, and is set directly in `deploy/time-tracker.service` via a
plain `Environment=` line instead (see section 2). Do not add
`DATABASE_PATH` or anything else to this protected file; it is scoped
to `SECRET_KEY` only.

Cline has not read, inspected, or modified the contents of this file,
and will not do so. If you ever need to (re)generate a strong
`SECRET_KEY` yourself:

```bash
python3 -c "import secrets; print(secrets.token_hex(32))"
```

---


## 6. Migrating the existing development database to production

This is a **one-time** step, done once before the first production
start, to carry over the existing `instance/time_tracker.sqlite` data
(entered during development before dev/prod separation) into
production. Afterwards, development switches to a separate, synthetic
database (`instance/time_tracker_dev.sqlite`, seeded via
`scripts/seed_dev_data.py`), and this migration is never repeated.

**Order of operations for the very first deployment:** complete section
3 (accounts/directories) and section 4 (deploy a release, so
`deploy/backup_db.py` exists on disk to run), then run this migration
*before* doing section 5's `systemctl start time-tracker` for the first
time — production refuses to start against a missing database file (see
section 2), so the database must already be in place first.

All steps use Python's built-in `sqlite3` module (via
`deploy/backup_db.py`), since the `sqlite3` CLI tool is not installed
on this server, and the SQLite backup API is used throughout for a
consistent copy — never a plain `cp`.

### Why this needs a hand-off, not a single command

`sg` and `time-tracker` are separate, unprivileged accounts that
**cannot read each other's protected files**:

- A backup created by `deploy/backup_db.py backup` is written with mode
  `0600`, owned by whichever account ran it. If `sg` creates it, the
  `time-tracker` account cannot open it to restore from it.
- The production database at `/var/lib/time-tracker/time_tracker.sqlite`
  is owned by `time-tracker` inside a `750` directory — `sg` cannot
  read it directly either, even to verify it.

So the migration below explicitly hands the backup from `sg` to
`time-tracker` via `install` (root performing a deliberate, visible
ownership change on one specific file), and each verification step runs
*as the account that actually needs to read that particular file*,
rather than assuming one account can see both sides.

### Before migrating: stop anything that touches the files involved

```bash
# Nothing should be writing to the dev database while it's backed up,
# and the production service must not be running yet during a first
# migration (it would otherwise be started against a not-yet-restored
# database). If this is a later re-migration/disaster-recovery
# scenario instead, stop the live service first:
sudo systemctl stop time-tracker 2>/dev/null || true
```

### Migration steps

```bash
cd /home/sg/projects/time_tracker

# 1. Safety backup of the current dev file, as `sg` (which owns it).
#    This backup is mode 0600, owned by sg -- time-tracker cannot read
#    it yet; that's fixed in step 2.
.venv/bin/python deploy/backup_db.py backup \
    instance/time_tracker.sqlite instance/pre_migration_backups

# 2. Hand a copy of that specific backup file to time-tracker via a
#    controlled, explicit `install` (run once, as root, on one named
#    file -- not a recursive chown of anything sg owns). This is the
#    "controlled installation of a verified SQLite snapshot": the file
#    time-tracker receives is the exact, already-integrity-checked
#    output of step 1, nothing else.
sudo install -o time-tracker -g time-tracker -m 600 \
    instance/pre_migration_backups/time_tracker_<timestamp>.sqlite \
    /var/lib/time-tracker/_migration_snapshot.sqlite

# 3. Restore FROM that handed-off snapshot INTO the final production
#    path, running as time-tracker (which can now read the snapshot it
#    was just given, and owns the destination directory).
#    restore_backup() re-verifies the snapshot's integrity before
#    writing, and verifies the destination afterwards; dest_db does not
#    exist yet on a first migration, so --force is not needed.
sudo mkdir -p /var/lib/time-tracker
sudo chown time-tracker:time-tracker /var/lib/time-tracker
sudo chmod 750 /var/lib/time-tracker
sudo -u time-tracker python3 deploy/backup_db.py restore \
    /var/lib/time-tracker/_migration_snapshot.sqlite \
    /var/lib/time-tracker/time_tracker.sqlite

# 4. Clean up the intermediate snapshot -- it has served its purpose
#    and duplicates what's now the live production file.
sudo rm -f /var/lib/time-tracker/_migration_snapshot.sqlite

# 5. Verify EACH database under the account that can actually read it
#    -- sg verifies its own dev copy; time-tracker verifies the
#    production file. Neither account reads the other's file directly.
.venv/bin/python deploy/backup_db.py verify instance/time_tracker.sqlite
sudo -u time-tracker python3 deploy/backup_db.py verify \
    /var/lib/time-tracker/time_tracker.sqlite

# 6. Row-count parity as an extra sanity check, same account-per-file
#    rule: sg reads the dev file, time-tracker reads the production one.
.venv/bin/python -c "
import sqlite3
conn = sqlite3.connect('file:instance/time_tracker.sqlite?mode=ro', uri=True)
print('dev:', conn.execute('SELECT COUNT(*) FROM time_entries').fetchone())
conn.close()
"
sudo -u time-tracker python3 -c "
import sqlite3
conn = sqlite3.connect('file:/var/lib/time-tracker/time_tracker.sqlite?mode=ro', uri=True)
print('production:', conn.execute('SELECT COUNT(*) FROM time_entries').fetchone())
conn.close()
"
```

`instance/time_tracker.sqlite` is **never deleted** by this process —
see the policy addition in `policy.md` prohibiting deletion of existing
databases, backups, or user-data directories without explicit approval.
Once you have confirmed production looks correct, removing the old dev
copy (or reseeding `instance/` with synthetic data via
`scripts/seed_dev_data.py`) is a separate, explicitly approved step.

---

## 7. Day-to-day operation

```bash
sudo systemctl status time-tracker      # check running state
sudo systemctl restart time-tracker     # restart (e.g. after a deploy)
sudo systemctl stop time-tracker        # stop
sudo systemctl start time-tracker       # start
journalctl -u time-tracker -f           # follow live logs
journalctl -u time-tracker --since today   # today's logs only
```

### Recovering from the start-rate limit (`StartLimitIntervalSec`/`StartLimitBurst`)

If the unit has failed 5 times within a 600-second window (section 2),
systemd stops trying to restart it and `systemctl status` shows a
`failed` state with a message about the start limit being reached.
Simply running `systemctl start` again at that point does **not**
work — systemd still considers the unit within its exhausted retry
budget. You must explicitly clear that count first:

```bash
# Diagnose and fix the underlying cause first (see journalctl output),
# then clear the exhausted restart-attempt counter:
sudo systemctl reset-failed time-tracker
sudo systemctl start time-tracker
sudo systemctl status time-tracker
```

`reset-failed` only clears systemd's internal failure/restart-attempt
bookkeeping for the unit — it does not change any configuration, code,
or data, and is safe to run at any time.

---

## 8. Local development

```bash
.venv/bin/python run.py                     # 127.0.0.1:5001, debug off by default
.venv/bin/python run.py --debug             # 127.0.0.1:5001, Flask debug mode on
.venv/bin/python run.py --tailscale         # 100.69.126.25:5001, debug always off
```

Local development never needs `TIME_TRACKER_ENV`, `SECRET_KEY`, or
`DATABASE_PATH` set — `app/__init__.py` falls back to the insecure
built-in `SECRET_KEY` default (with a logged warning) and to
`instance/time_tracker_dev.sqlite` for the database. Seed that database
with clearly-marked synthetic entries via:

```bash
.venv/bin/python scripts/seed_dev_data.py
```

Because development (port 5001, `time_tracker_dev.sqlite`,
`time_tracker_dev_session` cookie) and production (port 5000,
`/var/lib/time-tracker/time_tracker.sqlite`,
`time_tracker_session` cookie) never share a port, database file, or
session cookie name, both can run at the same time without
interfering with each other, including when the dev server is bound
to Tailscale with `--tailscale`.

---

## 9. Verification tests (after deployment)

1. **Service is active:**
   ```bash
   sudo systemctl is-active time-tracker   # expect: active
   sudo systemctl is-enabled time-tracker  # expect: enabled
   ```
2. **App responds over Tailscale:**
   ```bash
   curl -I http://100.69.126.25:5000/
   ```
   Expect an HTTP 200 (or 302) response, not a connection error.
3. **App is NOT reachable over the LAN:** from another device on your
   regular Wi-Fi/LAN (not the tailnet), confirm
   `http://<server-LAN-IP>:5000` is unreachable. (No code or firewall
   change is involved in this — it's a direct consequence of Gunicorn
   binding only to the Tailscale IP.)
4. **Debug mode is off — corrected explanation:** the previous
   instruction to "visit an invalid `/edit/<id>` and expect no
   debugger" was not actually a meaningful test: that route calls
   `abort(404)`, which Flask treats as a normal handled HTTP response,
   never reaching Werkzeug's interactive debugger regardless of debug
   mode. What actually keeps the debugger off in production is that
   `create_app()` never sets `app.config["DEBUG"] = True` anywhere, and
   Gunicorn (unlike `run.py`) never calls `app.run(debug=...)` at all —
   Werkzeug's debugger is a feature of Flask's own dev server, and
   Gunicorn never invokes it in the first place. The correct
   verification is a static config check, not a live HTTP request:
   ```bash
   grep -n "DEBUG" app/__init__.py   # expect: no line sets DEBUG = True
   ```
5. **SECRET_KEY / DATABASE_PATH enforcement works:** validated
   logically in `app/__init__.py` (raises `RuntimeError` listing
   exactly which of `SECRET_KEY`/`DATABASE_PATH` is missing or invalid
   when `TIME_TRACKER_ENV=production`) — if the service fails to start,
   `journalctl -u time-tracker` will show this exact error message.
6. **Crash recovery works** (optional, destructive-ish test — only do
   this if you're comfortable):
   ```bash
   # MainPID is Gunicorn's master/arbiter process (not a worker process
   # — with --workers 1 there is exactly one worker subprocess, but
   # MainPID always refers to the arbiter that supervises it).
   systemctl show -p MainPID --value time-tracker
   sudo kill -9 <PID>
   sleep 12
   sudo systemctl status time-tracker   # expect: active again, restarted
   ```
7. **Existing data is intact:** open the app in a browser and confirm
   previously entered time entries are still listed.
8. **Reboot test** (optional, when convenient): reboot the server and
   confirm the service comes up on its own:
   ```bash
   sudo reboot
   # after reconnecting:
   sudo systemctl status time-tracker
   curl -I http://100.69.126.25:5000/
   ```

---

## 10. Rollback

Rolling back means pointing `/opt/time-tracker/current` back at a
previously deployed release that is still present under
`/opt/time-tracker/releases/`, using the same atomic
temp-symlink-then-`mv`  pattern as section 4.5 (plain `ln -sfn` is not
atomic -- see that section for why):

```bash
sudo ln -s /opt/time-tracker/releases/<PREV_SHA> /opt/time-tracker/current.new
sudo mv -T /opt/time-tracker/current.new /opt/time-tracker/current
sudo systemctl restart time-tracker
sudo systemctl status time-tracker
```

No code is overwritten in place — this is a symlink swap, and each
release keeps its own `.venv`, so the exact previous dependency
versions come back too (see section 1).

### Rollback limitations — read before relying on this

- **If `time-tracker.service` itself changed** between the old and new
  release, rollback of the *code* does not roll back the *installed*
  unit file in `/etc/systemd/system/`. You must also re-copy the old
  release's service file and `daemon-reload`:
  ```bash
  sudo cp /opt/time-tracker/releases/<PREV_SHA>/deploy/time-tracker.service \
      /etc/systemd/system/time-tracker.service
  sudo systemctl daemon-reload
  sudo systemctl restart time-tracker
  ```
- **If `app/schema.sql` changed between releases (a database schema
  change)**, rolling back the code does **not** roll back the
  database. `CREATE TABLE IF NOT EXISTS` statements are additive only —
  rolling back to older code that doesn't know about a newly added
  column or table does not remove that column/table, and older code
  may simply ignore new columns it doesn't reference. However, if a
  schema change ever involves renaming/removing a column (not just
  additive `CREATE TABLE IF NOT EXISTS`), code rollback alone is
  **not** sufficient to restore compatibility — restoring the
  corresponding database backup (see below) is required, and this
  must be a deliberate, explicitly approved action, never automatic.
- **The database itself is never touched by a code rollback.** If data
  corruption (not just a code bug) is the actual problem, restoring
  from a backup is a separate, deliberate step:
  ```bash
  # 1. Stop the service first so nothing writes to the file mid-restore.
  sudo systemctl stop time-tracker

  # 2. Restore via the backup API, run as time-tracker (which owns both
  #    the backup file under /var/backups/time-tracker/ and the
  #    destination). backup_db.py has no third-party dependencies, so
  #    plain python3 is sufficient -- no venv required for this script.
  #    restore_backup() verifies the backup's integrity before copying
  #    anything, builds the restored copy in a temp file and verifies
  #    THAT before touching the existing destination, and -- even with
  #    --force (required here because the destination already exists) --
  #    preserves the previous database by renaming it aside to
  #    time_tracker.sqlite.pre-restore-<timestamp> (together with any
  #    -wal/-journal/-shm sidecar files) rather than deleting it. Only
  #    run this once you are sure the live file is actually
  #    corrupted/lost, per the explicit-approval policy in policy.md.
  sudo -u time-tracker python3 \
      /opt/time-tracker/current/deploy/backup_db.py restore \
      /var/backups/time-tracker/time_tracker_<timestamp>.sqlite \
      /var/lib/time-tracker/time_tracker.sqlite \
      --force

  # 3. Restart and verify.
  sudo systemctl start time-tracker
  sudo systemctl status time-tracker
  ```
  The preserved `*.pre-restore-<timestamp>` file from step 2 is not
  deleted automatically -- remove it explicitly yourself once you're
  confident the restore was correct (see the data-deletion policy in
  `policy.md`: Cline does not delete it on your behalf).
