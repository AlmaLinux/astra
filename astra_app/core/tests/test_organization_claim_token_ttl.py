import time
from unittest.mock import patch

from django.core import signing
from django.test import SimpleTestCase, override_settings

from core.tokens import make_organization_claim_token, read_organization_claim_token


class OrganizationClaimTokenTtlTests(SimpleTestCase):
    @override_settings(ORGANIZATION_CLAIM_TOKEN_TTL_SECONDS=1234)
    def test_claim_token_is_valid_until_the_configured_ttl_then_expires(self) -> None:
        payload = {"org_id": 42, "claim_secret": "secret-value"}
        token = make_organization_claim_token(payload)
        issued_at = time.time()

        with patch("django.core.signing.time.time", return_value=issued_at + 1200):
            self.assertEqual(read_organization_claim_token(token), payload)

        with patch("django.core.signing.time.time", return_value=issued_at + 1300):
            with self.assertRaises(signing.SignatureExpired):
                read_organization_claim_token(token)
