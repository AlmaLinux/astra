import datetime
import json
import re
import time
from smtplib import SMTPRecipientsRefused
from types import SimpleNamespace
from unittest.mock import Mock, patch
from urllib.parse import quote, unquote

import requests
from django.conf import settings
from django.contrib.messages import get_messages
from django.core.cache import cache
from django.test import Client, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone
from python_freeipa import exceptions

from core import views_registration
from core.freeipa.exceptions import FreeIPAUnavailableError
from core.freeipa.user import FreeIPAUser
from core.freeipa.utils import _users_list_cache_key
from core.logging_extras import exception_log_fields
from core.models import AccountInvitation, RateLimitCounter
from core.tests.utils_test_data import (
    no_such_group,
    no_such_user,
    patch_freeipa_users,
)
from core.tokens import make_registration_activation_token, read_registration_activation_token
from core.views_auth import PENDING_ACCOUNT_INVITATION_TOKEN_SESSION_KEY

REGISTRATION_TEMPORARILY_UNAVAILABLE_MESSAGE = (
    "Registration is temporarily unavailable. Please try again in a few minutes. "
    "If the problem continues, contact support."
)
REGISTRATION_ACTIVATION_TEMPORARY_VERIFICATION_FAILURE_MESSAGE = (
    "We could not verify your registration right now. Please try the activation link again in a few minutes."
)
REGISTRATION_CONFIRM_TEMPORARY_VERIFICATION_FAILURE_MESSAGE = (
    "We could not verify your registration right now. Please try again in a few minutes or use the link from your email again."
)
REGISTRATION_ACTIVATION_FOLLOW_UP_WARNING_MESSAGE = (
    "Your account may already be ready. Please try signing in. If you cannot sign in yet, wait a few minutes and try again."
)


def _field_value(response, name: str) -> object:
    """The value a GET API form payload gives one field."""
    return next(field["value"] for field in response.json()["form"]["fields"] if field["name"] == name)


class RegistrationFlowTests(TestCase):
    @override_settings(REGISTRATION_OPEN=True)
    def test_register_get_uses_session_pending_invite_when_query_absent(self) -> None:
        client = Client()

        invitation = AccountInvitation.objects.create(
            email="invitee@example.com",
            full_name="Invitee",
            note="",
            invited_by_username="committee",
        )
        token = str(invitation.invitation_token)

        first_response = client.get(f'{reverse("api-register")}?invite={token}')
        self.assertEqual(first_response.status_code, 200)

        second_response = client.get(reverse("api-register"))

        self.assertEqual(second_response.status_code, 200)
        self.assertEqual(_field_value(second_response, "invitation_token"), token)

    @override_settings(REGISTRATION_OPEN=True)
    def test_register_get_invalid_invite_token_is_not_stashed_or_used(self) -> None:
        client = Client()

        invalid_query_response = client.get(f'{reverse("api-register")}?invite=invalid-token')

        self.assertEqual(invalid_query_response.status_code, 200)
        self.assertNotIn(PENDING_ACCOUNT_INVITATION_TOKEN_SESSION_KEY, client.session)
        self.assertEqual(_field_value(invalid_query_response, "invitation_token"), "")

        session = client.session
        session[PENDING_ACCOUNT_INVITATION_TOKEN_SESSION_KEY] = "invalid-token"
        session.save()

        fallback_response = client.get(reverse("api-register"))

        self.assertEqual(fallback_response.status_code, 200)
        self.assertEqual(_field_value(fallback_response, "invitation_token"), "")

    @override_settings(REGISTRATION_OPEN=True, DEFAULT_FROM_EMAIL="noreply@example.com")
    def test_confirm_resend_preserves_session_invitation_token_in_activation_payload(self) -> None:
        client = Client()

        invitation = AccountInvitation.objects.create(
            email="invitee@example.com",
            full_name="Invitee",
            note="",
            invited_by_username="committee",
        )
        invitation_token = str(invitation.invitation_token)

        session = client.session
        session[PENDING_ACCOUNT_INVITATION_TOKEN_SESSION_KEY] = invitation_token
        session.save()

        ipa_client = SimpleNamespace()
        ipa_client.stageuser_show = lambda *args, **kwargs: {
            "result": {
                "uid": ["alice"],
                "givenname": ["Alice"],
                "sn": ["User"],
                "mail": ["alice@example.com"],
            }
        }

        with (
            patch("core.views_registration.FreeIPAUser.get_client", autospec=True, return_value=ipa_client),
            patch("core.views_registration.queue_templated_email", autospec=True) as queue_email_mock,
        ):
            response = client.post(
                f'{reverse("api-register-confirm")}?username=alice',
                data={"username": "alice"},
            )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {"ok": True})

        self.assertEqual(queue_email_mock.call_args.kwargs["priority"], "high")
        email_context = queue_email_mock.call_args.kwargs.get("context", {})
        activate_url = email_context.get("activate_url", "")
        # The request came in on "testserver"; links always use the configured public origin.
        self.assertTrue(activate_url.startswith(f"{settings.PUBLIC_BASE_URL}/"), msg=activate_url)
        self.assertTrue(email_context["confirm_url"].startswith(f"{settings.PUBLIC_BASE_URL}/"))
        token_match = re.search(r"token=([^\s&]+)", activate_url)
        self.assertIsNotNone(token_match)
        assert token_match is not None
        activation_payload = read_registration_activation_token(unquote(token_match.group(1)))
        self.assertEqual(activation_payload.get("i"), invitation_token)

    @override_settings(REGISTRATION_OPEN=True, DEFAULT_FROM_EMAIL="noreply@example.com")
    def test_confirm_resend_answers_the_same_whether_or_not_registration_is_pending(self) -> None:
        """Anyone can post a resend for any username, so the answer must not reveal a pending registration."""

        def _stageuser_show(username: str, *args, **kwargs):
            _ = args, kwargs
            if username != "alice":
                raise exceptions.NotFound
            return {"result": {"uid": ["alice"], "mail": ["alice@example.com"]}}

        ipa_client = SimpleNamespace(stageuser_show=_stageuser_show)
        responses = {}
        with (
            patch("core.views_registration.FreeIPAUser.get_client", autospec=True, return_value=ipa_client),
            patch("core.views_registration.queue_templated_email", autospec=True) as queue_email_mock,
        ):
            for username in ("alice", "ghost"):
                responses[username] = Client().post(
                    f'{reverse("api-register-confirm")}?username={username}',
                    data={"username": username},
                )

        # Only a pending registration has an address to send to.
        self.assertEqual(queue_email_mock.call_count, 1)
        for username, response in responses.items():
            with self.subTest(username=username):
                self.assertEqual(response.status_code, 200)
                self.assertEqual(response.json(), {"ok": True})
        self.assertEqual(
            [str(m) for m in get_messages(responses["alice"].wsgi_request)],
            [str(m) for m in get_messages(responses["ghost"].wsgi_request)],
        )

    @override_settings(REGISTRATION_OPEN=True)
    def test_confirm_get_does_not_reveal_pending_registration(self) -> None:
        """Anyone can open the confirm page for any username, so it must not disclose the pending email."""

        def _stageuser_show(username: str, *args, **kwargs):
            _ = args, kwargs
            if username != "alice":
                raise exceptions.NotFound
            return {"result": {"uid": ["alice"], "mail": ["alice@example.com"]}}

        ipa_client = SimpleNamespace(stageuser_show=_stageuser_show)
        with patch("core.views_registration.FreeIPAUser.get_client", autospec=True, return_value=ipa_client):
            pending_response = self.client.get(f'{reverse("api-register-confirm")}?username=alice')
            unknown_response = self.client.get(f'{reverse("api-register-confirm")}?username=ghost')

        self.assertEqual(pending_response.status_code, 200)
        self.assertEqual(unknown_response.status_code, 200)
        self.assertNotContains(pending_response, "alice@example.com")
        self.assertEqual(
            json.dumps(pending_response.json()).replace("alice", "USER"),
            json.dumps(unknown_response.json()).replace("ghost", "USER"),
        )

    @override_settings(
        REGISTRATION_OPEN=True,
        DEFAULT_FROM_EMAIL="noreply@example.com",
        AUTH_RATE_LIMIT_REGISTRATION_LIMIT=2,
        AUTH_RATE_LIMIT_REGISTRATION_WINDOW_SECONDS=900,
    )
    def test_confirm_resend_is_rate_limited_per_username(self) -> None:
        """Resends must be capped per pending registration, so rotating client IPs cannot mail-bomb it."""
        cache.clear()
        ipa_client = SimpleNamespace(
            stageuser_show=lambda *args, **kwargs: {"result": {"uid": ["alice"], "mail": ["alice@example.com"]}}
        )

        with (
            patch("core.views_registration.FreeIPAUser.get_client", autospec=True, return_value=ipa_client),
            patch("core.views_registration.queue_templated_email", autospec=True) as queue_email_mock,
        ):
            responses = [
                self.client.post(
                    f'{reverse("api-register-confirm")}?username=alice',
                    data={"username": "alice"},
                    REMOTE_ADDR=f"198.51.100.{index}",
                )
                for index in range(1, 4)
            ]

        self.assertEqual([response.status_code for response in responses], [200, 200, 429])
        self.assertEqual(queue_email_mock.call_count, 2)
        self.assertEqual(
            responses[2].json(), {"ok": False, "error": "Too many resend attempts. Please try again later."}
        )

    @override_settings(
        REGISTRATION_OPEN=True,
        DEFAULT_FROM_EMAIL="noreply@example.com",
        AUTH_RATE_LIMIT_REGISTRATION_LIMIT=100,
        AUTH_RATE_LIMIT_VALIDATION_MAIL_LIMIT=100,
    )
    def test_confirm_resend_is_capped_over_the_long_window(self) -> None:
        """Short windows renew all day; the long cap bounds the mail one stage user can generate."""
        cache.clear()
        ipa_client = SimpleNamespace(
            stageuser_show=lambda *args, **kwargs: {"result": {"uid": ["alice"], "mail": ["alice@example.com"]}}
        )

        with (
            patch("core.views_registration.FreeIPAUser.get_client", autospec=True, return_value=ipa_client),
            patch("core.views_registration.queue_templated_email", autospec=True) as queue_email_mock,
        ):
            statuses = [
                self.client.post(
                    f'{reverse("api-register-confirm")}?username=alice', data={"username": "alice"}
                ).status_code
                for _ in range(4)
            ]

        self.assertEqual(statuses, [200, 200, 200, 429])
        self.assertEqual(queue_email_mock.call_count, 3)

    @override_settings(
        REGISTRATION_OPEN=True,
        DEFAULT_FROM_EMAIL="noreply@example.com",
        AUTH_RATE_LIMIT_REGISTRATION_LIMIT=100,
        AUTH_RATE_LIMIT_VALIDATION_MAIL_LIMIT=2,
    )
    def test_one_address_is_limited_across_usernames_on_register_and_resend(self) -> None:
        cache.clear()
        stage_users = {"alice": "victim@example.com", "bobby": "victim@example.com"}
        ipa_client = SimpleNamespace(
            user_show=no_such_user,
            group_show=no_such_group,
            stageuser_add=Mock(return_value={"result": {}}),
            stageuser_show=lambda username, **kwargs: {"result": {"uid": [username], "mail": [stage_users[username]]}},
        )

        with (
            patch("core.views_registration.FreeIPAUser.get_client", autospec=True, return_value=ipa_client),
            patch("core.views_registration.queue_templated_email", autospec=True) as queue_email_mock,
        ):
            register_statuses = [
                self.client.post(
                    reverse("api-register"),
                    data={
                        "username": f"user-{index}-abc",
                        "first_name": "Alice",
                        "last_name": "User",
                        "email": "victim@example.com",
                        "over_16": "on",
                    },
                ).status_code
                for index in range(3)
            ]
            # The two sends above used the address budget up, so resends are skipped as well, and
            # answer like any other resend so nothing reveals the registration is pending.
            resend_response = self.client.post(
                f'{reverse("api-register-confirm")}?username=alice', data={"username": "alice"}
            )

        self.assertEqual(register_statuses, [200, 200, 429])
        self.assertEqual(ipa_client.stageuser_add.call_count, 2)
        self.assertEqual(resend_response.status_code, 200)
        self.assertEqual(queue_email_mock.call_count, 2)

    def _register_from(self, address: str, index: int) -> int:
        return self.client.post(
            reverse("api-register"),
            data={
                "username": f"user-{index}-abc",
                "first_name": "Alice",
                "last_name": "User",
                "email": f"user{index}@example.com",
                "over_16": "on",
            },
            REMOTE_ADDR=address,
        ).status_code

    @override_settings(
        REGISTRATION_OPEN=True,
        DEFAULT_FROM_EMAIL="noreply@example.com",
        TRUSTED_PROXY_HOPS=0,
        AUTH_RATE_LIMIT_REGISTRATION_GLOBAL_LIMIT=2,
    )
    def test_registration_is_capped_site_wide_and_the_trip_is_logged_once(self) -> None:
        cache.clear()
        ipa_client = SimpleNamespace(
            user_show=no_such_user, group_show=no_such_group, stageuser_add=Mock(return_value={"result": {}})
        )

        with (
            patch("core.views_registration.FreeIPAUser.get_client", autospec=True, return_value=ipa_client),
            patch("core.views_registration.queue_templated_email", autospec=True) as queue_email_mock,
            self.assertLogs("core.views_registration", level="WARNING") as logs,
        ):
            statuses = [self._register_from(f"198.51.100.{index}", index) for index in range(1, 5)]

        self.assertEqual(statuses, [200, 200, 429, 429])
        self.assertEqual(ipa_client.stageuser_add.call_count, 2)
        self.assertEqual(queue_email_mock.call_count, 2)
        trips = [r for r in logs.records if r.event == "astra.security.registration.global_cap_exhausted"]
        self.assertEqual([record.levelname for record in trips], ["ERROR"])

    def _register_as(self, username: str, email: str, address: str) -> int:
        return self.client.post(
            reverse("api-register"),
            data={"username": username, "first_name": "Alice", "last_name": "User", "email": email, "over_16": "on"},
            REMOTE_ADDR=address,
        ).status_code

    @staticmethod
    def _ipa_client_where_taken_names_exist() -> SimpleNamespace:
        return SimpleNamespace(
            user_show=lambda username, **kwargs: (
                {"result": {"uid": [username]}} if username.startswith("taken") else no_such_user(username, **kwargs)
            ),
            group_show=no_such_group,
            stageuser_add=Mock(return_value={"result": {}}),
        )

    @override_settings(
        REGISTRATION_OPEN=True,
        DEFAULT_FROM_EMAIL="noreply@example.com",
        TRUSTED_PROXY_HOPS=0,
        AUTH_RATE_LIMIT_REGISTRATION_GLOBAL_LIMIT=2,
    )
    def test_taken_usernames_do_not_spend_the_site_wide_cap(self) -> None:
        cache.clear()
        ipa_client = self._ipa_client_where_taken_names_exist()

        with (
            patch("core.views_registration.FreeIPAUser.get_client", autospec=True, return_value=ipa_client),
            patch("core.views_registration.queue_templated_email", autospec=True),
        ):
            taken = [
                self._register_as(f"taken{index}", f"user{index}@example.com", f"198.51.100.{index}")
                for index in range(1, 5)
            ]
            free = self._register_as("freename", "free@example.com", "198.51.100.9")

        self.assertNotIn(429, taken)
        self.assertEqual(free, 200)

    @override_settings(
        REGISTRATION_OPEN=True,
        DEFAULT_FROM_EMAIL="noreply@example.com",
        TRUSTED_PROXY_HOPS=0,
        AUTH_RATE_LIMIT_VALIDATION_MAIL_LIMIT=2,
    )
    def test_taken_usernames_do_not_spend_the_per_inbox_cap(self) -> None:
        cache.clear()
        ipa_client = self._ipa_client_where_taken_names_exist()

        with (
            patch("core.views_registration.FreeIPAUser.get_client", autospec=True, return_value=ipa_client),
            patch("core.views_registration.queue_templated_email", autospec=True),
        ):
            taken = [
                self._register_as(f"taken{index}", "victim@example.com", f"198.51.100.{index}") for index in range(1, 5)
            ]
            free = self._register_as("freename", "victim@example.com", "198.51.100.9")

        self.assertNotIn(429, taken)
        self.assertEqual(free, 200)

    @override_settings(
        REGISTRATION_OPEN=True,
        DEFAULT_FROM_EMAIL="noreply@example.com",
        TRUSTED_PROXY_HOPS=0,
        AUTH_RATE_LIMIT_VALIDATION_MAIL_LIMIT=2,
    )
    def test_plus_tags_and_case_do_not_buy_more_mail_to_one_inbox(self) -> None:
        cache.clear()
        ipa_client = self._ipa_client_where_taken_names_exist()

        with (
            patch("core.views_registration.FreeIPAUser.get_client", autospec=True, return_value=ipa_client),
            patch("core.views_registration.queue_templated_email", autospec=True),
        ):
            statuses = [
                self._register_as(f"user-{index}-abc", email, f"198.51.100.{index}")
                for index, email in enumerate(
                    ["a+1@example.org", "A+2@Example.org", "a+3@example.org", "a@example.org"], start=1
                )
            ]
            other_inbox = self._register_as("user-9-abc", "b+1@example.org", "198.51.100.9")

        self.assertEqual(statuses, [200, 200, 429, 429])
        self.assertEqual(other_inbox, 200)
        self.assertEqual(ipa_client.stageuser_add.call_count, 3)  # a+1, A+2, b+1

    @override_settings(
        REGISTRATION_OPEN=True,
        DEFAULT_FROM_EMAIL="noreply@example.com",
        TRUSTED_PROXY_HOPS=0,
        AUTH_RATE_LIMIT_REGISTRATION_LIMIT=1,
        AUTH_RATE_LIMIT_REGISTRATION_GLOBAL_LIMIT=2,
    )
    def test_a_refused_client_does_not_spend_the_site_wide_cap(self) -> None:
        cache.clear()
        ipa_client = SimpleNamespace(
            user_show=no_such_user, group_show=no_such_group, stageuser_add=Mock(return_value={"result": {}})
        )

        with (
            patch("core.views_registration.FreeIPAUser.get_client", autospec=True, return_value=ipa_client),
            patch("core.views_registration.queue_templated_email", autospec=True),
        ):
            statuses = [self._register_from("198.51.100.1", index) for index in range(4)]
            other = self._register_from("198.51.100.2", 9)

        self.assertEqual(statuses, [200, 429, 429, 429])
        self.assertEqual(other, 200)

    def _resend_for_stage_user_aged(self, age: datetime.timedelta) -> Mock:
        """Resend for a stage user created `age` ago; returns the queue mock."""
        created = (timezone.now() - age).astimezone(datetime.UTC)
        ipa_client = SimpleNamespace(
            stageuser_show=lambda *args, **kwargs: {
                "result": {
                    "uid": ["alice"],
                    "mail": ["alice@example.com"],
                    "fascreationtime": [{"__datetime__": f"{created:%Y%m%d%H%M%S}Z"}],
                }
            }
        )
        with (
            patch("core.views_registration.FreeIPAUser.get_client", autospec=True, return_value=ipa_client),
            patch("core.views_registration.queue_templated_email", autospec=True) as queue_email_mock,
        ):
            response = self.client.post(f'{reverse("api-register-confirm")}?username=alice', data={"username": "alice"})

        self.assertEqual((response.status_code, response.json()), (200, {"ok": True}))
        return queue_email_mock

    @override_settings(REGISTRATION_OPEN=True, DEFAULT_FROM_EMAIL="noreply@example.com")
    def test_a_resent_link_dies_with_the_stage_user(self) -> None:
        # Deleted 25 hours after signup, so two hours remain; a fresh link would claim 24.
        context = self._resend_for_stage_user_aged(datetime.timedelta(hours=23)).call_args.kwargs["context"]

        self.assertIn(context["ttl_minutes"], (119, 120))
        token = unquote(context["activate_url"].split("token=")[1])
        activate_url = f'{reverse("api-register-activate")}?token={quote(token)}'
        with patch("core.tokens.time.time", return_value=time.time() + 2 * 3600 + 60):
            response = self.client.get(activate_url)
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.json()["error"], "This token is no longer valid, please register again.")

    @override_settings(REGISTRATION_OPEN=True, DEFAULT_FROM_EMAIL="noreply@example.com")
    def test_a_resend_early_in_the_registration_has_the_full_link_lifetime(self) -> None:
        context = self._resend_for_stage_user_aged(datetime.timedelta(minutes=30)).call_args.kwargs["context"]

        self.assertEqual(context["ttl_minutes"], 24 * 60)

    @override_settings(REGISTRATION_OPEN=True, DEFAULT_FROM_EMAIL="noreply@example.com")
    def test_no_link_is_resent_for_a_stage_user_that_is_due_for_deletion(self) -> None:
        self._resend_for_stage_user_aged(datetime.timedelta(hours=25, minutes=30)).assert_not_called()

    @staticmethod
    def _ipa_client_refusing_stage_users(error: exceptions.FreeIPAError) -> SimpleNamespace:
        """stageuser_add raises `error` for usernames starting with "refused" and creates the rest."""

        def _add(username: str, **_kwargs: object) -> dict[str, object]:
            if username.startswith("refused"):
                raise error
            return {"result": {}}

        return SimpleNamespace(user_show=no_such_user, group_show=no_such_group, stageuser_add=Mock(side_effect=_add))

    def _assert_refused_stage_users_spend_nothing(self) -> None:
        # A pending username or an email in use is a DuplicateEntry; FreeIPA also rejects some
        # addresses the form accepts, such as an IP literal.
        for index, error in enumerate(
            (exceptions.DuplicateEntry("already registered", 4002), exceptions.ValidationError("invalid email", 3009))
        ):
            with (
                self.subTest(error=type(error).__name__),
                patch(
                    "core.views_registration.FreeIPAUser.get_client",
                    autospec=True,
                    return_value=self._ipa_client_refusing_stage_users(error),
                ),
                patch("core.views_registration.queue_templated_email", autospec=True),
            ):
                RateLimitCounter.objects.all().delete()
                inbox = f"victim{index}@example.com"
                refused = [
                    self._register_as("refusedname", inbox, f"198.51.100.{10 * index + attempt}") for attempt in range(3)
                ]
                free = self._register_as(f"freename{index}", inbox, f"198.51.100.{10 * index + 9}")

                self.assertEqual(refused, [400, 400, 400])
                self.assertEqual(free, 200)

    @override_settings(
        REGISTRATION_OPEN=True,
        DEFAULT_FROM_EMAIL="noreply@example.com",
        TRUSTED_PROXY_HOPS=0,
        AUTH_RATE_LIMIT_REGISTRATION_GLOBAL_LIMIT=2,
        AUTH_RATE_LIMIT_VALIDATION_MAIL_LIMIT=100,
    )
    def test_a_refused_stage_user_does_not_spend_the_site_wide_cap(self) -> None:
        self._assert_refused_stage_users_spend_nothing()

    @override_settings(
        REGISTRATION_OPEN=True,
        DEFAULT_FROM_EMAIL="noreply@example.com",
        TRUSTED_PROXY_HOPS=0,
        AUTH_RATE_LIMIT_REGISTRATION_GLOBAL_LIMIT=100,
        AUTH_RATE_LIMIT_VALIDATION_MAIL_LIMIT=2,
    )
    def test_a_refused_stage_user_does_not_spend_the_per_inbox_cap(self) -> None:
        self._assert_refused_stage_users_spend_nothing()

    @override_settings(
        REGISTRATION_OPEN=True,
        DEFAULT_FROM_EMAIL="noreply@example.com",
        TRUSTED_PROXY_HOPS=0,
        AUTH_RATE_LIMIT_REGISTRATION_GLOBAL_LIMIT=1,
        AUTH_RATE_LIMIT_VALIDATION_MAIL_LIMIT=1,
    )
    def test_the_site_wide_cap_does_not_spend_the_per_inbox_cap(self) -> None:
        cache.clear()
        ipa_client = self._ipa_client_where_taken_names_exist()

        with (
            patch("core.views_registration.FreeIPAUser.get_client", autospec=True, return_value=ipa_client),
            patch("core.views_registration.queue_templated_email", autospec=True),
        ):
            self.assertEqual(self._register_as("firstname", "first@example.com", "198.51.100.1"), 200)
            self.assertEqual(self._register_as("latename", "late@example.com", "198.51.100.2"), 429)
            with self.settings(AUTH_RATE_LIMIT_REGISTRATION_GLOBAL_LIMIT=0):
                reopened = self._register_as("latename", "late@example.com", "198.51.100.2")

        self.assertEqual(reopened, 200)

    def _register_invited(self, username: str, email: str, token: str, address: str) -> int:
        return self.client.post(
            reverse("api-register"),
            data={
                "username": username,
                "first_name": "Alice",
                "last_name": "User",
                "email": email,
                "over_16": "on",
                "invitation_token": token,
            },
            REMOTE_ADDR=address,
        ).status_code

    @override_settings(
        REGISTRATION_OPEN=True,
        DEFAULT_FROM_EMAIL="noreply@example.com",
        TRUSTED_PROXY_HOPS=0,
        AUTH_RATE_LIMIT_REGISTRATION_GLOBAL_LIMIT=1,
    )
    def test_an_invitee_can_sign_up_when_strangers_have_spent_the_site_wide_cap(self) -> None:
        cache.clear()
        invitation = AccountInvitation.objects.create(email="Invitee@example.com", invited_by_username="committee")
        token = str(invitation.invitation_token)
        ipa_client = self._ipa_client_where_taken_names_exist()

        with (
            patch("core.views_registration.FreeIPAUser.get_client", autospec=True, return_value=ipa_client),
            patch("core.views_registration.queue_templated_email", autospec=True),
        ):
            self.assertEqual(self._register_as("stranger", "stranger@example.com", "198.51.100.1"), 200)
            borrowed = self._register_invited("borrower", "other@example.com", token, "198.51.100.2")
            invited = self._register_invited("invitee", "invitee@example.com", token, "198.51.100.3")

        self.assertEqual(borrowed, 429)
        self.assertEqual(invited, 200)

    @override_settings(
        REGISTRATION_OPEN=True,
        DEFAULT_FROM_EMAIL="noreply@example.com",
        TRUSTED_PROXY_HOPS=0,
        AUTH_RATE_LIMIT_REGISTRATION_GLOBAL_LIMIT=1,
    )
    def test_a_refused_invited_signup_does_not_refund_the_site_wide_cap(self) -> None:
        cache.clear()
        invitation = AccountInvitation.objects.create(email="invitee@example.com", invited_by_username="committee")
        ipa_client = self._ipa_client_refusing_stage_users(exceptions.DuplicateEntry("already registered", 4002))

        with (
            patch("core.views_registration.FreeIPAUser.get_client", autospec=True, return_value=ipa_client),
            patch("core.views_registration.queue_templated_email", autospec=True),
        ):
            self.assertEqual(self._register_as("stranger", "stranger@example.com", "198.51.100.1"), 200)
            refused = self._register_invited(
                "refusedname", "invitee@example.com", str(invitation.invitation_token), "198.51.100.2"
            )
            next_stranger = self._register_as("stranger2", "stranger2@example.com", "198.51.100.3")

        self.assertEqual(refused, 400)
        self.assertEqual(next_stranger, 429)

    def _assert_second_signup_is_refused_without_validation(self) -> None:
        cache.clear()
        ipa_client = self._ipa_client_where_taken_names_exist()
        with (
            patch("core.views_registration.FreeIPAUser.get_client", autospec=True, return_value=ipa_client),
            patch("core.views_registration.queue_templated_email", autospec=True),
        ):
            self.assertEqual(self._register_as("firstname", "first@example.com", "198.51.100.1"), 200)
            with patch("core.forms_registration.RegistrationForm.clean_username", autospec=True) as clean_username_mock:
                response = self.client.post(
                    reverse("api-register"), data={"username": "probedname"}, REMOTE_ADDR="198.51.100.1"
                )

        self.assertEqual(response.status_code, 429)
        self.assertEqual(
            response.json(), {"ok": False, "error": "Too many registration attempts. Please try again later."}
        )
        clean_username_mock.assert_not_called()

    @override_settings(
        REGISTRATION_OPEN=True,
        DEFAULT_FROM_EMAIL="noreply@example.com",
        TRUSTED_PROXY_HOPS=0,
        AUTH_RATE_LIMIT_REGISTRATION_LIMIT=1,
    )
    def test_a_throttled_signup_says_nothing_about_what_was_posted(self) -> None:
        self._assert_second_signup_is_refused_without_validation()

    @override_settings(
        REGISTRATION_OPEN=True,
        DEFAULT_FROM_EMAIL="noreply@example.com",
        TRUSTED_PROXY_HOPS=0,
        AUTH_RATE_LIMIT_REGISTRATION_LIMIT=100,
        AUTH_RATE_LIMIT_FREEIPA_CLIENT_LIMIT=1,
    )
    def test_a_signup_over_the_freeipa_budget_says_nothing_about_what_was_posted(self) -> None:
        self._assert_second_signup_is_refused_without_validation()

    @override_settings(REGISTRATION_OPEN=True, DEFAULT_FROM_EMAIL="noreply@example.com")
    def test_register_post_dates_the_stage_user_for_cleanup(self) -> None:
        cache.clear()
        ipa_client = SimpleNamespace(
            user_show=no_such_user, group_show=no_such_group, stageuser_add=Mock(return_value={"result": {}})
        )

        with (
            patch("core.views_registration.FreeIPAUser.get_client", autospec=True, return_value=ipa_client),
            patch("core.views_registration.queue_templated_email", autospec=True),
        ):
            self.client.post(
                reverse("api-register"),
                data={
                    "username": "alice",
                    "first_name": "Alice",
                    "last_name": "User",
                    "email": "alice@example.com",
                    "over_16": "on",
                },
            )

        self.assertRegex(ipa_client.stageuser_add.call_args.kwargs["fascreationtime"], r"^\d{14}Z$")

    def test_load_registration_stage_data_retries_stage_lookup_unauthorized(self) -> None:
        first_client = SimpleNamespace()
        second_client = SimpleNamespace()
        first_client.stageuser_show = Mock(side_effect=exceptions.Unauthorized())
        second_client.stageuser_show = Mock(
            return_value={
                "result": {
                    "uid": ["alice"],
                    "mail": ["alice@example.com"],
                }
            }
        )

        with patch(
            "core.views_registration.FreeIPAUser.get_client",
            autospec=True,
            side_effect=[first_client, second_client],
        ) as get_client_mock:
            stage_data = views_registration._load_registration_stage_data("alice")

        self.assertEqual(stage_data, {"uid": ["alice"], "mail": ["alice@example.com"]})
        self.assertEqual(get_client_mock.call_count, 2)

    @override_settings(REGISTRATION_OPEN=True)
    def test_confirm_resend_service_login_unauthorized_answers_with_temporary_verification_message(self) -> None:
        client = Client()
        lookup_error = exceptions.Unauthorized("confirm lookup boom")

        with (
            patch(
                "core.views_registration.FreeIPAUser.get_client",
                autospec=True,
                side_effect=lookup_error,
            ),
            patch("core.views_registration.logger.exception") as exception_mock,
        ):
            response = client.post(
                f'{reverse("api-register-confirm")}?username=alice', data={"username": "alice"}
            )

        self.assertEqual(response.status_code, 503)
        self.assertEqual(
            response.json(),
            {"ok": False, "error": REGISTRATION_CONFIRM_TEMPORARY_VERIFICATION_FAILURE_MESSAGE},
        )
        exception_mock.assert_called_once()
        self.assertEqual(
            exception_mock.call_args.args,
            (
                "Registration confirm verification failed username=%s error_class=%s error=%s",
                "alice",
                "Unauthorized",
                lookup_error,
            ),
        )
        self.assertEqual(
            exception_mock.call_args.kwargs["extra"],
            {
                "event": "astra.registration.confirm.verification_failed",
                "component": "registration",
                "outcome": "error",
                "endpoint": "register-confirm",
                "username": "alice",
                "error_type": "Unauthorized",
                "error_message": "confirm lookup boom",
                "error_repr": "Unauthorized('confirm lookup boom')",
                "error_args": "('confirm lookup boom',)",
            },
        )

    @override_settings(REGISTRATION_OPEN=True)
    def test_confirm_resend_freeipa_unavailable_reaches_503_middleware(self) -> None:
        client = Client(raise_request_exception=False)

        with patch(
            "core.views_registration.FreeIPAUser.get_client",
            autospec=True,
            side_effect=FreeIPAUnavailableError("confirm service unavailable"),
        ):
            response = client.post(f'{reverse("api-register-confirm")}?username=alice', data={"username": "alice"})

        self.assertEqual(response.status_code, 503)
        self.assertContains(response, "temporarily unavailable", status_code=503)

    def test_registration_email_template_exists(self):
        from post_office.models import EmailTemplate

        self.assertTrue(EmailTemplate.objects.filter(name="registration-email-validation").exists())

    def test_account_invite_email_template_exists(self):
        from post_office.models import EmailTemplate

        self.assertTrue(EmailTemplate.objects.filter(name="account-invite").exists())

    @override_settings(REGISTRATION_OPEN=True)
    def test_register_get_renders_vue_shell_contract(self) -> None:
        response = self.client.get(reverse("register"))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'data-register-root=""')
        self.assertContains(response, f'data-register-login-url="{reverse("login")}"')
        self.assertContains(response, f'data-register-register-url="{reverse("register")}"')
        self.assertContains(response, f'data-register-api-url="{reverse("api-register")}"')
        self.assertNotContains(response, 'id="id_username"')
        self.assertNotContains(response, "registration-initial-payload")

        payload = self.client.get(reverse("api-register")).json()
        self.assertTrue(payload["registration_open"])
        self.assertFalse(payload["form"]["is_bound"])
        self.assertEqual(payload["form"]["fields"][0]["name"], "username")
        self.assertEqual(payload["form"]["fields"][-1]["name"], "invitation_token")
        self.assertNotIn("login_url", payload)
        self.assertNotIn("submit_url", payload)
        self.assertNotIn("step_label", payload)

    @override_settings(REGISTRATION_OPEN=False)
    def test_register_post_is_refused_when_registration_is_closed(self) -> None:
        get_response = self.client.get(reverse("api-register"))
        self.assertFalse(get_response.json()["registration_open"])

        response = self.client.post(
            reverse("api-register"),
            data={"username": "alice", "first_name": "A", "last_name": "U", "email": "a@example.com", "over_16": "on"},
        )

        self.assertEqual(response.status_code, 403)
        self.assertEqual(response.json(), {"ok": False, "error": "Registration is closed at the moment."})

    @override_settings(REGISTRATION_OPEN=True)
    def test_register_post_refuses_a_username_that_an_active_user_holds(self) -> None:
        cache.clear()
        ipa_client = SimpleNamespace(
            user_show=Mock(return_value={"result": {"uid": ["alice"]}}),
            group_show=no_such_group,
            stageuser_add=Mock(return_value={"result": {}}),
        )

        with (
            patch("core.views_registration.FreeIPAUser.get_client", autospec=True, return_value=ipa_client),
            patch("core.views_registration._send_registration_email", autospec=True) as send_email_mock,
        ):
            response = self.client.post(
                reverse("api-register"),
                data={
                    "username": "alice",
                    "first_name": "Alice",
                    "last_name": "User",
                    "email": "alice@example.com",
                    "over_16": "on",
                },
            )

        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.json()["errors"], {"username": ["The username 'alice' is already taken."]})
        ipa_client.stageuser_add.assert_not_called()
        send_email_mock.assert_not_called()

    @override_settings(REGISTRATION_OPEN=True)
    def test_register_post_accepts_a_json_body(self) -> None:
        cache.clear()
        ipa_client = SimpleNamespace(
            user_show=no_such_user, group_show=no_such_group, stageuser_add=Mock(return_value={"result": {}})
        )

        with (
            patch("core.views_registration.FreeIPAUser.get_client", autospec=True, return_value=ipa_client),
            patch("core.views_registration.queue_templated_email", autospec=True),
        ):
            response = self.client.post(
                reverse("api-register"),
                data={
                    "username": "alice",
                    "first_name": "Alice",
                    "last_name": "User",
                    "email": "alice@example.com",
                    "over_16": True,
                },
                content_type="application/json",
            )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {"ok": True, "username": "alice"})

    def test_register_api_paths_require_auth(self) -> None:
        # The public "/register" prefix and the anonymous "auth/" prefix must not leak onto other API paths.
        blocked_response = self.client.get("/api/v1/register/probe", HTTP_ACCEPT="application/json")

        self.assertEqual(blocked_response.status_code, 403)
        self.assertEqual(blocked_response.json(), {"ok": False, "error": "Authentication required."})

    @override_settings(REGISTRATION_OPEN=True)
    def test_confirm_get_renders_vue_shell_contract(self) -> None:
        response = self.client.get(f'{reverse("register-confirm")}?username=alice')

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'data-register-confirm-root=""')
        self.assertContains(response, f'data-register-confirm-api-url="{reverse("api-register-confirm")}"')
        self.assertContains(response, f'data-register-confirm-login-url="{reverse("login")}"')
        self.assertNotContains(response, 'type="submit" class="btn btn-secondary"')
        self.assertNotContains(response, "registration-initial-payload")

        payload = self.client.get(f'{reverse("api-register-confirm")}?username=alice').json()
        self.assertEqual(payload["username"], "alice")
        self.assertFalse(payload["form"]["is_bound"])
        self.assertEqual(payload["form"]["fields"][0]["name"], "username")
        self.assertNotIn("login_url", payload)
        self.assertNotIn("submit_url", payload)

    def test_confirm_api_without_username_is_rejected(self) -> None:
        response = self.client.get(reverse("api-register-confirm"))

        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.json(), {"ok": False, "error": "No username provided"})

    @override_settings(REGISTRATION_OPEN=True)
    def test_activate_get_renders_vue_shell_contract(self) -> None:
        token = make_registration_activation_token({"u": "alice", "e": "alice@example.com"})
        ipa_client = SimpleNamespace()
        ipa_client.stageuser_show = lambda *args, **kwargs: {
            "result": {
                "uid": ["alice"],
                "mail": ["alice@example.com"],
            }
        }

        response = self.client.get(f'{reverse("register-activate")}?token={token}')

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'data-register-activate-root=""')
        self.assertContains(response, "src/entrypoints/registration.ts")
        self.assertNotContains(response, "registration-initial-payload")
        self.assertContains(response, f'data-register-activate-api-url="{reverse("api-register-activate")}"')
        self.assertContains(response, f'data-register-activate-start-over-url="{reverse("register")}"')
        self.assertNotContains(response, 'id="id_password"')

        with patch("core.views_registration.FreeIPAUser.get_client", autospec=True, return_value=ipa_client):
            payload = self.client.get(f'{reverse("api-register-activate")}?token={token}').json()
        self.assertEqual(payload["username"], "alice")
        self.assertFalse(payload["form"]["is_bound"])
        self.assertEqual(payload["form"]["fields"][0]["name"], "password")
        self.assertEqual(payload["form"]["fields"][1]["name"], "password_confirm")
        self.assertNotIn("start_over_url", payload)
        self.assertNotIn("submit_url", payload)

    @override_settings(REGISTRATION_OPEN=True, DEFAULT_FROM_EMAIL="noreply@example.com")
    def test_register_post_creates_stage_user_and_sends_email(self):
        client = Client()

        ipa_client = SimpleNamespace(user_show=no_such_user, group_show=no_such_group)
        ipa_client.stageuser_add = lambda *args, **kwargs: {
            "result": {"uid": ["alice"], "givenname": ["Alice"], "sn": ["User"], "mail": ["alice@example.com"]}
        }

        with patch("core.views_registration.FreeIPAUser.get_client", autospec=True, return_value=ipa_client):
            with patch("core.views_registration.queue_templated_email", autospec=True) as post_office_send_mock:
                post_office_send_mock.return_value = None

                resp = client.post(
                    reverse("api-register"),
                    data={
                        "username": "alice",
                        "first_name": "Alice",
                        "last_name": "User",
                        "email": "alice@example.com",
                        "over_16": "on",
                    },
                    follow=False,
                )

        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.json(), {"ok": True, "username": "alice"})
        # Registration email must use django-post-office's EmailTemplate feature
        self.assertEqual(post_office_send_mock.call_count, 1)
        self.assertEqual(post_office_send_mock.call_args.kwargs.get("template_name"), "registration-email-validation")

        ctx = post_office_send_mock.call_args.kwargs.get("context") or {}
        self.assertEqual(ctx.get("username"), "alice")
        self.assertEqual(ctx.get("first_name"), "Alice")
        self.assertEqual(ctx.get("last_name"), "User")
        self.assertIn("full_name", ctx)
        self.assertNotIn("displayname", ctx)

    @override_settings(REGISTRATION_OPEN=True, DEBUG=False)
    def test_register_post_service_login_unauthorized_shows_service_message_and_logs_metadata(self) -> None:
        client = Client()
        unauthorized_error = exceptions.Unauthorized()

        with (
            patch(
                "core.views_registration.FreeIPAUser.get_client",
                autospec=True,
                side_effect=unauthorized_error,
            ),
            patch("core.views_registration.logger.warning") as warning_mock,
        ):
            response = client.post(
                reverse("api-register"),
                data={
                    "username": "alice",
                    "first_name": "Alice",
                    "last_name": "User",
                    "email": "alice@example.com",
                    "over_16": "on",
                },
                HTTP_X_REQUEST_ID="req-169-service-login",
                follow=False,
            )

        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.json()["errors"], {"__all__": [REGISTRATION_TEMPORARILY_UNAVAILABLE_MESSAGE]})
        warning_mock.assert_called_once()
        log_extra = warning_mock.call_args.kwargs["extra"]
        expected_error_fields = exception_log_fields(unauthorized_error)
        self.assertEqual(warning_mock.call_args.args, ("Registration FreeIPA Unauthorized username=%s", "alice"))
        self.assertEqual(log_extra["username"], "alice")
        self.assertEqual(log_extra["freeipa_phase"], "service_login")
        self.assertEqual(log_extra["freeipa_exception_class"], "Unauthorized")
        self.assertEqual(log_extra["error_type"], expected_error_fields["error_type"])
        self.assertEqual(log_extra["error_message"], expected_error_fields["error_message"])
        self.assertEqual(log_extra["error_repr"], expected_error_fields["error_repr"])
        self.assertEqual(log_extra["error_args"], expected_error_fields["error_args"])
        self.assertTrue(log_extra["retry_attempted"])
        self.assertEqual(log_extra["retry_outcome"], "failed")
        self.assertEqual(log_extra["request_id"], "req-169-service-login")
        self.assertNotIn("alice@example.com", str(log_extra).lower())

    # Limits of one: the retry must not charge the inbox or the site-wide cap a second time.
    @override_settings(
        REGISTRATION_OPEN=True,
        DEFAULT_FROM_EMAIL="noreply@example.com",
        AUTH_RATE_LIMIT_VALIDATION_MAIL_LIMIT=1,
        AUTH_RATE_LIMIT_REGISTRATION_GLOBAL_LIMIT=1,
    )
    def test_register_post_stageuser_add_unauthorized_retries_once_and_logs_recovery(self) -> None:
        client = Client()

        first_client = SimpleNamespace(user_show=no_such_user, group_show=no_such_group)
        second_client = SimpleNamespace(user_show=no_such_user, group_show=no_such_group)
        first_client.stageuser_add = Mock(side_effect=exceptions.Unauthorized())
        second_client.stageuser_add = Mock(
            return_value={
                "result": {
                    "uid": ["alice"],
                    "givenname": ["Alice"],
                    "sn": ["User"],
                    "mail": ["alice@example.com"],
                }
            }
        )

        with (
            patch(
                "core.views_registration.FreeIPAUser.get_client",
                autospec=True,
                side_effect=[first_client, second_client],
            ) as get_client_mock,
            patch("core.views_registration._send_registration_email", autospec=True) as send_email_mock,
            patch("core.views_registration.logger.info") as info_mock,
            patch("core.views_registration.logger.warning") as warning_mock,
        ):
            response = client.post(
                reverse("api-register"),
                data={
                    "username": "alice",
                    "first_name": "Alice",
                    "last_name": "User",
                    "email": "alice@example.com",
                    "over_16": "on",
                },
                HTTP_X_REQUEST_ID="req-169-stageuser-recovered",
                follow=False,
            )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {"ok": True, "username": "alice"})
        self.assertEqual(get_client_mock.call_count, 2)
        send_email_mock.assert_called_once()
        warning_mock.assert_not_called()
        info_mock.assert_called_once()
        log_extra = info_mock.call_args.kwargs["extra"]
        self.assertEqual(
            info_mock.call_args.args, ("Registration FreeIPA Unauthorized recovered username=%s", "alice")
        )
        self.assertEqual(log_extra["username"], "alice")
        self.assertEqual(log_extra["freeipa_phase"], "stageuser_add")
        self.assertEqual(log_extra["freeipa_exception_class"], "Unauthorized")
        self.assertTrue(log_extra["retry_attempted"])
        self.assertEqual(log_extra["retry_outcome"], "recovered")
        self.assertEqual(log_extra["request_id"], "req-169-stageuser-recovered")
        self.assertNotIn("alice@example.com", str(log_extra).lower())

    @override_settings(REGISTRATION_OPEN=True, DEFAULT_FROM_EMAIL="noreply@example.com")
    def test_register_post_duplicate_entry_logs_without_exception(self) -> None:
        client = Client()

        duplicate_error = exceptions.DuplicateEntry(
            "Login 'alice' or email address 'alice@example.com' are already registered.",
            4002,
        )
        ipa_client = SimpleNamespace(user_show=no_such_user, group_show=no_such_group)
        ipa_client.stageuser_add = Mock(side_effect=duplicate_error)

        with (
            patch("core.views_registration.FreeIPAUser.get_client", autospec=True, return_value=ipa_client),
            patch("core.views_registration._send_registration_email", autospec=True) as send_email_mock,
            patch("core.views_registration.logger.info") as info_mock,
            patch("core.freeipa.client.logger.exception") as backend_exception_mock,
        ):
            response = client.post(
                reverse("api-register"),
                data={
                    "username": "alice",
                    "first_name": "Alice",
                    "last_name": "User",
                    "email": "alice@example.com",
                    "over_16": "on",
                },
                follow=False,
            )

        self.assertEqual(response.status_code, 400)
        self.assertEqual(
            response.json()["errors"],
            {"__all__": ["The username 'alice' or the email address 'alice@example.com' are already taken."]},
        )
        send_email_mock.assert_not_called()
        backend_exception_mock.assert_not_called()
        info_mock.assert_called_once()
        self.assertEqual(
            info_mock.call_args.args,
            (
                "Registration duplicate entry username=%s email=%s error=%s",
                "alice",
                "alice@example.com",
                duplicate_error,
            ),
        )

    @override_settings(
        REGISTRATION_OPEN=True,
        DEFAULT_FROM_EMAIL="noreply@example.com",
        EMAIL_VALIDATION_TOKEN_TTL_SECONDS=3600,
    )
    def test_register_email_context_includes_full_utc_date_and_time_for_expiry(self) -> None:
        client = Client()

        ipa_client = SimpleNamespace(user_show=no_such_user, group_show=no_such_group)
        ipa_client.stageuser_add = lambda *args, **kwargs: {
            "result": {"uid": ["alice"], "givenname": ["Alice"], "sn": ["User"], "mail": ["alice@example.com"]}
        }

        with (
            patch("core.views_registration.FreeIPAUser.get_client", autospec=True, return_value=ipa_client),
            patch("core.views_registration.queue_templated_email", autospec=True) as post_office_send_mock,
        ):
            response = client.post(
                reverse("api-register"),
                data={
                    "username": "alice",
                    "first_name": "Alice",
                    "last_name": "User",
                    "email": "alice@example.com",
                    "over_16": "on",
                },
                follow=False,
            )

        self.assertEqual(response.status_code, 200)
        ctx = post_office_send_mock.call_args.kwargs.get("context") or {}
        self.assertRegex(str(ctx.get("valid_until_utc", "")), r"^[A-Z][a-z]{2} \d{2}, \d{4} \d{2}:\d{2} \(UTC\)$")

    @override_settings(REGISTRATION_OPEN=True, DEFAULT_FROM_EMAIL="noreply@example.com")
    def test_register_post_requires_over_16_checkbox(self):
        client = Client()

        with patch("core.views_registration.FreeIPAUser.get_client", autospec=True) as get_client_mock:
            with patch("core.views_registration.queue_templated_email", autospec=True) as post_office_send_mock:
                resp = client.post(
                    reverse("api-register"),
                    data={
                        "username": "alice",
                        "first_name": "Alice",
                        "last_name": "User",
                        "email": "alice@example.com",
                        # Missing: over_16
                    },
                    follow=False,
                )

        self.assertEqual(resp.status_code, 400)
        self.assertIn("You must be over 16 years old to create an account", resp.json()["errors"]["over_16"])
        get_client_mock.assert_not_called()
        post_office_send_mock.assert_not_called()

    @override_settings(REGISTRATION_OPEN=True, DEFAULT_FROM_EMAIL="noreply@example.com")
    def test_register_post_links_invitation_by_token_on_activate(self):
        client = Client()

        invitation = AccountInvitation.objects.create(
            email="invitee@example.com",
            full_name="Invitee",
            note="",
            invited_by_username="committee",
        )
        token = str(invitation.invitation_token)

        ipa_client = SimpleNamespace(user_show=no_such_user, group_show=no_such_group)
        ipa_client.stageuser_add = lambda *args, **kwargs: {
            "result": {
                "uid": ["alice"],
                "givenname": ["Alice"],
                "sn": ["User"],
                "mail": ["different@example.com"],
            }
        }

        with patch("core.views_registration.FreeIPAUser.get_client", autospec=True, return_value=ipa_client):
            with patch("core.views_registration.queue_templated_email", autospec=True) as post_office_send_mock:
                resp = client.post(
                    reverse("api-register"),
                    data={
                        "username": "alice",
                        "first_name": "Alice",
                        "last_name": "User",
                        "email": "different@example.com",
                        "over_16": "on",
                        "invitation_token": token,
                    },
                    follow=False,
                )

        self.assertEqual(resp.status_code, 200)
        invitation.refresh_from_db()
        self.assertIsNone(invitation.accepted_at)
        activate_url = post_office_send_mock.call_args.kwargs.get("context", {}).get("activate_url", "")
        token_match = re.search(r"token=([^\s&]+)", activate_url)
        self.assertIsNotNone(token_match)
        assert token_match is not None
        activation_token = token_match.group(1)

        ipa_client2 = SimpleNamespace()
        ipa_client2.stageuser_show = lambda *args, **kwargs: {
            "result": {
                "uid": ["alice"],
                "givenname": ["Alice"],
                "sn": ["User"],
                "mail": ["different@example.com"],
            }
        }
        ipa_client2.stageuser_activate = lambda *args, **kwargs: {"result": {"uid": ["alice"]}}
        ipa_client2.current_host = "ipa.test"
        ipa_client2.user_mod = lambda *args, **kwargs: {"result": {"uid": ["alice"]}}

        with patch("core.views_registration.FreeIPAUser.get_client", autospec=True, return_value=ipa_client2):
            with patch("core.views_registration.build_freeipa_client", autospec=True) as mocked_build:
                client_meta = mocked_build.return_value
                client_meta.change_password.return_value = None

                activation_post = client.post(
                    f'{reverse("api-register-activate")}?token={activation_token}',
                    data={"password": "S3curePassword!", "password_confirm": "S3curePassword!"},
                    follow=False,
                )

        self.assertEqual(activation_post.status_code, 200)
        invitation.refresh_from_db()
        self.assertIsNotNone(invitation.accepted_at)
        self.assertIn("alice", invitation.freeipa_matched_usernames)

    @override_settings(REGISTRATION_OPEN=True, DEFAULT_FROM_EMAIL="noreply@example.com")
    def test_register_activate_with_org_linked_invite_keeps_invitation_pending(self) -> None:
        from core.models import Organization

        client = Client()

        organization = Organization.objects.create(
            name="Pending Claim Org",
            business_contact_email="invitee@example.com",
        )
        invitation = AccountInvitation.objects.create(
            email="invitee@example.com",
            full_name="Invitee",
            note="",
            invited_by_username="committee",
            organization=organization,
        )
        token = str(invitation.invitation_token)

        ipa_client = SimpleNamespace(user_show=no_such_user, group_show=no_such_group)
        ipa_client.stageuser_add = lambda *args, **kwargs: {
            "result": {
                "uid": ["alice"],
                "givenname": ["Alice"],
                "sn": ["User"],
                "mail": ["invitee@example.com"],
            }
        }

        with patch("core.views_registration.FreeIPAUser.get_client", autospec=True, return_value=ipa_client):
            with patch("core.views_registration.queue_templated_email", autospec=True) as post_office_send_mock:
                resp = client.post(
                    reverse("api-register"),
                    data={
                        "username": "alice",
                        "first_name": "Alice",
                        "last_name": "User",
                        "email": "invitee@example.com",
                        "over_16": "on",
                        "invitation_token": token,
                    },
                    follow=False,
                )

        self.assertEqual(resp.status_code, 200)
        activate_url = post_office_send_mock.call_args.kwargs.get("context", {}).get("activate_url", "")
        token_match = re.search(r"token=([^\s&]+)", activate_url)
        self.assertIsNotNone(token_match)
        assert token_match is not None
        activation_token = token_match.group(1)

        ipa_client2 = SimpleNamespace()
        ipa_client2.stageuser_show = lambda *args, **kwargs: {
            "result": {
                "uid": ["alice"],
                "givenname": ["Alice"],
                "sn": ["User"],
                "mail": ["invitee@example.com"],
            }
        }
        ipa_client2.stageuser_activate = lambda *args, **kwargs: {"result": {"uid": ["alice"]}}
        ipa_client2.current_host = "ipa.test"
        ipa_client2.user_mod = lambda *args, **kwargs: {"result": {"uid": ["alice"]}}

        with patch("core.views_registration.FreeIPAUser.get_client", autospec=True, return_value=ipa_client2):
            with patch("core.views_registration.build_freeipa_client", autospec=True) as mocked_build:
                client_meta = mocked_build.return_value
                client_meta.change_password.return_value = None

                activation_post = client.post(
                    f'{reverse("api-register-activate")}?token={activation_token}',
                    data={"password": "S3curePassword!", "password_confirm": "S3curePassword!"},
                    follow=False,
                )

        self.assertEqual(activation_post.status_code, 200)
        invitation.refresh_from_db()
        self.assertIsNone(invitation.accepted_at)
        self.assertIn("alice", invitation.freeipa_matched_usernames)

    @override_settings(REGISTRATION_OPEN=True, DEFAULT_FROM_EMAIL="noreply@example.com")
    def test_activate_flow_happy_path(self):
        client = Client()

        # Arrange: register to generate an email that contains the token.
        ipa_client = SimpleNamespace(user_show=no_such_user, group_show=no_such_group)
        ipa_client.stageuser_add = lambda *args, **kwargs: {
            "result": {"uid": ["alice"], "givenname": ["Alice"], "sn": ["User"], "mail": ["alice@example.com"]}
        }

        with patch("core.views_registration.FreeIPAUser.get_client", autospec=True, return_value=ipa_client):
            with patch("core.views_registration.queue_templated_email", autospec=True) as post_office_send_mock:
                post_office_send_mock.return_value = None

                resp = client.post(
                    reverse("api-register"),
                    data={
                        "username": "alice",
                        "first_name": "Alice",
                        "last_name": "User",
                        "email": "alice@example.com",
                        "over_16": "on",
                    },
                    follow=False,
                )

        self.assertEqual(resp.status_code, 200)
        activate_url = post_office_send_mock.call_args.kwargs.get("context", {}).get("activate_url", "")
        token_match = re.search(r"token=([^\s&]+)", activate_url)
        self.assertIsNotNone(token_match)
        assert token_match is not None
        token = token_match.group(1)

        # The activation page's API describes a password form.
        ipa_client2 = SimpleNamespace()
        ipa_client2.stageuser_show = lambda *args, **kwargs: {
            "result": {"uid": ["alice"], "givenname": ["Alice"], "sn": ["User"], "mail": ["alice@example.com"]}
        }
        ipa_client2.stageuser_activate = lambda *args, **kwargs: {"result": {"uid": ["alice"]}}
        ipa_client2.current_host = "ipa.test"
        ipa_client2.user_mod = lambda *args, **kwargs: {"result": {"uid": ["alice"]}}

        with patch("core.views_registration.FreeIPAUser.get_client", autospec=True, return_value=ipa_client2):
            activation_get = client.get(f'{reverse("api-register-activate")}?token={token}')
        self.assertEqual(activation_get.status_code, 200)
        self.assertEqual(
            [field["name"] for field in activation_get.json()["form"]["fields"]], ["password", "password_confirm"]
        )

        # Activation POST activates stage user and sets password.
        # A users list cached before activation must not hide the new account.
        cache.set(_users_list_cache_key(), [{"uid": ["bob"]}])
        # Neither may an earlier batch lookup that found no such user.
        with patch(
            "core.freeipa.user.FreeIPAUser.get_client",
            autospec=True,
            return_value=SimpleNamespace(user_show=no_such_user, user_find=lambda **_kwargs: {"count": 0}),
        ):
            self.assertEqual(FreeIPAUser.get_many(["alice"]), {})

        with patch("core.views_registration.FreeIPAUser.get_client", autospec=True, return_value=ipa_client2):
            with patch("core.views_registration.build_freeipa_client", autospec=True) as mocked_build:
                client_meta = mocked_build.return_value
                client_meta.change_password.return_value = None

                activation_post = client.post(
                    f'{reverse("api-register-activate")}?token={token}',
                    data={"password": "S3curePassword!", "password_confirm": "S3curePassword!"},
                    follow=False,
                )

        self.assertEqual(activation_post.status_code, 200)
        self.assertEqual(activation_post.json(), {"ok": True})
        self.assertIsNone(cache.get(_users_list_cache_key()))
        activated = SimpleNamespace(user_show=lambda *_args, **_kwargs: {"result": {"uid": ["alice"]}})
        with patch("core.freeipa.user.FreeIPAUser.get_client", autospec=True, return_value=activated):
            self.assertEqual(set(FreeIPAUser.get_many(["alice"])), {"alice"})

        # The success message waits in the session for the login page.
        msgs = [m.message for m in get_messages(activation_post.wsgi_request)]
        self.assertTrue(any("account" in m.lower() and "created" in m.lower() for m in msgs))

    def test_activate_post_rejects_a_password_below_the_freeipa_minimum(self) -> None:
        cache.clear()

        def pwpolicy_show(o_user: str | None = None) -> dict[str, object]:
            # A stage user has no policy of its own, so only the global one can be read.
            if o_user is not None:
                raise exceptions.NotFound("no such user")
            return {"result": {"krbpwdminlength": ["8"]}}

        ipa_client = SimpleNamespace(
            stageuser_show=lambda *args, **kwargs: {"result": {"uid": ["alice"], "mail": ["alice@example.com"]}},
            stageuser_activate=Mock(),
            user_mod=Mock(),
            pwpolicy_show=Mock(side_effect=pwpolicy_show),
        )
        token = make_registration_activation_token({"u": "alice", "e": "alice@example.com"})

        with patch("core.views_registration.FreeIPAUser.get_client", autospec=True, return_value=ipa_client):
            response = Client().post(
                f'{reverse("api-register-activate")}?token={token}',
                data={"password": "Sh0rt!7", "password_confirm": "Sh0rt!7"},
            )

        self.assertEqual(response.status_code, 400)
        self.assertIn("password", response.json()["errors"])
        ipa_client.stageuser_activate.assert_not_called()
        ipa_client.user_mod.assert_not_called()

    def test_activate_post_stage_lookup_unauthorized_answers_with_temporary_verification_message(self) -> None:
        client = Client()
        activation_token = make_registration_activation_token({"u": "alice", "e": "alice@example.com"})
        lookup_error = exceptions.Unauthorized("activate lookup boom")

        with (
            patch(
                "core.views_registration.FreeIPAUser.get_client",
                autospec=True,
                side_effect=lookup_error,
            ),
            patch("core.views_registration.logger.exception") as exception_mock,
        ):
            response = client.post(
                f'{reverse("api-register-activate")}?token={activation_token}',
                data={"password": "S3curePassword!", "password_confirm": "S3curePassword!"},
                follow=False,
            )

        self.assertEqual(response.status_code, 503)
        self.assertEqual(
            response.json(),
            {"ok": False, "error": REGISTRATION_ACTIVATION_TEMPORARY_VERIFICATION_FAILURE_MESSAGE},
        )
        exception_mock.assert_called_once()
        self.assertEqual(
            exception_mock.call_args.args,
            (
                "Registration activation verification failed username=%s error_class=%s error=%s",
                "alice",
                "Unauthorized",
                lookup_error,
            ),
        )
        self.assertEqual(
            exception_mock.call_args.kwargs["extra"],
            {
                "event": "astra.registration.activate.verification_failed",
                "component": "registration",
                "outcome": "error",
                "endpoint": "register-activate",
                "username": "alice",
                "error_type": "Unauthorized",
                "error_message": "activate lookup boom",
                "error_repr": "Unauthorized('activate lookup boom')",
                "error_args": "('activate lookup boom',)",
            },
        )

    def test_activate_api_rejects_missing_invalid_and_unknown_links(self) -> None:
        unknown_stage_token = make_registration_activation_token({"u": "ghost", "e": "ghost@example.com"})
        ipa_client = SimpleNamespace(stageuser_show=Mock(side_effect=exceptions.NotFound))
        mismatch_token = make_registration_activation_token({"u": "alice", "e": "other@example.com"})
        pending_client = SimpleNamespace(
            stageuser_show=lambda *args, **kwargs: {"result": {"uid": ["alice"], "mail": ["alice@example.com"]}}
        )
        url = reverse("api-register-activate")

        with patch("core.views_registration.FreeIPAUser.get_client", autospec=True, return_value=ipa_client):
            unknown = self.client.get(f"{url}?token={unknown_stage_token}")
        with patch("core.views_registration.FreeIPAUser.get_client", autospec=True, return_value=pending_client):
            mismatch = self.client.get(f"{url}?token={mismatch_token}")

        self.assertEqual((self.client.get(url).status_code, self.client.get(f"{url}?token=garbage").status_code), (400, 400))
        self.assertEqual(unknown.status_code, 404)
        self.assertEqual(mismatch.status_code, 400)

    def test_activate_post_connection_error_reaches_503_middleware(self) -> None:
        client = Client(raise_request_exception=False)
        activation_token = make_registration_activation_token({"u": "alice", "e": "alice@example.com"})

        with patch(
            "core.views_registration.FreeIPAUser.get_client",
            autospec=True,
            side_effect=requests.exceptions.ConnectionError("activate network down"),
        ):
            response = client.post(
                f'{reverse("api-register-activate")}?token={activation_token}',
                data={"password": "S3curePassword!", "password_confirm": "S3curePassword!"},
                follow=False,
            )

        self.assertEqual(response.status_code, 503)
        self.assertContains(response, "temporarily unavailable", status_code=503)

    def test_activate_post_reconcile_failure_preserves_pending_invitation_for_login_recovery(self) -> None:
        client = Client()
        invitation = AccountInvitation.objects.create(
            email="alice@example.com",
            full_name="Invitee",
            note="",
            invited_by_username="committee",
        )
        invitation_token = str(invitation.invitation_token)
        activation_token = make_registration_activation_token(
            {"u": "alice", "e": "alice@example.com", "i": invitation_token}
        )

        session = client.session
        session[PENDING_ACCOUNT_INVITATION_TOKEN_SESSION_KEY] = invitation_token
        session.save()

        stage_client = SimpleNamespace(
            stageuser_show=lambda *args, **kwargs: {
                "result": {
                    "uid": ["alice"],
                    "mail": ["alice@example.com"],
                }
            },
            stageuser_activate=lambda *args, **kwargs: {"result": {"uid": ["alice"]}},
            current_host="ipa.test",
            user_mod=lambda *args, **kwargs: {"result": {"uid": ["alice"]}},
        )
        password_client = SimpleNamespace(change_password=lambda *args, **kwargs: None)
        user = FreeIPAUser(
            "alice",
            {
                "uid": ["alice"],
                "givenname": ["Alice"],
                "sn": ["User"],
                "mail": ["alice@example.com"],
            },
        )
        reconcile_error = RuntimeError("reconcile boom")

        with (
            patch("core.views_registration.FreeIPAUser.get_client", autospec=True, return_value=stage_client),
            patch("core.views_registration.build_freeipa_client", autospec=True, return_value=password_client),
            patch("core.views_registration.load_account_invitation_from_token", return_value=invitation),
            patch(
                "core.views_registration.reconcile_account_invitation_for_username",
                side_effect=reconcile_error,
            ),
            patch("core.views_registration.logger.exception") as registration_exception_mock,
            patch("django.contrib.auth.forms.authenticate", return_value=user),
            # login() now binds the session from the service-account view of the user.
            patch_freeipa_users(user),
            patch("core.views_auth.load_account_invitation_from_token", return_value=invitation) as auth_load_mock,
            patch("core.views_auth.reconcile_account_invitation_for_username") as auth_reconcile_mock,
        ):
            response = client.post(
                f'{reverse("api-register-activate")}?token={activation_token}',
                data={"password": "S3curePassword!", "password_confirm": "S3curePassword!"},
                follow=False,
            )

            self.assertEqual(client.session.get(PENDING_ACCOUNT_INVITATION_TOKEN_SESSION_KEY), invitation_token)

            login_response = client.post(
                "/login/",
                data={"username": "alice", "password": "pw"},
                follow=False,
            )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {"ok": True})
        registration_exception_mock.assert_called_once()
        self.assertEqual(
            registration_exception_mock.call_args.args,
            (
                "Registration activation post-success follow-up failed username=%s error_class=%s error=%s",
                "alice",
                "RuntimeError",
                reconcile_error,
            ),
        )
        self.assertEqual(
            registration_exception_mock.call_args.kwargs["extra"],
            {
                "event": "astra.registration.activate.follow_up_failed",
                "component": "registration",
                "outcome": "error",
                "endpoint": "register-activate",
                "username": "alice",
                "error_type": "RuntimeError",
                "error_message": "reconcile boom",
                "error_repr": "RuntimeError('reconcile boom')",
                "error_args": "('reconcile boom',)",
            },
        )
        self.assertEqual(login_response.status_code, 302)
        auth_load_mock.assert_called_once_with(invitation_token)
        auth_reconcile_mock.assert_called_once()
        self.assertNotIn(PENDING_ACCOUNT_INVITATION_TOKEN_SESSION_KEY, client.session)

        messages_list = [message.message for message in get_messages(response.wsgi_request)]
        self.assertIn(REGISTRATION_ACTIVATION_FOLLOW_UP_WARNING_MESSAGE, messages_list)


@override_settings(REGISTRATION_OPEN=True, DEFAULT_FROM_EMAIL="noreply@example.com", DEBUG=False)
class RegistrationFailureTests(TestCase):
    """What a visitor gets when FreeIPA or the mail server fails part way through."""

    _REGISTRATION = {
        "username": "alice",
        "first_name": "Alice",
        "last_name": "User",
        "email": "alice@example.com",
        "over_16": "on",
    }
    _PASSWORD = {"password": "S3curePassword!", "password_confirm": "S3curePassword!"}

    def setUp(self) -> None:
        cache.clear()

    def _ipa_client(self, **overrides: object) -> SimpleNamespace:
        attrs: dict[str, object] = {
            "user_show": no_such_user,
            "group_show": no_such_group,
            "stageuser_add": Mock(return_value={"result": {}}),
            "stageuser_show": Mock(return_value={"result": {"uid": ["alice"], "mail": ["alice@example.com"]}}),
            "stageuser_activate": Mock(),
            "user_mod": Mock(),
            "current_host": "ipa.test",
        }
        return SimpleNamespace(**(attrs | overrides))

    def _activate(
        self,
        ipa_client: SimpleNamespace,
        *,
        password_error: Exception | None = None,
        token_payload: dict[str, str] | None = None,
    ):
        token = make_registration_activation_token(token_payload or {"u": "alice", "e": "alice@example.com"})
        with (
            patch("core.views_registration.FreeIPAUser.get_client", autospec=True, return_value=ipa_client),
            patch("core.views_registration.build_freeipa_client", autospec=True) as build_client_mock,
        ):
            build_client_mock.return_value.change_password.side_effect = password_error
            return self.client.post(f'{reverse("api-register-activate")}?token={token}', data=self._PASSWORD)

    def test_a_failed_stage_user_creation_sends_no_mail_and_keeps_the_error_to_itself(self) -> None:
        for error in (exceptions.FreeIPAError("ldap secret detail"), RuntimeError("ldap secret detail")):
            with self.subTest(error=type(error).__name__):
                ipa_client = self._ipa_client(stageuser_add=Mock(side_effect=error))
                with (
                    patch("core.views_registration.FreeIPAUser.get_client", autospec=True, return_value=ipa_client),
                    patch("core.views_registration.queue_templated_email", autospec=True) as queue_email_mock,
                ):
                    response = self.client.post(reverse("api-register"), data=self._REGISTRATION)

                self.assertEqual(response.status_code, 400)
                self.assertTrue(response.json()["errors"]["__all__"])
                self.assertNotContains(response, "secret detail", status_code=400)
                queue_email_mock.assert_not_called()

    def test_an_account_whose_validation_mail_fails_is_told_so(self) -> None:
        for error in (SMTPRecipientsRefused({}), RuntimeError("queue secret detail")):
            with self.subTest(error=type(error).__name__):
                with (
                    patch(
                        "core.views_registration.FreeIPAUser.get_client",
                        autospec=True,
                        return_value=self._ipa_client(),
                    ),
                    patch("core.views_registration.queue_templated_email", autospec=True, side_effect=error),
                ):
                    response = Client().post(reverse("api-register"), data=self._REGISTRATION)

                # The stage user exists, so the visitor is sent on to the page that resends the mail.
                self.assertEqual(response.json(), {"ok": True, "username": "alice"})
                self.assertEqual(
                    [str(m) for m in get_messages(response.wsgi_request)],
                    ["We could not send you the address validation email, please retry later"],
                )

    def test_a_failed_resend_is_not_reported_as_sent(self) -> None:
        with (
            patch("core.views_registration.FreeIPAUser.get_client", autospec=True, return_value=self._ipa_client()),
            patch(
                "core.views_registration.queue_templated_email", autospec=True, side_effect=RuntimeError("boom")
            ),
        ):
            response = self.client.post(
                f'{reverse("api-register-confirm")}?username=alice', data={"username": "alice"}
            )

        self.assertEqual(response.status_code, 502)
        self.assertEqual(list(get_messages(response.wsgi_request)), [])

    @override_settings(AUTH_RATE_LIMIT_REGISTRATION_GLOBAL_LIMIT=1, AUTH_RATE_LIMIT_VALIDATION_MAIL_LIMIT=100)
    def test_a_name_freeipa_rejects_before_anything_was_charged_refunds_nothing(self) -> None:
        def _user_show(username: str, **kwargs: object) -> object:
            if username == "rejected":
                raise exceptions.ValidationError("invalid name", 3009)
            return no_such_user(username, **kwargs)

        ipa_client = self._ipa_client(user_show=_user_show)
        with (
            patch("core.views_registration.FreeIPAUser.get_client", autospec=True, return_value=ipa_client),
            patch("core.views_registration.queue_templated_email", autospec=True),
        ):
            statuses = [
                self.client.post(
                    reverse("api-register"),
                    data=self._REGISTRATION | {"username": username, "email": f"{username}@example.com"},
                ).status_code
                for username in ("alice", "rejected", "bobby")
            ]

        # A refund here would let a stranger reopen the spent site-wide cap.
        self.assertEqual(statuses, [200, 400, 429])

    def test_a_failed_activation_sets_no_password(self) -> None:
        for error in (exceptions.FreeIPAError("ldap secret detail"), RuntimeError("ldap secret detail")):
            with self.subTest(error=type(error).__name__):
                ipa_client = self._ipa_client(stageuser_activate=Mock(side_effect=error))

                response = self._activate(ipa_client)

                self.assertEqual(response.status_code, 400)
                self.assertTrue(response.json()["errors"]["__all__"])
                self.assertNotContains(response, "secret detail", status_code=400)
                ipa_client.user_mod.assert_not_called()
                self.assertEqual(list(get_messages(response.wsgi_request)), [])

    def test_an_activated_account_whose_password_stays_expired_is_told_so(self) -> None:
        cases = (
            (exceptions.PWChangePolicyError("too simple"), "does not comply with policy"),
            (RuntimeError("replica down"), "an error occurred while setting your password"),
        )
        for error, expected in cases:
            with self.subTest(error=type(error).__name__):
                self.client = Client()
                ipa_client = self._ipa_client()

                response = self._activate(ipa_client, password_error=error)

                self.assertEqual(response.json(), {"ok": True})
                ipa_client.user_mod.assert_called_once_with(
                    "alice", o_userpassword=self._PASSWORD["password"], o_mail="alice@example.com"
                )
                [message] = [str(m) for m in get_messages(response.wsgi_request)]
                self.assertIn(expected, message)

    def test_an_activated_account_left_without_a_password_is_sent_to_the_password_reset(self) -> None:
        for error in (exceptions.FreeIPAError("ldap secret detail"), RuntimeError("ldap secret detail")):
            with self.subTest(error=type(error).__name__):
                self.client = Client()

                def _refuse_the_password(username: str, refusal: Exception = error, **kwargs: object) -> None:
                    if "o_userpassword" in kwargs:
                        raise refusal

                response = self._activate(self._ipa_client(user_mod=Mock(side_effect=_refuse_the_password)))

                # Trying again cannot work: the stage user is gone and the username is taken.
                self.assertEqual(response.json(), {"ok": True})
                self.assertEqual(
                    [str(m) for m in get_messages(response.wsgi_request)],
                    [
                        "Your account has been created, but your password could not be set. "
                        'Use "Forgot password?" to choose one.'
                    ],
                )

    def test_activation_with_an_invitation_that_is_gone_reports_no_problem(self) -> None:
        response = self._activate(
            self._ipa_client(),
            token_payload={"u": "alice", "e": "alice@example.com", "i": "no-longer-there"},
        )

        self.assertEqual(response.json(), {"ok": True})
        self.assertEqual(len(list(get_messages(response.wsgi_request))), 1)

    def test_activation_reads_freeipa_answers_of_other_shapes(self) -> None:
        token = make_registration_activation_token({"u": "alice", "e": "alice@example.com"})
        cases = (
            ("address not in a list", {"result": {"uid": ["alice"], "mail": "alice@example.com"}}, 200),
            ("no entry in the answer", {"result": None}, 404),
            ("not a mapping", [], 404),
        )
        for label, answer, expected_status in cases:
            with self.subTest(label):
                ipa_client = self._ipa_client(stageuser_show=Mock(return_value=answer))
                with patch("core.views_registration.FreeIPAUser.get_client", autospec=True, return_value=ipa_client):
                    response = self.client.get(f'{reverse("api-register-activate")}?token={token}')

                self.assertEqual(response.status_code, expected_status)
