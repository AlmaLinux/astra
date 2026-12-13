
import json
from types import SimpleNamespace
from unittest.mock import patch

from django.contrib.messages import get_messages
from django.contrib.messages.storage.fallback import FallbackStorage
from django.contrib.sessions.middleware import SessionMiddleware
from django.http import HttpResponse
from django.test import RequestFactory, TestCase, override_settings
from django.urls import reverse

from core import views_membership, views_settings
from core.country_codes import country_code_status_from_user_data, country_name_from_code
from core.membership_notes import CUSTOS
from core.models import MembershipRequest, MembershipType, MembershipTypeCategory, Note, Organization


class MembershipCountryRequirementsTests(TestCase):
    def setUp(self) -> None:
        self.factory = RequestFactory()
        self._coc_patcher = patch("core.views_membership.user.block_action_without_coc", return_value=None)
        self._coc_patcher.start()
        self.addCleanup(self._coc_patcher.stop)

    def _ensure_membership_type(self) -> MembershipType:
        MembershipTypeCategory.objects.update_or_create(
            pk="individual",
            defaults={
                "is_individual": True,
                "is_organization": False,
                "sort_order": 0,
            },
        )
        membership_type, _created = MembershipType.objects.get_or_create(
            code="individual",
            defaults={
                "name": "Individual",
                "group_cn": "members",
                "category_id": "individual",
                "enabled": True,
            },
        )

        update_fields: list[str] = []
        if membership_type.name != "Individual":
            membership_type.name = "Individual"
            update_fields.append("name")
        if membership_type.group_cn != "members":
            membership_type.group_cn = "members"
            update_fields.append("group_cn")
        if membership_type.category_id != "individual":
            membership_type.category_id = "individual"
            update_fields.append("category")
        if not membership_type.enabled:
            membership_type.enabled = True
            update_fields.append("enabled")
        if update_fields:
            membership_type.save(update_fields=update_fields)

        return membership_type

    def _add_session_and_messages(self, request):
        SessionMiddleware(lambda r: None).process_request(request)
        request.session.save()
        setattr(request, "_messages", FallbackStorage(request))
        return request

    def _auth_user(self, username: str = "alice"):
        return SimpleNamespace(
            is_authenticated=True,
            get_username=lambda: username,
            email=f"{username}@example.org",
            has_perm=lambda _perm: False,
        )

    def _committee_user(self, username: str = "committee"):
        return SimpleNamespace(
            is_authenticated=True,
            get_username=lambda: username,
            has_perm=lambda _p: True,
            has_perms=lambda _ps: True,
        )

    @staticmethod
    def _fake_freeipa_user(*, username: str, user_data: dict) -> SimpleNamespace:
        return SimpleNamespace(
            username=username,
            _user_data=user_data,
            email=None,
            first_name="",
            last_name="",
            full_name=username,
        )

    def _ensure_org_membership_type(self) -> MembershipType:
        MembershipTypeCategory.objects.update_or_create(
            pk="sponsorship",
            defaults={
                "is_organization": True,
                "sort_order": 1,
            },
        )
        membership_type, _created = MembershipType.objects.get_or_create(
            code="sponsor",
            defaults={
                "name": "Sponsor",
                "group_cn": "sponsor-group",
                "category_id": "sponsorship",
                "enabled": True,
            },
        )

        update_fields: list[str] = []
        if membership_type.name != "Sponsor":
            membership_type.name = "Sponsor"
            update_fields.append("name")
        if membership_type.group_cn != "sponsor-group":
            membership_type.group_cn = "sponsor-group"
            update_fields.append("group_cn")
        if membership_type.category_id != "sponsorship":
            membership_type.category_id = "sponsorship"
            update_fields.append("category")
        if not membership_type.enabled:
            membership_type.enabled = True
            update_fields.append("enabled")
        if update_fields:
            membership_type.save(update_fields=update_fields)

        return membership_type

    def test_membership_request_blocks_when_country_missing(self) -> None:
        self._ensure_membership_type()

        request = self.factory.get("/membership/request/")
        self._add_session_and_messages(request)
        request.user = self._auth_user("alice")

        fake_user = self._fake_freeipa_user(username="alice", user_data={})
        with patch("core.freeipa.user.FreeIPAUser.get", autospec=True, return_value=fake_user):
            response = views_membership.membership_request(request)

        self.assertEqual(response.status_code, 302)
        expected = reverse("settings") + "?tab=profile&highlight=country_code"
        location = str(response["Location"])
        self.assertTrue(location.startswith(expected))
        self.assertIn("return=", location)
        msgs = [m.message for m in get_messages(request)]
        self.assertTrue(any("country" in m.lower() for m in msgs))

    def test_membership_request_submit_api_blocks_when_country_missing_without_flash(self) -> None:
        self._ensure_membership_type()

        request = self.factory.post("/api/v1/membership/request/submit", {"membership_type": "individual"})
        self._add_session_and_messages(request)
        request.user = self._auth_user("alice")

        fake_user = self._fake_freeipa_user(username="alice", user_data={})
        with patch("core.freeipa.user.FreeIPAUser.get", autospec=True, return_value=fake_user):
            response = views_membership.membership_request_submit_api(request)

        self.assertEqual(response.status_code, 403)
        payload = json.loads(response.content)
        self.assertFalse(payload["ok"])
        self.assertIn("country code is required", payload["error"])
        # The API reports the block itself; a queued flash would resurface on the next page load.
        self.assertEqual(list(get_messages(request)), [])

    def test_org_membership_request_blocks_when_representative_country_missing(self) -> None:
        self._ensure_org_membership_type()

        org = Organization.objects.create(
            name="Example Org",
            representative="bob",
        )

        request = self.factory.get(f"/organization/{org.pk}/membership/request/")
        self._add_session_and_messages(request)
        request.user = self._auth_user("bob")

        fake_user = self._fake_freeipa_user(username="bob", user_data={})
        with patch("core.freeipa.user.FreeIPAUser.get", autospec=True, return_value=fake_user):
            response = views_membership.membership_request(request, organization_id=org.pk)

        self.assertEqual(response.status_code, 302)
        expected = reverse("settings") + "?tab=profile&highlight=country_code"
        location = str(response["Location"])
        self.assertTrue(location.startswith(expected))
        self.assertIn("return=", location)
        self.assertFalse(MembershipRequest.objects.filter(requested_organization=org).exists())

    @override_settings(SELF_SERVICE_ADDRESS_COUNTRY_ATTR="c")
    def test_country_code_status_accepts_case_insensitive_attr(self) -> None:
        status = country_code_status_from_user_data({"C": ["US"]})
        self.assertTrue(status.is_valid)
        self.assertEqual(status.code, "US")

    @override_settings(MEMBERSHIP_EMBARGOED_COUNTRY_CODES=["RU", "IR"])
    def test_membership_request_does_not_warn_user_when_country_embargoed(self) -> None:
        self._ensure_membership_type()

        request = self.factory.get("/membership/request/")
        self._add_session_and_messages(request)
        request.user = self._auth_user("alice")

        fake_user = self._fake_freeipa_user(username="alice", user_data={"fasstatusnote": ["RU"]})

        captured: dict[str, object] = {}

        def fake_render(_request, template, context):
            captured["template"] = template
            captured["context"] = context
            return HttpResponse("ok")

        with patch("core.freeipa.user.FreeIPAUser.get", autospec=True, return_value=fake_user):
            with patch("core.views_membership.user.render", autospec=True, side_effect=fake_render):
                response = views_membership.membership_request(request)

        self.assertEqual(response.status_code, 200)
        self.assertEqual(captured.get("template"), "core/membership_request.html")
        msgs = [m.message for m in get_messages(request)]
        self.assertFalse(any("embargo" in m.lower() for m in msgs))

    @override_settings(MEMBERSHIP_EMBARGOED_COUNTRY_CODES=["RU", "IR"])
    def test_membership_request_submits_and_does_not_persist_embargoed_country_warning(self) -> None:
        self._ensure_membership_type()

        request = self.factory.post(
            "/membership/request/",
            data={
                "membership_type": "individual",
                "q_contributions": "Did contributions",
            },
        )
        self._add_session_and_messages(request)
        request.user = self._auth_user("alice")

        fake_user = self._fake_freeipa_user(username="alice", user_data={"fasstatusnote": ["RU"]})

        with (
            patch(
                "core.forms_membership.get_membership_request_eligibility",
                autospec=True,
                return_value=SimpleNamespace(
                    blocked_membership_type_codes=set(),
                    pending_membership_category_ids=set(),
                ),
            ),
            patch("core.freeipa.user.FreeIPAUser.get", autospec=True, return_value=fake_user),
            self.captureOnCommitCallbacks(execute=True),
        ):
            response = views_membership.membership_request_submit_api(request)

        mr = MembershipRequest.objects.get(requested_username="alice")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(json.loads(response.content), {"ok": True, "id": mr.pk})
        # Embargoed-country warning is computed at display time for committee review,
        # not persisted into the request itself.
        keys = {k.lower() for item in (mr.responses or []) for k in item.keys()}
        self.assertNotIn("country warning", keys)
        self.assertNotIn("country code", keys)

        system_note = mr.notes.filter(username=CUSTOS).first()
        self.assertIsNotNone(system_note)
        assert system_note is not None
        self.assertEqual(
            system_note.content,
            f"This user's declared country, {country_name_from_code('RU')} (RU), is on the list of embargoed countries.",
        )

    @override_settings(MEMBERSHIP_EMBARGOED_COUNTRY_CODES=["RU", "IR"])
    def test_embargoed_country_match_from_country_code(self) -> None:
        from core.country_codes import embargoed_country_match_from_country_code

        match = embargoed_country_match_from_country_code("ru")
        self.assertIsNotNone(match)
        assert match is not None
        self.assertEqual(match.code, "RU")
        self.assertEqual(match.label, f"{country_name_from_code('RU')} (RU)")

        self.assertIsNone(embargoed_country_match_from_country_code("US"))
        self.assertIsNone(embargoed_country_match_from_country_code(""))
        self.assertIsNone(embargoed_country_match_from_country_code("ZZ"))

    @override_settings(MEMBERSHIP_EMBARGOED_COUNTRY_CODES=["RU", "IR"])
    def test_org_membership_request_submits_and_persists_embargoed_country_note(self) -> None:
        membership_type = self._ensure_org_membership_type()

        org = Organization.objects.create(
            name="Embargo Org",
            representative="bob",
        )

        request = self.factory.post(
            f"/organization/{org.pk}/membership/request/",
            data={
                "membership_type": membership_type.code,
                "q_sponsorship_details": "Please consider our sponsorship request.",
            },
        )
        self._add_session_and_messages(request)
        request.user = self._auth_user("bob")

        fake_user = self._fake_freeipa_user(username="bob", user_data={"fasstatusnote": ["RU"]})

        with (
            patch("core.freeipa.user.FreeIPAUser.get", autospec=True, return_value=fake_user),
            self.captureOnCommitCallbacks(execute=True),
        ):
            response = views_membership.membership_request_submit_api(request, organization_id=org.pk)

        mr = MembershipRequest.objects.get(requested_organization=org)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(json.loads(response.content), {"ok": True, "id": mr.pk})
        system_note = mr.notes.filter(username=CUSTOS).first()
        self.assertIsNotNone(system_note)
        assert system_note is not None
        self.assertEqual(
            system_note.content,
            (
                "This organization's representative's declared country, "
                f"{country_name_from_code('RU')} (RU), is on the list of embargoed countries."
            ),
        )

    @override_settings(MEMBERSHIP_EMBARGOED_COUNTRY_CODES=["RU", "IR"])
    def test_org_membership_request_adds_embargo_note_for_org_declared_country(self) -> None:
        membership_type = self._ensure_org_membership_type()

        org = Organization.objects.create(
            name="Embargo Org Country",
            representative="bob",
            country_code="IR",
        )

        request = self.factory.post(
            f"/organization/{org.pk}/membership/request/",
            data={
                "membership_type": membership_type.code,
                "q_sponsorship_details": "Please consider our sponsorship request.",
            },
        )
        self._add_session_and_messages(request)
        request.user = self._auth_user("bob")

        fake_user = self._fake_freeipa_user(username="bob", user_data={"fasstatusnote": ["US"]})

        with (
            patch("core.freeipa.user.FreeIPAUser.get", autospec=True, return_value=fake_user),
            self.captureOnCommitCallbacks(execute=True),
        ):
            response = views_membership.membership_request_submit_api(request, organization_id=org.pk)

        self.assertEqual(response.status_code, 200)

        mr = MembershipRequest.objects.get(requested_organization=org)
        system_notes = list(mr.notes.filter(username=CUSTOS).order_by("timestamp", "pk"))
        self.assertTrue(system_notes)
        self.assertTrue(
            any(
                note.content
                == (
                    "This organization's declared country, "
                    f"{country_name_from_code('IR')} (IR), is on the list of embargoed countries."
                )
                for note in system_notes
            )
        )

    @override_settings(MEMBERSHIP_EMBARGOED_COUNTRY_CODES=["RU", "IR"])
    def test_org_membership_request_adds_two_embargo_notes_when_rep_and_org_embargoed(self) -> None:
        membership_type = self._ensure_org_membership_type()

        org = Organization.objects.create(
            name="Embargo Org Both",
            representative="bob",
            country_code="IR",
        )

        request = self.factory.post(
            f"/organization/{org.pk}/membership/request/",
            data={
                "membership_type": membership_type.code,
                "q_sponsorship_details": "Please consider our sponsorship request.",
            },
        )
        self._add_session_and_messages(request)
        request.user = self._auth_user("bob")

        fake_user = self._fake_freeipa_user(username="bob", user_data={"fasstatusnote": ["RU"]})

        with (
            patch("core.freeipa.user.FreeIPAUser.get", autospec=True, return_value=fake_user),
            self.captureOnCommitCallbacks(execute=True),
        ):
            response = views_membership.membership_request_submit_api(request, organization_id=org.pk)

        self.assertEqual(response.status_code, 200)

        mr = MembershipRequest.objects.get(requested_organization=org)
        system_notes = list(mr.notes.filter(username=CUSTOS).order_by("timestamp", "pk"))
        self.assertTrue(system_notes)

        rep_note = (
            "This organization's representative's declared country, "
            f"{country_name_from_code('RU')} (RU), is on the list of embargoed countries."
        )
        org_note = (
            "This organization's declared country, "
            f"{country_name_from_code('IR')} (IR), is on the list of embargoed countries."
        )

        self.assertEqual(sum(1 for note in system_notes if note.content == rep_note), 1)
        self.assertEqual(sum(1 for note in system_notes if note.content == org_note), 1)

    @override_settings(MEMBERSHIP_EMBARGOED_COUNTRY_CODES=["RU", "IR"])
    def test_org_membership_request_does_not_add_embargo_notes_when_countries_not_embargoed(self) -> None:
        membership_type = self._ensure_org_membership_type()

        org = Organization.objects.create(
            name="Non Embargo Org",
            representative="bob",
            country_code="US",
        )

        request = self.factory.post(
            f"/organization/{org.pk}/membership/request/",
            data={
                "membership_type": membership_type.code,
                "q_sponsorship_details": "Please consider our sponsorship request.",
            },
        )
        self._add_session_and_messages(request)
        request.user = self._auth_user("bob")

        fake_user = self._fake_freeipa_user(username="bob", user_data={"fasstatusnote": ["US"]})

        with (
            patch("core.freeipa.user.FreeIPAUser.get", autospec=True, return_value=fake_user),
            self.captureOnCommitCallbacks(execute=True),
        ):
            response = views_membership.membership_request_submit_api(request, organization_id=org.pk)

        self.assertEqual(response.status_code, 200)

        mr = MembershipRequest.objects.get(requested_organization=org)
        self.assertFalse(mr.notes.filter(username=CUSTOS).exists())

    @override_settings(MEMBERSHIP_EMBARGOED_COUNTRY_CODES=["RU", "IR"])
    def test_membership_committee_sees_embargoed_country_warning(self) -> None:
        self._ensure_membership_type()

        mr = MembershipRequest.objects.create(
            requested_username="alice",
            membership_type_id="individual",
            status=MembershipRequest.Status.pending,
            responses=[],
        )

        request = self.factory.get(f"/membership/requests/{mr.pk}/")
        self._add_session_and_messages(request)
        request.user = self._committee_user()

        fake_target = SimpleNamespace(
            username="alice",
            full_name="Alice User",
            _user_data={"fasstatusnote": ["RU"]},
        )

        with patch("core.freeipa.user.FreeIPAUser.get", autospec=True, return_value=fake_target) as get_mock:
            response = views_membership.membership_request_detail(request, pk=mr.pk)

            api_request = self.factory.get(f"/api/v1/membership/requests/{mr.pk}/detail")
            self._add_session_and_messages(api_request)
            api_request.user = self._committee_user()
            api_response = views_membership.membership_request_detail_api(api_request, pk=mr.pk)

        self.assertEqual(response.status_code, 200)
        self.assertIn('data-membership-request-detail-root=""', response.content.decode())
        self.assertIn(reverse("api-membership-request-detail", args=[mr.pk]), response.content.decode())
        self.assertEqual(api_response.status_code, 200)
        payload = json.loads(api_response.content)
        self.assertEqual(
            payload["committee"]["compliance_warning"],
            {
                "country_code": "RU",
                "country_label": f"{country_name_from_code('RU')} (RU)",
            },
        )
        get_mock.assert_any_call("alice", respect_privacy=False)

    @override_settings(MEMBERSHIP_EMBARGOED_COUNTRY_CODES=["RU", "IR"])
    def test_membership_committee_sees_org_representative_embargo_warning(self) -> None:
        membership_type = self._ensure_org_membership_type()

        org = Organization.objects.create(
            name="Embargo Org",
            representative="bob",
        )
        mr = MembershipRequest.objects.create(
            requested_username="",
            requested_organization=org,
            membership_type=membership_type,
            status=MembershipRequest.Status.pending,
            responses=[],
        )

        request = self.factory.get(f"/membership/requests/{mr.pk}/")
        self._add_session_and_messages(request)
        request.user = self._committee_user()

        fake_rep = SimpleNamespace(
            username="bob",
            full_name="Bob Rep",
            email="bob@example.com",
            _user_data={"fasstatusnote": ["RU"]},
        )

        with patch("core.freeipa.user.FreeIPAUser.get", autospec=True, return_value=fake_rep) as get_mock:
            response = views_membership.membership_request_detail(request, pk=mr.pk)

            api_request = self.factory.get(f"/api/v1/membership/requests/{mr.pk}/detail")
            self._add_session_and_messages(api_request)
            api_request.user = self._committee_user()
            api_response = views_membership.membership_request_detail_api(api_request, pk=mr.pk)

        self.assertEqual(response.status_code, 200)
        self.assertIn('data-membership-request-detail-root=""', response.content.decode())
        self.assertIn(reverse("api-membership-request-detail", args=[mr.pk]), response.content.decode())
        self.assertEqual(api_response.status_code, 200)
        payload = json.loads(api_response.content)
        self.assertEqual(
            payload["committee"]["compliance_warning"],
            {
                "country_code": "RU",
                "country_label": f"{country_name_from_code('RU')} (RU)",
            },
        )
        get_mock.assert_any_call("bob", respect_privacy=False)

    def test_country_change_with_pending_request_creates_system_note(self) -> None:
        self._ensure_membership_type()

        mr = MembershipRequest.objects.create(
            requested_username="alice",
            membership_type_id="individual",
            status=MembershipRequest.Status.pending,
            responses=[],
        )

        request = self.factory.post(
            "/api/v1/settings/profile",
            data={
                "givenname": "Alice",
                "sn": "User",
                "country_code": "US",
                "fasPronoun": "",
                "fasLocale": "",
                "fasTimezone": "",
                "fasWebsiteUrl": "",
                "fasRssUrl": "",
                "fasIRCNick": "",
                "fasGitHubUsername": "",
                "fasGitLabUsername": "",
            },
        )
        request.user = self._auth_user("alice")

        fake_user = self._fake_freeipa_user(
            username="alice",
            user_data={
                "givenname": ["Alice"],
                "sn": ["User"],
                "cn": ["Alice User"],
                "fasstatusnote": ["RU"],
            },
        )

        with (
            patch("core.views_settings._get_full_user", autospec=True, return_value=fake_user),
            patch("core.views_settings._update_user_attrs", autospec=True, return_value=([], True)),
            self.captureOnCommitCallbacks(execute=True),
        ):
            response = views_settings.settings_profile_api(request)

        self.assertEqual(response.status_code, 200)
        self.assertEqual(json.loads(response.content), {"ok": True, "changed": True, "skipped_fields": []})

        notes = list(Note.objects.filter(membership_request=mr, username=CUSTOS).order_by("timestamp", "pk"))
        self.assertTrue(
            any(
                n.content
                == f"alice updated their country from {country_name_from_code('RU')} (RU) to {country_name_from_code('US')} (US)."
                for n in notes
            ),
            "Expected a system note about the country change.",
        )
