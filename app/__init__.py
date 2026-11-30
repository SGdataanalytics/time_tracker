"""
Application factory for the time_tracker Flask app.

A "factory function" (`create_app`) builds and configures the Flask app,
rather than creating it as a bare module-level object. This is a standard
Flask pattern and keeps configuration (like the database path) explicit
and easy to override later, e.g. for automated tests.

Per the fixed Phase 1 architecture decisions in PROJECT.md, routes are
registered directly on the `app` object — Flask Blueprints are not used
in Phase 1.
"""

import os

from flask import Flask

from . import db


def create_app(test_config=None):
    app = Flask(__name__, instance_relative_config=True)

    # Default configuration. `instance_path` points at the instance/
    # folder next to this package, which is git-ignored and intended for
    # environment-specific, non-source files such as the SQLite database.
    #
    # SECRET_KEY is read from the process environment, never hard-coded.
    # For permanent/production operation (the systemd service in
    # deploy/time-tracker.service), the real value is supplied via
    # systemd's EnvironmentFile pointing at an untracked, root-only file
    # outside the repository (see deploy/README.md). Application code
    # never reads, logs, or stores that file itself -- only the resulting
    # environment variable's presence is checked below.
    app.config.from_mapping(
        SECRET_KEY=os.environ.get("SECRET_KEY") or "dev",
        DATABASE=os.path.join(app.instance_path, "time_tracker.sqlite"),
    )

    if test_config is not None:
        # Allow tests to override configuration (e.g. use a separate
        # test database file) without touching real application data.
        # Explicit test configuration is never subject to the
        # production SECRET_KEY check below.
        app.config.from_mapping(test_config)
    elif os.environ.get("TIME_TRACKER_ENV") == "production":
        # Permanent/production operation must never run with a missing or
        # insecure SECRET_KEY: Flask uses it to sign session cookies and
        # other security-sensitive data, which matters once the app is
        # reachable continuously over the tailnet. Fail loudly and refuse
        # to start rather than silently falling back to an insecure
        # default. TIME_TRACKER_ENV=production is set only by the
        # systemd-managed deployment (see deploy/time-tracker.service and
        # deploy/README.md), never by local development.
        if app.config["SECRET_KEY"] in (None, "", "dev"):
            raise RuntimeError(
                "SECRET_KEY environment variable must be set to a real, "
                "non-default secret value when TIME_TRACKER_ENV=production. "
                "Refusing to start the permanent/production service with a "
                "missing or insecure SECRET_KEY. See deploy/README.md."
            )
    elif app.config["SECRET_KEY"] == "dev":
        # Local development only (e.g. `python run.py`, no
        # TIME_TRACKER_ENV set): the insecure built-in default is
        # accepted so development keeps working without extra setup, but
        # a warning is logged so it is never used by accident.
        app.logger.warning(
            "SECRET_KEY is not set; using the insecure built-in default "
            "'dev'. This is only acceptable for local development, never "
            "for permanent/production operation."
        )

    db.init_app(app)

    # Make sure the database schema exists before the app serves requests.
    # init_db() is safe to call every time: schema.sql uses
    # CREATE TABLE IF NOT EXISTS, so existing data is never destroyed.
    with app.app_context():
        db.init_db()

    # Routes are registered directly on the app object (see module
    # docstring above) rather than through a Blueprint.
    from . import routes

    routes.init_app(app)

    return app

