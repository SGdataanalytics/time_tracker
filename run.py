"""
Development entry point for the time_tracker Flask app.

Run with:
    .venv/bin/python run.py

This starts Flask's built-in development server. It is intended for local
development only, not for production deployment.

Avoiding port conflicts with the permanent service
----------------------------------------------------
The permanent systemd service (see deploy/time-tracker.service) runs
Gunicorn bound to the same address this script uses by default,
100.69.126.25:5000. Only one process can bind a given host:port at a
time, so if the systemd service is already running, starting this
script as-is will fail with "Address already in use".

To develop locally without stopping the permanent service, either:

  1. Temporarily stop the service first (requires sudo, run manually):
         sudo systemctl stop time-tracker
     then restart it when done:
         sudo systemctl start time-tracker

  2. Or run the dev server on a different port, leaving the permanent
     service untouched:
         .venv/bin/python run.py --port 5001
     and browse to http://100.69.126.25:5001 instead.

Option 2 is usually simplest for day-to-day development.
"""

import argparse

from app import create_app

app = create_app()

if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--port",
        type=int,
        default=5000,
        help="Port to bind the dev server to (default: 5000). Use a "
        "different port (e.g. 5001) to avoid conflicting with the "
        "permanent systemd service if it is already running.",
    )
    args = parser.parse_args()

    # host="100.69.126.25" binds the dev server specifically to this
    # machine's Tailscale interface (tailscale0), instead of the previous
    # default of 127.0.0.1 (localhost only). This is a least-privilege
    # choice: the app becomes reachable from other devices on your
    # private Tailscale tailnet (e.g. your phone), but NOT from the
    # regular home LAN/Wi-Fi interfaces, since Flask only listens on the
    # one IP address given here. No firewall, router, port-forwarding,
    # SSH, or Tailscale configuration is changed by this.
    #
    # From a phone joined to the same tailnet, the app is reachable at:
    #   http://100.69.126.25:<port>
    #
    # debug=False here (instead of the usual development default of
    # True) because the server is now reachable over a real network
    # interface rather than only from this machine. Werkzeug's debug
    # mode includes an interactive in-browser debugger that can execute
    # arbitrary Python, so it must not be exposed over the tailnet. When
    # working purely on localhost (host left at its 127.0.0.1 default),
    # debug=True remains fine to re-enable for a tighter edit/reload
    # loop.
    app.run(host="100.69.126.25", port=args.port, debug=False)

