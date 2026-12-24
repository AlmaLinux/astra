from collections.abc import Callable
from contextlib import AbstractContextManager
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from django.core.cache import cache
from django.test import Client, TestCase, override_settings
from django.urls import reverse
from python_freeipa import exceptions

from core.freeipa.agreement import FreeIPAFASAgreement


def _no_service_client() -> AbstractContextManager[MagicMock]:
    """Hand the (mocked) agreement RPCs a stand-in client so none logs in to the real FreeIPA server."""
    return patch("core.freeipa.agreement.FreeIPAFASAgreement.get_client", return_value=object())


def _no_such_agreement() -> AbstractContextManager[MagicMock]:
    """FreeIPA answers every `fasagreement_show` with NotFound; the mock counts the lookups."""
    return patch(
        "core.freeipa.agreement.FreeIPAFASAgreement._rpc",
        autospec=True,
        side_effect=exceptions.NotFound("no such agreement", 404),
    )


@override_settings(TRUSTED_PROXY_HOPS=0, AUTH_RATE_LIMIT_FREEIPA_CLIENT_LIMIT=3)
class AnonymousFreeIPAClientBudgetTests(TestCase):
    """Every anonymous route that costs FreeIPA work draws on one budget per client.

    The routes' own throttles are keyed on values the client chooses (username, identifier, cn),
    so rotating them used to buy unlimited FreeIPA round trips.
    """

    def setUp(self) -> None:
        super().setUp()
        cache.clear()
        self.enterContext(_no_service_client())

    def _assert_fourth_distinct_request_is_refused(self, send: Callable[[Client, int], int], freeipa_calls: object) -> None:
        client = Client()
        statuses = [send(client, index) for index in range(4)]

        self.assertEqual(statuses[-1], 429, msg=statuses)
        self.assertNotIn(429, statuses[:-1])
        self.assertEqual(freeipa_calls.call_count, 3)  # type: ignore[attr-defined]

    def test_login_with_rotating_usernames(self) -> None:
        with patch(
            "core.freeipa.auth_backend.get_freeipa_client",
            autospec=True,
            side_effect=exceptions.InvalidSessionPassword("bad", 401),
        ) as freeipa_login:
            self._assert_fourth_distinct_request_is_refused(
                lambda client, index: client.post(
                    reverse("login"), data={"username": f"user{index}", "password": "guess"}
                ).status_code,
                freeipa_login,
            )

    def test_password_reset_request_with_rotating_identifiers(self) -> None:
        with patch("core.views_auth.find_user_for_password_reset", autospec=True, return_value=None) as lookup:
            self._assert_fourth_distinct_request_is_refused(
                lambda client, index: client.post(
                    reverse("api-password-reset-request"), data={"username_or_email": f"user{index}"}
                ).status_code,
                lookup,
            )

    def test_otp_sync_with_rotating_usernames(self) -> None:
        with patch("core.views_auth.requests.Session", autospec=True) as session_class:
            session_class.return_value.post.return_value = SimpleNamespace(ok=False, text="Token sync rejected")
            self._assert_fourth_distinct_request_is_refused(
                lambda client, index: client.post(
                    reverse("api-otp-sync"),
                    data={
                        "username": f"user{index}",
                        "password": "guess",
                        "first_code": "123456",
                        "second_code": "654321",
                    },
                ).status_code,
                session_class.return_value.post,
            )

    def test_password_expired_with_rotating_usernames(self) -> None:
        new_password = "N3w-Correct-Horse-Battery"
        with (
            patch("core.forms_security.password_min_length", autospec=True, return_value=None),
            patch("core.views_auth.build_freeipa_client", autospec=True) as build_client,
        ):
            build_client.return_value.change_password.side_effect = exceptions.PWChangeInvalidPassword("bad", 400)
            self._assert_fourth_distinct_request_is_refused(
                lambda client, index: client.post(
                    reverse("api-password-expired"),
                    data={
                        "username": f"user{index}",
                        "current_password": "guess",
                        "new_password": new_password,
                        "confirm_new_password": new_password,
                    },
                ).status_code,
                build_client.return_value.change_password,
            )

    def test_registration_resend_with_rotating_usernames(self) -> None:
        with patch("core.views_registration._load_registration_stage_data", autospec=True, return_value=None) as lookup:
            self._assert_fourth_distinct_request_is_refused(
                lambda client, index: client.post(
                    f"{reverse('api-register-confirm')}?username=user{index}", data={"username": f"user{index}"}
                ).status_code,
                lookup,
            )

    def test_registration_activation_with_rotating_tokens(self) -> None:
        with (
            patch(
                "core.views_registration.read_registration_activation_token",
                autospec=True,
                return_value={"u": "alice", "e": "alice@example.com"},
            ),
            patch("core.views_registration._load_registration_stage_data", autospec=True, return_value=None) as lookup,
        ):
            self._assert_fourth_distinct_request_is_refused(
                lambda client, index: client.get(f"{reverse('api-register-activate')}?token=t{index}").status_code,
                lookup,
            )

    def test_agreement_pages_with_rotating_cns(self) -> None:
        with _no_such_agreement() as lookup:
            self._assert_fourth_distinct_request_is_refused(
                lambda client, index: client.get(reverse("agreement-detail", kwargs={"cn": f"cn{index}"})).status_code,
                lookup,
            )

    def test_sign_in_and_recovery_routes_draw_on_one_shared_budget(self) -> None:
        client = Client()
        with (
            patch(
                "core.freeipa.auth_backend.get_freeipa_client",
                autospec=True,
                side_effect=exceptions.InvalidSessionPassword("bad", 401),
            ),
            patch("core.views_auth.find_user_for_password_reset", autospec=True, return_value=None),
            patch("core.views_registration._load_registration_stage_data", autospec=True, return_value=None) as lookup,
        ):
            client.post(reverse("login"), data={"username": "alice", "password": "guess"})
            client.post(reverse("api-password-reset-request"), data={"username_or_email": "bob"})
            statuses = [
                client.post(
                    f"{reverse('api-register-confirm')}?username={name}", data={"username": name}
                ).status_code
                for name in ("user1", "user2")
            ]

        self.assertEqual(statuses, [200, 429])
        self.assertEqual(lookup.call_count, 1)

    def test_another_client_keeps_its_own_budget(self) -> None:
        with _no_such_agreement():
            for index in range(3):
                Client().get(reverse("agreement-detail", kwargs={"cn": f"cn{index}"}), REMOTE_ADDR="198.51.100.1")
            refused = Client().get(reverse("agreement-detail", kwargs={"cn": "x"}), REMOTE_ADDR="198.51.100.1")
            other = Client().get(reverse("agreement-detail", kwargs={"cn": "x"}), REMOTE_ADDR="198.51.100.2")

        self.assertEqual(refused.status_code, 429)
        self.assertEqual(other.status_code, 404)


@override_settings(TRUSTED_PROXY_HOPS=0, AUTH_RATE_LIMIT_FREEIPA_CLIENT_LIMIT=100, AUTH_RATE_LIMIT_FREEIPA_GLOBAL_LIMIT=2)
class AnonymousFreeIPAGlobalCeilingTests(TestCase):
    """A site-wide ceiling covers the cheap-to-deny routes, and never login."""

    def setUp(self) -> None:
        super().setUp()
        cache.clear()
        self.enterContext(_no_service_client())

    def test_agreement_pages_are_capped_across_clients(self) -> None:
        with _no_such_agreement() as lookup:
            statuses = [
                Client().get(reverse("agreement-detail", kwargs={"cn": f"cn{index}"}), REMOTE_ADDR=f"198.51.100.{index}").status_code
                for index in range(1, 4)
            ]

        self.assertEqual(statuses, [404, 404, 429])
        self.assertEqual(lookup.call_count, 2)

    def test_registration_resend_is_capped_across_clients(self) -> None:
        with patch("core.views_registration._load_registration_stage_data", autospec=True, return_value=None) as lookup:
            statuses = [
                Client()
                .post(
                    f"{reverse('api-register-confirm')}?username=user{index}",
                    data={"username": f"user{index}"},
                    REMOTE_ADDR=f"198.51.100.{index}",
                )
                .status_code
                for index in range(1, 4)
            ]

        self.assertEqual(statuses, [200, 200, 429])
        self.assertEqual(lookup.call_count, 2)

    def test_agreement_pages_cannot_spend_the_registration_resend_ceiling(self) -> None:
        with _no_such_agreement():
            for index in range(1, 4):
                Client().get(reverse("agreement-detail", kwargs={"cn": f"cn{index}"}), REMOTE_ADDR=f"198.51.100.{index}")
        with patch("core.views_registration._load_registration_stage_data", autospec=True, return_value=None):
            resend = Client().post(
                f"{reverse('api-register-confirm')}?username=user1", data={"username": "user1"}, REMOTE_ADDR="198.51.100.9"
            )

        self.assertEqual(resend.status_code, 200)

    @override_settings(AUTH_RATE_LIMIT_FREEIPA_CLIENT_LIMIT=1)
    def test_cached_agreement_views_do_not_spend_the_budgets_but_a_lookup_does(self) -> None:
        url = reverse("agreement-detail", kwargs={"cn": "coc"})
        data = {"cn": ["coc"], "description": ["Be nice"], "ipaenabledflag": ["TRUE"]}
        rpc = patch("core.freeipa.agreement.FreeIPAFASAgreement._rpc", autospec=True, return_value={"result": data})
        with rpc as show:
            statuses = [Client().get(url, REMOTE_ADDR="198.51.100.1").status_code for _ in range(5)]
            # The cold lookup spent the client's only charge; the cached views did not need one.
            other_cn = Client().get(
                reverse("agreement-detail", kwargs={"cn": "other"}), REMOTE_ADDR="198.51.100.1"
            ).status_code

        self.assertEqual(statuses, [200] * 5)
        self.assertEqual(other_cn, 429)
        self.assertEqual(show.call_count, 1)

    def test_login_is_never_capped_globally(self) -> None:
        with patch(
            "core.freeipa.auth_backend.get_freeipa_client",
            autospec=True,
            side_effect=exceptions.InvalidSessionPassword("bad", 401),
        ) as freeipa_login:
            statuses = [
                Client()
                .post(
                    reverse("login"),
                    data={"username": f"user{index}", "password": "guess"},
                    REMOTE_ADDR=f"198.51.100.{index}",
                )
                .status_code
                for index in range(1, 5)
            ]

        self.assertNotIn(429, statuses)
        self.assertEqual(freeipa_login.call_count, 4)


class AgreementLookupTests(TestCase):
    def setUp(self) -> None:
        super().setUp()
        cache.clear()
        self.enterContext(_no_service_client())

    def test_unknown_agreement_is_a_quiet_404_and_costs_one_freeipa_call(self) -> None:
        with patch(
            "core.freeipa.agreement.FreeIPAFASAgreement._rpc",
            autospec=True,
            side_effect=exceptions.NotFound("no such agreement", 404),
        ) as rpc:
            with self.assertNoLogs(level="ERROR"):
                first = self.client.get(reverse("agreement-detail", kwargs={"cn": "ghost"}))
                second = self.client.get(reverse("agreement-detail", kwargs={"cn": "ghost"}))

        self.assertEqual((first.status_code, second.status_code), (404, 404))
        self.assertEqual(rpc.call_count, 1)

    def test_agreement_created_after_a_miss_is_found_at_once(self) -> None:
        def rpc(_client: object, method: str, *_args: object, **_kwargs: object) -> dict[str, object]:
            if method == "fasagreement_add":
                return {"result": {}}
            if rpc.created:
                return {"result": {"cn": ["ghost"], "description": ["Hello"], "ipaenabledflag": ["TRUE"]}}
            raise exceptions.NotFound("no such agreement", 404)

        rpc.created = False  # type: ignore[attr-defined]
        with patch("core.freeipa.agreement.FreeIPAFASAgreement._rpc", autospec=True, side_effect=rpc):
            self.assertIsNone(FreeIPAFASAgreement.get("ghost"))
            rpc.created = True  # type: ignore[attr-defined]
            created = FreeIPAFASAgreement.create("ghost", description="Hello")

        self.assertEqual(created.description, "Hello")
