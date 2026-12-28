import json
import threading
from types import SimpleNamespace
from unittest.mock import Mock, patch

import requests
import sentry_sdk
from django.test import SimpleTestCase, override_settings
from sentry_sdk.traces import Span

from core.freeipa.client import (
    _annotate_freeipa_response_span,
    _FreeIPATimeoutSession,
    _get_freeipa_service_client_cached,
)
from core.freeipa.e2e_registry import E2EFreeIPAClient


class FreeIPAClientTests(SimpleTestCase):
    def test_timeout_session_registers_sentry_response_hook(self) -> None:
        session = _FreeIPATimeoutSession(default_timeout=10.0)

        self.assertIn(_annotate_freeipa_response_span, session.hooks["response"])

    def _annotated_span(self, body: bytes, *, content_length: str, content: bytes = b"") -> Span:
        # A real SDK span, not a Mock: a Mock accepts attributes the SDK has dropped, and an error
        # in this hook fails every FreeIPA call.
        span = Span(name="POST https://ipa.example/ipa/session/json", scope=sentry_sdk.Scope())
        response = requests.Response()
        response.raw = SimpleNamespace(connection=SimpleNamespace(_sentrysdk_span=span))
        response.headers["Content-Length"] = content_length
        response._content = content
        response.request = requests.Request("POST", "https://ipa.example/", data=body).prepare()

        self.assertIs(_annotate_freeipa_response_span(response), response)
        return span

    def test_response_hook_adds_freeipa_rpc_method_to_sentry_span(self) -> None:
        span = self._annotated_span(
            b'{"method": "user_show", "params": [["alice"], {"all": true, "raw": false}], "id": 0}',
            content_length="321",
        )

        self.assertEqual(span.name, "POST https://ipa.example/ipa/session/json [user_show]")
        self.assertLessEqual(
            {
                "freeipa.rpc_method": "user_show",
                "freeipa.rpc_arg_count": 1,
                "freeipa.rpc_option_keys": ["all", "raw"],
                "freeipa.rpc_response_bytes": 321,
            }.items(),
            span.get_attributes().items(),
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
                attributes = self._annotated_span(body, content_length="10").get_attributes()

                self.assertNotIn(secret, json.dumps(attributes))
                self.assertNotIn("alice", json.dumps(attributes))
                self.assertEqual(attributes["freeipa.rpc_method"], method)
                self.assertEqual(attributes["freeipa.rpc_option_keys"], option_keys)
                self.assertIn("freeipa.rpc_arg_count", attributes)

    def test_response_hook_records_nothing_from_a_body_that_is_no_rpc_call(self) -> None:
        # The login request is a form that carries the password.
        for case, body in (
            ("login form", b"user=alice&password=S3cret-pass"),
            ("not text", b"\xff\xfe"),
            ("no object", b'["S3cret-pass"]'),
            ("no method", b'{"password": "S3cret-pass"}'),
            ("blank method", b'{"method": " ", "params": ["S3cret-pass"]}'),
        ):
            with self.subTest(case=case):
                span = self._annotated_span(body, content_length="10")

                self.assertEqual(span.name, "POST https://ipa.example/ipa/session/json")
                self.assertNotIn("S3cret-pass", json.dumps(span.get_attributes()))

    def test_response_hook_falls_back_to_buffered_response_size_when_content_length_is_invalid(self) -> None:
        content = b'{"result": [{"uid": ["alice"]}]}'
        span = self._annotated_span(
            b'{"method": "user_find", "params": [[], {"uid": "alice"}], "id": 0}',
            content_length="not-a-number",
            content=content,
        )

        self.assertEqual(span.get_attributes()["freeipa.rpc_response_bytes"], len(content))

    def test_toggling_fake_freeipa_mode_drops_the_cached_service_client(self) -> None:
        with patch("core.freeipa.client._service_client_local", new=threading.local()) as service_client_local:
            real_client = Mock()
            service_client_local.client = real_client

            with override_settings(ASTRA_E2E_MODE=True, ASTRA_E2E_FAKE_FREEIPA_ENABLED=True):
                fake_client = _get_freeipa_service_client_cached()
                self.assertIsInstance(fake_client, E2EFreeIPAClient)

            self.assertFalse(hasattr(service_client_local, "client"))
