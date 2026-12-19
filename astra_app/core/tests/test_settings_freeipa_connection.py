import unittest

from core.tests.test_settings_env_quoting import _import_settings

_VERIFY = "settings.FREEIPA_VERIFY_SSL"


class TestSettingsFreeIPAConnection(unittest.TestCase):
    """Outside DEBUG, Astra must not start with a FreeIPA connection that sends secrets somewhere unverified."""

    def test_missing_host_or_service_user_stops_startup(self) -> None:
        for name in ("FREEIPA_HOST", "FREEIPA_SERVICE_USER"):
            with self.subTest(name=name):
                result = _import_settings({name: None})
                self.assertNotEqual(result.returncode, 0, msg=result.stdout)
                self.assertIn(name, result.stderr)

    def test_service_user_admin_stops_startup(self) -> None:
        result = _import_settings({"FREEIPA_SERVICE_USER": "admin"})
        self.assertNotEqual(result.returncode, 0, msg=result.stdout)
        self.assertIn("FREEIPA_SERVICE_USER", result.stderr)

    def test_disabled_tls_verification_is_allowed_in_production(self) -> None:
        # Maintainer decision: verification is an operator choice, not a startup requirement.
        result = _import_settings({"FREEIPA_VERIFY_SSL": "false"}, print_expr=_VERIFY)
        self.assertEqual(result.returncode, 0, msg=result.stderr)
        self.assertEqual(result.stdout.strip(), "False")

    def test_verification_is_on_by_default(self) -> None:
        result = _import_settings({}, print_expr=_VERIFY)
        self.assertEqual(result.returncode, 0, msg=result.stderr)
        self.assertEqual(result.stdout.strip(), "True")

    def test_ca_bundle_becomes_the_verify_value(self) -> None:
        # FREEIPA_VERIFY_SSL=false must not matter once a CA bundle verifies the connection.
        result = _import_settings(
            {"FREEIPA_CA_BUNDLE": __file__, "FREEIPA_VERIFY_SSL": "false"},
            print_expr=_VERIFY,
        )
        self.assertEqual(result.returncode, 0, msg=result.stderr)
        self.assertEqual(result.stdout.strip(), __file__)

    def test_missing_ca_bundle_file_stops_startup(self) -> None:
        result = _import_settings({"FREEIPA_CA_BUNDLE": "/nonexistent/ipa_ca.crt"})
        self.assertNotEqual(result.returncode, 0, msg=result.stdout)
        self.assertIn("FREEIPA_CA_BUNDLE", result.stderr)

    def test_debug_keeps_development_defaults(self) -> None:
        result = _import_settings(
            {"DEBUG": "1", "FREEIPA_HOST": None, "FREEIPA_SERVICE_USER": None, "FREEIPA_VERIFY_SSL": "false"},
            print_expr=_VERIFY,
        )
        self.assertEqual(result.returncode, 0, msg=result.stderr)
        self.assertEqual(result.stdout.strip(), "False")
