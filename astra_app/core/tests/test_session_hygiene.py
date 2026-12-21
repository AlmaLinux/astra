import time
from unittest.mock import patch

import pyotp
from django.contrib.sessions.backends.db import SessionStore
from django.contrib.sessions.models import Session
from django.core.cache import cache
from django.test import TestCase, override_settings

from core.freeipa.auth_backend import SESSION_USERNAME_KEY
from core.freeipa.user import FreeIPAUser
from core.tests.test_account_security_notices import _alice_with, _captured_notices
from core.tests.test_views_selfservice_otp import FREEIPA_TEST_SETTINGS, _SettingsRequestMixin
from core.tests.utils_test_data import patch_freeipa_users
from core.views_settings.otp import (
    settings_otp_confirm_api,
    settings_otp_delete_api,
    settings_otp_disable_api,
    settings_otp_enable_api,
)
from core.views_settings.password import settings_password_api


def _other_session(username: str) -> str:
    session = SessionStore()
    session[SESSION_USERNAME_KEY] = username
    session.create()
    return session.session_key


@override_settings(**FREEIPA_TEST_SETTINGS)
class SessionHygieneTests(_SettingsRequestMixin, TestCase):
    def setUp(self) -> None:
        super().setUp()
        cache.clear()
        patcher = patch("core.views_settings.shell.has_enabled_agreements", autospec=True, return_value=False)
        patcher.start()
        self.addCleanup(patcher.stop)

    def _alice(self) -> FreeIPAUser:
        return _alice_with({"fasstatusnote": ["US"]})

    def test_password_change_moves_this_browser_to_a_new_session_key(self) -> None:
        request = self._post(
            {"current_password": "old", "new_password": "Newpassw0rd!x", "confirm_new_password": "Newpassw0rd!x"}
        )
        request.session[SESSION_USERNAME_KEY] = "alice"
        request.session.save()
        old_key = request.session.session_key

        with (
            _captured_notices(),
            patch_freeipa_users(self._alice()),
            patch("core.forms_security.password_min_length", autospec=True, return_value=None),
            patch("core.views_settings.password.build_freeipa_client", autospec=True),
        ):
            response = settings_password_api(request)

        self.assertEqual(response.status_code, 200)
        self.assertNotEqual(request.session.session_key, old_key)
        self.assertFalse(Session.objects.filter(session_key=old_key).exists())
        self.assertTrue(Session.objects.filter(session_key=request.session.session_key).exists())
        self.assertEqual(request.session[SESSION_USERNAME_KEY], "alice")

    def test_adding_a_token_moves_this_browser_to_a_new_session_key(self) -> None:
        secret = pyotp.random_base32()
        request = self._post({"confirm-code": pyotp.TOTP(secret).now()})
        request.session["_otp_pending"] = {"secret": secret, "description": "", "issued_at": time.time()}
        request.session.save()
        old_key = request.session.session_key

        with (
            _captured_notices(),
            patch_freeipa_users(self._alice()),
            patch("core.freeipa.user.FreeIPAUser.get_client", autospec=True),
            override_settings(OTP_ENROLMENT_MAX_AGE_SECONDS=600),
        ):
            response = settings_otp_confirm_api(request)

        self.assertEqual(response.status_code, 200)
        self.assertNotEqual(request.session.session_key, old_key)
        self.assertFalse(Session.objects.filter(session_key=old_key).exists())

    def test_deleting_a_token_ends_the_users_other_sessions_but_not_this_one(self) -> None:
        request = self._post({"token": "t1", "password": "pw"})
        request.session[SESSION_USERNAME_KEY] = "alice"
        request.session.save()
        old_key = request.session.session_key
        other_alice = _other_session("alice")
        bob = _other_session("bob")

        with (
            _captured_notices(),
            patch_freeipa_users(self._alice()),
            patch("core.freeipa.user.FreeIPAUser.get_client", autospec=True),
            patch(
                "core.freeipa.user.FreeIPAUser.otp_tokens",
                autospec=True,
                return_value=[{"ipatokenuniqueid": ["t1"]}, {"ipatokenuniqueid": ["t2"]}],
            ),
            patch("core.views_settings._helpers.get_freeipa_client", autospec=True),
        ):
            response = settings_otp_delete_api(request)

        self.assertEqual(response.status_code, 200)
        self.assertFalse(Session.objects.filter(session_key=other_alice).exists())
        self.assertTrue(Session.objects.filter(session_key=bob).exists())
        self.assertNotEqual(request.session.session_key, old_key)
        self.assertTrue(Session.objects.filter(session_key=request.session.session_key).exists())

    def test_disabling_ends_other_sessions_and_enabling_only_rotates_this_one(self) -> None:
        for view, ends_others in ((settings_otp_disable_api, True), (settings_otp_enable_api, False)):
            with self.subTest(view=view.__name__):
                request = self._post({"token": "t1", "password": "pw"})
                request.session[SESSION_USERNAME_KEY] = "alice"
                request.session.save()
                old_key = request.session.session_key
                other_alice = _other_session("alice")

                with (
                    _captured_notices(),
                    patch_freeipa_users(self._alice()),
                    patch("core.freeipa.user.FreeIPAUser.get_client", autospec=True),
                    patch(
                        "core.freeipa.user.FreeIPAUser.otp_tokens",
                        autospec=True,
                        return_value=[{"ipatokenuniqueid": ["t1"]}, {"ipatokenuniqueid": ["t2"]}],
                    ),
                    patch("core.views_settings._helpers.get_freeipa_client", autospec=True),
                ):
                    response = view(request)

                self.assertEqual(response.status_code, 200)
                self.assertEqual(not Session.objects.filter(session_key=other_alice).exists(), ends_others)
                self.assertNotEqual(request.session.session_key, old_key)
                self.assertTrue(Session.objects.filter(session_key=request.session.session_key).exists())

    def test_a_refused_token_deletion_leaves_other_sessions_alone(self) -> None:
        request = self._post({"token": "t1", "password": "pw"})
        request.session[SESSION_USERNAME_KEY] = "alice"
        request.session.save()
        other_alice = _other_session("alice")

        with (
            _captured_notices(),
            patch_freeipa_users(self._alice()),
            patch("core.freeipa.user.FreeIPAUser.otp_tokens", autospec=True, return_value=[{"ipatokenuniqueid": ["t1"]}]),
            patch("core.views_settings._helpers.get_freeipa_client", autospec=True),
        ):
            response = settings_otp_delete_api(request)

        self.assertEqual(response.status_code, 400)
        self.assertTrue(Session.objects.filter(session_key=other_alice).exists())
