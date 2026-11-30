# Permanent deployment (Gunicorn + systemd)

This folder contains the version-controlled **template** files used to run
time_tracker as a permanent background service on the Ubuntu server,
instead of a manually started `python run.py` session.

Files here:

- `time-tracker.service` — systemd unit template. Copy (not symlink) to
  `/etc/systemd/system/time-tracker.service` to deploy.
- `wait_for_tailscale_ip.sh` — helper script run by systemd before
  Gunicorn starts, to make sure the Tailscale IP actually exists yet.
- `backup_db.sh` — creates a safe, consistent backup of the SQLite
  database.

This document assumes you have already read the architecture explanation
discussed in chat; it focuses on the exact commands.

---

## 1. Why a few things are done this way

- **Gunicorn** replaces Flask's development server for continuous
  operation: no debugger, no auto-reloader, designed to run unattended.
- **One worker** (`--workers 1`): this is a single-user app backed by
  SQLite, so a single worker process is sufficient and keeps resource use
  minimal.
- **Bind address stays `100.69.126.25:5000`** — the same Tailscale IP
  already used by `run.py`. No firewall, router, or Tailscale changes are
  involved; reachability is controlled purely by which interface the
  process binds to.
- **`ExecStartPre=wait_for_tailscale_ip.sh`**: `tailscaled.service` being
  reported "active" by systemd does not guarantee the IP address is
  already bound to the `tailscale0` interface at that instant during
  boot. This script polls (every 2s, up to 60s by default) until
  `100.69.126.25` actually appears on `tailscale0` before Gunicorn is
  started, avoiding a startup failure race.
- **`Restart=on-failure` + `RestartSec=10`**: if Gunicorn crashes, or the
  IP-wait script times out, systemd retries after a 10s pause.
- **`StartLimitIntervalSec=300` / `StartLimitBurst=5`** (in `[Unit]`):
  caps restart attempts to 5 within any 300-second window. If the
  underlying problem doesn't resolve itself (e.g. Tailscale never comes
  up), the unit is marked `failed` after 5 tries instead of restarting
  forever — `systemctl status time-tracker` and `journalctl -u
  time-tracker` then show the real error for you to investigate.
- **`EnvironmentFile=/etc/time-tracker/time-tracker.env`**: supplies
  `SECRET_KEY` from a file outside this Git repository, created and
  owned by you (root, mode 600). Cline never creates, reads, or prints
  this file.
- **`Environment=TIME_TRACKER_ENV=production`**: tells
  `app/__init__.py` this is the permanent deployment, so it refuses to
  start if `SECRET_KEY` is missing, empty, or still `"dev"`.


## 2. One-time setup (you run these manually; none of this is automated by Cline)

### 2.1 Install Gunicorn into the existing virtual environment (no sudo)

```bash
cd /home/sg/projects/time_tracker
.venv/bin/pip install -r requirements.txt
```

This installs `gunicorn==27.0.1` (MIT license) alongside the existing
Flask dependency, inside `.venv` only — no system-wide package changes.

### 2.2 Create the secret file (you already did this)

You've confirmed you created:

```
/etc/time-tracker/time-tracker.env
```

with directory permissions `700` and file permissions `600`, both
root-owned, containing a line like:

```
SECRET_KEY=<your-generated-secret>
```

Cline has not read, inspected, or verified the contents of this file, and
will not do so. If you ever need to confirm the key is being picked up
correctly at runtime, use the safe check in section 6 (verification),
which only confirms presence, never the value.

### 2.3 Back up the existing database (recommended before every deployment change)

```bash
cd /home/sg/projects/time_tracker
deploy/backup_db.sh
```

This writes a timestamped copy to `instance/backups/`, e.g.:

```
instance/backups/time_tracker_20261130_230000.sqlite
```

`instance/` is already git-ignored, so backups are never committed. This
step is read-only with respect to the live database — it does not
touch, lock, or modify `instance/time_tracker.sqlite`.

### 2.4 Install the systemd unit (sudo — run manually)

```bash
sudo cp /home/sg/projects/time_tracker/deploy/time-tracker.service /etc/systemd/system/time-tracker.service
sudo systemctl daemon-reload
sudo systemctl enable time-tracker.service
sudo systemctl start time-tracker.service
```

`enable` makes it start automatically on every future boot; `start`
starts it immediately this time.

---


## 3. Day-to-day operation

```bash
sudo systemctl status time-tracker      # check running state
sudo systemctl restart time-tracker     # restart (e.g. after a code change)
sudo systemctl stop time-tracker        # stop
sudo systemctl start time-tracker       # start
journalctl -u time-tracker -f           # follow live logs
journalctl -u time-tracker --since today   # today's logs only
```

(`status`/`journalctl` typically work without sudo too, since user `sg`
is in the `adm` group, but `sudo` always works regardless.)

---

## 4. Local development alongside the permanent service

`run.py` still uses Flask's own development server and is unaffected by
any of this. Because the permanent service binds the same
`100.69.126.25:5000` address, you have two options when you want to run
`run.py` at the same time the service is active:

```bash
# Option A: use a different port, leave the service running
.venv/bin/python run.py --port 5001
# then browse to http://100.69.126.25:5001

# Option B: stop the service while you develop, restart afterwards
sudo systemctl stop time-tracker
.venv/bin/python run.py
# ... develop ...
sudo systemctl start time-tracker
```

Local development never needs `TIME_TRACKER_ENV` or a real `SECRET_KEY`
set — `app/__init__.py` falls back to a built-in insecure default for
this case only, with a logged warning.

---

## 5. Applying a code change to the permanent service

```bash
cd /home/sg/projects/time_tracker
deploy/backup_db.sh          # safety net before restarting
sudo systemctl restart time-tracker
sudo systemctl status time-tracker
```

The database schema is never dropped or recreated destructively — see
`app/db.py` / `app/schema.sql` (`CREATE TABLE IF NOT EXISTS`) — so a
restart alone never touches existing entries. The backup above is an
extra safety net for your own peace of mind, not because the app itself
is destructive.

---


## 6. Verification tests (after deployment)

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
4. **debug is off:** visit a URL that would normally trigger a Flask
   error (e.g. an invalid `/edit/<id>`) and confirm you see a plain
   generic error page, not Werkzeug's interactive debugger.
5. **SECRET_KEY enforcement works:** this was validated logically in
   `app/__init__.py` (raises `RuntimeError` if `TIME_TRACKER_ENV=production`
   and `SECRET_KEY` is missing/empty/`"dev"`) — if the service fails to
   start, `journalctl -u time-tracker` will show this exact error message
   if the secret file/variable isn't set up correctly.
6. **Crash recovery works** (optional, destructive-ish test — only do
   this if you're comfortable):
   ```bash
   # find the worker PID and kill it to simulate a crash
   systemctl show -p MainPID time-tracker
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

## 7. Rollback

If anything goes wrong and you want to return to the previous manual
workflow:

```bash
sudo systemctl stop time-tracker
sudo systemctl disable time-tracker
sudo rm /etc/systemd/system/time-tracker.service
sudo systemctl daemon-reload
```

Then run the app the old way:

```bash
cd /home/sg/projects/time_tracker
.venv/bin/python run.py
```

The database is untouched by any of the above — `instance/time_tracker.sqlite`
is never deleted or modified by install/rollback steps. If you ever do
need to restore from a backup:

```bash
cp instance/backups/time_tracker_<timestamp>.sqlite instance/time_tracker.sqlite
```

(Only do this if the live file is actually corrupted/lost — it will
overwrite current data with the backup's contents.)

---
