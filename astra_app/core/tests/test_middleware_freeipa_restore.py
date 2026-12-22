
import logging
import re
import time
from types import SimpleNamespace
from typing import override
from unittest.mock import Mock, patch

import requests
from django.conf import settings
from django.contrib.auth.models import AnonymousUser
from django.contrib.sessions.middleware import SessionMiddleware
from django.core.cache import cache
from django.db import connection
from django.http import HttpResponse, HttpResponseRedirect
from django.test import Client, RequestFactory, TestCase, override_settings
from django.test.utils import CaptureQueriesContext
from django.utils import timezone
from django.utils.functional import SimpleLazyObject

from config.logging_context import get_request_log_context
from core.freeipa.auth_backend import (
    SESSION_CHECKED_AT_KEY,
    SESSION_CREDENTIAL_FINGERPRINT_KEY,
    SESSION_USERNAME_KEY,
)
from core.freeipa.circuit_breaker import freeipa_breaker
from core.freeipa.exceptions import FreeIPAUnavailableError
from core.freeipa.user import DegradedFreeIPAUser, FreeIPAUser
from core.freeipa.utils import _user_cache_key
from core.middleware import (
    FreeIPAAuthenticationMiddleware,
    FreeIPAUnavailableMiddleware,
    SentryRequestContextMiddleware,
    StructuredAccessLogMiddleware,
)
from core.tests.utils_test_data import login_as_freeipa, patch_freeipa_users
from core.views_utils import get_username


class FreeIPAMiddlewareRestoreTests(TestCase):
    def _add_session(self, request):
        # Attach a working session to the request.
        middleware = SessionMiddleware(lambda r: None)
        middleware.process_request(request)
        request.session.save()
        return request

    def _login_session(self, request, username: str, *, fingerprint: str | None = "") -> None:
        """Leave the session as a login would; `fingerprint=None` models a session from before fingerprints."""
        request.session[SESSION_USERNAME_KEY] = username
        request.session[SESSION_CHECKED_AT_KEY] = int(time.time())
        if fingerprint is not None:
            request.session[SESSION_CREDENTIAL_FINGERPRINT_KEY] = fingerprint
        request.session.save()

    def test_restores_freeipa_user_from_session_username(self):
        factory = RequestFactory()
        request = factory.get("/")
        self._add_session(request)
        self._login_session(request, "alice")

        fake_user = FreeIPAUser("alice", {"uid": ["alice"]})

        with patch("core.middleware.FreeIPAUser.get", autospec=True) as mocked_get:
            mocked_get.return_value = fake_user

            middleware = FreeIPAAuthenticationMiddleware(lambda req: req.user)
            user = middleware(request)

        self.assertTrue(getattr(user, "is_authenticated", False))
        self.assertEqual(getattr(user, "username", None), "alice")
        mocked_get.assert_called_once_with("alice")

    def _restore(self, request, freeipa_user):
        with patch("core.middleware.FreeIPAUser.get", autospec=True, return_value=freeipa_user):
            return FreeIPAAuthenticationMiddleware(lambda req: req.user)(request)

    def test_password_change_ends_session_stamped_with_old_fingerprint(self):
        request = self._add_session(RequestFactory().get("/"))
        self._login_session(request, "alice", fingerprint="20260101000000Z")
        changed = FreeIPAUser("alice", {"uid": ["alice"], "krbLastPwdChange": ["20260201000000Z"]})

        user = self._restore(request, changed)

        self.assertIsInstance(user, AnonymousUser)
        self.assertNotIn(SESSION_USERNAME_KEY, request.session)

    def test_session_without_fingerprint_is_ended(self):
        # Sessions issued before fingerprints existed must re-authenticate once.
        request = self._add_session(RequestFactory().get("/"))
        self._login_session(request, "alice", fingerprint=None)

        user = self._restore(request, FreeIPAUser("alice", {"uid": ["alice"]}))

        self.assertIsInstance(user, AnonymousUser)
        self.assertNotIn(SESSION_USERNAME_KEY, request.session)

    def test_matching_fingerprint_keeps_session_including_users_without_password_change_date(self):
        for stored, attrs in (("20260101000000Z", {"krbLastPwdChange": ["20260101000000Z"]}), ("", {})):
            with self.subTest(stored=stored):
                request = self._add_session(RequestFactory().get("/"))
                self._login_session(request, "alice", fingerprint=stored)

                user = self._restore(request, FreeIPAUser("alice", {"uid": ["alice"], **attrs}))

                self.assertEqual(user.username, "alice")
                self.assertEqual(request.session[SESSION_USERNAME_KEY], "alice")

    def test_password_set_after_session_started_without_one_ends_session(self):
        request = self._add_session(RequestFactory().get("/"))
        self._login_session(request, "alice", fingerprint="")
        changed = FreeIPAUser("alice", {"uid": ["alice"], "krbLastPwdChange": ["20260201000000Z"]})

        self.assertIsInstance(self._restore(request, changed), AnonymousUser)

    def test_locked_account_ends_session_but_ipa_false_string_does_not_lock(self):
        for nsaccountlock, authenticated in ((True, False), (["TRUE"], False), (["FALSE"], True), (["false"], True)):
            with self.subTest(nsaccountlock=nsaccountlock):
                request = self._add_session(RequestFactory().get("/"))
                self._login_session(request, "alice")

                user = self._restore(request, FreeIPAUser("alice", {"uid": ["alice"], "nsaccountlock": nsaccountlock}))

                self.assertEqual(user.is_authenticated, authenticated)

    def test_reading_the_user_while_logging_a_failed_lookup_does_not_repeat_the_lookup(self):
        # Sentry reads `request.user` for every error it records, including the one logged by the
        # lookup that is resolving `request.user`.
        request = self._add_session(RequestFactory().get("/"))
        self._login_session(request, "alice")
        seen_while_logging = []

        class ReadsRequestUser(logging.Handler):
            @override
            def emit(self, record: logging.LogRecord) -> None:
                # Bounded, so that a regression fails instead of recursing.
                if lookup.call_count < 3:
                    seen_while_logging.append(request.user.is_authenticated)

        handler = ReadsRequestUser()
        logger = logging.getLogger("core.backends")
        logger.addHandler(handler)
        self.addCleanup(logger.removeHandler, handler)

        with (
            patch("core.freeipa.user.FreeIPAUser.get_client", autospec=True),
            patch(
                "core.freeipa.user.FreeIPAUser._fetch_full_user", autospec=True, side_effect=ValueError("bad reply")
            ) as lookup,
            self.assertRaisesMessage(ValueError, "bad reply"),
        ):
            FreeIPAAuthenticationMiddleware(lambda req: req.user)(request)

        self.assertEqual(lookup.call_count, 1)
        self.assertEqual(set(seen_while_logging), {False})
        # The failure stays visible to later readers; the request must not turn anonymous.
        self.assertIsInstance(request.user, SimpleLazyObject)

    def test_freeipa_unavailable_keeps_degraded_user_without_ending_session(self):
        request = self._add_session(RequestFactory().get("/"))
        self._login_session(request, "alice")

        with patch("core.middleware.FreeIPAUser.get", autospec=True, side_effect=FreeIPAUnavailableError("down")):
            user = FreeIPAAuthenticationMiddleware(lambda req: req.user)(request)

        self.assertIsInstance(user, DegradedFreeIPAUser)
        self.assertEqual(request.session[SESSION_USERNAME_KEY], "alice")

    def test_user_lookup_timeout_keeps_degraded_user_instead_of_logging_the_user_out(self):
        request = self._add_session(RequestFactory().get("/"))
        self._login_session(request, "alice")
        client = Mock()
        client.user_show.side_effect = requests.exceptions.Timeout("read timed out")
        client.user_find.side_effect = requests.exceptions.Timeout("read timed out")

        with patch("core.freeipa.user.FreeIPAUser.get_client", autospec=True, return_value=client):
            user = FreeIPAAuthenticationMiddleware(lambda req: req.user)(request)

        self.assertIsInstance(user, DegradedFreeIPAUser)
        self.assertEqual(request.session[SESSION_USERNAME_KEY], "alice")

    def test_ended_session_is_rejected_by_api_and_redirected_by_pages(self):
        client = Client()
        login_as_freeipa(client, "alice", fingerprint="old")
        locked = FreeIPAUser("alice", {"uid": ["alice"], "nsaccountlock": ["TRUE"]})

        with patch_freeipa_users(locked):
            api_response = client.get("/api/v1/settings/detail", HTTP_ACCEPT="application/json")
        login_as_freeipa(client, "alice", fingerprint="old")
        with patch_freeipa_users(locked):
            page_response = client.get("/settings/")

        self.assertEqual(api_response.status_code, 403)
        self.assertEqual(page_response.status_code, 302)
        self.assertTrue(page_response["Location"].startswith("/login/"))

    def _service_read(self, lpc: str) -> dict[str, object]:
        return {"uid": ["alice"], "krbLastPwdChange": [lpc]}

    def test_session_restore_rereads_freeipa_when_cached_user_is_stale(self):
        # A password change made directly in FreeIPA must not wait for the full cache TTL.
        stale = self._service_read("20260101000000Z")
        cache.set(_user_cache_key("alice"), stale)
        request = self._add_session(RequestFactory().get("/"))
        self._login_session(request, "alice", fingerprint="20260101000000Z")

        with patch(
            "core.freeipa.user.with_freeipa_service_client_retry",
            return_value=self._service_read("20260201000000Z"),
        ) as mocked_read:
            user = FreeIPAAuthenticationMiddleware(lambda req: req.user)(request)

        self.assertIsInstance(user, AnonymousUser)
        mocked_read.assert_called_once()

    def test_session_stays_valid_after_a_batch_job_warms_the_user_from_an_older_directory_list(self):
        # The all-users list outlives a password change; warming must not put its old row over the fresh entry.
        old, new = "20260101000000Z", "20260201000000Z"
        cache.set("freeipa_users_all", [self._service_read(old)])
        cache.set(_user_cache_key("alice"), self._service_read(new))

        FreeIPAUser.warm_user_cache(["alice"])

        # Inside the freshness window the restore trusts the per-user entry instead of re-reading it.
        cache.set("astra:session-freshness:alice", True)
        request = self._add_session(RequestFactory().get("/"))
        self._login_session(request, "alice", fingerprint=new)
        user = FreeIPAAuthenticationMiddleware(lambda req: req.user)(request)

        self.assertEqual(user.username, "alice")

    def test_restore_inside_the_freshness_window_only_reads_the_cache(self):
        # DatabaseCache.add counts the whole cache table before every call, even when nothing is written.
        cache.set("astra:session-freshness:alice", True)
        cache.set(_user_cache_key("alice"), self._service_read("20260101000000Z"))
        request = self._add_session(RequestFactory().get("/"))
        self._login_session(request, "alice", fingerprint="20260101000000Z")

        with CaptureQueriesContext(connection) as queries:
            user = FreeIPAAuthenticationMiddleware(lambda req: req.user)(request)

        self.assertEqual(user.username, "alice")
        statements = [q["sql"] for q in queries.captured_queries]
        self.assertFalse([s for s in statements if "COUNT(*)" in s.upper()], statements)
        self.assertFalse([s for s in statements if s.lstrip().upper().startswith(("INSERT", "UPDATE", "DELETE"))])

    def test_session_restore_uses_cached_user_within_freshness_window(self):
        read = self._service_read("20260101000000Z")
        with patch("core.freeipa.user.with_freeipa_service_client_retry", return_value=read) as mocked_read:
            for _ in range(3):
                request = self._add_session(RequestFactory().get("/"))
                self._login_session(request, "alice", fingerprint="20260101000000Z")
                user = FreeIPAAuthenticationMiddleware(lambda req: req.user)(request)
                self.assertEqual(user.username, "alice")

        mocked_read.assert_called_once()

    def test_restores_anonymous_when_freeipa_user_missing(self):
        factory = RequestFactory()
        request = factory.get("/")
        self._add_session(request)
        request.session["_freeipa_username"] = "missing"
        request.session.save()

        with patch("core.middleware.FreeIPAUser.get", autospec=True) as mocked_get:
            mocked_get.return_value = None
            middleware = FreeIPAAuthenticationMiddleware(lambda req: req.user)
            user = middleware(request)

        self.assertIsInstance(user, AnonymousUser)
        mocked_get.assert_called_once_with("missing")

    def test_activates_and_deactivates_timezone_from_user_data(self):
        factory = RequestFactory()
        request = factory.get("/")
        self._add_session(request)
        self._login_session(request, "alice")

        fake_user = FreeIPAUser("alice", {"uid": ["alice"], "fasTimezone": ["Europe/Paris"]})

        observed = {}

        def get_response(req):
            observed["in_request_tz"] = timezone.get_current_timezone_name()
            return req.user

        before = timezone.get_current_timezone_name()
        with patch("core.middleware.FreeIPAUser.get", autospec=True) as mocked_get:
            mocked_get.return_value = fake_user
            middleware = FreeIPAAuthenticationMiddleware(get_response)
            user = middleware(request)

        after = timezone.get_current_timezone_name()

        self.assertEqual(getattr(user, "username", None), "alice")
        self.assertEqual(observed.get("in_request_tz"), "Europe/Paris")
        # Middleware should deactivate, restoring the previous timezone.
        self.assertEqual(after, before)

    def test_invalid_timezone_falls_back_to_utc(self):
        factory = RequestFactory()
        request = factory.get("/")
        self._add_session(request)
        self._login_session(request, "alice")

        fake_user = FreeIPAUser("alice", {"uid": ["alice"], "fasTimezone": ["Not/AZone"]})

        observed = {}

        def get_response(req):
            observed["in_request_tz"] = timezone.get_current_timezone_name()
            return req.user

        with patch("core.middleware.FreeIPAUser.get", autospec=True) as mocked_get:
            mocked_get.return_value = fake_user
            middleware = FreeIPAAuthenticationMiddleware(get_response)
            middleware(request)

        self.assertEqual(observed.get("in_request_tz"), "UTC")

    def test_does_not_call_freeipa_when_django_user_authenticated(self):
        factory = RequestFactory()
        request = factory.get("/")
        self._add_session(request)

        # Simulate Django already having an authenticated user.
        request.user = FreeIPAUser("already", {"uid": ["already"], "fasTimezone": ["UTC"]})

        with patch("core.middleware.FreeIPAUser.get", autospec=True) as mocked_get:
            middleware = FreeIPAAuthenticationMiddleware(lambda req: req.user)
            user = middleware(request)

        self.assertTrue(getattr(user, "is_authenticated", False))
        mocked_get.assert_not_called()

    def test_preserves_authenticated_user_and_still_applies_timezone(self):
        factory = RequestFactory()
        request = factory.get("/")
        self._add_session(request)

        request.user = FreeIPAUser("already", {"uid": ["already"], "fasTimezone": ["Europe/Paris"]})

        observed = {}

        def get_response(req):
            observed["in_request_tz"] = timezone.get_current_timezone_name()
            return req.user

        with patch("core.middleware.FreeIPAUser.get", autospec=True) as mocked_get:
            middleware = FreeIPAAuthenticationMiddleware(get_response)
            user = middleware(request)

        self.assertEqual(getattr(user, "username", None), "already")
        self.assertEqual(observed.get("in_request_tz"), "Europe/Paris")
        mocked_get.assert_not_called()

    def test_uses_degraded_user_when_circuit_open(self):
        factory = RequestFactory()
        request = factory.get("/")
        self._add_session(request)
        request.session["_freeipa_username"] = "alice"
        request.session[SESSION_CHECKED_AT_KEY] = int(time.time())
        request.session.save()

        freeipa_breaker.open()

        def get_response(req):
            return req.user

        with patch("core.middleware.FreeIPAUser.get", autospec=True) as mocked_get:
            with patch("core.middleware.timezone.activate", side_effect=AssertionError("timezone activated")):
                middleware = FreeIPAAuthenticationMiddleware(get_response)
                user = middleware(request)

        self.assertIsInstance(user, DegradedFreeIPAUser)
        mocked_get.assert_not_called()
        freeipa_breaker.reset()

    def test_outage_accepts_only_sessions_that_passed_a_check_within_the_freshness_window(self):
        for checked_at, expect_degraded in (
            (int(time.time()), True),
            (int(time.time()) - settings.SESSION_FRESHNESS_SECONDS - 60, False),
            (None, False),
        ):
            with self.subTest(checked_at=checked_at):
                request = self._add_session(RequestFactory().get("/"))
                self._login_session(request, "alice")
                if checked_at is None:
                    del request.session[SESSION_CHECKED_AT_KEY]
                else:
                    request.session[SESSION_CHECKED_AT_KEY] = checked_at
                request.session.save()

                for outage in ("breaker open", "lookup fails"):
                    # A fresh middleware pass for each way the outage shows up.
                    request.__dict__.pop("user", None)
                    if outage == "breaker open":
                        freeipa_breaker.open()
                        user = FreeIPAAuthenticationMiddleware(lambda req: req.user)(request)
                        freeipa_breaker.reset()
                    else:
                        with patch(
                            "core.middleware.FreeIPAUser.get", autospec=True, side_effect=FreeIPAUnavailableError("down")
                        ):
                            user = FreeIPAAuthenticationMiddleware(lambda req: req.user)(request)

                    self.assertEqual(isinstance(user, DegradedFreeIPAUser), expect_degraded, outage)
                    self.assertEqual(user.is_authenticated, expect_degraded, outage)

    def test_a_passed_check_renews_the_stamp_once_it_is_half_a_window_old(self):
        stale = int(time.time()) - settings.SESSION_FRESHNESS_SECONDS // 2 - 5
        request = self._add_session(RequestFactory().get("/"))
        self._login_session(request, "alice")
        request.session[SESSION_CHECKED_AT_KEY] = stale
        request.session.save()

        self._restore(request, FreeIPAUser("alice", {"uid": ["alice"]}))

        self.assertGreater(request.session[SESSION_CHECKED_AT_KEY], stale)

    def test_freeipa_unavailable_middleware_returns_503(self):
        factory = RequestFactory()
        request = factory.get("/user/alice/")

        middleware = FreeIPAUnavailableMiddleware(lambda _req: HttpResponse("ok"))
        with patch("core.middleware.logger.warning", autospec=True) as mocked_warning:
            response = middleware.process_exception(request, FreeIPAUnavailableError("open"))

        self.assertEqual(response.status_code, 503)
        self.assertIn(
            b"AlmaLinux Accounts is temporarily unavailable",
            response.content,
        )
        mocked_warning.assert_called_once()

        warning_kwargs = mocked_warning.call_args.kwargs
        self.assertEqual(warning_kwargs["extra"]["event"], "astra.freeipa.unavailable")
        self.assertEqual(warning_kwargs["extra"]["component"], "middleware")
        self.assertEqual(warning_kwargs["extra"]["outcome"], "error")
        self.assertEqual(warning_kwargs["extra"]["request_path"], "/user/alice/")
        self.assertEqual(warning_kwargs["extra"]["error_type"], "FreeIPAUnavailableError")
        self.assertEqual(warning_kwargs["extra"]["error_message"], "open")
        self.assertIn("open", warning_kwargs["extra"]["error_repr"])
        self.assertEqual(warning_kwargs["extra"]["error_args"], "('open',)")

    def test_avoids_evaluating_lazy_user_when_circuit_open(self):
        factory = RequestFactory()
        request = factory.get("/")
        self._add_session(request)
        request.session["_freeipa_username"] = "alice"
        request.session[SESSION_CHECKED_AT_KEY] = int(time.time())
        request.session.save()

        request.user = SimpleLazyObject(
            lambda: (_ for _ in ()).throw(FreeIPAUnavailableError("open"))
        )
        freeipa_breaker.open()

        middleware = FreeIPAAuthenticationMiddleware(lambda req: req.user)
        user = middleware(request)

        self.assertIsInstance(user, DegradedFreeIPAUser)
        freeipa_breaker.reset()

    def test_username_ssot_session_authoritative_across_layers_without_lazy_evaluation(self):
        factory = RequestFactory()
        request = factory.get("/")
        self._add_session(request)
        self._login_session(request, "alice")

        lazy_eval_count = {"count": 0}

        def _build_lazy_user():
            lazy_eval_count["count"] += 1
            return SimpleNamespace(is_authenticated=True, get_username=lambda: "bob", username="bob")

        request.user = SimpleLazyObject(_build_lazy_user)

        middleware = FreeIPAAuthenticationMiddleware(lambda req: HttpResponse("ok"))

        with (
            patch("core.middleware.set_current_viewer_username", autospec=True) as mocked_set_viewer,
            patch("core.middleware.FreeIPAUser.get", return_value=FreeIPAUser("alice", {"uid": ["alice"]})),
        ):
            response = middleware(request)

        self.assertEqual(response.status_code, 200)
        mocked_set_viewer.assert_called_once_with("alice")
        self.assertEqual(get_username(request), "alice")
        self.assertEqual(get_username(request, allow_user_fallback=False), "alice")
        self.assertEqual(lazy_eval_count["count"], 0)

    @override_settings(TRUSTED_PROXY_HOPS=1)
    def test_sentry_request_context_middleware_sets_user_and_tags(self):
        factory = RequestFactory()
        request = factory.get(
            "/organizations/",
            # The client sent the first entry itself; our proxy appended the real peer.
            HTTP_X_FORWARDED_FOR="198.18.0.9, 203.0.113.8",
            HTTP_X_REQUEST_ID="req-42",
        )
        request.user = SimpleNamespace(is_authenticated=True, username="alice")

        observed_context = {}

        def get_response(_req):
            observed_context.update(get_request_log_context() or {})
            return HttpResponse("ok")

        with patch("core.middleware.sentry_sdk.set_user", autospec=True) as mocked_set_user:
            with (
                patch("core.middleware.sentry_sdk.set_tag", autospec=True) as mocked_set_tag,
                patch("core.middleware.sentry_sdk.set_attribute", autospec=True) as mocked_set_attribute,
            ):
                middleware = SentryRequestContextMiddleware(get_response)
                response = middleware(request)

        self.assertEqual(response.status_code, 200)
        self.assertEqual(observed_context["client_ip"], "203.0.113.8")
        self.assertEqual(observed_context["user_id"], "alice")
        self.assertEqual(observed_context["request_id"], "req-42")
        self.assertEqual(observed_context["request_path"], "/organizations/")
        self.assertEqual(observed_context["request_method"], "GET")
        self.assertIsNone(get_request_log_context())

        mocked_set_user.assert_called_once_with({"id": "alice", "username": "alice"})
        # Traces have no tags, so without the attributes they could not be searched by address.
        for setter in (mocked_set_tag, mocked_set_attribute):
            setter.assert_any_call("client_ip", "203.0.113.8")
            setter.assert_any_call("request_id", "req-42")

    def test_sentry_request_context_middleware_clears_user_for_anonymous(self):
        factory = RequestFactory()
        request = factory.get("/login")
        request.user = AnonymousUser()

        with patch("core.middleware.sentry_sdk.set_user", autospec=True) as mocked_set_user:
            middleware = SentryRequestContextMiddleware(lambda _req: HttpResponse("ok"))
            response = middleware(request)

        self.assertEqual(response.status_code, 200)
        mocked_set_user.assert_called_once_with(None)

    def test_structured_access_log_middleware_logs_authenticated_request(self):
        factory = RequestFactory()
        request = factory.get(
            "/organizations/?q=alma",
            HTTP_X_REQUEST_ID="req-123",
            HTTP_USER_AGENT="pytest-agent",
            HTTP_REFERER="https://accounts.almalinux.org/",
            REMOTE_ADDR="198.51.100.14",
        )
        request.user = SimpleNamespace(is_authenticated=True, username="alice")

        with (
            patch("core.middleware.time.monotonic", side_effect=[10.0, 10.145], autospec=True),
            patch("core.middleware._format_access_log_timestamp", return_value="[14/Mar/2026:19:30:00 +0000]"),
            patch("core.middleware.access_logger.info", autospec=True) as mocked_info,
        ):
            middleware = StructuredAccessLogMiddleware(lambda _req: HttpResponse("ok", status=201))
            response = middleware(request)

        self.assertEqual(response.status_code, 201)
        mocked_info.assert_called_once()
        self.assertEqual(
            mocked_info.call_args.args[0],
            '%({x-forwarded-for}i)s %(l)s %(u)s %(t)s "%(r)s" %(s)s %(b)s "%(f)s" "%(a)s"',
        )
        atoms = mocked_info.call_args.args[1]
        self.assertEqual(
            mocked_info.call_args.args[0] % atoms,
            '198.51.100.14 - alice [14/Mar/2026:19:30:00 +0000] "GET /organizations/?q=alma HTTP/1.1" 201 2 "https://accounts.almalinux.org/" "pytest-agent"',
        )
        extra = mocked_info.call_args.kwargs["extra"]
        self.assertEqual(extra["event"], "astra.http.access")
        self.assertEqual(extra["component"], "http")
        self.assertEqual(extra["outcome"], "success")
        self.assertEqual(extra["http_status"], 201)
        self.assertEqual(extra["request_method"], "GET")
        self.assertEqual(extra["request_path"], "/organizations/")
        self.assertEqual(extra["request_query"], "q=alma")
        self.assertEqual(extra["duration_ms"], 145)
        self.assertEqual(extra["user_id"], "alice")
        self.assertEqual(extra["client_ip"], "198.51.100.14")
        self.assertEqual(extra["request_id"], "req-123")

    def test_structured_access_log_middleware_logs_exception_context(self):
        factory = RequestFactory()
        request = factory.get("/settings", HTTP_USER_AGENT="pytest-agent", REMOTE_ADDR="198.51.100.15")
        request.user = AnonymousUser()

        def _boom(_request):
            raise RuntimeError("middleware boom")

        with (
            patch("core.middleware.time.monotonic", side_effect=[20.0, 20.200], autospec=True),
            patch("core.middleware._format_access_log_timestamp", return_value="[14/Mar/2026:19:31:00 +0000]"),
            patch("core.middleware.access_logger.info", autospec=True) as mocked_info,
        ):
            middleware = StructuredAccessLogMiddleware(_boom)
            with self.assertRaises(RuntimeError):
                middleware(request)

        mocked_info.assert_called_once()
        self.assertEqual(
            mocked_info.call_args.args[0],
            '%({x-forwarded-for}i)s %(l)s %(u)s %(t)s "%(r)s" %(s)s %(b)s "%(f)s" "%(a)s"',
        )
        atoms = mocked_info.call_args.args[1]
        self.assertEqual(
            mocked_info.call_args.args[0] % atoms,
            '198.51.100.15 - - [14/Mar/2026:19:31:00 +0000] "GET /settings HTTP/1.1" 500 - "-" "pytest-agent"',
        )
        self.assertEqual(atoms["s"], 500)
        extra = mocked_info.call_args.kwargs["extra"]
        self.assertEqual(extra["http_status"], 500)
        self.assertEqual(extra["outcome"], "server_error")
        self.assertEqual(extra["error_type"], "RuntimeError")
        self.assertEqual(extra["error_message"], "middleware boom")

    def test_structured_access_log_middleware_redacts_password_reset_confirm_tokens(self):
        factory = RequestFactory()
        html_request = factory.get(
            "/password-reset/confirm/?token=secret-reset-token&foo=bar",
            HTTP_USER_AGENT="pytest-agent",
            REMOTE_ADDR="198.51.100.16",
        )
        html_request.user = AnonymousUser()

        with (
            patch(
                "core.middleware.time.monotonic",
                side_effect=[30.0, 30.05],
                autospec=True,
            ),
            patch(
                "core.middleware._format_access_log_timestamp",
                return_value="[14/Mar/2026:19:32:00 +0000]",
            ),
            patch("core.middleware.access_logger.info", autospec=True) as mocked_info,
        ):
            middleware = StructuredAccessLogMiddleware(lambda _req: HttpResponse("ok", status=200))
            middleware(html_request)

        self.assertEqual(mocked_info.call_count, 1)

        atoms = mocked_info.call_args.args[1]
        extra = mocked_info.call_args.kwargs["extra"]
        self.assertIn("token=[redacted]", atoms["r"])
        self.assertEqual(extra["request_query"], "token=[redacted]&foo=bar")
        self.assertNotIn("secret-reset-token", atoms["r"])
        self.assertNotIn("secret-reset-token", str(extra))

    def test_structured_access_log_middleware_redacts_settings_email_validation_tokens(self):
        factory = RequestFactory()
        html_request = factory.get(
            "/settings/emails/validate/?token=secret-settings-token&foo=bar",
            HTTP_USER_AGENT="pytest-agent",
            REMOTE_ADDR="198.51.100.18",
        )
        html_request.user = AnonymousUser()

        with (
            patch(
                "core.middleware.time.monotonic",
                side_effect=[40.0, 40.05],
                autospec=True,
            ),
            patch(
                "core.middleware._format_access_log_timestamp",
                return_value="[14/Mar/2026:19:33:00 +0000]",
            ),
            patch("core.middleware.access_logger.info", autospec=True) as mocked_info,
        ):
            middleware = StructuredAccessLogMiddleware(lambda _req: HttpResponse("ok", status=200))
            middleware(html_request)

        self.assertEqual(mocked_info.call_count, 1)

        atoms = mocked_info.call_args.args[1]
        extra = mocked_info.call_args.kwargs["extra"]
        self.assertIn("token=[redacted]", atoms["r"])
        self.assertEqual(extra["request_query"], "token=[redacted]&foo=bar")
        self.assertNotIn("secret-settings-token", atoms["r"])
        self.assertNotIn("secret-settings-token", str(extra))

    def test_structured_access_log_middleware_redacts_link_secrets_on_every_path(self):
        # Activation tokens, invitations and org claim links are bearer secrets wherever they appear,
        # including in the Referer of the page a user lands on next.
        request = RequestFactory().get(
            "/organizations/claim/claim-secret/?invite=invite-secret&foo=bar",
            HTTP_REFERER="https://accounts.example/register/activate/?token=activate-secret",
            HTTP_USER_AGENT="pytest-agent",
            REMOTE_ADDR="198.51.100.19",
        )
        request.user = AnonymousUser()

        with patch("core.middleware.access_logger.info", autospec=True) as mocked_info:
            StructuredAccessLogMiddleware(lambda _req: HttpResponse("ok", status=200))(request)

        logged = str(mocked_info.call_args)
        for secret in ("claim-secret", "invite-secret", "activate-secret"):
            with self.subTest(secret=secret):
                self.assertNotIn(secret, logged)
        self.assertIn("/organizations/claim/[redacted]/", mocked_info.call_args.args[1]["r"])
        self.assertEqual(mocked_info.call_args.kwargs["extra"]["request_query"], "invite=[redacted]&foo=bar")

    def test_structured_access_log_middleware_redacts_ballot_receipt_of_old_emailed_links(self):
        request = RequestFactory().get(
            "/elections/ballot/verify/?receipt=receipt-secret",
            REMOTE_ADDR="198.51.100.20",
        )
        request.user = AnonymousUser()

        with patch("core.middleware.access_logger.info", autospec=True) as mocked_info:
            StructuredAccessLogMiddleware(lambda _req: HttpResponse("ok", status=200))(request)

        self.assertNotIn("receipt-secret", str(mocked_info.call_args))
        self.assertEqual(mocked_info.call_args.kwargs["extra"]["request_query"], "receipt=[redacted]")

    def test_structured_access_log_middleware_redacts_secrets_in_url_encoded_next(self):
        # The login redirect carries the original URL percent-encoded in `next`, and the follow-up
        # request to /login/ (and its Referer) is logged like any other.
        encoded_next = "%2Fsettings%2Femails%2Fvalidate%2F%3Fstatus%3Dx%26token%3Dnext-token%26invite%3Dnext-invite"
        request = RequestFactory().get(
            f"/login/?next={encoded_next}",
            HTTP_REFERER=f"https://accounts.example/login/?next={encoded_next}",
            REMOTE_ADDR="198.51.100.21",
        )
        request.user = AnonymousUser()

        with patch("core.middleware.access_logger.info", autospec=True) as mocked_info:
            StructuredAccessLogMiddleware(lambda _req: HttpResponse("ok", status=200))(request)

        logged = str(mocked_info.call_args)
        for secret in ("next-token", "next-invite"):
            with self.subTest(secret=secret):
                self.assertNotIn(secret, logged)

    def test_structured_access_log_atoms_hold_only_what_the_template_needs(self):
        # Sentry exports every log argument, so anything beyond the template (the WSGI environ,
        # which under runserver includes the process environment; response headers such as a
        # Location carrying a login `next`) is a leak waiting to happen.
        request = RequestFactory().get(
            "/settings/emails/validate/?token=loc-secret",
            SECRET_KEY="env-secret",
            HTTP_X_API_KEY="api-secret",
            REMOTE_ADDR="198.51.100.22",
        )
        request.user = AnonymousUser()

        def redirect_view(_req: object) -> HttpResponse:
            return HttpResponseRedirect("/login/?next=/settings/emails/validate/?token=loc-secret")

        with patch("core.middleware.access_logger.info", autospec=True) as mocked_info:
            StructuredAccessLogMiddleware(redirect_view)(request)

        template, atoms = mocked_info.call_args.args
        self.assertEqual(set(atoms), set(re.findall(r"%\(([^)]+)\)", template)))
        logged = str(mocked_info.call_args)
        for secret in ("env-secret", "api-secret", "loc-secret"):
            with self.subTest(secret=secret):
                self.assertNotIn(secret, logged)

    def test_structured_access_log_middleware_leaves_out_credential_headers(self):
        # Sentry's logging integration ships every log argument, so a session cookie here would
        # hand live sessions to anyone who can read the Sentry project.
        request = RequestFactory().get(
            "/user/alice/",
            HTTP_COOKIE="sessionid=session-secret; csrftoken=csrf-secret",
            HTTP_AUTHORIZATION="Bearer bearer-secret",
            REMOTE_ADDR="198.51.100.20",
        )
        request.user = AnonymousUser()

        with patch("core.middleware.access_logger.info", autospec=True) as mocked_info:
            StructuredAccessLogMiddleware(lambda _req: HttpResponse("ok", status=200))(request)

        logged = str(mocked_info.call_args)
        for secret in ("session-secret", "csrf-secret", "bearer-secret"):
            with self.subTest(secret=secret):
                self.assertNotIn(secret, logged)

