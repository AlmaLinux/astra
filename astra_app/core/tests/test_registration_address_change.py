"""Correcting a mistyped address: only the browser that registered may see or change it.

Everyone else must observe exactly the same for a pending, an active and an unknown username.
"""

import logging
import re
import traceback
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from typing import Any, override
from unittest.mock import patch
from urllib.parse import unquote

from django.conf import settings
from django.contrib.messages import get_messages
from django.core.cache import cache
from django.db import connections
from django.test import Client, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone
from python_freeipa import exceptions

from core.models import AccountInvitation, EmailAddressRule, RateLimitCounter
from core.tokens import read_registration_activation_token

_ADDRESS = "maximiliana@example.test"
_NEW_ADDRESS = "maxi.h@example.test"


@contextmanager
def _every_log_record() -> Iterator[list[logging.LogRecord]]:
    """Every record of every logger, where Sentry hooks in: most loggers here don't reach the root."""
    records: list[logging.LogRecord] = []
    original = logging.Logger.callHandlers

    def collect(logger: logging.Logger, record: logging.LogRecord) -> None:
        records.append(record)
        original(logger, record)

    with patch.object(logging.Logger, "callHandlers", collect):
        yield records


@contextmanager
def _registration_held(username: str) -> Iterator[None]:
    """Hold the registration's lock as another request would, on a connection of its own."""
    other = connections["default"].copy()
    try:
        with other.cursor() as cursor:
            cursor.execute("SELECT pg_advisory_lock(hashtextextended(%s, 0))", [f"registration:{username}"])
        yield
    finally:
        other.close()


class _Directory:
    """The FreeIPA calls registration makes, counted, over stage and active users."""

    current_host = "ipa.example.test"

    def __init__(self) -> None:
        self.stage: dict[str, dict[str, Any]] = {}
        self.active: set[str] = set()
        self.calls: list[str] = []
        self.mod_error: Exception | None = None
        # Active accounts made by activation: their address, and those switched off.
        self.account_mail: dict[str, str] = {}
        self.disabled: set[str] = set()
        # What `user_mod` raises, by the attribute written.
        self.user_mod_errors: dict[str, Exception] = {}
        # Runs as activation reaches FreeIPA, after whatever the app checked before it.
        self.before_activation: Callable[[str], None] | None = None

    def user_show(self, username: str, **kwargs: object) -> dict[str, object]:
        self.calls.append("user_show")
        if username in self.active:
            return {"result": {"uid": [username]}}
        raise exceptions.NotFound

    def group_show(self, name: str, **kwargs: object) -> dict[str, object]:
        self.calls.append("group_show")
        raise exceptions.NotFound

    def stageuser_add(self, username: str, **kwargs: Any) -> dict[str, object]:
        self.calls.append("stageuser_add")
        if username in self.stage:
            raise exceptions.DuplicateEntry("exists", 4002)
        self.stage[username] = {
            "uid": [username],
            "givenname": [kwargs["o_givenname"]],
            "sn": [kwargs["o_sn"]],
            "mail": [kwargs["o_mail"]],
            # The shape FreeIPA returns a DateTime attribute in.
            "fascreationtime": [{"__datetime__": kwargs["fascreationtime"]}],
        }
        return {"result": self.stage[username]}

    def stageuser_show(self, username: str, **kwargs: object) -> dict[str, object]:
        self.calls.append("stageuser_show")
        if username not in self.stage:
            raise exceptions.NotFound
        return {"result": self.stage[username]}

    def stageuser_mod(self, username: str, **kwargs: Any) -> dict[str, object]:
        self.calls.append("stageuser_mod")
        if self.mod_error is not None:
            raise self.mod_error
        self.stage[username]["mail"] = [kwargs["o_mail"]]
        return {"result": self.stage[username]}

    def stageuser_activate(self, username: str, **kwargs: object) -> dict[str, object]:
        self.calls.append("stageuser_activate")
        if self.before_activation is not None:
            self.before_activation(username)
        self.account_mail[username] = self.stage.pop(username)["mail"][0]
        self.active.add(username)
        return {}

    def user_mod(self, username: str, **kwargs: Any) -> dict[str, object]:
        for attribute in kwargs:
            if attribute in self.user_mod_errors:
                raise self.user_mod_errors[attribute]
        if "o_mail" in kwargs:
            self.account_mail[username] = kwargs["o_mail"]
        return {}

    def user_disable(self, username: str, **kwargs: object) -> dict[str, object]:
        self.disabled.add(username)
        return {}

    def pwpolicy_show(self, **kwargs: object) -> dict[str, object]:
        return {"result": {"krbpwdminlength": ["12"]}}


@override_settings(
    REGISTRATION_OPEN=True,
    AUTH_RATE_LIMIT_REGISTRATION_LIMIT=50,
    AUTH_RATE_LIMIT_REGISTRATION_RESEND_LIMIT=50,
    AUTH_RATE_LIMIT_REGISTRATION_ADDRESS_LIMIT=50,
    AUTH_RATE_LIMIT_VALIDATION_MAIL_LIMIT=50,
    AUTH_RATE_LIMIT_REGISTRATION_GLOBAL_LIMIT=50,
)
class _RegistrationTestCase(TestCase):
    @override
    def setUp(self) -> None:
        cache.clear()
        self.ipa = _Directory()
        for target, replacement in (
            ("core.views_registration.FreeIPAUser.get_client", self.ipa),
            ("core.views_registration.build_freeipa_client", None),
        ):
            patcher = patch(target, return_value=replacement)
            patcher.start()
            self.addCleanup(patcher.stop)
        patcher = patch("core.views_registration.queue_templated_email")
        self.mail = patcher.start()
        self.addCleanup(patcher.stop)

    def _register(self, client: Client, username: str = "maxi-hohenstein", email: str = _ADDRESS) -> None:
        response = client.post(
            reverse("api-register"),
            data={
                "username": username,
                "first_name": "Maxi",
                "last_name": "Hohenstein",
                "email": email,
                "over_16": "on",
            },
        )
        self.assertEqual(response.status_code, 200, response.content)

    def _status(self, client: Client, username: str = "maxi-hohenstein"):
        return client.get(f"{reverse('api-register-confirm')}?username={username}")

    def _change(self, client: Client, email: str = _NEW_ADDRESS, username: str = "maxi-hohenstein"):
        return client.post(f"{reverse('api-register-address')}?username={username}", data={"email": email})

    def _resend(self, client: Client, username: str = "maxi-hohenstein"):
        return client.post(f"{reverse('api-register-confirm')}?username={username}", data={"username": username})

    def _last_token(self) -> str:
        match = re.search(r"token=([^\s&]+)", self.mail.call_args.kwargs["context"]["activate_url"])
        assert match is not None
        return unquote(match.group(1))

    def _activate(self, token: str, client: Client | None = None, *, post: bool = False):
        url = f"{reverse('api-register-activate')}?token={token}"
        client = client or Client()
        if post:
            password = "correct-horse-battery-staple"
            return client.post(url, data={"password": password, "password_confirm": password})
        return client.get(url)

    def _counters(self) -> dict[str, int]:
        return {row.key: row.count for row in RateLimitCounter.objects.all()}


class RegisteringBrowserTests(_RegistrationTestCase):
    def test_shows_the_address_without_revealing_it_to_another_browser(self) -> None:
        self._register(self.client)

        self.assertEqual(self._status(self.client).json()["email"], _ADDRESS)
        other = self._status(Client())
        self.assertNotIn("email", other.json())
        self.assertNotContains(other, _ADDRESS)

    def test_changed_address_gets_the_only_link_that_works(self) -> None:
        self._register(self.client)
        old_token = self._last_token()
        created = self.ipa.stage["maxi-hohenstein"]["fascreationtime"]

        response = self._change(self.client)

        self.assertEqual(response.json(), {"ok": True})
        self.assertEqual(self.mail.call_args.kwargs["recipients"], [_NEW_ADDRESS])
        self.assertEqual(self._status(self.client).json()["email"], _NEW_ADDRESS)
        self.assertEqual(self._activate(old_token).status_code, 400)
        self.assertEqual(self._activate(self._last_token()).status_code, 200)
        # The registration's deadline stays where it was.
        self.assertEqual(self.ipa.stage["maxi-hohenstein"]["fascreationtime"], created)
        expires = read_registration_activation_token(self._last_token())["exp"]
        self.assertLessEqual(
            expires - int(timezone.now().timestamp()), settings.REGISTRATION_STAGE_USER_MAX_AGE_SECONDS
        )

    def test_same_address_is_sent_again_without_a_directory_write(self) -> None:
        self._register(self.client)

        self.assertEqual(self._change(self.client, _ADDRESS).status_code, 200)

        self.assertNotIn("stageuser_mod", self.ipa.calls)
        self.assertEqual(self.mail.call_count, 2)

    def test_the_new_link_keeps_the_invitation(self) -> None:
        invitation = AccountInvitation.objects.create(
            email=_ADDRESS, full_name="Maxi", note="", invited_by_username="committee"
        )
        self.client.get(f"{reverse('api-register')}?invite={invitation.invitation_token}")
        self._register(self.client)

        self._change(self.client)

        self.assertEqual(
            read_registration_activation_token(self._last_token())["i"], str(invitation.invitation_token)
        )

    def test_registration_gets_a_new_session_key(self) -> None:
        # A session planted in the browser must not receive the right to change the address.
        session = self.client.session
        session["planted"] = True
        session.save()
        planted_key = session.session_key

        self._register(self.client)

        self.assertNotEqual(self.client.session.session_key, planted_key)

    def test_a_later_registration_in_the_same_browser_replaces_the_earlier_one(self) -> None:
        self._register(self.client)
        self._register(self.client, username="second-account", email="second@example.test")

        self.assertNotIn("email", self._status(self.client).json())
        self.assertEqual(self._change(self.client).status_code, 403)
        self.assertEqual(self._change(self.client, username="second-account").status_code, 200)
        self.assertEqual(self.ipa.stage["maxi-hohenstein"]["mail"], [_ADDRESS])

    def test_a_session_that_no_longer_exists_changes_nothing(self) -> None:
        self._register(self.client)
        self.client.cookies.clear()

        self.assertNotIn("email", self._status(self.client).json())
        self.assertEqual(self._change(self.client).status_code, 403)

    def test_cannot_change_somebody_elses_later_registration_of_the_username(self) -> None:
        self._register(self.client)
        del self.ipa.stage["maxi-hohenstein"]
        later = timezone.now() + timezone.timedelta(hours=30)
        with patch("django.utils.timezone.now", return_value=later):
            self._register(Client(), email="stranger@example.test")
        # The first browser's session outlives the first registration.
        self.assertNotIn("email", self._status(self.client).json())

        self.mail.reset_mock()
        response = self._change(self.client)

        self.assertEqual(response.status_code, 403)
        self.assertEqual(self.ipa.stage["maxi-hohenstein"]["mail"], ["stranger@example.test"])
        self.mail.assert_not_called()

    def test_a_stage_user_without_a_creation_time_cannot_be_changed(self) -> None:
        self._register(self.client)
        del self.ipa.stage["maxi-hohenstein"]["fascreationtime"]

        self.assertNotIn("email", self._status(self.client).json())
        self.assertEqual(self._change(self.client).status_code, 403)

    def test_activation_ends_the_right_to_change(self) -> None:
        self._register(self.client)
        self.assertEqual(self._activate(self._last_token(), self.client, post=True).status_code, 200)

        self.ipa.calls.clear()
        self.assertNotIn("email", self._status(self.client).json())
        self.assertEqual(self._change(self.client).status_code, 403)
        self.assertEqual(self.ipa.calls, [])

    def test_activation_elsewhere_ends_the_right_to_change(self) -> None:
        self._register(self.client)
        self._activate(self._last_token(), post=True)

        self.assertNotIn("email", self._status(self.client).json())
        self.assertEqual(self._change(self.client).status_code, 403)
        self.assertNotIn("stageuser_mod", self.ipa.calls)

    def test_status_falls_back_to_the_ordinary_page_when_freeipa_fails(self) -> None:
        self._register(self.client)
        with patch.object(self.ipa, "stageuser_show", side_effect=exceptions.FreeIPAError("boom", 1)):
            response = self._status(self.client)

        self.assertEqual(response.status_code, 200)
        self.assertNotIn("email", response.json())


class AddressChangeRefusalTests(_RegistrationTestCase):
    def _assert_unchanged(self) -> None:
        self.assertEqual(self.ipa.stage["maxi-hohenstein"]["mail"], [_ADDRESS])
        self.assertEqual(self.mail.call_count, 1)

    def test_format_and_disposable_domains_are_checked(self) -> None:
        self._register(self.client)
        EmailAddressRule.objects.create(value="throwaway.test", action=EmailAddressRule.Action.block)

        for address in ("not-an-address", "me@throwaway.test"):
            with self.subTest(address=address):
                response = self._change(self.client, address)
                self.assertEqual(response.status_code, 400)
                self.assertIn("email", response.json()["errors"])
                self.assertNotIn("stageuser_mod", self.ipa.calls)
        self._assert_unchanged()

    def test_closing_registration_also_closes_the_address_change(self) -> None:
        self._register(self.client)

        with override_settings(REGISTRATION_OPEN=False):
            response = self._change(self.client)

        self.assertEqual(response.status_code, 403)
        self._assert_unchanged()

    def test_each_limit_refuses_before_the_directory_is_written(self) -> None:
        for setting in (
            "AUTH_RATE_LIMIT_REGISTRATION_LIMIT",
            "AUTH_RATE_LIMIT_REGISTRATION_ADDRESS_LIMIT",
            "AUTH_RATE_LIMIT_VALIDATION_MAIL_LIMIT",
            "AUTH_RATE_LIMIT_REGISTRATION_GLOBAL_LIMIT",
        ):
            with self.subTest(setting=setting):
                RateLimitCounter.objects.all().delete()
                self.ipa.stage.clear()
                self.mail.reset_mock()
                client = Client()
                with override_settings(**{setting: 1}):
                    self._register(client)
                    if setting in {"AUTH_RATE_LIMIT_VALIDATION_MAIL_LIMIT", "AUTH_RATE_LIMIT_REGISTRATION_ADDRESS_LIMIT"}:
                        # One change fits these: they are keyed on the new address and on changes.
                        self.assertEqual(self._change(client, _NEW_ADDRESS).status_code, 200)
                        self.ipa.stage["maxi-hohenstein"]["mail"] = [_ADDRESS]
                        self.mail.reset_mock()
                        self.ipa.calls.clear()
                        response = self._change(client, _NEW_ADDRESS)
                    else:
                        self.mail.reset_mock()
                        self.ipa.calls.clear()
                        response = self._change(client)

                self.assertEqual(response.status_code, 429)
                self.assertNotIn("stageuser_mod", self.ipa.calls)
                self.assertEqual(self.ipa.stage["maxi-hohenstein"]["mail"], [_ADDRESS])
                self.mail.assert_not_called()

    @override_settings(AUTH_RATE_LIMIT_REGISTRATION_RESEND_LIMIT=3, AUTH_RATE_LIMIT_REGISTRATION_ADDRESS_LIMIT=3)
    def test_corrections_and_a_strangers_resends_do_not_use_up_each_other(self) -> None:
        self._register(self.client)
        stranger = Client()
        self.assertEqual([self._resend(stranger).status_code for _ in range(4)], [200, 200, 200, 429])

        statuses = [self._change(self.client, f"maxi{number}@example.test").status_code for number in range(4)]

        self.assertEqual(statuses, [200, 200, 200, 429])
        self.assertEqual(self.ipa.stage["maxi-hohenstein"]["mail"], ["maxi2@example.test"])
        # A new registration of the name is another one, with its own corrections.
        del self.ipa.stage["maxi-hohenstein"]
        with patch("django.utils.timezone.now", return_value=timezone.now() + timezone.timedelta(minutes=5)):
            self._register(self.client)
        self.assertEqual(self._change(self.client).status_code, 200)

    @override_settings(AUTH_RATE_LIMIT_REGISTRATION_RESEND_LIMIT=1, AUTH_RATE_LIMIT_REGISTRATION_ADDRESS_LIMIT=3)
    def test_corrections_leave_the_resends_alone(self) -> None:
        self._register(self.client)
        self._change(self.client)

        self.assertEqual(self._resend(Client()).status_code, 200)

    @override_settings(AUTH_RATE_LIMIT_REGISTRATION_ADDRESS_LIMIT=1)
    def test_a_change_freeipa_refuses_does_not_count_as_a_correction(self) -> None:
        self._register(self.client)
        for error in (exceptions.DuplicateEntry("taken", 4002), exceptions.BadRequest("boom", 3000)):
            self.ipa.mod_error = error
            self.assertEqual(self._change(self.client).status_code, 400)
        self.ipa.mod_error = None

        self.assertEqual(self._change(self.client).status_code, 200)

    def test_an_invitee_changing_to_the_invited_address_skips_the_site_wide_cap(self) -> None:
        invitation = AccountInvitation.objects.create(
            email=_NEW_ADDRESS, full_name="Maxi", note="", invited_by_username="committee"
        )
        self.client.get(f"{reverse('api-register')}?invite={invitation.invitation_token}")
        with override_settings(AUTH_RATE_LIMIT_REGISTRATION_GLOBAL_LIMIT=1):
            self._register(self.client)
            self.assertEqual(self._change(self.client).status_code, 200)

    def test_a_refusal_by_freeipa_keeps_the_old_address_and_gives_the_mail_budgets_back(self) -> None:
        self._register(self.client)
        for error, expected in (
            (exceptions.DuplicateEntry("taken", 4002), f"The email address '{_NEW_ADDRESS}' is already taken."),
            (exceptions.ValidationError("invalid 'email': no", 3009), "invalid 'email': no"),
            (exceptions.FreeIPAError("boom", 1), None),
        ):
            with self.subTest(error=type(error).__name__):
                self.ipa.mod_error = error
                before = self._counters()

                response = self._change(self.client)

                self.assertEqual(response.status_code, 400)
                errors = sum(response.json()["errors"].values(), [])
                if expected is not None:
                    self.assertEqual(errors, [expected])
                self._assert_unchanged()
                # Attempts stay counted (client, cost, resends); nothing keyed on mail does.
                new_hits = {key for key, count in self._counters().items() if count > before.get(key, 0)}
                self.assertFalse([key for key in new_hits if "mail." in key or "registration_global" in key])

    def test_a_failed_change_logs_no_address_and_raises_no_error_event(self) -> None:
        self._register(self.client)
        failures = (
            exceptions.DuplicateEntry(f"{_NEW_ADDRESS} is taken", 4002),
            exceptions.ValidationError(f"invalid 'email': {_NEW_ADDRESS}", 3009),
            exceptions.FreeIPAError(f"refused {_NEW_ADDRESS}", 1),
            exceptions.BadRequest(f"cannot write {_NEW_ADDRESS}", 3000),
        )

        with _every_log_record() as records:
            for error in failures:
                self.ipa.mod_error = error
                self.assertEqual(self._change(self.client).status_code, 400)
            self.ipa.mod_error = None
            self.mail.side_effect = RuntimeError(f"cannot send to {_NEW_ADDRESS}")
            self.assertEqual(self._change(self.client).status_code, 502)

        self.assertTrue(records)
        for record in records:
            # The message, the traceback and every structured field, which Sentry receives too.
            shipped = f"{record.getMessage()} {vars(record)}"
            if record.exc_info:
                shipped += "".join(traceback.format_exception(*record.exc_info))
            self.assertNotIn(_NEW_ADDRESS, shipped)
            self.assertNotIn(_ADDRESS, shipped)
            # An error becomes a Sentry event, which carries the request body with the address.
            self.assertLess(record.levelno, logging.ERROR, record.getMessage())

    def test_a_failed_lookup_raises_no_error_event(self) -> None:
        self._register(self.client)

        with (
            _every_log_record() as records,
            patch.object(self.ipa, "stageuser_show", side_effect=exceptions.FreeIPAError("boom", 1)),
        ):
            self.assertEqual(self._change(self.client).status_code, 503)

        # The retry wrapper's own record is left to it.
        errors = [r for r in records if r.name in {"core.views_registration", "django.request"} and r.levelno >= logging.ERROR]
        self.assertEqual([r.getMessage() for r in errors], [])

    def test_freeipa_saying_nothing_changed_still_sends_the_link(self) -> None:
        self._register(self.client)
        self.ipa.mod_error = exceptions.BadRequest("no modifications to be performed", 4202)

        self.assertEqual(self._change(self.client).status_code, 200)
        self.assertEqual(self.mail.call_count, 2)

    def test_a_change_waits_its_turn_behind_an_activation(self) -> None:
        self._register(self.client)
        token = self._last_token()
        before = self._counters()

        with _registration_held("maxi-hohenstein"):
            change = self._change(self.client)
            activation = self._activate(token, post=True)

        self.assertEqual((change.status_code, activation.status_code), (409, 409))
        self.assertNotIn("stageuser_mod", self.ipa.calls)
        self.assertNotIn("stageuser_activate", self.ipa.calls)
        self.assertEqual(self.mail.call_count, 1)
        new_hits = {key for key, count in self._counters().items() if count > before.get(key, 0)}
        self.assertFalse([key for key in new_hits if "mail." in key or "registration_global" in key])
        # Nothing is left held.
        self.assertEqual(self._change(self.client).status_code, 200)


class ProvenAddressTests(_RegistrationTestCase):
    """An activated account gets the address whose link was opened, whatever happens meanwhile."""

    def _token_then_change_during_activation(self) -> str:
        self._register(self.client)
        token = self._last_token()

        def change(username: str) -> None:
            self.ipa.stage[username]["mail"] = ["stranger@example.test"]

        self.ipa.before_activation = change
        return token

    def test_the_account_gets_the_address_of_the_link(self) -> None:
        token = self._token_then_change_during_activation()

        self.assertEqual(self._activate(token, post=True).status_code, 200)

        self.assertEqual(self.ipa.account_mail["maxi-hohenstein"], _ADDRESS)
        self.assertEqual(self.ipa.disabled, set())

    def test_the_address_is_written_even_when_the_password_is_refused(self) -> None:
        token = self._token_then_change_during_activation()
        self.ipa.user_mod_errors["o_userpassword"] = exceptions.FreeIPAError("boom", 1)

        self.assertEqual(self._activate(token, post=True).status_code, 200)

        self.assertEqual(self.ipa.account_mail["maxi-hohenstein"], _ADDRESS)
        self.assertEqual(self.ipa.disabled, set())

    def test_an_account_whose_address_cannot_be_written_is_disabled(self) -> None:
        token = self._token_then_change_during_activation()
        self.ipa.user_mod_errors["o_mail"] = exceptions.FreeIPAError(f"refused {_ADDRESS}", 1)

        with _every_log_record() as records:
            response = self._activate(token, self.client, post=True)

        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.ipa.disabled, {"maxi-hohenstein"})
        warnings = [str(message) for message in get_messages(response.wsgi_request)]
        self.assertNotIn("Forgot password", " ".join(warnings))
        self.assertIn("contact support", " ".join(warnings))
        self.assertNotIn(_ADDRESS, " ".join(f"{r.getMessage()} {vars(r)}" for r in records))

    def test_an_address_freeipa_already_has_disables_nothing(self) -> None:
        self._register(self.client)
        token = self._last_token()
        self.ipa.user_mod_errors["o_userpassword"] = exceptions.FreeIPAError("boom", 1)
        self.ipa.user_mod_errors["o_mail"] = exceptions.BadRequest("no modifications to be performed", 4202)

        self.assertEqual(self._activate(token, post=True).status_code, 200)

        self.assertEqual(self.ipa.disabled, set())

    def test_opening_the_first_link_after_a_correction_is_ordinary(self) -> None:
        self._register(self.client)
        old_token = self._last_token()
        self._change(self.client)

        with _every_log_record() as records:
            self.assertEqual(self._activate(old_token).status_code, 400)

        [mismatch] = [r for r in records if r.name == "core.views_registration"]
        self.assertEqual(mismatch.levelno, logging.INFO)
        self.assertIn("maxi-hohenstein", mismatch.getMessage())
        self.assertNotIn("@", mismatch.getMessage())


class OutsiderTests(_RegistrationTestCase):
    """What a browser without the right to change can observe for each kind of username."""

    USERNAMES = ("pending-person", "active-person", "unknown-person")

    @override
    def setUp(self) -> None:
        super().setUp()
        self._register(Client(), username="pending-person", email="pending@example.test")
        self.ipa.active.add("active-person")

    def _observe(self, call, client_factory) -> dict[str, tuple[object, ...]]:
        seen = {}
        for username in self.USERNAMES:
            client = client_factory()
            self.ipa.calls.clear()
            self.mail.reset_mock()
            before = self._counters()
            response = call(client, username)
            after = self._counters()
            seen[username] = (
                response.status_code,
                response.content.decode().replace(username, "NAME"),
                {key: value for key, value in response.headers.items() if key != "Content-Length"},
                sorted(response.cookies),
                [str(message) for message in get_messages(response.wsgi_request)],
                list(self.ipa.calls),
                self.mail.call_count,
                # The rows touched, by scope: the keys differ per username by design.
                sorted(key.split(":")[2] for key, count in after.items() if count != before.get(key, 0)),
            )
        return seen

    def _browsers(self):
        """A fresh browser, and one that may change a registration of its own."""
        yield "fresh", Client

        def own_registration() -> Client:
            client = Client()
            self.ipa.stage.pop("own-account", None)
            self._register(client, username="own-account", email="own@example.test")
            return client

        yield "registered another", own_registration

    def test_status_is_identical_and_costs_nothing(self) -> None:
        for name, factory in self._browsers():
            with self.subTest(browser=name):
                seen = self._observe(self._status, factory)
                self.assertEqual(seen["pending-person"], seen["unknown-person"])
                self.assertEqual(seen["active-person"], seen["unknown-person"])
                self.assertEqual(seen["unknown-person"][5:], ([], 0, []))

    def test_address_change_is_refused_identically_and_costs_nothing(self) -> None:
        for name, factory in self._browsers():
            with self.subTest(browser=name):
                seen = self._observe(lambda client, username: self._change(client, username=username), factory)
                self.assertEqual(seen["pending-person"], seen["unknown-person"])
                self.assertEqual(seen["active-person"], seen["unknown-person"])
                self.assertEqual(seen["unknown-person"][0], 403)
                self.assertEqual(seen["unknown-person"][5:], ([], 0, []))

    def test_resend_answers_identically(self) -> None:
        seen = self._observe(self._resend, Client)

        # Only a pending registration has somewhere to send to, which shows in the mail and in the
        # budget of the address it goes to; the visitor sees neither.
        visible = {username: observed[:6] for username, observed in seen.items()}
        self.assertEqual(visible["pending-person"], visible["unknown-person"])
        self.assertEqual(visible["active-person"], visible["unknown-person"])
