import subprocess
import sys
import textwrap
import unittest
from pathlib import Path


class TestSettingsSentryInit(unittest.TestCase):
    def test_settings_initialize_sentry_when_dsn_is_set(self) -> None:
        # The test suite runs without SENTRY_DSN, so the settings-time sentry_sdk.init()
        # (and the scrubbing it configures) is otherwise only exercised in production.
        project_dir = Path(__file__).resolve().parents[2]
        env = {
            "DEBUG": "0",
            "DATABASE_HOST": "db.example.internal",
            "DATABASE_NAME": "astra",
            "DATABASE_USER": "astra",
            "DATABASE_PASSWORD": "supersecret",
            # Unroutable on purpose: init must not need to reach Sentry.
            "SENTRY_DSN": "http://public@127.0.0.1:9/1",
        }

        code = textwrap.dedent(
            f"""
            import sys

            sys.path.insert(0, {str(project_dir)!r})
            # `migrate` skips the web-runtime secrets this test doesn't care about.
            sys.argv = ["manage.py", "migrate", "--noinput"]

            import config.settings  # noqa: F401
            import sentry_sdk

            print("active" if sentry_sdk.get_client().is_active() else "inactive")
            """
        ).strip()

        result = subprocess.run(
            [sys.executable, "-c", code],
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )

        self.assertEqual(
            result.returncode,
            0,
            msg=f"settings import failed:\nstdout:\n{result.stdout}\nstderr:\n{result.stderr}",
        )
        self.assertEqual(result.stdout.strip().splitlines()[-1], "active")
