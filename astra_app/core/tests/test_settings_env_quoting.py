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


def _import_settings(
    extra_env: dict[str, str | None],
    *,
    print_expr: str = '",".join(settings.MEMBERSHIP_EMBARGOED_COUNTRY_CODES)',
) -> subprocess.CompletedProcess[str]:
    """Import config.settings in a fresh interpreter and print `print_expr`.

    A None value in `extra_env` removes the variable.
    """
    env = os.environ.copy()
    for name in (
        "DATABASE_URL",
        "MEMBERSHIP_EMBARGOED_COUNTRY_CODES",
        "FREEIPA_FILTERED_USERNAMES",
        "FREEIPA_HOST",
        "FREEIPA_VERIFY_SSL",
        "FREEIPA_CA_BUNDLE",
        "FREEIPA_SERVICE_USER",
    ):
        env.pop(name, None)
    env.update(_BASE_ENV)
    for name, value in extra_env.items():
        if value is None:
            env.pop(name, None)
        else:
            env[name] = value
    code = textwrap.dedent(
        f"""
        import os
        import sys

        sys.path.insert(0, os.path.join(os.getcwd(), "astra_app"))

        import config.settings as settings

        print({print_expr})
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
            ("EMAIL_URL", '"smtp://mail.example.org:25"'),
            ("ELECTION_REKOR_ENDPOINT", '"https://rekor.example.org"'),
            ("ELECTION_REKOR_SIGNING_KEY", "'-----BEGIN PRIVATE KEY-----'"),
            ("AWS_SES_REGION_ENDPOINT", '"email.us-east-1.amazonaws.com"'),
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
