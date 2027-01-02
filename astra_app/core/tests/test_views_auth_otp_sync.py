from types import SimpleNamespace
from unittest.mock import patch

import requests
from django.contrib.messages import get_messages
from django.test import Client, TestCase, override_settings
from django.urls import reverse

_SYNC_DATA = {
    "username": "alice",
    "password": "pw",
    "first_code": "123456",
    "second_code": "234567",
}


class OTPSyncViewTests(TestCase):
    def test_page_is_a_data_free_vue_shell(self) -> None:
        resp = Client().get("/otp/sync/")

        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, 'data-auth-recovery-otp-sync-root=""')
        self.assertContains(resp, f'data-auth-recovery-otp-sync-api-url="{reverse("api-otp-sync")}"')
        self.assertContains(resp, f'data-auth-recovery-otp-sync-login-url="{reverse("login")}"')
        self.assertNotContains(resp, 'id="id_username"')

    def test_get_api_returns_unbound_form(self) -> None:
        resp = Client().get(reverse("api-otp-sync"))

        self.assertEqual(resp.status_code, 200)
        form = resp.json()["form"]
        self.assertFalse(form["is_bound"])
        self.assertEqual(form["fields"][0]["name"], "username")
        self.assertEqual(form["fields"][-1]["name"], "token")

    @override_settings(FREEIPA_HOST="ipa.test", FREEIPA_VERIFY_SSL=False)
    def test_post_success_flashes_and_returns_ok(self):
        django_client = Client()

        response = SimpleNamespace(ok=True, text="All good!")

        with patch("core.views_auth.requests.Session", autospec=True) as session_cls:
            session_cls.return_value.post.return_value = response

            resp = django_client.post(reverse("api-otp-sync"), data={**_SYNC_DATA, "token": ""})

        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.json(), {"ok": True})
        msgs = [m.message for m in get_messages(resp.wsgi_request)]
        self.assertTrue(any("successfully" in m.lower() for m in msgs))

    @override_settings(FREEIPA_HOST="ipa.test", FREEIPA_VERIFY_SSL=False)
    def test_the_password_is_sent_exactly_as_typed(self) -> None:
        # Otherwise a sync accepts a password that the login form, which keeps the spaces, then fails with.
        with patch("core.views_auth.requests.Session", autospec=True) as session_cls:
            session_cls.return_value.post.return_value = SimpleNamespace(ok=True, text="All good!")

            self.client.post(reverse("api-otp-sync"), data={**_SYNC_DATA, "password": " pw "})

        self.assertEqual(session_cls.return_value.post.call_args.kwargs["data"]["password"], " pw ")

    @override_settings(FREEIPA_HOST="ipa.test", FREEIPA_VERIFY_SSL=False)
    def test_post_rejected_shows_form_error(self):
        response = SimpleNamespace(ok=True, text="Token sync rejected")

        with patch("core.views_auth.requests.Session", autospec=True) as session_cls:
            session_cls.return_value.post.return_value = response

            resp = Client().post(reverse("api-otp-sync"), data=_SYNC_DATA)

        self.assertEqual(resp.status_code, 400)
        self.assertIn("not correct", resp.json()["errors"]["__all__"][0])

    @override_settings(FREEIPA_HOST="ipa.test", FREEIPA_VERIFY_SSL=False)
    def test_post_no_server_shows_form_error(self):
        with patch("core.views_auth.requests.Session", autospec=True) as session_cls:
            session_cls.return_value.post.side_effect = requests.exceptions.RequestException("boom")

            resp = Client().post(reverse("api-otp-sync"), data=_SYNC_DATA)

        self.assertEqual(resp.status_code, 400)
        self.assertIn("No IPA server available", resp.json()["errors"]["__all__"])

    @override_settings(FREEIPA_HOST="ipa.test", FREEIPA_VERIFY_SSL=False)
    def test_post_unexpected_error_shows_form_error(self) -> None:
        with patch("core.views_auth.requests.Session", autospec=True) as session_cls:
            session_cls.return_value.post.side_effect = RuntimeError("boom")

            resp = Client().post(reverse("api-otp-sync"), data=_SYNC_DATA)

        self.assertEqual(resp.status_code, 400)
        self.assertIn("Something went wrong", resp.json()["errors"]["__all__"])

    @override_settings(FREEIPA_HOST="ipa.test", FREEIPA_VERIFY_SSL=False, AUTH_RATE_LIMIT_LOGIN_LIMIT=1)
    def test_post_rate_limit_denial_returns_429_and_skips_sync_request(self) -> None:
        with patch("core.views_auth.requests.Session", autospec=True) as session_cls:
            session_cls.return_value.post.return_value = SimpleNamespace(ok=True, text="All good!")
            first, response = (Client().post(reverse("api-otp-sync"), data=_SYNC_DATA) for _ in range(2))

        self.assertEqual((first.status_code, response.status_code), (200, 429))
        self.assertIn("Too many OTP sync attempts", response.json()["errors"]["__all__"][0])
        session_cls.return_value.post.assert_called_once()
