import os
from unittest.mock import patch

from django.test import SimpleTestCase

from config.settings import _env_str


class EnvStrTests(SimpleTestCase):
    def test_surrounding_whitespace_is_stripped(self) -> None:
        with patch.dict(os.environ, {"ASTRA_TEST_ENV_STR": "  account-invite \n"}):
            self.assertEqual(_env_str("ASTRA_TEST_ENV_STR", default="fallback"), "account-invite")

    def test_blank_value_falls_back_to_the_default(self) -> None:
        with patch.dict(os.environ, {"ASTRA_TEST_ENV_STR": "   "}):
            self.assertEqual(_env_str("ASTRA_TEST_ENV_STR", default="fallback"), "fallback")
