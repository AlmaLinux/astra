import subprocess
import sys
import textwrap
import unittest
from pathlib import Path

_PROJECT_DIR = Path(__file__).resolve().parents[2]

_PRODUCTION_ENV = {
    "DEBUG": "0",
    "SECRET_KEY": "test-secret-key-not-insecure-37-chars",
    "ALLOWED_HOSTS": "example.com",
    "PUBLIC_BASE_URL": "https://example.com",
    "FREEIPA_HOST": "ipa.example.org",
    "FREEIPA_SERVICE_USER": "svc_astra",
    "FREEIPA_SERVICE_PASSWORD": "password",
    "AWS_STORAGE_BUCKET_NAME": "astra-media",
    "AWS_SNS_EVENT_TRUSTED_TOPIC_ARNS": "arn:aws:sns:us-east-1:111111111111:astra",
    "AWS_S3_DOMAIN": "http://localhost:9000",
    "DATABASE_HOST": "db.example.internal",
    "DATABASE_PORT": "5432",
    "DATABASE_NAME": "astra",
    "DATABASE_USER": "astra",
    "DATABASE_PASSWORD": "supersecret",
}


_PRINT_TLS_OPTIONS = "print({k: v for k, v in settings.DATABASES['default']['OPTIONS'].items() if k.startswith('ssl')})"


def _run_settings(
    body: str,
    *,
    drop: tuple[str, ...] = (),
    argv: tuple[str, ...] = ("gunicorn", "config.wsgi:application"),
    **env_overrides: str,
) -> subprocess.CompletedProcess[str]:
    """Import the settings in a fresh interpreter with a production-like env, then run `body`."""
    env = {**_PRODUCTION_ENV, **env_overrides}
    for name in drop:
        env.pop(name, None)
    code = textwrap.dedent(
        f"""
        import sys

        sys.path.insert(0, {str(_PROJECT_DIR)!r})
        sys.argv = {list(argv)!r}
        import config.settings as settings
        """
    ).strip()
    return subprocess.run(
        [sys.executable, "-c", f"{code}\n{textwrap.dedent(body).strip()}"],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )


class TestSettingsProductionRequirements(unittest.TestCase):
    def test_database_config_is_required_outside_debug(self) -> None:
        result = _run_settings("print('unexpected')", drop=("DATABASE_HOST",))

        self.assertNotEqual(result.returncode, 0)
        self.assertIn("DATABASE_URL or DATABASE_HOST must be set in production", result.stderr)

    def test_unsafe_or_incomplete_configuration_stops_the_start(self) -> None:
        cases: dict[str, tuple[dict[str, str], str]] = {
            "placeholder secret key": ({"SECRET_KEY": ""}, "SECRET_KEY"),
            "short secret key": ({"SECRET_KEY": "too-short"}, "too weak"),
            "no allowed hosts": ({"ALLOWED_HOSTS": ""}, "ALLOWED_HOSTS must be set"),
            "no service password": ({"FREEIPA_SERVICE_PASSWORD": ""}, "FREEIPA_SERVICE_PASSWORD must be set"),
            "unusable FreeIPA host": ({"FREEIPA_HOST": "https://ipa.example.org/x"}, "FREEIPA_HOST is invalid"),
            "missing CA bundle": ({"FREEIPA_CA_BUNDLE": "/nonexistent/ca.pem"}, "FREEIPA_CA_BUNDLE is not a file"),
            # A typo must not silently turn certificate checking off.
            "mistyped boolean": ({"FREEIPA_VERIFY_SSL": "ture"}, "must be a boolean"),
            "no media bucket": ({"AWS_STORAGE_BUCKET_NAME": ""}, "AWS_STORAGE_BUCKET_NAME must be set"),
            "database user missing": ({"DATABASE_USER": ""}, "DATABASE_NAME and DATABASE_USER must be set"),
            "wrong database scheme": ({"DATABASE_URL": "mysql://u:p@db/astra"}, "Unsupported DATABASE_URL scheme"),
            "fake FreeIPA outside E2E": (
                {"DEBUG": "1", "ASTRA_E2E_FAKE_FREEIPA_ENABLED": "1"},
                "requires ASTRA_E2E_MODE",
            ),
        }
        for label, (overrides, message) in cases.items():
            with self.subTest(label):
                result = _run_settings("print('unexpected')", **overrides)

                self.assertNotEqual(result.returncode, 0)
                self.assertIn(message, result.stderr)

    def test_database_host_path_verifies_the_server_certificate_outside_debug(self) -> None:
        result = _run_settings(_PRINT_TLS_OPTIONS)

        self.assertEqual(result.returncode, 0, msg=result.stderr)
        # The bundle path is where the Dockerfile's runtime stage installs the RDS CA bundle.
        self.assertEqual(
            result.stdout.strip().splitlines()[-1],
            "{'sslmode': 'verify-full', 'sslrootcert': '/etc/ssl/rds/global-bundle.pem'}",
        )

    def test_database_sslmode_and_root_cert_come_from_env(self) -> None:
        result = _run_settings(
            _PRINT_TLS_OPTIONS,
            DATABASE_SSLMODE="verify-full",
            DATABASE_SSLROOTCERT="/etc/ssl/rds.pem",
        )

        self.assertEqual(result.returncode, 0, msg=result.stderr)
        self.assertEqual(
            result.stdout.strip().splitlines()[-1],
            "{'sslmode': 'verify-full', 'sslrootcert': '/etc/ssl/rds.pem'}",
        )

    def test_database_url_query_overrides_sslmode_default(self) -> None:
        result = _run_settings(
            _PRINT_TLS_OPTIONS,
            drop=("DATABASE_HOST",),
            DATABASE_URL="postgres://u:p@db.example.internal:5432/astra?sslmode=verify-ca",
        )

        self.assertEqual(result.returncode, 0, msg=result.stderr)
        self.assertEqual(
            result.stdout.strip().splitlines()[-1],
            "{'sslmode': 'verify-ca', 'sslrootcert': '/etc/ssl/rds/global-bundle.pem'}",
        )

    def test_public_base_url_is_required_outside_debug(self) -> None:
        result = _run_settings("print('unexpected')", drop=("PUBLIC_BASE_URL",))

        self.assertNotEqual(result.returncode, 0)
        self.assertIn("PUBLIC_BASE_URL must be set in production", result.stderr)

    def test_public_base_url_must_be_https_outside_debug(self) -> None:
        result = _run_settings("print('unexpected')", PUBLIC_BASE_URL="http://example.com")

        self.assertNotEqual(result.returncode, 0)
        self.assertIn("PUBLIC_BASE_URL must use https", result.stderr)

    def test_e2e_mode_is_refused_outside_debug(self) -> None:
        # The fake FreeIPA backend accepts published passwords, so it must never run in production.
        result = _run_settings(
            "print('unexpected')", ASTRA_E2E_MODE="True", ASTRA_E2E_FAKE_FREEIPA_ENABLED="True"
        )

        self.assertNotEqual(result.returncode, 0)
        self.assertIn("ASTRA_E2E_MODE requires DEBUG=True", result.stderr)

    def test_e2e_mode_is_allowed_in_debug(self) -> None:
        result = _run_settings(
            "print(settings.ASTRA_E2E_MODE)", DEBUG="1", ASTRA_E2E_MODE="True", ASTRA_E2E_FAKE_FREEIPA_ENABLED="True"
        )

        self.assertEqual(result.returncode, 0, msg=result.stderr)
        self.assertEqual(result.stdout.strip().splitlines()[-1], "True")

    def test_sns_topic_arns_are_required_outside_debug(self) -> None:
        result = _run_settings("print('unexpected')", drop=("AWS_SNS_EVENT_TRUSTED_TOPIC_ARNS",))

        self.assertNotEqual(result.returncode, 0)
        self.assertIn("AWS_SNS_EVENT_TRUSTED_TOPIC_ARNS must be set in production", result.stderr)

    def test_migrate_does_not_require_sns_topic_arns(self) -> None:
        result = _run_settings(
            "print('ok')",
            drop=("AWS_SNS_EVENT_TRUSTED_TOPIC_ARNS",),
            argv=("manage.py", "migrate"),
        )

        self.assertEqual(result.returncode, 0, msg=result.stderr)

    def test_migrate_does_not_require_public_base_url(self) -> None:
        result = _run_settings("print('ok')", drop=("PUBLIC_BASE_URL",), argv=("manage.py", "migrate"))

        self.assertEqual(result.returncode, 0, msg=result.stderr)

    def test_tokens_signed_with_a_previous_secret_key_still_validate(self) -> None:
        sign = _run_settings(
            """
            import django
            django.setup()
            from core.tokens import make_password_reset_token
            print(make_password_reset_token({"u": "alice"}))
            """,
            SECRET_KEY="the-previous-secret-key-is-long-enough",
            DJANGO_SETTINGS_MODULE="config.settings",
        )
        self.assertEqual(sign.returncode, 0, msg=sign.stderr)
        token = sign.stdout.strip().splitlines()[-1]

        read = _run_settings(
            f"""
            import django
            django.setup()
            from core.tokens import read_password_reset_token
            print(read_password_reset_token({token!r})["u"])
            """,
            SECRET_KEY="the-rotated-secret-key-is-long-enough-too",
            SECRET_KEY_FALLBACKS="the-previous-secret-key-is-long-enough",
            DJANGO_SETTINGS_MODULE="config.settings",
        )

        self.assertEqual(read.returncode, 0, msg=read.stderr)
        self.assertEqual(read.stdout.strip().splitlines()[-1], "alice")
