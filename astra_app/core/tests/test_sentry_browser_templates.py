import datetime
from types import SimpleNamespace
from unittest.mock import patch

from django.conf import settings
from django.test import SimpleTestCase, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from core.context_processors import build_info
from core.freeipa.user import FreeIPAUser
from core.models import Election, MembershipRequest
from core.tests.utils_test_data import (
    ensure_membership_type,
    login_as_freeipa,
    make_freeipa_user,
    patch_freeipa_users,
)
from core.tokens import make_password_reset_token, make_registration_activation_token


class SentryBrowserContextTests(SimpleTestCase):
    @override_settings(
        SENTRY_DSN="https://public@example.ingest.sentry.io/1",
        SENTRY_ENVIRONMENT="staging",
        SENTRY_RELEASE="build-123",
        SENTRY_TRACES_SAMPLE_RATE=0.25,
        SENTRY_REPLAY_SESSION_SAMPLE_RATE=0.0,
        SENTRY_REPLAY_ON_ERROR_SAMPLE_RATE=0.0,
    )
    def test_build_info_exposes_sentry_browser_bundle_and_config(self) -> None:
        with patch("core.context_processors.sentry_sdk.get_traceparent", return_value="trace-parent"), patch(
            "core.context_processors.sentry_sdk.get_baggage",
            return_value="sentry-sample=value",
        ):
            context = build_info(SimpleNamespace())

        self.assertEqual(
            context["sentry_browser_bundle_src"],
            "src/entrypoints/sentryBrowser.ts",
        )
        self.assertEqual(
            context["sentry_browser_config"],
            {
                "dsn": "https://public@example.ingest.sentry.io/1",
                "environment": "staging",
                "release": "build-123",
                "sendDefaultPii": False,
                "tracesSampleRate": 0.25,
                "replaysSessionSampleRate": 0.0,
                "replaysOnErrorSampleRate": 0.0,
                "tunnel": "/_ci/envelope/",
            },
        )
        self.assertEqual(context["sentry_trace"], "trace-parent")
        self.assertEqual(context["sentry_baggage"], "sentry-sample=value")

    @override_settings(
        SENTRY_DSN="https://public@example.ingest.sentry.io/1",
        SENTRY_TRACES_SAMPLE_RATE=0.25,
        SENTRY_REPLAY_SESSION_SAMPLE_RATE=0.0,
        SENTRY_REPLAY_ON_ERROR_SAMPLE_RATE=0.0,
    )
    def test_build_info_browser_config_disables_default_pii(self) -> None:
        context = build_info(SimpleNamespace())

        config = context["sentry_browser_config"]

        assert config is not None
        self.assertIn("sendDefaultPii", config)
        self.assertFalse(config["sendDefaultPii"])

    @override_settings(
        SENTRY_DSN="https://public@example.ingest.sentry.io/1",
        SENTRY_REPLAY_SESSION_SAMPLE_RATE=0.0,
        SENTRY_REPLAY_ON_ERROR_SAMPLE_RATE=0.0,
    )
    def test_build_info_exposes_replay_sample_rates(self) -> None:
        context = build_info(SimpleNamespace())

        config = context["sentry_browser_config"]

        assert config is not None
        self.assertEqual(config["replaysSessionSampleRate"], 0.0)
        self.assertEqual(config["replaysOnErrorSampleRate"], 0.0)

    @override_settings(SENTRY_DSN="")
    def test_build_info_omits_sentry_browser_config_without_dsn(self) -> None:
        context = build_info(SimpleNamespace())

        self.assertEqual(context["sentry_browser_bundle_src"], "")
        self.assertIsNone(context["sentry_browser_config"])
        self.assertEqual(context["sentry_trace"], "")
        self.assertEqual(context["sentry_baggage"], "")


class SentryBrowserTemplateTests(TestCase):
    def _assert_rendered_page_disables_sentry_replay(self, response) -> None:
        self.assertContains(response, 'id="sentry-browser-config"')
        self.assertContains(response, "window.Sentry && window.Sentry.init")
        self.assertNotContains(response, "window.Sentry.replayIntegration")

    @override_settings(
        SENTRY_DSN="https://public@example.ingest.sentry.io/1",
        SENTRY_ENVIRONMENT="staging",
        SENTRY_RELEASE="build-123",
        SENTRY_TRACES_SAMPLE_RATE=0.25,
        SENTRY_REPLAY_SESSION_SAMPLE_RATE=0.0,
        SENTRY_REPLAY_ON_ERROR_SAMPLE_RATE=0.0,
    )
    def test_groups_page_includes_sentry_browser_bundle_and_tunnel_config(self) -> None:
        username = "admin"
        login_as_freeipa(self.client, username)

        freeipa_user = FreeIPAUser(
            username,
            {
                "uid": [username],
                "givenname": ["A"],
                "sn": ["Dmin"],
                "mail": ["admin@example.com"],
            },
        )

        with patch_freeipa_users(freeipa_user), patch(
            "core.context_processors.sentry_sdk.get_traceparent",
            return_value="trace-parent",
        ), patch(
            "core.context_processors.sentry_sdk.get_baggage",
            return_value="sentry-sample=value",
        ):
            response = self.client.get("/groups/")

        self.assertEqual(response.status_code, 200)
        self.assertContains(
            response,
            'src="http://localhost:5173/src/entrypoints/sentryBrowser.ts"',
        )
        self.assertContains(response, 'id="sentry-browser-config"')
        self.assertContains(response, '<meta name="sentry-trace" content="trace-parent">', html=True)
        self.assertContains(response, '<meta name="baggage" content="sentry-sample=value">', html=True)
        self.assertContains(response, "window.Sentry && window.Sentry.init")
        self.assertContains(response, "window.Sentry.feedbackIntegration")
        self.assertContains(response, "window.Sentry.replayIntegration")
        self.assertContains(response, "window.Sentry.browserSessionIntegration")
        self.assertContains(response, "beforeSend: window.astraScrubSentryEvent")
        self.assertContains(response, "beforeSendTransaction: window.astraScrubSentryEvent")
        self.assertContains(response, "maskAllText: false")
        self.assertContains(response, "maskAllInputs: true")
        self.assertContains(response, "blockAllMedia: false")
        self.assertContains(response, '"environment": "staging"')
        self.assertContains(response, '"release": "build-123"')
        self.assertContains(response, '"sendDefaultPii": false')
        self.assertContains(response, '"tracesSampleRate": 0.25')
        self.assertContains(response, '"replaysSessionSampleRate": 0.0')
        self.assertContains(response, '"replaysOnErrorSampleRate": 0.0')
        self.assertContains(response, '"tunnel": "/_ci/envelope/"')
        self.assertContains(response, 'data-sentry-feedback-link=""')
        self.assertContains(response, '>Contact Support<', html=False)
        self.assertContains(response, 'href="mailto:astra@almalinux.org"', html=False)
        self.assertNotContains(response, '>Support<', html=False)
        self.assertNotContains(response, 'Report a bug')

    @override_settings(
        SENTRY_DSN="https://public@example.ingest.sentry.io/1",
        SENTRY_REPLAY_SESSION_SAMPLE_RATE=0.0,
        SENTRY_REPLAY_ON_ERROR_SAMPLE_RATE=0.0,
    )
    def test_login_page_disables_sentry_capture_and_replay(self) -> None:
        response = self.client.get("/login/")

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "window.Sentry.feedbackIntegration")
        self.assertNotContains(response, "window.Sentry.replayIntegration")

    @override_settings(
        SENTRY_DSN="https://public@example.ingest.sentry.io/1",
        SENTRY_REPLAY_SESSION_SAMPLE_RATE=0.0,
        SENTRY_REPLAY_ON_ERROR_SAMPLE_RATE=0.0,
    )
    def test_sentry_browser_init_denies_browser_extension_frames(self) -> None:
        """Extension scripts injected into our pages trip the global onerror handler."""
        response = self.client.get("/login/")

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "denyUrls:")
        for pattern in (
            r"/^chrome-extension:\/\//i",
            r"/^moz-extension:\/\//i",
            r"/^safari-(web-)?extension:\/\//i",
            r"/^chrome:\/\//i",
            r"/^resource:\/\//i",
        ):
            self.assertContains(response, pattern)

    @override_settings(
        SENTRY_DSN="https://public@example.ingest.sentry.io/1",
        SENTRY_REPLAY_SESSION_SAMPLE_RATE=0.0,
        SENTRY_REPLAY_ON_ERROR_SAMPLE_RATE=0.0,
    )
    def test_settings_security_shell_runtime_disables_sentry_replay(self) -> None:
        login_as_freeipa(self.client, "alice")
        otp_client = SimpleNamespace(otptoken_find=lambda **_kwargs: {"result": []})
        fake_user = SimpleNamespace(
            username="alice",
            email="alice@example.org",
            is_authenticated=True,
            groups_list=[],
            _user_data={
                "givenname": ["Alice"],
                "sn": ["User"],
                "cn": ["Alice User"],
                "mail": ["alice@example.org"],
                "fasstatusnote": ["US"],
            },
        )

        with (
            patch("core.views_settings._get_full_user", autospec=True, return_value=fake_user),
            patch("core.views_settings.has_enabled_agreements", autospec=True, return_value=False),
            patch("core.views_settings._get_freeipa_client", autospec=True, return_value=otp_client),
        ):
            response = self.client.get("/settings/?tab=security")

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'data-settings-root=""')
        self._assert_rendered_page_disables_sentry_replay(response)

    @override_settings(
        SENTRY_DSN="https://public@example.ingest.sentry.io/1",
        SENTRY_REPLAY_SESSION_SAMPLE_RATE=0.0,
        SENTRY_REPLAY_ON_ERROR_SAMPLE_RATE=0.0,
    )
    def test_otp_sync_runtime_disables_sentry_replay(self) -> None:
        response = self.client.get("/otp/sync/")

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'data-auth-recovery-otp-sync-root=""')
        self._assert_rendered_page_disables_sentry_replay(response)

    @override_settings(
        SENTRY_DSN="https://public@example.ingest.sentry.io/1",
        SENTRY_REPLAY_SESSION_SAMPLE_RATE=0.0,
        SENTRY_REPLAY_ON_ERROR_SAMPLE_RATE=0.0,
    )
    def test_election_vote_runtime_disables_sentry_replay(self) -> None:
        login_as_freeipa(self.client, "voter")

        now = timezone.now()
        election = Election.objects.create(
            name="Board election",
            description="",
            start_datetime=now - datetime.timedelta(days=1),
            end_datetime=now + datetime.timedelta(days=1),
            number_of_seats=1,
            status=Election.Status.open,
        )
        voter = FreeIPAUser("voter", {"uid": ["voter"], "memberof_group": []})

        with (
            patch_freeipa_users(voter),
            patch("core.views_elections.vote.block_action_without_coc", return_value=None),
        ):
            response = self.client.get(f"/elections/{election.id}/vote/")

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "data-election-vote-root")
        self._assert_rendered_page_disables_sentry_replay(response)

    @override_settings(
        SENTRY_DSN="https://public@example.ingest.sentry.io/1",
        SENTRY_REPLAY_SESSION_SAMPLE_RATE=0.0,
        SENTRY_REPLAY_ON_ERROR_SAMPLE_RATE=0.0,
    )
    def test_password_reset_request_runtime_disables_sentry_replay(self) -> None:
        response = self.client.get("/password-reset/")

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'data-auth-recovery-password-reset-root=""')
        self._assert_rendered_page_disables_sentry_replay(response)

    @override_settings(DEFAULT_FROM_EMAIL="Astra Support <support-test@example.com>")
    def test_login_page_support_link_omits_mailto_email_for_anonymous_user(self) -> None:
        response = self.client.get("/login/")

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'data-sentry-feedback-footer=""')
        self.assertContains(response, 'data-sentry-feedback-hidden="true"')
        self.assertContains(response, 'data-sentry-feedback-link=""')
        self.assertContains(response, '>Contact Support<', html=False)
        self.assertNotContains(response, 'href="mailto:support-test@example.com"', html=False)
        self.assertNotContains(response, 'support-test@example.com')
        self.assertNotContains(response, 'btn btn-link', html=False)


@override_settings(
    SENTRY_DSN="https://public@example.ingest.sentry.io/1",
    SENTRY_REPLAY_SESSION_SAMPLE_RATE=0.0,
    SENTRY_REPLAY_ON_ERROR_SAMPLE_RATE=0.0,
)
class SentryReplayPagesRenderedTests(TestCase):
    """Pages where people type secrets must not load session replay; the membership pages keep it."""

    def _assert_replay_disabled(self, response) -> None:
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'id="sentry-browser-config"')
        self.assertNotContains(response, "window.Sentry.replayIntegration")

    def _assert_replay_kept(self, response) -> None:
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "window.Sentry.replayIntegration")

    def test_register_page_disables_replay(self) -> None:
        self._assert_replay_disabled(self.client.get("/register/"))

    def test_register_activate_page_disables_replay(self) -> None:
        token = make_registration_activation_token({"u": "alice", "e": "alice@example.com"})
        ipa_client = SimpleNamespace(
            stageuser_show=lambda *args, **kwargs: {"result": {"uid": ["alice"], "mail": ["alice@example.com"]}},
        )

        with patch("core.views_registration.FreeIPAUser.get_client", autospec=True, return_value=ipa_client):
            response = self.client.get(f'{reverse("register-activate")}?token={token}')

        self._assert_replay_disabled(response)

    def test_email_validation_page_disables_replay(self) -> None:
        login_as_freeipa(self.client, "alice")

        self._assert_replay_disabled(self.client.get(reverse("settings-email-validate")))

    def test_password_reset_confirm_page_disables_replay(self) -> None:
        token = make_password_reset_token({"u": "alice", "e": "alice@example.com", "lpc": ""})
        current_user = SimpleNamespace(
            username="alice",
            email="alice@example.com",
            last_password_change="",
            first_name="Alice",
            last_name="User",
            full_name="Alice User",
            is_superuser=False,
        )
        otp_lookup_client = SimpleNamespace(otptoken_find=lambda **_kwargs: {"result": []})

        with (
            patch("core.views_auth.find_user_for_password_reset", autospec=True, return_value=current_user),
            patch("core.views_auth.FreeIPAUser.get_client", autospec=True, return_value=otp_lookup_client),
        ):
            response = self.client.get(f'{reverse("password-reset-confirm")}?token={token}')

        self._assert_replay_disabled(response)

    def test_password_expired_page_disables_replay(self) -> None:
        self._assert_replay_disabled(self.client.get(reverse("password-expired")))

    def test_user_profile_page_keeps_replay(self) -> None:
        login_as_freeipa(self.client, "alice")

        self._assert_replay_kept(self.client.get("/user/alice/"))

    def test_membership_request_page_keeps_replay(self) -> None:
        ensure_membership_type("individual")
        alice = FreeIPAUser("alice", {"uid": ["alice"], "mail": ["alice@example.com"], "memberof_group": [], "c": ["US"]})
        login_as_freeipa(self.client, "alice")

        with (
            patch_freeipa_users(alice),
            patch("core.views_membership.user.block_action_without_coc", return_value=None),
            patch("core.views_membership.user.block_action_without_country_code", return_value=None),
        ):
            response = self.client.get(reverse("membership-request"))

        self._assert_replay_kept(response)

    def test_membership_request_detail_page_keeps_replay(self) -> None:
        ensure_membership_type("individual")
        membership_request = MembershipRequest.objects.create(requested_username="alice", membership_type_id="individual")
        reviewer = make_freeipa_user(
            "reviewer", email="reviewer@example.com", groups=[settings.FREEIPA_MEMBERSHIP_COMMITTEE_GROUP],
        )
        alice = make_freeipa_user("alice", email="alice@example.com")
        login_as_freeipa(self.client, "reviewer")

        with patch_freeipa_users(reviewer, alice):
            response = self.client.get(reverse("membership-request-detail", args=[membership_request.pk]))

        self._assert_replay_kept(response)

    def test_membership_audit_log_page_keeps_replay(self) -> None:
        reviewer = make_freeipa_user(
            "reviewer", email="reviewer@example.com", groups=[settings.FREEIPA_MEMBERSHIP_COMMITTEE_GROUP],
        )
        login_as_freeipa(self.client, "reviewer")

        with patch_freeipa_users(reviewer):
            response = self.client.get(reverse("membership-audit-log"))

        self._assert_replay_kept(response)
