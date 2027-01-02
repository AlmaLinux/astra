"""Every line the app prints while it serves a request says who sent the request."""

import logging
from typing import override

from django.test import Client, TestCase, override_settings
from django.urls import reverse

from config.logging_context import RequestLogContext, reset_request_log_context, set_request_log_context
from core.tests.utils_test_data import capture_journal


@override_settings(TRUSTED_PROXY_HOPS=0)
class JournalRequestContextTests(TestCase):
    @override
    def setUp(self) -> None:
        super().setUp()
        self._lines = capture_journal(self)

    def _serving(self, *, user_id: str | None = None) -> None:
        token = set_request_log_context(
            RequestLogContext(
                client_ip="198.51.100.7", user_id=user_id, request_id=None, request_path="/", request_method="GET"
            )
        )
        self.addCleanup(reset_request_log_context, token)

    def test_a_refused_reset_link_says_which_address_used_it(self) -> None:
        Client().get(reverse("api-password-reset-confirm"), data={"token": "broken"}, REMOTE_ADDR="198.51.100.7")

        self.assertEqual(
            self._lines(),
            [
                # It names the address itself.
                "WARNING core.views_auth: Password reset confirm rejected event=astra.security.auth.password_reset.rejected "
                "reason=bad_link client_ip=198.51.100.7 user_id=-",
                # Django's own line comes once the request is over.
                "WARNING django.request: Bad Request: /api/v1/auth/password-reset/confirm [client_ip=198.51.100.7]",
            ],
        )

    def test_a_signed_in_user_is_named_before_the_traceback(self) -> None:
        self._serving(user_id="alice")
        try:
            raise ValueError("boom")
        except ValueError:
            logging.getLogger("core.views_settings.avatar").exception("Failed to delete avatar")

        lines = self._lines()
        self.assertEqual(
            lines[0], "ERROR core.views_settings.avatar: Failed to delete avatar [client_ip=198.51.100.7 user_id=alice]"
        )
        self.assertEqual(lines[-1], "ValueError: boom")

    def test_a_message_with_the_address_does_not_repeat_it(self) -> None:
        self._serving()
        logging.getLogger("core.views_auth").warning("Login failed client_ip=%s user_id=alice", "198.51.100.7")
        # Another address in the message, such as one a visitor typed, does not hide the real one.
        logging.getLogger("core.views_auth").warning("Refused username=%s", "x client_ip=203.0.113.1")
        logging.getLogger("core.views_auth").warning("Refused username=%s", "x client_ip=198.51.100.77")

        self.assertEqual(
            [line.partition(": ")[2] for line in self._lines()],
            [
                "Login failed client_ip=198.51.100.7 user_id=alice",
                "Refused username=x client_ip=203.0.113.1 [client_ip=198.51.100.7]",
                "Refused username=x client_ip=198.51.100.77 [client_ip=198.51.100.7]",
            ],
        )

    def test_election_messages_do_not_name_the_voter(self) -> None:
        self._serving(user_id="voter1")
        for name in ("core.elections_services.emails", "core.views_elections.vote"):
            logging.getLogger(name).warning("Vote receipt not queued: election 5 closed meanwhile")

        printed = "\n".join(self._lines())
        self.assertIn("Vote receipt not queued", printed)
        self.assertNotIn("voter1", printed)
        self.assertNotIn("198.51.100.7", printed)

    def test_work_outside_a_request_is_logged_as_it_is(self) -> None:
        logging.getLogger("core.mail_runner").warning("Mail run finished")

        self.assertEqual(self._lines(), ["WARNING core.mail_runner: Mail run finished"])
