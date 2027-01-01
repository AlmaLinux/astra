"""Every line the app prints while it serves a request says who sent the request."""

import io
import logging
from typing import override
from unittest.mock import patch

from django.conf import settings
from django.test import Client, TestCase, override_settings
from django.urls import reverse

from config.logging_context import RequestLogContext, reset_request_log_context, set_request_log_context
from core.tokens import make_password_reset_token


@override_settings(TRUSTED_PROXY_HOPS=0)
class JournalRequestContextTests(TestCase):
    @override
    def setUp(self) -> None:
        super().setUp()
        # The configured handler, so that these are the lines production prints.
        self.journal = io.StringIO()
        (handler,) = logging.getLogger("core").handlers
        self.enterContext(patch.object(handler, "stream", self.journal))

    def _serving(self, *, user_id: str | None = None) -> None:
        token = set_request_log_context(
            RequestLogContext(
                client_ip="198.51.100.7", user_id=user_id, request_id=None, request_path="/", request_method="GET"
            )
        )
        self.addCleanup(reset_request_log_context, token)

    def _lines(self) -> list[str]:
        # Without the time stamp.
        return [line.partition("] ")[2] or line for line in self.journal.getvalue().splitlines()]

    def test_a_refused_reset_link_says_which_address_used_it(self) -> None:
        Client().get(reverse("api-password-reset-confirm"), data={"token": "broken"}, REMOTE_ADDR="198.51.100.7")

        self.assertEqual(
            self._lines(),
            [
                "WARNING core.views_auth: Password reset confirm rejected: invalid token signature [ip=198.51.100.7]",
                # Django's own line comes once the request is over.
                "WARNING django.request: Bad Request: /api/v1/auth/password-reset/confirm [ip=198.51.100.7]",
            ],
        )

    def test_a_worn_out_reset_link_names_its_account(self) -> None:
        token = make_password_reset_token({"u": "alice", "n": settings.PASSWORD_RESET_MAX_ATTEMPTS})
        Client().get(reverse("api-password-reset-confirm"), data={"token": token}, REMOTE_ADDR="198.51.100.7")

        self.assertEqual(
            self._lines()[0],
            "WARNING core.views_auth: Password reset confirm rejected: attempt limit reached username=alice "
            "[ip=198.51.100.7]",
        )

    def test_a_signed_in_user_is_named_before_the_traceback(self) -> None:
        self._serving(user_id="alice")
        try:
            raise ValueError("boom")
        except ValueError:
            logging.getLogger("core.views_settings.avatar").exception("Failed to delete avatar")

        lines = self._lines()
        self.assertEqual(
            lines[0], "ERROR core.views_settings.avatar: Failed to delete avatar [ip=198.51.100.7 user=alice]"
        )
        self.assertEqual(lines[-1], "ValueError: boom")

    def test_a_message_with_the_address_does_not_repeat_it(self) -> None:
        self._serving()
        logging.getLogger("core.views_auth").warning("Login failed ip=%s username=alice", "198.51.100.7")
        # Another address in the message, such as one a visitor typed, does not hide the real one.
        logging.getLogger("core.views_auth").warning("Refused username=%s", "x ip=203.0.113.1")
        logging.getLogger("core.views_auth").warning("Refused username=%s", "x ip=198.51.100.77")

        self.assertEqual(
            [line.partition(": ")[2] for line in self._lines()],
            [
                "Login failed ip=198.51.100.7 username=alice",
                "Refused username=x ip=203.0.113.1 [ip=198.51.100.7]",
                "Refused username=x ip=198.51.100.77 [ip=198.51.100.7]",
            ],
        )

    def test_election_messages_do_not_name_the_voter(self) -> None:
        self._serving(user_id="voter1")
        for name in ("core.elections_services.emails", "core.views_elections.vote"):
            logging.getLogger(name).warning("Vote receipt not queued: election 5 closed meanwhile")

        self.assertNotIn("voter1", self.journal.getvalue())
        self.assertNotIn("198.51.100.7", self.journal.getvalue())

    def test_work_outside_a_request_is_logged_as_it_is(self) -> None:
        logging.getLogger("core.mail_runner").warning("Mail run finished")

        self.assertEqual(self._lines(), ["WARNING core.mail_runner: Mail run finished"])
