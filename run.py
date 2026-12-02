"""
Development entry point for the time_tracker Flask app.

Run with:
    .venv/bin/python run.py

This starts Flask's built-in development server. It is intended for local
development only, not for production deployment.

Defaults
--------
By default this binds to 127.0.0.1:5001 (localhost only, not reachable
from other devices). Port 5001 is used so local development never
collides with the permanent production service, which runs entirely
separately under /opt/time-tracker (see deploy/README.md) and is
unaffected by anything in this repository checkout.

The development database defaults to instance/time_tracker_dev.sqlite
(see app/__init__.py), a file intended to hold only synthetic test data
(see scripts/seed_dev_data.py) -- never the real production data, which
lives at /var/lib/time-tracker/time_tracker.sqlite under the separate
time-tracker service account.

Optional: binding to Tailscale
-------------------------------
Pass --tailscale to instead bind to this machine's Tailscale IP
(100.69.126.25), e.g. to test from a phone on the tailnet:

    .venv/bin/python run.py --tailscale --port 5001

debug is always False when --tailscale is used (enforced below,
regardless of --debug), since Werkzeug's interactive in-browser debugger
can execute arbitrary Python and must never be exposed over a real
network interface. debug=True is only ever allowed on the default
127.0.0.1-only binding, and only if --debug is passed explicitly.

No firewall, router, port-forwarding, SSH, or Tailscale configuration is
changed by this script -- it only chooses which local interface Flask's
own development server listens on.
"""

import argparse

from app import create_app

app = create_app()

if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--port",
        type=int,
        default=5001,
        help="Port to bind the dev server to (default: 5001).",
    )
    parser.add_argument(
        "--tailscale",
        action="store_true",
        help=(
            "Bind to this machine's Tailscale IP (100.69.126.25) instead "
            "of 127.0.0.1, so the dev server is reachable from other "
            "devices on the private tailnet (e.g. a phone). debug is "
            "always disabled when this is used. No network/Tailscale "
            "configuration is changed by this flag."
        ),
    )
    parser.add_argument(
        "--debug",
        action="store_true",
        help=(
            "Enable Flask's debug mode (auto-reload + interactive "
            "debugger). Only has an effect on the default 127.0.0.1-only "
            "binding; ignored (forced off) when --tailscale is used."
        ),
    )
    args = parser.parse_args()

    if args.tailscale:
        host = "100.69.126.25"
        debug = False
    else:
        host = "127.0.0.1"
        debug = args.debug

    # From a phone joined to the same tailnet (only when --tailscale is
    # given), the app is reachable at: http://100.69.126.25:<port>
    app.run(host=host, port=args.port, debug=debug)

