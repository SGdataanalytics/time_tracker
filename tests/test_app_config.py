"""
Unit tests for app/__init__.py's environment-driven configuration
(SECRET_KEY, DATABASE_PATH, SESSION_COOKIE_NAME, and the production
startup checks).

Every test uses an isolated temporary database file/directory created
via `tempfile`, and explicit `test_config` overrides -- never the real
development or production database. This follows the project's
"use isolated temporary databases for tests" requirement.

Run with:
    .venv/bin/python -m unittest tests/test_app_config.py -v
"""

import os
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app import create_app  # noqa: E402


class _EnvSandbox:
    """Context manager to temporarily set/clear environment variables."""

    def __init__(self, **changes):
        self.changes = changes
        self._previous = {}

    def __enter__(self):
        for key, value in self.changes.items():
            self._previous[key] = os.environ.get(key)
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
        return self

    def __exit__(self, *exc):
        for key, previous in self._previous.items():
            if previous is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = previous


class TestConfigOverrideTests(unittest.TestCase):
    def test_isolated_test_database_is_used(self):
        with tempfile.TemporaryDirectory() as tmp:
            db_path = os.path.join(tmp, "test.sqlite")
            app = create_app({"DATABASE": db_path, "SECRET_KEY": "test-secret"})
            self.assertEqual(app.config["DATABASE"], db_path)

    def test_test_config_bypasses_production_checks(self):
        # Even with TIME_TRACKER_ENV=production and no SECRET_KEY/
        # DATABASE_PATH set, an explicit test_config must not raise,
        # since tests should never depend on production environment
        # variables being set.
        with _EnvSandbox(TIME_TRACKER_ENV="production", SECRET_KEY=None, DATABASE_PATH=None):
            with tempfile.TemporaryDirectory() as tmp:
                db_path = os.path.join(tmp, "test.sqlite")
                app = create_app({"DATABASE": db_path, "SECRET_KEY": "test-secret"})
                self.assertEqual(app.config["DATABASE"], db_path)


class DevelopmentDefaultsTests(unittest.TestCase):
    # All tests here pass an isolated tempfile directory as
    # `instance_path` so that exercising the *default* instance-relative
    # database path never creates or touches the real project's
    # instance/ folder.

    def test_dev_database_defaults_under_instance_path(self):
        with _EnvSandbox(TIME_TRACKER_ENV=None, DATABASE_PATH=None, SECRET_KEY=None):
            with tempfile.TemporaryDirectory() as tmp:
                app = create_app(instance_path=tmp)
                self.assertTrue(
                    app.config["DATABASE"].endswith("time_tracker_dev.sqlite")
                )
                self.assertTrue(app.config["DATABASE"].startswith(tmp))

    def test_dev_session_cookie_name_default(self):
        with _EnvSandbox(TIME_TRACKER_ENV=None, SESSION_COOKIE_NAME=None):
            with tempfile.TemporaryDirectory() as tmp:
                app = create_app(instance_path=tmp)
                self.assertEqual(
                    app.config["SESSION_COOKIE_NAME"], "time_tracker_dev_session"
                )

    def test_dev_falls_back_to_insecure_secret_with_warning(self):
        with _EnvSandbox(TIME_TRACKER_ENV=None, SECRET_KEY=None):
            with tempfile.TemporaryDirectory() as tmp:
                app = create_app(instance_path=tmp)
                self.assertEqual(app.config["SECRET_KEY"], "dev")


class ProductionChecksTests(unittest.TestCase):
    def test_missing_secret_key_raises(self):
        with _EnvSandbox(
            TIME_TRACKER_ENV="production",
            SECRET_KEY=None,
            DATABASE_PATH="/tmp/does-not-matter.sqlite",
        ):
            with self.assertRaises(RuntimeError) as ctx:
                create_app()
            self.assertIn("SECRET_KEY", str(ctx.exception))

    def test_default_dev_secret_key_raises(self):
        with _EnvSandbox(
            TIME_TRACKER_ENV="production",
            SECRET_KEY="dev",
            DATABASE_PATH="/tmp/does-not-matter.sqlite",
        ):
            with self.assertRaises(RuntimeError):
                create_app()

    def test_missing_database_path_raises(self):
        with _EnvSandbox(
            TIME_TRACKER_ENV="production",
            SECRET_KEY="a-real-secret",
            DATABASE_PATH=None,
        ):
            with self.assertRaises(RuntimeError) as ctx:
                create_app()
            self.assertIn("DATABASE_PATH", str(ctx.exception))

    def test_valid_production_config_succeeds(self):
        # Production also requires the database file to already exist
        # (see test_missing_database_file_raises below) -- pre-create a
        # minimal valid SQLite file here to isolate this test to just
        # the SECRET_KEY/DATABASE_PATH presence checks.
        with tempfile.TemporaryDirectory() as tmp:
            db_path = os.path.join(tmp, "prod.sqlite")
            sqlite3.connect(db_path).close()
            with _EnvSandbox(
                TIME_TRACKER_ENV="production",
                SECRET_KEY="a-real-secret",
                DATABASE_PATH=db_path,
            ):
                app = create_app()
                self.assertEqual(app.config["DATABASE"], db_path)
                self.assertEqual(app.config["SESSION_COOKIE_NAME"], "time_tracker_session")

    def test_missing_database_file_raises(self):
        # Production must refuse to start (not silently auto-create an
        # empty database) if DATABASE_PATH points at a file that does
        # not exist yet.
        with tempfile.TemporaryDirectory() as tmp:
            db_path = os.path.join(tmp, "does_not_exist.sqlite")
            with _EnvSandbox(
                TIME_TRACKER_ENV="production",
                SECRET_KEY="a-real-secret",
                DATABASE_PATH=db_path,
            ):
                with self.assertRaises(RuntimeError) as ctx:
                    create_app()
                self.assertIn("does not exist", str(ctx.exception))
                self.assertFalse(os.path.exists(db_path))


if __name__ == "__main__":
    unittest.main()
