from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import patch
from urllib.parse import parse_qs, urlparse

from django.contrib.sessions.middleware import SessionMiddleware
from django.http import HttpResponse
from django.test import RequestFactory, SimpleTestCase
from django.urls import reverse
from django.utils.functional import SimpleLazyObject

from core.agreements import AgreementForUser
from core.freeipa.utils import normalize_freeipa_name
from core.views_utils import (
    block_action_without_coc,
    get_username,
    has_signed_coc,
    settings_context,
    settings_url,
    try_get_username_from_user,
)


class ViewsUtilsSSOTTests(SimpleTestCase):
    def test_settings_context_exposes_registry_filtered_tabs(self):
        from core.settings_tabs import SETTINGS_TAB_REGISTRY

        with patch("core.views_utils.has_enabled_agreements", return_value=False):
            context = settings_context("agreements")

        self.assertEqual(context["tabs"], [tab.tab_id for tab in SETTINGS_TAB_REGISTRY])
        self.assertEqual(
            [tab.tab_id for tab in context["settings_tabs"]],
            ["profile", "emails", "socials", "keys", "security", "privacy", "membership"],
        )
        self.assertEqual(context["active_tab"], "profile")
        self.assertFalse(context["show_agreements_tab"])

    def test_settings_url_rejects_protocol_relative_return_path(self):
        url = settings_url(tab="profile", return_to="//evil.example/path")
        query = parse_qs(urlparse(url).query)
        self.assertEqual(query.get("tab"), ["profile"])
        self.assertNotIn("return", query)

    def test_block_action_without_coc_redirect_includes_current_path(self):
        request = RequestFactory().get("/organizations/claim/")

        with (
            patch("core.views_utils.has_signed_coc", return_value=False),
            patch("core.views_utils.messages.error") as flash_mock,
            patch("core.views_utils.settings.COMMUNITY_CODE_OF_CONDUCT_AGREEMENT_CN", "coc"),
        ):
            blocked = block_action_without_coc(
                request,
                username="alice",
                action_label="claim this organization",
            )
            # Only the page response flashes, so APIs can report the reason without one.
            flash_mock.assert_not_called()
            response = blocked.page_response(request)

        flash_mock.assert_called_once_with(request, "You must sign the coc before you can claim this organization.")
        self.assertEqual(response.status_code, 302)
        location = str(response["Location"])
        parsed = urlparse(location)
        self.assertEqual(parsed.path, reverse("settings"))
        query = parse_qs(parsed.query)
        self.assertEqual(query.get("tab"), ["agreements"])
        self.assertEqual(query.get("agreement"), ["coc"])
        self.assertEqual(query.get("return"), ["/organizations/claim/"])

    def test_has_signed_coc_uses_shared_agreement_state(self):
        listed_coc = AgreementForUser(
            cn="coc",
            description="Code of Conduct",
            signed=True,
            applicable=True,
            enabled=True,
            groups=(),
        )

        with (
            patch("core.views_utils.settings.COMMUNITY_CODE_OF_CONDUCT_AGREEMENT_CN", "coc"),
            patch("core.agreements.list_agreements_for_user", return_value=[listed_coc]),
            patch(
                "core.freeipa.agreement.FreeIPAFASAgreement.get",
                side_effect=AssertionError("stale direct-detail lookup should not be used"),
            ),
        ):
            self.assertTrue(has_signed_coc("alice"))

    def test_nobody_counts_as_having_signed_without_a_configured_code_of_conduct_or_a_name(self):
        with patch("core.views_utils.get_agreement_for_user") as lookup:
            lookup.return_value.signed = True
            for label, agreement_cn, username in (("no code of conduct", "", "alice"), ("blank name", "coc", "  ")):
                with self.subTest(label), patch("core.views_utils.settings.COMMUNITY_CODE_OF_CONDUCT_AGREEMENT_CN", agreement_cn):
                    self.assertFalse(has_signed_coc(username))
        lookup.assert_not_called()

    def test_nobody_has_signed_a_code_of_conduct_that_freeipa_does_not_have(self):
        with (
            patch("core.views_utils.settings.COMMUNITY_CODE_OF_CONDUCT_AGREEMENT_CN", "coc"),
            patch("core.views_utils.get_agreement_for_user", return_value=None),
        ):
            self.assertFalse(has_signed_coc("alice"))

    def test_settings_context_hides_the_agreements_tab_when_they_cannot_be_listed(self):
        with patch("core.views_utils.has_enabled_agreements", side_effect=RuntimeError("FreeIPA down")):
            context = settings_context("agreements")

        self.assertFalse(context["show_agreements_tab"])
        self.assertEqual(context["active_tab"], "profile")

    def test_username_helpers_normalize_case(self):
        self.assertEqual(normalize_freeipa_name(" Infra-Team "), "infra-team")
        self.assertEqual(try_get_username_from_user(SimpleNamespace(username="ALEX")), "alex")
        self.assertEqual(try_get_username_from_user(SimpleNamespace(get_username=lambda: "Bob")), "bob")

    def test_get_username_can_skip_user_fallback_without_forcing_lazy_user(self):
        request = RequestFactory().get("/")
        SessionMiddleware(lambda _request: HttpResponse("ok")).process_request(request)
        request.session["_freeipa_username"] = ""

        lazy_eval_count = {"count": 0}

        def _build_user():
            lazy_eval_count["count"] += 1
            return SimpleNamespace(get_username=lambda: "bob")

        cast(Any, request).user = SimpleLazyObject(_build_user)

        self.assertEqual(get_username(request, allow_user_fallback=False), "")
        self.assertEqual(lazy_eval_count["count"], 0)

