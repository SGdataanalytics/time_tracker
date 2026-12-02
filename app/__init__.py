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


def create_app(test_config=None, instance_path=None):
    """Build and configure the Flask app.

    `instance_path` is an optional override of Flask's own
    `instance_path` (which otherwise defaults to an `instance/` folder
    next to this package). Tests pass an isolated `tempfile` directory
    here so that exercising the *default* database-path logic (i.e.
    calling `create_app()` with no `test_config["DATABASE"]` override)
    never creates or touches files under the real project's `instance/`
    folder. Normal application startup (run.py, the production systemd
    service) never passes this argument.
    """
    app = Flask(
        __name__, instance_relative_config=True, instance_path=instance_path
    )

    # Is this the permanent/production deployment? Set only by the
    # systemd-managed service (see deploy/time-tracker.service), never by
    # local development.
    is_production = os.environ.get("TIME_TRACKER_ENV") == "production"

    # DATABASE_PATH lets each environment point at its own database file
    # without changing code:
    # - Production (deploy/time-tracker.service) always sets it explicitly
    #   to /var/lib/time-tracker/time_tracker.sqlite.
    # - Local development normally leaves it unset and falls back to
    #   instance/time_tracker_dev.sqlite -- a separate file from any real
    #   data, intended to hold only synthetic data (see
    #   scripts/seed_dev_data.py). `instance/` is git-ignored either way.
    database_path_env = os.environ.get("DATABASE_PATH")
    default_database = database_path_env or os.path.join(
        app.instance_path, "time_tracker_dev.sqlite"
    )

    # SESSION_COOKIE_NAME is also environment-specific so a browser/device
    # that talks to both the dev server and the production service at the
    # same time (e.g. over Tailscale, see run.py --tailscale) never
    # confuses the two sessions by sharing one cookie name.
    default_cookie_name = (
        "time_tracker_session" if is_production else "time_tracker_dev_session"
    )

    # SECRET_KEY is read from the process environment, never hard-coded.
    # For permanent/production operation, the real value is supplied via
    # systemd's EnvironmentFile pointing at an untracked, root-only file
    # outside the repository (see deploy/README.md). Application code
    # never reads, logs, or stores that file itself -- only the resulting
    # environment variable's presence is checked below.
    app.config.from_mapping(
        SECRET_KEY=os.environ.get("SECRET_KEY") or "dev",
        DATABASE=default_database,
        SESSION_COOKIE_NAME=os.environ.get("SESSION_COOKIE_NAME")
        or default_cookie_name,
        # False by default (local development): sqlite3.connect() is
        # allowed to auto-create a missing database file, same as
        # before. Set to True only for the real production path below --
        # never implicitly for test_config, which bypasses all
        # production-only checks (see the `if test_config is not None`
        # branch immediately below).
        REQUIRE_EXISTING_DATABASE=False,
    )

    if test_config is not None:
        # Allow tests to override configuration (e.g. use a separate,
        # isolated temporary database file) without touching real
        # application data. Explicit test configuration is never subject
        # to the production checks below, including
        # REQUIRE_EXISTING_DATABASE -- tests create their own temporary
        # database files as needed and are not expected to pre-create an
        # empty file just to satisfy this check.
        app.config.from_mapping(test_config)
    elif is_production:
        # Permanent/production operation must never run with a missing or
        # insecure SECRET_KEY, or with no explicit DATABASE_PATH (which
        # would otherwise silently fall back to a path inside the
        # read-only, protected code directory -- see deploy/README.md and
        # the systemd hardening in deploy/time-tracker.service). Fail
        # loudly and refuse to start rather than silently using an
        # insecure or wrong default.
        #
        # The database file itself is also expected to already exist in
        # production -- created once via the migration/restore procedure
        # in deploy/README.md, never by the application. Silently
        # creating a brand-new, empty database file if the configured
        # path is missing (sqlite3.connect()'s normal behaviour) would be
        # exactly the wrong failure mode here: it would hide a wrong
        # DATABASE_PATH, a failed migration/restore, or an accidentally
        # deleted production database behind what looks like a
        # perfectly healthy, merely-empty app. See app/db.py's
        # get_db(), which enforces this on every new connection, not
        # just at startup (e.g. if the file is deleted while the
        # service is already running).
        app.config["REQUIRE_EXISTING_DATABASE"] = True

        missing = []
        if app.config["SECRET_KEY"] in (None, "", "dev"):
            missing.append(
                "SECRET_KEY (missing, empty, or still the insecure "
                "default 'dev')"
            )
        if not database_path_env:
            missing.append(
                "DATABASE_PATH (must be set explicitly for production; "
                "it never falls back to the instance/ default)"
            )
        if missing:
            raise RuntimeError(
                "Refusing to start the permanent/production service: "
                + "; ".join(missing)
                + ". See deploy/README.md."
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

