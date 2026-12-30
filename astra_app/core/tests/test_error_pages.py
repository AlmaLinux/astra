"""The site's own 403, 404, CSRF and 500 pages."""

import re
from collections.abc import Callable
from html import unescape
from typing import override
from unittest.mock import patch

from django.db import OperationalError, connection
from django.test import Client, TestCase
from django.urls import reverse

from core.freeipa.group import FreeIPAGroup
from core.models import Election
from core.tests.utils_test_data import (
    login_as_freeipa,
    make_freeipa_user,
    patch_freeipa_groups,
    patch_freeipa_users,
)

NOT_FOUND = ("We can't find that page", "The address may be mistyped, or the page was removed.")
FORBIDDEN = ("You can't open this page", "Your account doesn't have access to it.")
OUT_OF_DATE = ("This page is out of date", "Go back, reload it and try again.")
BROKEN = (
    "Something went wrong",
    "It's not your fault, and we have been told. Try again in a few minutes.",
)


def _database_down(execute: Callable[..., object], *args: object) -> object:
    raise OperationalError("database is down")


class ErrorPageTests(TestCase):
    @override
    def setUp(self) -> None:
        super().setUp()
        patcher = patch_freeipa_users(make_freeipa_user("alice", email="alice@example.com"))
        patcher.start()
        self.addCleanup(patcher.stop)

    def _assert_error_page(self, response, status: int, words: tuple[str, str], home: tuple[str, str]) -> str:
        """The page says `words` and offers `home` (label, URL) and Contact support."""
        self.assertEqual(response.status_code, status)
        html = unescape(response.content.decode())
        card = re.search(r"<section data-error-page.*?</section>", html, re.DOTALL)
        self.assertIsNotNone(card, "no error card on the page")
        title, message = words
        links = {
            " ".join(label.split()): href
            for href, label in re.findall(r'<a[^>]*?\shref="([^"]*)"[^>]*>([^<]*)</a>', card[0])
        }
        self.assertRegex(card[0], rf"<h1[^>]*>\s*{re.escape(title)}\s*</h1>")
        self.assertIn(message, card[0])
        label, url = home
        self.assertEqual(links[label], url)
        self.assertTrue(links["Contact support"].startswith("mailto:"))
        self.assertIn(f"<title>{title} - Astra</title>", html)
        return html

    def test_signed_in_404_keeps_the_menu_and_does_not_echo_the_address(self) -> None:
        login_as_freeipa(self.client, "alice")

        response = self.client.get("/no-such-page-zzz/?q=secret-zzz")

        html = self._assert_error_page(
            response, 404, NOT_FOUND, ("Go to My Profile", reverse("user-profile", args=["alice"]))
        )
        self.assertIn('aria-label="Main navigation"', html)
        self.assertNotIn("zzz", html)

    def test_signed_out_404_offers_to_log_in(self) -> None:
        response = self.client.get("/register/no-such-page-zzz/")

        html = self._assert_error_page(response, 404, NOT_FOUND, ("Log in", reverse("login")))
        self.assertNotIn('aria-label="Main navigation"', html)
        self.assertNotIn("zzz", html)

    def test_a_hidden_page_answers_like_a_missing_one(self) -> None:
        login_as_freeipa(self.client, "alice")
        now = "2026-01-01T00:00:00Z"
        draft = Election.objects.create(
            name="Secret draft zzz", status=Election.Status.draft, start_datetime=now, end_datetime=now
        )

        hidden = self.client.get(reverse("election-detail", args=[draft.pk]))
        missing = self.client.get(reverse("election-detail", args=[draft.pk + 1000]))

        def comparable(response) -> str:
            # Only the per-response secrets may differ.
            return re.sub(r'(csrfmiddlewaretoken" value=|nonce=)"[^"]*"', "", response.content.decode())

        self.assertEqual(hidden.status_code, 404)
        self.assertEqual(comparable(hidden), comparable(missing))

    def test_signed_in_403(self) -> None:
        login_as_freeipa(self.client, "alice")
        with patch_freeipa_groups(FreeIPAGroup("infra", {"cn": ["infra"], "objectclass": ["fasgroup"]})):
            response = self.client.get(reverse("group-edit", args=["infra"]))

        html = self._assert_error_page(
            response, 403, FORBIDDEN, ("Go to My Profile", reverse("user-profile", args=["alice"]))
        )
        self.assertNotIn("Only sponsors", html)

    def test_csrf_failure_signed_in_and_signed_out(self) -> None:
        signed_in = Client(enforce_csrf_checks=True)
        login_as_freeipa(signed_in, "alice")

        self._assert_error_page(
            signed_in.post(reverse("logout")),
            403,
            OUT_OF_DATE,
            ("Go to My Profile", reverse("user-profile", args=["alice"])),
        )
        self._assert_error_page(
            Client(enforce_csrf_checks=True).post(reverse("login")),
            403,
            OUT_OF_DATE,
            ("Log in", reverse("login")),
        )

    def _assert_static(self, html: str) -> None:
        # Nothing built by Vite or filled by a context processor, and no script the policy would refuse.
        self.assertNotIn("data-global-search-root", html)
        self.assertNotIn("site-url-templates", html)
        for tag in re.findall(r"<script[^>]*>", html):
            self.assertIn('src="/static/', tag)

    def test_500_page_needs_neither_database_nor_session_nor_context_processors(self) -> None:
        login_as_freeipa(self.client, "alice")
        self.client.raise_request_exception = False

        with (
            patch("core.context_processors.get_build_sha", side_effect=RuntimeError("broken")),
            connection.execute_wrapper(_database_down),
        ):
            response = self.client.get(reverse("users") + "?q=secret-zzz")

        html = self._assert_error_page(response, 500, BROKEN, ("Go to My Profile", "/"))
        self._assert_static(html)
        self.assertNotIn("database is down", html)
        self.assertNotIn("zzz", html)

    def test_404_that_cannot_be_rendered_falls_back_to_the_static_page(self) -> None:
        with patch("core.context_processors.get_build_sha", side_effect=RuntimeError("broken")):
            with self.assertLogs("core.middleware", "ERROR"):
                response = self.client.get("/register/no-such-page/")

        self._assert_static(self._assert_error_page(response, 404, NOT_FOUND, ("Log in", reverse("login"))))

    def test_404_with_the_database_down_is_the_static_page(self) -> None:
        login_as_freeipa(self.client, "alice")

        def permissions_unreadable(execute, sql, params, many, context):
            if "freeipapermissiongrant" in sql:
                raise OperationalError("database is down")
            return execute(sql, params, many, context)

        with connection.execute_wrapper(permissions_unreadable), self.assertLogs("core.middleware", "ERROR"):
            response = self.client.get("/no-such-page/")

        self._assert_static(self._assert_error_page(response, 404, NOT_FOUND, ("Go to My Profile", "/")))

    def test_a_404_stays_cheap(self) -> None:
        with self.assertNumQueries(0):
            self.client.get("/register/no-such-page/")

        login_as_freeipa(self.client, "alice")
        # A fresh object per lookup, as from the user cache, so permissions are not remembered between requests.
        with patch(
            "core.freeipa.user.FreeIPAUser.get",
            side_effect=lambda *_args, **_kwargs: make_freeipa_user(
                "alice", email="alice@example.com", groups=["some-group"]
            ),
        ) as lookup:
            self.client.get("/no-such-page/")
            lookup.reset_mock()
            # Session, circuit breaker, session freshness, the two permission grants and the avatar cache.
            with self.assertNumQueries(6):
                response = self.client.get("/no-such-page/")

        self.assertEqual(response.status_code, 404)
        # The middleware's own restore; a call to a real server would fail the run.
        self.assertEqual(lookup.call_count, 1)
