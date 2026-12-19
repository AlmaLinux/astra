import json
import threading
from unittest.mock import Mock, patch

from django.test import SimpleTestCase, override_settings

from core.freeipa.client import (
    _annotate_freeipa_response_span,
    _FreeIPATimeoutSession,
    _get_freeipa_service_client_cached,
    clear_freeipa_service_client_cache,
)
from core.freeipa.e2e_registry import E2EFreeIPAClient


class FreeIPAClientTests(SimpleTestCase):
    def test_timeout_session_registers_sentry_response_hook(self) -> None:
        session = _FreeIPATimeoutSession(default_timeout=10.0)

        self.assertIn(_annotate_freeipa_response_span, session.hooks["response"])

    def test_response_hook_adds_freeipa_rpc_method_to_sentry_span(self) -> None:
        span = Mock()
        span.description = "POST https://ipa02.awsuseast1.ipa.almalinux.org/ipa/session/json"
        connection = Mock()
        connection._sentrysdk_span = span
        response = Mock()
        response.raw.connection = connection
        response.headers = {"Content-Length": "321"}
        response.request.body = (
            b'{"method": "user_show", "params": [["alice"], {"all": true, "raw": false}], "id": 0}'
        )

        returned = _annotate_freeipa_response_span(response)

        self.assertIs(returned, response)
        self.assertEqual(
            span.description,
            "POST https://ipa02.awsuseast1.ipa.almalinux.org/ipa/session/json [user_show]",
        )
        span.set_tag.assert_called_once_with("freeipa.rpc_method", "user_show")
        span.update_data.assert_called_once_with(
            {
                "freeipa.rpc_method": "user_show",
                "freeipa.rpc_arg_count": 1,
                "freeipa.rpc_option_keys": ["all", "raw"],
                "freeipa.rpc_response_bytes": 321,
            }
        )

    def test_response_hook_never_puts_secret_values_in_span_data(self) -> None:
        cases = (
            ("user_mod", b'{"method": "user_mod", "params": [["alice"], {"userpassword": "S3cret-pass"}], "id": 0}',
             "S3cret-pass", ["userpassword"]),
            ("otptoken_add", b'{"method": "otptoken_add", "params": [[], {"ipatokenotpkey": "JBSWY3DPEHPK3PXP"}], "id": 0}',
             "JBSWY3DPEHPK3PXP", ["ipatokenotpkey"]),
        )
        for method, body, secret, option_keys in cases:
            with self.subTest(method=method):
                span = Mock()
                span.description = "POST https://ipa.example/ipa/session/json"
                span.update_data = Mock()
                connection = Mock()
                connection._sentrysdk_span = span
                response = Mock()
                response.raw.connection = connection
                response.headers = {"Content-Length": "10"}
                response.request.body = body

                _annotate_freeipa_response_span(response)

                span_data = span.update_data.call_args.args[0]
                self.assertNotIn(secret, json.dumps(span_data))
                self.assertNotIn("alice", json.dumps(span_data))
                self.assertEqual(span_data["freeipa.rpc_method"], method)
                self.assertEqual(span_data["freeipa.rpc_option_keys"], option_keys)
                self.assertIn("freeipa.rpc_arg_count", span_data)

    def test_response_hook_falls_back_to_buffered_response_size_when_content_length_is_invalid(self) -> None:
        span = Mock()
        span.description = "POST https://ipa02.awsuseast1.ipa.almalinux.org/ipa/session/json"
        connection = Mock()
        connection._sentrysdk_span = span
        response = Mock()
        response.raw.connection = connection
        response.headers = {"Content-Length": "not-a-number"}
        response._content = b'{"result": [{"uid": ["alice"]}]}'
        response.request.body = (
            b'{"method": "user_find", "params": [[], {"uid": "alice"}], "id": 0}'
        )

        _annotate_freeipa_response_span(response)

        span.update_data.assert_called_once_with(
            {
                "freeipa.rpc_method": "user_find",
                "freeipa.rpc_arg_count": 0,
                "freeipa.rpc_option_keys": ["uid"],
                "freeipa.rpc_response_bytes": len(response._content),
            }
        )

    def test_clear_service_client_cache_clears_thread_local_service_client(self) -> None:
        with patch("core.freeipa.client._service_client_local", new=threading.local()):
            from core.freeipa.client import _service_client_local as patched_service_client_local

            patched_service_client_local.client = Mock()
            self.assertTrue(hasattr(patched_service_client_local, "client"))

            clear_freeipa_service_client_cache()

            self.assertFalse(hasattr(patched_service_client_local, "client"))

    def test_toggling_fake_freeipa_mode_drops_the_cached_service_client(self) -> None:
        with patch("core.freeipa.client._service_client_local", new=threading.local()) as service_client_local:
            real_client = Mock()
            service_client_local.client = real_client

            with override_settings(ASTRA_E2E_MODE=True, ASTRA_E2E_FAKE_FREEIPA_ENABLED=True):
                fake_client = _get_freeipa_service_client_cached()
                self.assertIsInstance(fake_client, E2EFreeIPAClient)

            self.assertFalse(hasattr(service_client_local, "client"))
