import json
from pathlib import Path

from django.test import SimpleTestCase

from core.logging_extras import redact_url_secrets

_CASES = json.loads((Path(__file__).parent / "data" / "url_secret_redaction.json").read_text())["cases"]


class RedactUrlSecretsTests(SimpleTestCase):
    def test_shared_fixtures(self) -> None:
        for case in _CASES:
            with self.subTest(case["name"]):
                self.assertEqual(redact_url_secrets(case["input"]), case["expected"])
