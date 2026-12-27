"""The address a user asked to change to, shown in Settings until its validation link is opened."""

import re
import time
from typing import Any, override
from unittest.mock import patch
from urllib.parse import unquote

from django.conf import settings
from django.core.cache import cache
from django.test import Client, TestCase
from django.urls import reverse
from post_office.models import Email

from core.freeipa.user import FreeIPAUser
from core.tests.utils_test_data import login_as_freeipa, patch_freeipa_users


def _user(username: str, **attrs: list[str]) -> FreeIPAUser:
    return FreeIPAUser(
        username,
        {
            "uid": [username],
            "givenname": [username],
            "sn": ["Test"],
            "mail": [f"{username}@example.test"],
            "fasstatusnote": ["CH"],
            **attrs,
        },
    )


class PendingEmailTests(TestCase):
    @override
    def setUp(self) -> None:
        cache.clear()
        self.alice = _user("alice")
        self.bob = _user("bob")
        users = patch_freeipa_users(self.alice, self.bob)
        users.start()
        self.addCleanup(users.stop)
        self.enterContext(patch("core.views_settings.shell.has_enabled_agreements", autospec=True, return_value=False))
        self.enterContext(patch("core.freeipa.user.FreeIPAUser.otp_tokens", autospec=True, return_value=[]))
        self.enterContext(patch("core.forms_security.password_min_length", autospec=True, return_value=None))
        login_as_freeipa(self.client, "alice")

    def _save(self, *, mail: str = "alice@example.test", rhbz: str = "", status: int = 200) -> None:
        response = self.client.post(reverse("api-settings-emails"), {"mail": mail, "fasRHBZEmail": rhbz})
        self.assertEqual(response.status_code, status, response.content)

    def _pending(self, client: Client | None = None) -> list[dict[str, str]]:
        response = (client or self.client).get(reverse("api-settings-detail"))
        self.assertEqual(response.status_code, 200, response.content)
        return response.json()["emails"]["pending"]

    def _mailed_token(self) -> str:
        link = re.search(r"/settings/emails/validate/\?token=([^\s)]+)", Email.objects.latest("pk").message)
        assert link is not None
        return unquote(link[1])

    def test_the_address_is_reported_after_a_change_and_on_later_loads_without_its_link(self) -> None:
        self._save(mail="New@example.test")
        token = self._mailed_token()

        for _load in range(2):
            response = self.client.get(reverse("api-settings-detail"))
            self.assertEqual(response.json()["emails"]["pending"], [{"attr": "mail", "address": "new@example.test"}])
            self.assertNotIn(token, response.content.decode())

    def test_each_address_is_pending_on_its_own_and_a_newer_change_replaces_it(self) -> None:
        self._save(mail="first@example.test", rhbz="bugs@example.test")
        self._save(mail="second@example.test")

        self.assertEqual(
            self._pending(),
            [{"attr": "mail", "address": "second@example.test"}, {"attr": "fasRHBZEmail", "address": "bugs@example.test"}],
        )

    def test_an_address_applied_at_once_replaces_the_one_waiting(self) -> None:
        self.alice._user_data["fasRHBZEmail"] = ["bz@example.test"]
        self._save(mail="new@example.test", rhbz="bz@example.test")

        # The Bugzilla address is already verified, so it becomes the primary one without a link.
        with patch("core.views_settings.profile._update_user_attrs", autospec=True, return_value=([], True)):
            self._save(mail="bz@example.test", rhbz="bz@example.test")

        self.assertEqual(self._pending(), [])

    def test_clearing_the_bugzilla_address_drops_the_one_waiting(self) -> None:
        self._save(rhbz="bugs@example.test")
        self.alice._user_data["fasRHBZEmail"] = ["old-bugs@example.test"]

        with patch("core.views_settings.profile._update_user_attrs", autospec=True, return_value=([], True)):
            self._save(rhbz="")

        self.assertEqual(self._pending(), [])

    def test_a_link_opened_in_another_browser_ends_the_wait(self) -> None:
        self._save(mail="new@example.test")
        other_browser = Client()
        login_as_freeipa(other_browser, "alice")

        def apply(_username: str, *, direct_updates: dict[str, Any]) -> tuple[list[str], bool]:
            self.alice._user_data["mail"] = [direct_updates["o_mail"]]
            return [], True

        with patch("core.views_settings.email_validation._update_user_attrs", autospec=True, side_effect=apply):
            response = other_browser.post(reverse("api-settings-email-validate"), {"token": self._mailed_token()})
        self.assertEqual(response.status_code, 200, response.content)

        self.assertEqual(self._pending(), [])
        # Dropped, not only hidden: changing back later must not revive the notice.
        self.alice._user_data["mail"] = ["alice@example.test"]
        self.assertEqual(self._pending(), [])

    def test_the_wait_ends_when_the_link_expires(self) -> None:
        self._save(mail="new@example.test")
        later = time.time() + settings.EMAIL_VALIDATION_TOKEN_TTL_SECONDS + 1

        with patch("core.views_settings.email_validation.time.time", return_value=later):
            self.assertEqual(self._pending(), [])

    def test_another_user_of_the_same_session_does_not_see_it(self) -> None:
        self._save(mail="new@example.test")

        # The worst case: a session that changes owner without being flushed.
        login_as_freeipa(self.client, "bob")

        self.assertEqual(self._pending(), [])

    def test_someone_logging_in_after_a_logout_does_not_see_it(self) -> None:
        self._save(mail="new@example.test")

        self.client.post(reverse("logout"))
        # A browser drops the emptied cookie; the test client would keep writing to it.
        del self.client.cookies[settings.SESSION_COOKIE_NAME]
        login_as_freeipa(self.client, "bob")

        self.assertEqual(self._pending(), [])

    def test_nothing_is_pending_when_the_mail_could_not_be_queued(self) -> None:
        with (
            patch("core.views_settings.email_validation.queue_templated_email", side_effect=RuntimeError("no queue")),
            self.assertLogs("core.views_settings", level="ERROR"),
        ):
            self._save(mail="new@example.test", status=500)

        self.assertEqual(self._pending(), [])
