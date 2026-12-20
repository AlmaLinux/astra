from unittest.mock import patch

from django.test import Client, TestCase, override_settings
from django.urls import reverse

from core.freeipa.user import FreeIPAUser
from core.models import RateLimitCounter
from core.tests.utils_test_data import login_as_freeipa, patch_freeipa_users

# (page route, API route, query string the API needs to get past its own argument check)
_FLOWS = (
    ("password-reset", "api-password-reset-request", ""),
    ("password-reset-confirm", "api-password-reset-confirm", "?token=x"),
    ("password-expired", "api-password-expired", ""),
    ("otp-sync", "api-otp-sync", ""),
    ("register", "api-register", ""),
    ("register-confirm", "api-register-confirm", "?username=alice"),
    ("register-activate", "api-register-activate", "?token=x"),
)


class AnonymousAuthApiContractTests(TestCase):
    def test_other_methods_get_a_json_405_naming_the_allowed_ones(self) -> None:
        for _page, api, query in _FLOWS:
            for method in ("put", "delete"):
                with self.subTest(api=api, method=method):
                    response = getattr(self.client, method)(reverse(api) + query)

                    self.assertEqual(response.status_code, 405)
                    self.assertEqual(response["Allow"], "GET, POST")
                    self.assertEqual(response.json(), {"ok": False, "error": "Method not allowed."})

    def test_page_routes_are_get_only_shells(self) -> None:
        for page, _api, query in _FLOWS:
            with self.subTest(page=page, method="post"):
                self.assertEqual(self.client.post(reverse(page) + query).status_code, 405)
            with self.subTest(page=page, method="get"):
                self.assertEqual(self.client.get(reverse(page) + query).status_code, 200)

    def test_anonymous_visitors_reach_every_endpoint_without_the_login_wall(self) -> None:
        for _page, api, query in _FLOWS:
            for method in ("get", "post"):
                with (
                    self.subTest(api=api, method=method),
                    patch("core.forms_security.password_min_length", autospec=True, return_value=None),
                ):
                    response = getattr(self.client, method)(reverse(api) + query, HTTP_ACCEPT="application/json")

                    self.assertNotEqual(response.json().get("error"), "Authentication required.")
                    self.assertNotEqual(response.status_code, 403)

    def test_signed_in_users_are_refused_by_the_api_and_sent_home_from_the_pages(self) -> None:
        client = Client()
        login_as_freeipa(client, "alice")
        alice = FreeIPAUser("alice", {"uid": ["alice"], "mail": ["alice@example.com"]})

        with patch_freeipa_users(alice):
            for page, api, query in _FLOWS:
                with self.subTest(api=api):
                    for method in ("get", "post"):
                        response = getattr(client, method)(reverse(api) + query)
                        self.assertEqual(response.status_code, 403)
                        self.assertEqual(response.json(), {"ok": False, "error": "You are already signed in."})

                with self.subTest(page=page):
                    response = client.get(reverse(page) + query)
                    self.assertEqual(response.status_code, 302)
                    self.assertEqual(response["Location"], reverse("home"))

    def test_posts_without_a_csrf_token_are_rejected(self) -> None:
        client = Client(enforce_csrf_checks=True)

        for _page, api, query in _FLOWS:
            with self.subTest(api=api):
                response = client.post(reverse(api) + query, data={})

                self.assertEqual(response.status_code, 403)


@override_settings(TRUSTED_PROXY_HOPS=0, AUTH_RATE_LIMIT_FREEIPA_CLIENT_LIMIT=5)
class AnonymousThrottleRowGrowthTests(TestCase):
    """Throttle rows keyed on a value the client picks must stay bounded by the client's own budget."""

    def test_resend_posts_with_distinct_usernames_leave_a_bounded_number_of_rows(self) -> None:
        with patch("core.views_registration._load_registration_stage_data", autospec=True, return_value=None):
            for index in range(40):
                username = f"ghost-{index:03d}"
                Client().post(
                    f'{reverse("api-register-confirm")}?username={username}',
                    data={"username": username},
                    REMOTE_ADDR="198.51.100.7",
                )

        # Two username rows per admitted request, plus the client and site-wide cost rows.
        self.assertLessEqual(RateLimitCounter.objects.count(), 2 * 5 + 2)

    def test_resend_posts_with_malformed_usernames_leave_no_rows(self) -> None:
        with patch("core.views_registration._load_registration_stage_data", autospec=True) as load_stage_data:
            for username in ("x", "-bad-name-", "UPPER-case", "a" * 80, "sp-ace-"):
                response = Client().post(
                    f'{reverse("api-register-confirm")}?username={username}', data={"username": username}
                )
                self.assertEqual(response.status_code, 200)

        load_stage_data.assert_not_called()
        self.assertEqual(RateLimitCounter.objects.count(), 0)

    def test_reset_confirm_with_junk_tokens_leaves_no_rows(self) -> None:
        for method in ("get", "post"):
            response = getattr(Client(), method)(reverse("api-password-reset-confirm") + "?token=junk")
            self.assertEqual(response.status_code, 400)

        self.assertEqual(RateLimitCounter.objects.count(), 0)
