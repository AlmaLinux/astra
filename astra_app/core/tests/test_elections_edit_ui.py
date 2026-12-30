import datetime
from unittest.mock import patch

from django.conf import settings
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone
from post_office.models import EmailTemplate

from core.elections_eligibility import CandidateValidationResult
from core.freeipa.exceptions import FreeIPAMisconfiguredError, FreeIPAUnavailableError
from core.freeipa.group import FreeIPAGroup
from core.freeipa.user import FreeIPAUser
from core.models import (
    Candidate,
    Election,
    ExclusionGroup,
    ExclusionGroupCandidate,
    Membership,
    MembershipType,
    Organization,
)
from core.permissions import ASTRA_ADD_ELECTION
from core.tests.utils_test_data import (
    ensure_core_categories,
    grant_permission,
    login_as_freeipa,
    make_freeipa_user,
    patch_election_groups,
    patch_freeipa_users,
)

_ALL_VALID = CandidateValidationResult(
    eligible_candidates={"alice"},
    eligible_nominators={"bob"},
    disqualified_candidates=set(),
    disqualified_nominators=set(),
    ineligible_candidates=set(),
    ineligible_nominators=set(),
)


def _save_data(
    *,
    candidates: list[dict[str, str]] | None = None,
    groups: list[dict[str, object]] | None = None,
    **fields: str,
) -> dict[str, object]:
    """Body of a save-draft API request: the election and email fields plus both formsets."""
    data: dict[str, object] = {
        "name": "",
        "description": "",
        "url": "",
        "start_datetime": "",
        "end_datetime": "",
        "number_of_seats": "",
        "quorum": "",
        "eligible_group_cn": "",
        "email_template_id": "",
        "subject": "",
        "html_content": "",
        "text_content": "",
        **fields,
    }
    for prefix, rows in (("candidates", candidates or []), ("groups", groups or [])):
        data[f"{prefix}-TOTAL_FORMS"] = str(len(rows))
        data[f"{prefix}-INITIAL_FORMS"] = str(sum(1 for row in rows if row.get("id")))
        data[f"{prefix}-MIN_NUM_FORMS"] = "0"
        data[f"{prefix}-MAX_NUM_FORMS"] = "1000"
        for index, row in enumerate(rows):
            for key, value in row.items():
                data[f"{prefix}-{index}-{key}"] = value
    return data


def _local(value: datetime.datetime) -> str:
    return timezone.localtime(value).strftime("%Y-%m-%dT%H:%M")


class _ElectionEditTestCase(TestCase):
    def setUp(self) -> None:
        super().setUp()
        ensure_core_categories()

    def _login_as_manager(self) -> None:
        """Log in as an election manager; tests may patch `FreeIPAUser.get` again to override."""
        self.enterContext(patch_freeipa_users(make_freeipa_user("admin")))
        self.enterContext(
            patch_election_groups(FreeIPAGroup(settings.FREEIPA_ELECTION_COMMITTEE_GROUP, {"member_user": []}))
        )
        login_as_freeipa(self.client, "admin")
        grant_permission("admin", ASTRA_ADD_ELECTION)

    def _draft(self, **fields: object) -> Election:
        now = timezone.now()
        values: dict[str, object] = {
            "name": "Draft",
            "description": "",
            "url": "",
            "start_datetime": now + datetime.timedelta(days=10),
            "end_datetime": now + datetime.timedelta(days=11),
            "number_of_seats": 1,
            "status": Election.Status.draft,
            **fields,
        }
        return Election.objects.create(**values)

    def _save(self, election_id: int, data: dict[str, object]):
        return self.client.post(reverse("api-election-save-draft", args=[election_id]), data=data)


class ElectionsListNewElectionButtonTests(_ElectionEditTestCase):
    def test_elections_list_hides_new_button_without_permission(self) -> None:
        login_as_freeipa(self.client, "viewer")
        viewer = FreeIPAUser("viewer", {"uid": ["viewer"], "displayname": ["Viewer User"], "memberof_group": []})
        self._draft(status=Election.Status.open)

        with patch_freeipa_users(viewer):
            resp = self.client.get(reverse("elections"))
        self.assertEqual(resp.status_code, 200)
        self.assertNotContains(resp, reverse("election-edit", args=[0]))



class ElectionEditShellTests(_ElectionEditTestCase):
    def test_new_election_requires_permission(self) -> None:
        login_as_freeipa(self.client, "viewer")
        with patch_freeipa_users(make_freeipa_user("viewer")):
            resp = self.client.get(reverse("election-edit", args=[0]))
        # Pages a user may not see are 404s.
        self.assertEqual(resp.status_code, 404)

    def test_edit_apis_require_permission(self) -> None:
        login_as_freeipa(self.client, "viewer")
        election = self._draft()
        viewer = FreeIPAUser("viewer", {"uid": ["viewer"], "memberof_group": []})

        with patch_freeipa_users(viewer):
            responses = [
                self.client.get(reverse("api-election-edit", args=[0])),
                self._save(0, _save_data(name="Sneaky")),
                self.client.post(reverse("api-election-delete-draft", args=[election.id])),
                self.client.get(reverse("api-election-eligible-users-search", args=[0]), {"q": "al"}),
                self.client.get(reverse("api-election-nomination-users-search", args=[0]), {"q": "al"}),
                self.client.get(reverse("api-election-eligible-groups-search"), {"q": "al"}),
            ]

        for resp in responses:
            with self.subTest(url=resp.request["PATH_INFO"]):
                self.assertEqual(resp.status_code, 403)
                self.assertEqual(resp.json().get("error"), "Permission denied.")
        self.assertFalse(Election.objects.filter(name="Sneaky").exists())
        self.assertTrue(Election.objects.filter(pk=election.pk).exists())

    def test_new_election_shell_points_the_vue_page_at_the_create_mode_apis(self) -> None:
        self._login_as_manager()

        resp = self.client.get(reverse("election-edit", args=[0]))

        self.assertEqual(resp.status_code, 200)
        html = resp.content.decode("utf-8")
        self.assertIn("src/entrypoints/electionEdit.ts", html)
        self.assertIn("admin/js/vendor/select2/select2.full.js", html)
        self.assertIn("data-election-edit-root", html)
        self.assertIn(f'data-election-edit-api-url="{reverse("api-election-edit", args=[0])}"', html)
        self.assertIn(f'data-election-edit-save-api-url="{reverse("api-election-save-draft", args=[0])}"', html)
        self.assertIn(
            f'data-election-edit-email-preview-api-url="{reverse("api-election-email-render-preview", args=[0])}"',
            html,
        )
        self.assertIn('data-election-edit-url-template="/elections/__election_id__/edit/"', html)
        # An unsaved election can't be started or deleted yet.
        self.assertNotIn("data-election-edit-start-api-url", html)
        self.assertNotIn("data-election-edit-delete-api-url", html)
        # The page is a shell: the editor itself is rendered by the Vue page.
        self.assertNotIn('name="candidates-TOTAL_FORMS"', html)
        self.assertNotIn('name="html_content"', html)

    def test_draft_shell_mounts_the_start_control_with_its_api_endpoints(self) -> None:
        self._login_as_manager()
        election = self._draft()

        resp = self.client.get(reverse("election-edit", args=[election.id]))

        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, reverse("api-election-start", args=[election.id]))
        self.assertContains(resp, reverse("api-election-start-preview", args=[election.id]))
        self.assertContains(resp, reverse("api-election-mail-progress", args=[election.id]))
        self.assertContains(resp, reverse("api-election-auto-start", args=[election.id]))
        self.assertContains(resp, reverse("api-election-delete-draft", args=[election.id]))

    def test_edit_page_is_get_only(self) -> None:
        self._login_as_manager()
        election = self._draft()

        resp = self.client.post(reverse("election-edit", args=[election.id]), data=_save_data(name="Renamed"))

        self.assertEqual(resp.status_code, 405)
        election.refresh_from_db()
        self.assertEqual(election.name, "Draft")


class ElectionEditDetailApiTests(_ElectionEditTestCase):
    @override_settings(ELECTION_ELIGIBILITY_MIN_MEMBERSHIP_AGE_DAYS=17)
    def test_create_mode_returns_model_defaults(self) -> None:
        self._login_as_manager()

        resp = self.client.get(reverse("api-election-edit", args=[0]))

        self.assertEqual(resp.status_code, 200)
        payload = resp.json()
        self.assertEqual(payload["election"]["id"], None)
        self.assertEqual(payload["election"]["number_of_seats"], 1)
        self.assertEqual(payload["election"]["quorum"], 10)
        self.assertIsNone(payload["election"]["start_datetime"])
        self.assertEqual(payload["candidates"], [])
        self.assertEqual(payload["exclusion_groups"], [])
        self.assertEqual(payload["min_membership_age_days"], 17)

    def test_draft_returns_candidates_with_names_and_exclusion_groups(self) -> None:
        self._login_as_manager()
        election = self._draft(eligible_group_cn="restricted", quorum=40)
        organization = Organization.objects.create(name="Acme", representative="")
        alice = Candidate.objects.create(election=election, freeipa_username="alice", nominated_by="bob", url="https://a.example")
        carol = Candidate.objects.create(
            election=election, freeipa_username="carol", nominated_by=f"org:{organization.id}",
        )
        group = ExclusionGroup.objects.create(election=election, name="Employees of X", max_elected=1)
        ExclusionGroupCandidate.objects.create(exclusion_group=group, candidate=carol)
        ExclusionGroupCandidate.objects.create(exclusion_group=group, candidate=alice)

        names = {"admin": "Admin", "alice": "Alice Example", "bob": "Bob Example"}
        users = {
            username: FreeIPAUser(username, {"uid": [username], "displayname": [name], "memberof_group": []})
            for username, name in names.items()
        }

        # carol is unknown to FreeIPA.
        with (
            patch_freeipa_users(*users.values()),
            patch("core.freeipa.user.FreeIPAUser.get_many", return_value=users),
        ):
            resp = self.client.get(reverse("api-election-edit", args=[election.id]))

        self.assertEqual(resp.status_code, 200)
        payload = resp.json()
        self.assertEqual(payload["election"]["id"], election.id)
        self.assertEqual(payload["election"]["eligible_group_cn"], "restricted")
        self.assertEqual(payload["election"]["quorum"], 40)
        self.assertEqual(
            payload["election"]["start_datetime"][:16],
            _local(election.start_datetime),
        )
        self.assertEqual(
            payload["candidates"],
            [
                {
                    "id": alice.id,
                    "freeipa_username": "alice",
                    "full_name": "Alice Example",
                    "nominated_by": "bob",
                    "nominator_kind": "user",
                    "nominator_name": "Bob Example",
                    "description": "",
                    "url": "https://a.example",
                },
                {
                    "id": carol.id,
                    "freeipa_username": "carol",
                    "full_name": "",
                    "nominated_by": f"org:{organization.id}",
                    "nominator_kind": "organization",
                    "nominator_name": "Acme",
                    "description": "",
                    "url": "",
                },
            ],
        )
        self.assertEqual(
            payload["exclusion_groups"],
            [{"id": group.id, "name": "Employees of X", "max_elected": 1, "candidate_usernames": ["alice", "carol"]}],
        )

    def test_started_election_is_not_editable(self) -> None:
        self._login_as_manager()
        election = self._draft(status=Election.Status.open)

        resp = self.client.get(reverse("api-election-edit", args=[election.id]))

        self.assertEqual(resp.status_code, 400)
        self.assertFalse(resp.json()["ok"])


class ElectionEditEmailTests(_ElectionEditTestCase):
    def _default_template(self) -> EmailTemplate:
        EmailTemplate.objects.filter(name=settings.ELECTION_VOTING_CREDENTIAL_EMAIL_TEMPLATE_NAME).delete()
        return EmailTemplate.objects.create(
            name=settings.ELECTION_VOTING_CREDENTIAL_EMAIL_TEMPLATE_NAME,
            subject="Default subject",
            html_content="<p>Default html</p>",
            content="Default text",
        )

    def test_new_election_email_uses_default_template_and_placeholder_examples(self) -> None:
        self._login_as_manager()
        default_template = self._default_template()

        resp = self.client.get(reverse("api-election-credential-email-template", args=[0]))

        self.assertEqual(resp.status_code, 200)
        payload = resp.json()
        self.assertEqual(payload["selected_template_id"], default_template.pk)
        self.assertEqual(payload["subject"], "Default subject")
        examples = {variable["name"]: variable["example"] for variable in payload["variables"]}
        self.assertIn("username", examples)
        # Empty values show as placeholders, matching what the rendered preview shows.
        self.assertEqual(examples["election_name"], "-election_name-")
        self.assertEqual(examples["election_description"], "-election_description-")

    def test_draft_without_saved_template_selects_the_default_template(self) -> None:
        self._login_as_manager()
        default_template = self._default_template()
        election = self._draft()

        resp = self.client.get(reverse("api-election-credential-email-template", args=[election.id]))

        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.json()["selected_template_id"], default_template.pk)

    def test_new_election_preview_renders_unsaved_details(self) -> None:
        self._login_as_manager()

        resp = self.client.post(
            reverse("api-election-email-render-preview", args=[0]),
            data={
                "subject": "Vote in {{ election_name }} until {{ election_end_datetime }}",
                "html_content": "",
                "text_content": "",
                "name": "Board 2027",
                "start_datetime": "2027-03-01T10:00",
                "end_datetime": "2027-03-06T14:00",
            },
        )

        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.json()["subject"], "Vote in Board 2027 until Mar 06, 2027 14:00 (UTC)")


class ElectionEditUserSearchTests(_ElectionEditTestCase):
    def test_eligible_groups_search_lists_matching_groups_as_data(self) -> None:
        self._login_as_manager()
        groups = [
            FreeIPAGroup("voters", {"cn": ["voters"], "description": ["Voting members"]}),
            FreeIPAGroup("board", {"cn": ["board"], "description": ["Board of directors"]}),
            FreeIPAGroup("infra", {"cn": ["infra"], "description": ["Infrastructure"]}),
        ]

        with patch("core.freeipa.group.FreeIPAGroup.all", return_value=groups):
            resp = self.client.get(reverse("api-election-eligible-groups-search"), {"q": "o"})

        self.assertEqual(resp.status_code, 200)
        self.assertEqual(
            resp.json(),
            {
                "groups": [
                    {"cn": "board", "description": "Board of directors"},
                    {"cn": "voters", "description": "Voting members"},
                ]
            },
        )


class ElectionEditSearchAndPreviewEdgeTests(_ElectionEditTestCase):
    def _member_since_2020(self, **target: object) -> None:
        category = "individual" if "target_username" in target else "sponsorship"
        voter_type, _created = MembershipType.objects.update_or_create(
            code=f"{category}-voter",
            defaults={"name": f"{category} voter", "votes": 1, "category_id": category, "enabled": True},
        )
        membership = Membership.objects.create(
            membership_type=voter_type, expires_at=datetime.datetime(2099, 1, 1, tzinfo=datetime.UTC), **target
        )
        Membership.objects.filter(pk=membership.pk).update(created_at=datetime.datetime(2020, 1, 1, tzinfo=datetime.UTC))

    def test_pickers_of_a_new_election_answer_nothing_until_the_start_date_parses(self) -> None:
        self._login_as_manager()
        self._member_since_2020(target_username="alice")

        for route, empty in (
            ("api-election-eligible-users-search", {"users": []}),
            ("api-election-nomination-users-search", {"users": [], "organizations": []}),
        ):
            with self.subTest(route=route):
                response = self.client.get(reverse(route, args=[0]), {"start_datetime": "next spring"})

                self.assertEqual((response.status_code, response.json()), (200, empty))

    def test_pickers_of_a_missing_election_are_404(self) -> None:
        self._login_as_manager()

        for route in ("api-election-eligible-users-search", "api-election-nomination-users-search"):
            with self.subTest(route=route):
                self.assertEqual(self.client.get(reverse(route, args=[987654])).status_code, 404)

    def test_nominator_picker_filters_organizations_by_name_and_stops_at_twenty(self) -> None:
        self._login_as_manager()
        for name in [f"Mirror {index:02d}" for index in range(21)] + ["Acme"]:
            self._member_since_2020(target_organization=Organization.objects.create(name=name))
        url = reverse("api-election-nomination-users-search", args=[0])

        def names(q: str) -> list[str]:
            response = self.client.get(url, {"q": q, "start_datetime": "2030-01-01T00:00"})
            return [organization["name"] for organization in response.json()["organizations"]]

        self.assertEqual(names("acm"), ["Acme"])
        self.assertEqual(names("mirror"), [f"Mirror {index:02d}" for index in range(20)])

    def test_nominator_picker_reports_a_missing_committee_group(self) -> None:
        self._login_as_manager()
        self._member_since_2020(target_username="alice")

        with override_settings(FREEIPA_ELECTION_COMMITTEE_GROUP=""):
            response = self.client.get(
                reverse("api-election-nomination-users-search", args=[0]), {"start_datetime": "2030-01-01T00:00"}
            )

        self.assertEqual(response.status_code, 400)
        self.assertFalse(response.json()["ok"])
        self.assertTrue(response.json()["error"])

    def test_preview_of_a_saved_draft_shows_the_unsaved_edits_and_saves_none(self) -> None:
        self._login_as_manager()
        election = self._draft(name="Old name", description="old", url="https://old.example.org", number_of_seats=2)
        variables = (
            "{{ election_name }}|{{ election_description }}|{{ election_url }}|"
            "{{ election_start_datetime }}|{{ election_end_datetime }}|{{ election_number_of_seats }}"
        )
        url = reverse("api-election-email-render-preview", args=[election.id])

        edited = self.client.post(
            url,
            {
                "subject": variables,
                "html_content": "",
                "text_content": "",
                "name": "New name",
                "description": "new",
                "url": "https://new.example.org",
                "start_datetime": "2027-03-01T10:00",
                "end_datetime": "2027-03-06T14:00",
                "number_of_seats": "3",
            },
        )
        # A half-typed seat count keeps the saved one.
        half_typed = self.client.post(
            url,
            {"subject": "{{ election_number_of_seats }}", "html_content": "", "text_content": "", "number_of_seats": "x"},
        )

        self.assertEqual(
            edited.json()["subject"],
            "New name|new|https://new.example.org|Mar 01, 2027 10:00 (UTC)|Mar 06, 2027 14:00 (UTC)|3",
        )
        self.assertEqual(half_typed.json()["subject"], "2")
        election.refresh_from_db()
        self.assertEqual((election.name, election.number_of_seats), ("Old name", 2))

    def test_preview_of_an_election_without_a_url_shows_nothing_in_its_place(self) -> None:
        self._login_as_manager()
        election = self._draft(url="")

        preview = self.client.post(
            reverse("api-election-email-render-preview", args=[election.id]),
            {"subject": "Info: {{ election_url }}", "html_content": "", "text_content": "", "url": ""},
        )

        self.assertEqual(preview.json()["subject"], "Info: ")

    def test_preview_shows_the_managers_own_details_when_the_electorate_cannot_be_checked(self) -> None:
        self._login_as_manager()
        election = self._draft()
        self._member_since_2020(target_username="alice")
        alice = make_freeipa_user("alice", email="alice@example.com")
        data = {"preview_username": "alice", "subject": "{{ email }}", "html_content": "", "text_content": ""}
        url = reverse("api-election-email-render-preview", args=[election.id])

        with patch_freeipa_users(make_freeipa_user("admin", email="admin@example.com"), alice):
            checked = self.client.post(url, data)
            # The group typed in the editor decides, although it is not saved yet.
            unchecked = self.client.post(url, {**data, "eligible_group_cn": "gone-group"})

        self.assertEqual(checked.json()["subject"], "alice@example.com")
        self.assertEqual(unchecked.json()["subject"], "admin@example.com")


class ElectionDraftSaveAndDeleteTests(_ElectionEditTestCase):
    def test_draft_election_is_deletable(self) -> None:
        self._login_as_manager()
        election = self._draft()

        resp = self.client.post(reverse("api-election-delete-draft", args=[election.id]))

        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.json(), {"ok": True})
        self.assertFalse(Election.objects.filter(pk=election.pk).exists())

    def test_started_election_is_not_deletable(self) -> None:
        self._login_as_manager()
        election = self._draft(status=Election.Status.open)

        resp = self.client.post(reverse("api-election-delete-draft", args=[election.id]))

        self.assertEqual(resp.status_code, 400)
        self.assertFalse(resp.json()["ok"])
        self.assertTrue(Election.objects.filter(pk=election.pk).exists())

    def test_new_election_save_draft_allows_zero_candidates(self) -> None:
        self._login_as_manager()
        now = timezone.now()

        resp = self._save(
            0,
            _save_data(
                name="New draft",
                start_datetime=_local(now + datetime.timedelta(days=10)),
                end_datetime=_local(now + datetime.timedelta(days=11)),
                number_of_seats="1",
                quorum="50",
                # The page's empty extra rows.
                candidates=[{"id": "", "freeipa_username": "", "nominated_by": "", "description": "", "url": ""}],
                groups=[{"id": "", "name": "", "max_elected": "1"}],
            ),
        )

        self.assertEqual(resp.status_code, 200, resp.json())
        election = Election.objects.get(name="New draft")
        self.assertFalse(ExclusionGroup.objects.exists())
        self.assertEqual(resp.json(), {"ok": True, "election": {"id": election.id}})
        self.assertEqual(election.status, Election.Status.draft)
        self.assertFalse(Candidate.objects.filter(election=election).exists())

    def test_save_draft_never_persists_an_invalid_seat_count(self) -> None:
        self._login_as_manager()
        election = self._draft(quorum=10)
        Candidate.objects.create(election=election, freeipa_username="alice", nominated_by="bob")

        with patch(
            "core.views_elections.edit.elections_eligibility.validate_candidates_for_election",
            return_value=_ALL_VALID,
        ):
            resp = self._save(
                election.id,
                _save_data(
                    name=election.name,
                    start_datetime=_local(election.start_datetime),
                    end_datetime=_local(election.end_datetime),
                    number_of_seats="0",
                    quorum="10",
                ),
            )

        self.assertEqual(resp.status_code, 200)
        election.refresh_from_db()
        # Partial drafts are allowed, but an invalid seat count is never persisted.
        self.assertEqual(election.number_of_seats, 1)
        self.assertEqual(election.status, Election.Status.draft)

    def test_partial_draft_save_drops_an_invalid_url(self) -> None:
        self._login_as_manager()

        resp = self._save(0, _save_data(name="Bad link draft", url="javascript:alert(1)"))

        self.assertEqual(resp.status_code, 200)
        self.assertEqual(Election.objects.get(name="Bad link draft").url, "")

    def test_partial_draft_save_keeps_the_previously_saved_url_when_the_new_one_is_invalid(self) -> None:
        self._login_as_manager()
        election = self._draft(url="https://example.com/vote-info")

        resp = self._save(election.id, _save_data(name="Renamed", url="javascript:alert(1)"))

        self.assertEqual(resp.status_code, 200)
        election.refresh_from_db()
        self.assertEqual(election.name, "Renamed")
        self.assertEqual(election.url, "https://example.com/vote-info")

    def test_partial_draft_save_stores_a_valid_url(self) -> None:
        self._login_as_manager()

        resp = self._save(0, _save_data(name="Good link draft", url="https://example.com/info"))

        self.assertEqual(resp.status_code, 200)
        self.assertEqual(Election.objects.get(name="Good link draft").url, "https://example.com/info")

    def test_new_election_save_with_only_name_and_candidate_creates_partial_election(self) -> None:
        self._login_as_manager()

        with patch(
            "core.views_elections.edit.elections_eligibility.validate_candidates_for_election",
            return_value=_ALL_VALID,
        ):
            resp = self._save(
                0,
                _save_data(
                    name="Partial draft",
                    candidates=[{"id": "", "freeipa_username": "alice", "nominated_by": "bob", "description": "", "url": ""}],
                ),
            )

        self.assertEqual(resp.status_code, 200)
        election = Election.objects.get(name="Partial draft")
        self.assertEqual(election.status, Election.Status.draft)
        self.assertEqual(election.start_datetime, election.end_datetime)
        self.assertTrue(Candidate.objects.filter(election=election, freeipa_username="alice").exists())

    def test_start_election_still_requires_required_fields_after_partial_draft_save(self) -> None:
        self._login_as_manager()

        save_resp = self._save(0, _save_data(name="Draft requiring completion"))
        self.assertEqual(save_resp.status_code, 200)
        election = Election.objects.get(name="Draft requiring completion")

        start_resp = self.client.post(reverse("api-election-start", args=[election.id]))

        self.assertEqual(start_resp.status_code, 400)
        self.assertTrue(start_resp.json()["errors"])
        election.refresh_from_db()
        self.assertEqual(election.status, Election.Status.draft)

    def test_save_without_name_reports_field_and_row_errors(self) -> None:
        self._login_as_manager()
        election = self._draft(name="Draft invalid save")

        resp = self._save(
            election.id,
            _save_data(
                name="",
                start_datetime=_local(election.end_datetime),
                end_datetime=_local(election.start_datetime),
                number_of_seats="1",
                quorum="50",
                candidates=[{"id": "", "freeipa_username": "", "nominated_by": "bob", "description": "", "url": ""}],
            ),
        )

        self.assertEqual(resp.status_code, 400)
        payload = resp.json()
        self.assertFalse(payload["ok"])
        self.assertEqual(payload["errors"]["name"], ["This field is required."])
        self.assertEqual(payload["errors"]["end_datetime"], ["The end must be after the start."])
        self.assertEqual(payload["candidate_errors"], [{"freeipa_username": ["This field is required."]}])
        self.assertEqual(payload["group_errors"], [])
        election.refresh_from_db()
        self.assertEqual(election.name, "Draft invalid save")

    @override_settings(ELECTION_ELIGIBILITY_MIN_MEMBERSHIP_AGE_DAYS=1)
    def test_save_draft_rejects_self_nomination_and_does_not_save_candidate(self) -> None:
        self._login_as_manager()
        now = timezone.now()
        mt = MembershipType.objects.create(code="voter", name="Voter", votes=1, category_id="individual", enabled=True)
        Membership.objects.create(
            target_username="alice",
            membership_type=mt,
            created_at=now - datetime.timedelta(days=10),
            expires_at=now + datetime.timedelta(days=365),
        )
        committee_group = FreeIPAGroup(settings.FREEIPA_ELECTION_COMMITTEE_GROUP, {"member_user": []})

        def _get_group(*, cn: str, require_fresh: bool = False) -> FreeIPAGroup:
            if cn != committee_group.cn:
                raise FreeIPAMisconfiguredError("Unknown group")
            return committee_group

        with patch("core.elections_eligibility.get_freeipa_group_for_elections", side_effect=_get_group):
            resp = self._save(
                0,
                _save_data(
                    name="Invalid self nomination",
                    start_datetime=_local(now + datetime.timedelta(days=10)),
                    end_datetime=_local(now + datetime.timedelta(days=11)),
                    number_of_seats="1",
                    quorum="10",
                    candidates=[{"id": "", "freeipa_username": "alice", "nominated_by": "alice", "description": "", "url": ""}],
                ),
            )

        self.assertEqual(resp.status_code, 400)
        self.assertEqual(resp.json()["candidate_errors"][0]["nominated_by"], ["Candidates cannot nominate themselves."])
        self.assertEqual(Candidate.objects.count(), 0)
        self.assertFalse(Election.objects.filter(name="Invalid self nomination").exists())

    def test_save_does_not_overwrite_an_election_started_while_it_was_being_validated(self) -> None:
        self._login_as_manager()
        election = self._draft(name="Racing draft", auto_start_enabled=True)

        def _start_meanwhile(**kwargs: object) -> CandidateValidationResult:
            # The slow eligibility check is where a concurrent start lands.
            Election.objects.filter(pk=election.pk).update(status=Election.Status.open, auto_start_enabled=False)
            return _ALL_VALID

        with patch(
            "core.views_elections.edit.elections_eligibility.validate_candidates_for_election",
            side_effect=_start_meanwhile,
        ):
            resp = self._save(
                election.id,
                _save_data(
                    name="Renamed by the stale save",
                    start_datetime=_local(election.start_datetime),
                    end_datetime=_local(election.end_datetime),
                    number_of_seats="1",
                    quorum="10",
                    candidates=[{"id": "", "freeipa_username": "alice", "nominated_by": "bob", "description": "", "url": ""}],
                ),
            )

        self.assertEqual(resp.status_code, 400)
        self.assertFalse(resp.json()["ok"])
        election.refresh_from_db()
        self.assertEqual(election.status, Election.Status.open)
        self.assertFalse(election.auto_start_enabled)
        self.assertEqual(election.name, "Racing draft")
        self.assertFalse(Candidate.objects.filter(election=election).exists())

    def test_delete_refuses_an_election_started_after_it_was_loaded(self) -> None:
        self._login_as_manager()
        election = self._draft()
        loaded_as_draft = Election.objects.get(pk=election.pk)
        Election.objects.filter(pk=election.pk).update(status=Election.Status.open)

        with patch("core.views_elections.edit._get_active_election", return_value=loaded_as_draft):
            resp = self.client.post(reverse("api-election-delete-draft", args=[election.id]))

        self.assertEqual(resp.status_code, 400)
        self.assertTrue(Election.objects.filter(pk=election.pk).exists())

    def test_save_rejects_duplicate_candidates_without_changing_stored_rows(self) -> None:
        self._login_as_manager()
        election = self._draft()
        alice = Candidate.objects.create(election=election, freeipa_username="alice", nominated_by="bob")

        with patch(
            "core.views_elections.edit.elections_eligibility.validate_candidates_for_election",
            return_value=_ALL_VALID,
        ):
            resp = self._save(
                election.id,
                _save_data(
                    name="Renamed",
                    start_datetime=_local(election.start_datetime),
                    end_datetime=_local(election.end_datetime),
                    number_of_seats="1",
                    quorum="10",
                    candidates=[
                        {"id": str(alice.id), "freeipa_username": "alice", "nominated_by": "bob", "description": "", "url": ""},
                        {"id": "", "freeipa_username": "alice", "nominated_by": "bob", "description": "", "url": ""},
                    ],
                ),
            )

        self.assertEqual(resp.status_code, 400)
        self.assertEqual(resp.json()["errors"]["__all__"], ["Each candidate can only be listed once."])
        election.refresh_from_db()
        self.assertEqual(election.name, "Draft")
        self.assertEqual(Candidate.objects.filter(election=election).count(), 1)

    def test_save_rejects_duplicate_exclusion_group_names(self) -> None:
        self._login_as_manager()
        election = self._draft()

        resp = self._save(
            election.id,
            _save_data(
                name="Renamed",
                start_datetime=_local(election.start_datetime),
                end_datetime=_local(election.end_datetime),
                number_of_seats="1",
                quorum="10",
                groups=[
                    {"id": "", "name": "Employees", "max_elected": "1"},
                    {"id": "", "name": "Employees", "max_elected": "2"},
                ],
            ),
        )

        self.assertEqual(resp.status_code, 400)
        self.assertEqual(resp.json()["errors"]["__all__"], ["Each exclusion group name can only be used once."])
        self.assertFalse(ExclusionGroup.objects.filter(election=election).exists())

    def test_save_rejects_a_candidate_in_two_exclusion_groups(self) -> None:
        self._login_as_manager()
        election = self._draft()

        resp = self._save(
            election.id,
            _save_data(
                name="Renamed",
                start_datetime=_local(election.start_datetime),
                end_datetime=_local(election.end_datetime),
                number_of_seats="1",
                quorum="10",
                groups=[
                    {"id": "", "name": "Employees", "max_elected": "1", "candidate_usernames": ["alice", "carol"]},
                    {"id": "", "name": "Region", "max_elected": "1", "candidate_usernames": ["alice"]},
                ],
            ),
        )

        self.assertEqual(resp.status_code, 400)
        (message,) = resp.json()["errors"]["__all__"]
        self.assertIn("alice", message)
        self.assertFalse(ExclusionGroup.objects.filter(election=election).exists())

    def test_save_allows_re_adding_a_candidate_removed_in_the_same_save(self) -> None:
        self._login_as_manager()
        election = self._draft()
        alice = Candidate.objects.create(election=election, freeipa_username="alice", nominated_by="bob")

        with patch(
            "core.views_elections.edit.elections_eligibility.validate_candidates_for_election",
            return_value=_ALL_VALID,
        ):
            resp = self._save(
                election.id,
                _save_data(
                    name="Draft",
                    start_datetime=_local(election.start_datetime),
                    end_datetime=_local(election.end_datetime),
                    number_of_seats="1",
                    quorum="10",
                    candidates=[
                        {"id": str(alice.id), "freeipa_username": "alice", "nominated_by": "bob", "description": "", "url": "", "DELETE": "on"},
                        {"id": "", "freeipa_username": "alice", "nominated_by": "bob", "description": "", "url": ""},
                    ],
                ),
            )

        self.assertEqual(resp.status_code, 200)
        self.assertEqual(Candidate.objects.filter(election=election, freeipa_username="alice").count(), 1)

    def test_save_removes_deleted_rows_and_links_group_candidates(self) -> None:
        self._login_as_manager()
        election = self._draft()
        alice = Candidate.objects.create(election=election, freeipa_username="alice", nominated_by="bob")
        gone = Candidate.objects.create(election=election, freeipa_username="gone", nominated_by="bob")
        old_group = ExclusionGroup.objects.create(election=election, name="Old group", max_elected=1)

        with patch(
            "core.views_elections.edit.elections_eligibility.validate_candidates_for_election",
            return_value=_ALL_VALID,
        ):
            resp = self._save(
                election.id,
                _save_data(
                    name=election.name,
                    start_datetime=_local(election.start_datetime),
                    end_datetime=_local(election.end_datetime),
                    number_of_seats="1",
                    quorum="10",
                    candidates=[
                        {"id": str(alice.id), "freeipa_username": "alice", "nominated_by": "bob", "description": "Blurb", "url": ""},
                        {"id": str(gone.id), "freeipa_username": "gone", "nominated_by": "bob", "description": "", "url": "", "DELETE": "on"},
                    ],
                    groups=[
                        {"id": str(old_group.id), "name": "Old group", "max_elected": "1", "DELETE": "on"},
                        {"id": "", "name": "New group", "max_elected": "1", "candidate_usernames": ["alice"]},
                    ],
                ),
            )

        self.assertEqual(resp.status_code, 200)
        self.assertEqual(list(Candidate.objects.filter(election=election).values_list("freeipa_username", flat=True)), ["alice"])
        alice.refresh_from_db()
        self.assertEqual(alice.description, "Blurb")
        group = ExclusionGroup.objects.get(election=election)
        self.assertEqual(group.name, "New group")
        self.assertEqual(list(group.candidates.values_list("freeipa_username", flat=True)), ["alice"])


@override_settings(ELECTION_ELIGIBILITY_MIN_MEMBERSHIP_AGE_DAYS=1)
class ElectionEditCreateModeGroupSelectionTests(_ElectionEditTestCase):
    def test_create_mode_save_draft_allows_group_candidate_selection_before_first_save(self) -> None:
        self._login_as_manager()
        now = timezone.now()
        mt = MembershipType.objects.create(code="voter", name="Voter", votes=1, category_id="individual", enabled=True)
        for username in ("alex", "sam"):
            Membership.objects.create(
                target_username=username,
                membership_type=mt,
                created_at=now - datetime.timedelta(days=30),
                expires_at=now + datetime.timedelta(days=365),
            )
        committee_group = FreeIPAGroup(settings.FREEIPA_ELECTION_COMMITTEE_GROUP, {"member_user": []})

        def _get_group(*, cn: str, require_fresh: bool = False) -> FreeIPAGroup:
            if str(cn) != committee_group.cn:
                raise FreeIPAMisconfiguredError("Unknown group")
            return committee_group

        with patch("core.elections_eligibility.get_freeipa_group_for_elections", side_effect=_get_group):
            resp = self._save(
                0,
                _save_data(
                    name="New draft",
                    start_datetime=_local(now + datetime.timedelta(days=10)),
                    end_datetime=_local(now + datetime.timedelta(days=11)),
                    number_of_seats="1",
                    quorum="50",
                    candidates=[{"id": "", "freeipa_username": "alex", "nominated_by": "sam", "description": "", "url": ""}],
                    groups=[{"id": "", "name": "Employees of X", "max_elected": "1", "candidate_usernames": ["alex"]}],
                ),
            )

        self.assertEqual(resp.status_code, 200)
        election = Election.objects.get(name="New draft")
        group = ExclusionGroup.objects.get(election=election, name="Employees of X")
        candidate = Candidate.objects.get(election=election, freeipa_username="alex")
        self.assertTrue(ExclusionGroupCandidate.objects.filter(exclusion_group=group, candidate=candidate).exists())


@override_settings(ELECTION_ELIGIBILITY_MIN_MEMBERSHIP_AGE_DAYS=1)
class ElectionCommitteeDisqualificationDraftTests(_ElectionEditTestCase):
    def _create_membership(self, *, username: str, now: datetime.datetime) -> None:
        mt, _created = MembershipType.objects.update_or_create(
            code="voter",
            defaults={"name": "Voter", "votes": 1, "category_id": "individual", "enabled": True},
        )
        Membership.objects.create(
            target_username=username,
            membership_type=mt,
            created_at=now - datetime.timedelta(days=30),
            expires_at=now + datetime.timedelta(days=365),
        )

    def _save_with_committee(self, committee_members: list[str]):
        now = timezone.now()
        self._create_membership(username="alice", now=now)
        self._create_membership(username="bob", now=now)
        committee_group = FreeIPAGroup(settings.FREEIPA_ELECTION_COMMITTEE_GROUP, {"member_user": committee_members})

        def _get_group(*, cn: str, require_fresh: bool = False) -> FreeIPAGroup:
            if str(cn) != committee_group.cn:
                raise FreeIPAMisconfiguredError("Unknown group")
            return committee_group

        def _get_user(username: str) -> FreeIPAUser | None:
            return FreeIPAUser(username, {"uid": [username], "memberof_group": []})

        with (
            patch("core.elections_eligibility.get_freeipa_group_for_elections", side_effect=_get_group),
            patch("core.freeipa.user.FreeIPAUser.get", side_effect=_get_user),
        ):
            return self._save(
                0,
                _save_data(
                    name="New draft",
                    start_datetime=_local(now + datetime.timedelta(days=10)),
                    end_datetime=_local(now + datetime.timedelta(days=11)),
                    number_of_seats="1",
                    quorum="50",
                    candidates=[{"id": "", "freeipa_username": "alice", "nominated_by": "bob", "description": "", "url": ""}],
                ),
            )

    def test_save_draft_rejects_a_candidate_and_nominator_without_membership(self) -> None:
        self._login_as_manager()

        resp = self._save(
            0,
            _save_data(
                name="New draft",
                candidates=[{"id": "", "freeipa_username": "alice", "nominated_by": "bob", "description": "", "url": ""}],
            ),
        )

        self.assertEqual(resp.status_code, 400)
        self.assertEqual(
            resp.json()["candidate_errors"],
            [
                {
                    "freeipa_username": ["User is not eligible."],
                    "nominated_by": ["Selected nominator is not eligible for this election."],
                }
            ],
        )
        self.assertFalse(Election.objects.exists())

    def test_save_draft_says_why_eligibility_could_not_be_checked(self) -> None:
        self._login_as_manager()

        resp = self._save(
            0,
            _save_data(
                name="New draft",
                eligible_group_cn="gone-group",
                candidates=[{"id": "", "freeipa_username": "alice", "nominated_by": "bob", "description": "", "url": ""}],
            ),
        )

        self.assertEqual(resp.status_code, 400)
        payload = resp.json()
        self.assertTrue(payload["error"])
        self.assertEqual(payload["errors"]["eligible_group_cn"], ["Unknown group."])
        self.assertFalse(Election.objects.exists())

    def test_save_draft_during_an_outage_does_not_call_the_group_unknown(self) -> None:
        self._login_as_manager()
        down = FreeIPAUnavailableError("down")

        with (
            patch("core.forms_elections.get_freeipa_group_for_elections", side_effect=down),
            patch("core.elections_eligibility.get_freeipa_group_for_elections", side_effect=down),
        ):
            resp = self._save(0, _save_data(name="New draft", eligible_group_cn="voters"))

        self.assertEqual(resp.status_code, 400)
        self.assertEqual(resp.json()["errors"]["eligible_group_cn"], ["FreeIPA is currently unavailable. Try again later."])
        self.assertFalse(Election.objects.exists())

    def test_save_draft_reports_a_malformed_email_field_and_saves_nothing(self) -> None:
        self._login_as_manager()

        resp = self._save(0, _save_data(name="New draft", email_template_id="first"))

        self.assertEqual(resp.status_code, 400)
        self.assertIn("email_template_id", resp.json()["errors"])
        self.assertFalse(Election.objects.exists())

    def test_save_draft_takes_a_malformed_organization_nominator_for_an_unknown_user(self) -> None:
        self._login_as_manager()
        row = {"id": "", "freeipa_username": "alice", "description": "", "url": ""}

        for nominator in ("org:acme", "org:0"):
            with self.subTest(nominator=nominator):
                resp = self._save(0, _save_data(name="New draft", candidates=[{**row, "nominated_by": nominator}]))

                self.assertEqual(resp.status_code, 400)
                self.assertEqual(
                    resp.json()["candidate_errors"][0]["nominated_by"],
                    ["Selected nominator is not eligible for this election."],
                )
                self.assertFalse(Election.objects.exists())

    def test_save_draft_rejects_committee_member_candidate(self) -> None:
        self._login_as_manager()

        resp = self._save_with_committee(["alice"])

        self.assertEqual(resp.status_code, 400)
        self.assertEqual(
            resp.json()["candidate_errors"][0]["freeipa_username"],
            ["Election committee members cannot be candidates for this election."],
        )
        self.assertFalse(Candidate.objects.filter(freeipa_username="alice").exists())

    def test_save_draft_rejects_committee_member_nominator(self) -> None:
        self._login_as_manager()

        resp = self._save_with_committee(["bob"])

        self.assertEqual(resp.status_code, 400)
        self.assertEqual(
            resp.json()["candidate_errors"][0]["nominated_by"],
            ["Election committee members cannot nominate candidates for this election."],
        )
        self.assertFalse(Candidate.objects.filter(freeipa_username="alice").exists())


@override_settings(ELECTION_ELIGIBILITY_MIN_MEMBERSHIP_AGE_DAYS=1)
class ElectionEditUtcTimesTests(_ElectionEditTestCase):
    """The editor's date fields are labelled UTC, whatever timezone the manager's profile names."""

    def _login_as_manager_in_paris(self) -> None:
        self._login_as_manager()
        self.enterContext(
            patch_freeipa_users(
                FreeIPAUser("admin", {"uid": ["admin"], "memberof_group": [], "fasTimezone": "Europe/Paris"})
            )
        )

    def test_times_are_read_and_written_as_utc(self) -> None:
        self._login_as_manager_in_paris()

        resp = self._save(
            0, _save_data(name="Paris draft", start_datetime="2030-01-10T10:00", end_datetime="2030-01-17T10:00")
        )

        self.assertEqual(resp.status_code, 200, resp.json())
        election = Election.objects.get(name="Paris draft")
        self.assertEqual(election.start_datetime, datetime.datetime(2030, 1, 10, 10, 0, tzinfo=datetime.UTC))
        payload = self.client.get(reverse("api-election-edit", args=[election.id])).json()["election"]
        self.assertEqual(payload["start_datetime"], "2030-01-10T10:00:00+00:00")
        self.assertEqual(payload["end_datetime"], "2030-01-17T10:00:00+00:00")

    def test_pickers_count_the_electorate_for_the_utc_start(self) -> None:
        self._login_as_manager_in_paris()
        MembershipType.objects.create(
            code="voter", name="Voter", category_id="individual", sort_order=1, enabled=True, votes=1
        )
        # Old enough for a start on the 10th (UTC), not for one on the 9th (the same typed time in Paris).
        Membership.objects.create(
            target_username="alice",
            membership_type_id="voter",
            created_at=datetime.datetime(2030, 1, 9, tzinfo=datetime.UTC),
            expires_at=datetime.datetime(2040, 1, 1, tzinfo=datetime.UTC),
        )

        resp = self.client.get(
            reverse("api-election-eligible-users-search", args=[0]),
            {"start_datetime": "2030-01-10T00:30", "count_only": "1"},
        )

        self.assertEqual(resp.json()["count"], 1)


class ElectionDraftProblemTests(_ElectionEditTestCase):
    """What keeps a saved draft from starting is returned, not thrown away."""

    END_BEFORE_START = {"end_datetime": ["The end must be after the start."]}

    def _payload_problems(self, election_id: int) -> dict[str, list[str]]:
        return self.client.get(reverse("api-election-edit", args=[election_id])).json()["problems"]

    def test_end_before_start_is_saved_and_reported_until_fixed(self) -> None:
        self._login_as_manager()
        data = _save_data(name="Board", start_datetime="2030-01-10T10:00", end_datetime="2030-01-09T10:00")

        resp = self._save(0, data)

        self.assertEqual(resp.status_code, 200, resp.json())
        self.assertEqual(resp.json()["problems"], self.END_BEFORE_START)
        election = Election.objects.get(name="Board")
        self.assertEqual(election.end_datetime, datetime.datetime(2030, 1, 9, 10, 0, tzinfo=datetime.UTC))
        self.assertEqual(self._payload_problems(election.id), self.END_BEFORE_START)

        fixed = self._save(election.id, {**data, "end_datetime": "2030-01-17T10:00", "number_of_seats": "1", "quorum": "10"})

        self.assertEqual(fixed.json(), {"ok": True, "election": {"id": election.id}})
        self.assertEqual(self._payload_problems(election.id), {})

    def test_missing_fields_are_no_problem(self) -> None:
        self._login_as_manager()

        self.assertEqual(self._payload_problems(0), {})
        resp = self._save(0, _save_data(name="Only a name"))

        self.assertEqual(resp.status_code, 200)
        self.assertNotIn("problems", resp.json())

    def test_values_the_draft_cannot_hold_are_reported_by_the_save(self) -> None:
        self._login_as_manager()
        election = self._draft(url="https://example.com/info")

        resp = self._save(
            election.id,
            _save_data(
                name="Draft",
                url="http://nowhere",
                start_datetime="2030-01-10T10:00",
                end_datetime="2030-01-17T10:00",
                number_of_seats="0",
                quorum="101",
            ),
        )

        self.assertEqual(resp.status_code, 200)
        self.assertEqual(set(resp.json()["problems"]), {"url", "number_of_seats", "quorum"})
        # None of them is stored, so none keeps the saved draft from starting.
        self.assertEqual(self._payload_problems(election.id), {})

    def test_an_unknown_group_is_a_problem_and_an_outage_is_not(self) -> None:
        self._login_as_manager()
        election = self._draft(eligible_group_cn="gone-group")
        lookup = "core.forms_elections.get_freeipa_group_for_elections"

        with patch(lookup, side_effect=FreeIPAMisconfiguredError("gone")):
            self.assertEqual(self._payload_problems(election.id), {"eligible_group_cn": ["Unknown group."]})
        with patch(lookup, side_effect=FreeIPAUnavailableError("down")):
            self.assertEqual(self._payload_problems(election.id), {})

    def test_a_name_too_long_to_store_is_refused(self) -> None:
        self._login_as_manager()

        resp = self._save(0, _save_data(name="n" * 256))

        self.assertEqual(resp.status_code, 400)
        self.assertIn("name", resp.json()["errors"])

    def test_an_exclusion_group_cap_is_checked_beside_other_problems(self) -> None:
        self._login_as_manager()

        resp = self._save(
            0,
            _save_data(
                name="Board",
                start_datetime="2030-01-10T10:00",
                end_datetime="2030-01-09T10:00",
                number_of_seats="1",
                groups=[{"id": "", "name": "Acme", "max_elected": "2"}],
            ),
        )

        self.assertEqual(resp.status_code, 400)
        self.assertIn("max_elected", resp.json()["group_errors"][0])
        self.assertFalse(Election.objects.exists())

    def test_an_end_that_is_over_is_a_problem_and_no_start_is_offered(self) -> None:
        self._login_as_manager()
        now = timezone.now()
        election = self._draft(
            start_datetime=now - datetime.timedelta(days=2), end_datetime=now - datetime.timedelta(days=1)
        )
        refusal = "The end date must be in the future. Extend it before starting the election."

        preview = self.client.get(reverse("api-election-start-preview", args=[election.id]))

        self.assertEqual(self._payload_problems(election.id), {"end_datetime": [refusal]})
        self.assertEqual((preview.status_code, preview.json()), (400, {"ok": False, "error": refusal}))

    def test_automatic_start_cannot_be_switched_on_while_the_draft_has_a_problem(self) -> None:
        self._login_as_manager()
        start = timezone.now() + datetime.timedelta(days=10)
        election = self._draft(start_datetime=start, end_datetime=start - datetime.timedelta(days=1))
        url = reverse("api-election-auto-start", args=[election.id])

        refused = self.client.post(url)

        self.assertEqual(refused.status_code, 400)
        self.assertIn("The end must be after the start.", refused.json()["error"])
        election.refresh_from_db()
        self.assertFalse(election.auto_start_enabled)

        # Switching it off starts nothing, so it always works.
        Election.objects.filter(pk=election.pk).update(auto_start_enabled=True)
        self.assertEqual(self.client.post(url).status_code, 200)
        election.refresh_from_db()
        self.assertFalse(election.auto_start_enabled)
