from unittest.mock import Mock, patch

from django.core.exceptions import ImproperlyConfigured
from django.test import TestCase, override_settings

from core.freeipa.client import get_freeipa_client
from core.freeipa.e2e_registry import get_e2e_auth_client


class E2EFakeFreeIPAAuthTests(TestCase):
    @override_settings(ASTRA_E2E_MODE=True, ASTRA_E2E_FAKE_FREEIPA_ENABLED=False)
    def test_fake_registry_refuses_activation_without_explicit_fake_freeipa_allow_flag(self) -> None:
        with self.assertRaisesMessage(ImproperlyConfigured, "ASTRA_E2E_FAKE_FREEIPA_ENABLED"):
            get_e2e_auth_client(username="regular", password="regular-password")

    @override_settings(ASTRA_E2E_MODE=True, ASTRA_E2E_FAKE_FREEIPA_ENABLED=False)
    def test_client_factory_uses_live_freeipa_path_when_only_e2e_mode_leaks(self) -> None:
        fake_client = Mock()

        with patch("core.freeipa.client.build_freeipa_client", return_value=fake_client) as build_client:
            get_freeipa_client("regular", "real-password")

        build_client.assert_called_once_with(None)
        fake_client.login.assert_called_once_with("regular", "real-password")
