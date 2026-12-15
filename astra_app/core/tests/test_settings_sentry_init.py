import json
import subprocess
import sys
import textwrap
import unittest
from pathlib import Path


def _run_with_sentry_settings(body: str) -> subprocess.CompletedProcess[str]:
    """Import the settings with SENTRY_DSN set, then run `body`, in a fresh interpreter."""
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
        """
    ).strip()
    return subprocess.run(
        [sys.executable, "-c", f"{code}\n{textwrap.dedent(body).strip()}"],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )


class TestSettingsSentryInit(unittest.TestCase):
    def test_settings_initialize_sentry_when_dsn_is_set(self) -> None:
        # The test suite runs without SENTRY_DSN, so the settings-time sentry_sdk.init()
        # (and the scrubbing it configures) is otherwise only exercised in production.
        result = _run_with_sentry_settings(
            'print("active" if sentry_sdk.get_client().is_active() else "inactive")'
        )

        self.assertEqual(
            result.returncode,
            0,
            msg=f"settings import failed:\nstdout:\n{result.stdout}\nstderr:\n{result.stderr}",
        )
        self.assertEqual(result.stdout.strip().splitlines()[-1], "active")

    def test_error_and_transaction_events_drop_passwords_and_link_tokens(self) -> None:
        # Request bodies are sent in full, so every password field and secret link must be
        # scrubbed, on traced requests (transactions) as well as on errors.
        result = _run_with_sentry_settings(
            """
            import json

            options = sentry_sdk.get_client().options
            scrubbed = {}
            for hook_name in ("before_send", "before_send_transaction"):
                for url, query_string in (
                    ("https://accounts.example/register/activate/", "token=ACTIVATE-SECRET&x=1"),
                    ("https://accounts.example/organizations/claim/CLAIM-SECRET/", ""),
                    ("https://accounts.example/login/", "next=/organizations/claim/NEXT-SECRET/"),
                ):
                    event = {
                        "type": "transaction" if hook_name == "before_send_transaction" else None,
                        "request": {
                            "url": url,
                            "query_string": query_string,
                            "data": {
                                "username": "alice",
                                "password": "PW-PLAIN",
                                "password_confirm": "PW-CONFIRM",
                                "current_password": "PW-CURRENT",
                                "new_password": "PW-NEW",
                                "confirm_new_password": "PW-NEW-CONFIRM",
                                "otp": "OTP-CODE",
                                "first_code": "OTP-FIRST",
                                "second_code": "OTP-SECOND",
                            },
                        },
                    }
                    scrubbed.setdefault(hook_name, []).append(options[hook_name](event, {}))
            print(json.dumps(scrubbed))
            """
        )

        self.assertEqual(result.returncode, 0, msg=result.stderr)
        output = result.stdout.strip().splitlines()[-1]
        for secret in (
            "ACTIVATE-SECRET",
            "CLAIM-SECRET",
            "NEXT-SECRET",
            "PW-PLAIN",
            "PW-CONFIRM",
            "PW-CURRENT",
            "PW-NEW",
            "OTP-CODE",
            "OTP-FIRST",
            "OTP-SECOND",
        ):
            self.assertNotIn(secret, output)
        events = json.loads(output)
        self.assertEqual(events["before_send_transaction"][0]["request"]["data"]["username"], "alice")
        self.assertEqual(events["before_send"][0]["request"]["query_string"], "token=[redacted]&x=1")
