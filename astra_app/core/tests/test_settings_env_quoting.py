import os
import subprocess
import sys
import textwrap
import unittest

_BASE_ENV = {
    "DEBUG": "0",
    "SECRET_KEY": "test-secret-key-not-insecure-37-chars",
    "ALLOWED_HOSTS": "example.com",
    "PUBLIC_BASE_URL": "https://example.com",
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


def _import_settings(extra_env: dict[str, str]) -> subprocess.CompletedProcess[str]:
    """Import config.settings in a fresh interpreter and print the embargo list."""
    env = os.environ.copy()
    env.pop("DATABASE_URL", None)
    env.pop("MEMBERSHIP_EMBARGOED_COUNTRY_CODES", None)
    env.pop("FREEIPA_FILTERED_USERNAMES", None)
    env.update(_BASE_ENV)
    env.update(extra_env)
    code = textwrap.dedent(
        """
        import os
        import sys

        sys.path.insert(0, os.path.join(os.getcwd(), "astra_app"))

        import config.settings as settings

        print(",".join(settings.MEMBERSHIP_EMBARGOED_COUNTRY_CODES))
        """
    ).strip()
    return subprocess.run([sys.executable, "-c", code], env=env, capture_output=True, text=True, check=False)


class TestSettingsEnvQuoting(unittest.TestCase):
    """podman --env-file keeps quotes literally, so quoted values must stop the app, not corrupt lists."""

    def test_quoted_values_are_rejected_naming_the_variable(self) -> None:
        for name, value in (
            ("MEMBERSHIP_EMBARGOED_COUNTRY_CODES", "'CU,IR,KP,MM,RU,SY,VE'"),
            ("MEMBERSHIP_EMBARGOED_COUNTRY_CODES", '"CU,IR"'),
            ("FREEIPA_FILTERED_USERNAMES", '"bind-a,bind-b"'),
            ("FREEIPA_SERVICE_USER", "'svc'"),
            ("DEBUG", "'0'"),
        ):
            with self.subTest(name=name, value=value):
                result = _import_settings({name: value})
                self.assertNotEqual(result.returncode, 0, msg=result.stdout)
                self.assertIn(name, result.stderr)
                self.assertIn("quotes", result.stderr)

    def test_invalid_embargo_code_fails_closed(self) -> None:
        result = _import_settings({"MEMBERSHIP_EMBARGOED_COUNTRY_CODES": "CU,XX"})
        self.assertNotEqual(result.returncode, 0, msg=result.stdout)
        self.assertIn("MEMBERSHIP_EMBARGOED_COUNTRY_CODES", result.stderr)
        self.assertIn("XX", result.stderr)

    def test_unquoted_embargo_list_imports(self) -> None:
        result = _import_settings({"MEMBERSHIP_EMBARGOED_COUNTRY_CODES": "CU,IR,KP,MM,RU,SY,VE"})
        self.assertEqual(result.returncode, 0, msg=result.stderr)
        self.assertEqual(result.stdout.strip().splitlines()[-1], "CU,IR,KP,MM,RU,SY,VE")
