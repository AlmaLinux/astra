import datetime
import json
import re
from unittest.mock import patch

from django.db import connection
from django.test import TestCase
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone

from core.freeipa.user import FreeIPAUser
from core.models import (
    AccountInvitation,
    Membership,
    MembershipRequest,
    MembershipType,
    MembershipTypeCategory,
    Organization,
)
from core.permissions import (
    ASTRA_ADD_MEMBERSHIP,
    ASTRA_CHANGE_MEMBERSHIP,
    ASTRA_VIEW_MEMBERSHIP,
    ASTRA_VIEW_USER_DIRECTORY,
)
from core.tests.utils_test_data import FAR_FUTURE, grant_permission, login_as_freeipa
from core.views_organizations import _filter_organization_queryset_by_search


class OrganizationListPaginationTests(TestCase):
    _membership_table_pattern = re.compile(
        r"(?:from|join)\s+(?:\"|`|\[)?core_membership(?:\"|`|\])?(?:\s+(?:as\s+)?(?P<alias>[a-z_][a-z0-9_]*))?"
    )
    _membership_type_join_pattern = re.compile(
        r"\bjoin\s+(?:\"|`|\[)?core_membershiptype(?:\"|`|\])?\b"
    )
    def _query_count_for_table(self, queries: list[dict[str, str]], table_name: str) -> int:
        escaped_table_name = re.escape(table_name.lower())
        table_pattern = re.compile(
            rf"(?<![a-z0-9_])(?:\"|`|\[)?{escaped_table_name}(?:\"|`|\])?(?![a-z0-9_])"
        )
        return sum(1 for query in queries if table_pattern.search(query["sql"].lower()))

    def _is_membership_family_c_query(self, sql: str) -> bool:
        normalized_sql = sql.lower()
        if self._membership_type_join_pattern.search(normalized_sql) is None:
            return False

        membership_match = self._membership_table_pattern.search(normalized_sql)
        if membership_match is None:
            return False

        alias = membership_match.group("alias")
        has_target_org_in_filter = re.search(
            r"target_organization_id(?:\"|`|\])?\s+in\s*\(",
            normalized_sql,
        ) is not None
        if not has_target_org_in_filter:
            return False

        if alias:
            alias_target_pattern = re.compile(
                rf"\b{re.escape(alias)}\.(?:\"|`|\[)?target_organization_id(?:\"|`|\])?\b"
            )
            if alias_target_pattern.search(normalized_sql):
                return True

        return re.search(
            r"(?:\"|`|\[)?core_membership(?:\"|`|\])?\.(?:\"|`|\[)?target_organization_id(?:\"|`|\])?",
            normalized_sql,
        ) is not None

    def _query_count_for_membership_family_c(self, queries: list[dict[str, str]]) -> int:
        return sum(1 for query in queries if self._is_membership_family_c_query(query["sql"]))

    def test_query_count_for_table_matches_common_sql_table_quoting_styles(self) -> None:
        queries = [
            {"sql": 'SELECT * FROM "core_membershiprequest"'},
            {"sql": "SELECT * FROM core_membershiprequest"},
            {"sql": "SELECT * FROM `core_membershiprequest`"},
            {"sql": "SELECT * FROM [core_membershiprequest]"},
            {"sql": "SELECT * FROM core_membershiprequest_archive"},
        ]

        self.assertEqual(self._query_count_for_table(queries, "core_membershiprequest"), 4)

    def test_query_count_for_membership_family_c_detects_join_shape_variants(self) -> None:
        queries = [
            {
                "sql": (
                    'SELECT "core_membership"."id" FROM "core_membership" '
                    'INNER JOIN "core_membershiptype" '
                    'ON ("core_membership"."membership_type_id" = "core_membershiptype"."code") '
                    "WHERE \"core_membership\".\"target_organization_id\" IN (1,2)"
                )
            },
            {
                "sql": (
                    "SELECT cm.id FROM core_membership cm "
                    "JOIN core_membershiptype mt ON (cm.membership_type_id = mt.code) "
                    "WHERE cm.target_organization_id IN (3,4)"
                )
            },
            {
                "sql": 'SELECT * FROM "core_membership" WHERE "core_membership"."target_organization_id" = 1'
            },
            {
                "sql": "SELECT * FROM core_membershiptype JOIN core_membershiptypecategory ON (1=1)",
            },
            {
                "sql": (
                    "SELECT mr.id FROM core_membershiprequest mr "
                    "JOIN core_membershiptype mt ON (mr.membership_type_id = mt.code) "
                    "WHERE mr.target_organization_id IN (7,8)"
                )
            },
        ]

        self.assertEqual(self._query_count_for_membership_family_c(queries), 2)

    def _ensure_org_membership_types(self) -> tuple[MembershipType, MembershipType]:
        MembershipTypeCategory.objects.update_or_create(
            pk="mirror",
            defaults={
                "is_individual": False,
                "is_organization": True,
                "sort_order": 0,
            },
        )
        MembershipTypeCategory.objects.update_or_create(
            pk="sponsorship",
            defaults={
                "is_individual": False,
                "is_organization": True,
                "sort_order": 1,
            },
        )
        mirror_type, _ = MembershipType.objects.update_or_create(
            code="mirror",
            defaults={
                "name": "Mirror",
                "category_id": "mirror",
                "sort_order": 0,
                "enabled": True,
            },
        )
        sponsor_type, _ = MembershipType.objects.update_or_create(
            code="sponsor",
            defaults={
                "name": "Sponsor",
                "category_id": "sponsorship",
                "sort_order": 0,
                "enabled": True,
            },
        )
        return mirror_type, sponsor_type

    def _get_cards(self, params: dict[str, str] | None = None) -> dict[str, object]:
        response = self.client.get(reverse("api-organizations"), params or {})
        self.assertEqual(response.status_code, 200)
        return response.json()

    @staticmethod
    def _names(payload: dict[str, object], card: str) -> list[str]:
        return [item["name"] for item in payload[f"{card}_card"]["items"]]

    @staticmethod
    def _pagination(payload: dict[str, object], card: str) -> dict[str, object]:
        return payload[f"{card}_card"]["pagination"]

    def test_organizations_list_paginates_with_stable_ordering(self) -> None:
        _, sponsor_type = self._ensure_org_membership_types()
        grant_permission("reviewer", ASTRA_VIEW_MEMBERSHIP)
        login_as_freeipa(self.client, "reviewer")

        for index in range(26):
            organization = Organization.objects.create(
                name=f"Org {index:02d}",
                representative=f"rep-{index}",
            )
            Membership.objects.create(expires_at=FAR_FUTURE, target_organization=organization, membership_type=sponsor_type)

        reviewer = FreeIPAUser(
            "reviewer",
            {"uid": ["reviewer"], "memberof_group": [], "c": ["US"]},
        )

        with patch("core.freeipa.user.FreeIPAUser.get", return_value=reviewer):
            page_1 = self._get_cards()

        self.assertEqual(self._pagination(page_1, "sponsor")["page"], 1)
        self.assertEqual(self._pagination(page_1, "sponsor")["num_pages"], 2)

        page_1_names = self._names(page_1, "sponsor")
        expected_names = [f"Org {index:02d}" for index in range(26)]
        per_page = len(page_1_names)
        self.assertEqual(page_1_names, expected_names[:per_page])
        self.assertEqual(self._names(page_1, "mirror"), [])

        with patch("core.freeipa.user.FreeIPAUser.get", return_value=reviewer):
            page_2 = self._get_cards({"page_sponsor": "2"})

        self.assertEqual(self._pagination(page_2, "sponsor")["page"], 2)
        self.assertEqual(self._names(page_2, "sponsor"), expected_names[per_page:])

    def test_organizations_list_paginates_search_results(self) -> None:
        _, sponsor_type = self._ensure_org_membership_types()
        grant_permission("reviewer", ASTRA_VIEW_MEMBERSHIP)
        login_as_freeipa(self.client, "reviewer")

        for index in range(26):
            match_org = Organization.objects.create(
                name=f"Match Org {index:02d}",
                representative=f"rep-match-{index}",
            )
            Membership.objects.create(expires_at=FAR_FUTURE, target_organization=match_org, membership_type=sponsor_type)
        for index in range(3):
            other_org = Organization.objects.create(
                name=f"Other Org {index:02d}",
                representative=f"rep-other-{index}",
            )
            Membership.objects.create(expires_at=FAR_FUTURE, target_organization=other_org, membership_type=sponsor_type)

        reviewer = FreeIPAUser(
            "reviewer",
            {"uid": ["reviewer"], "memberof_group": [], "c": ["US"]},
        )

        with patch("core.freeipa.user.FreeIPAUser.get", return_value=reviewer):
            page_1 = self._get_cards({"q_sponsor": "match", "q_mirror": "mirror-term", "page_mirror": "2"})

        self.assertEqual(page_1["sponsor_card"]["q"], "match")
        self.assertEqual(page_1["mirror_card"]["q"], "mirror-term")
        self.assertEqual(self._pagination(page_1, "sponsor")["page"], 1)
        self.assertEqual(self._pagination(page_1, "sponsor")["num_pages"], 2)
        per_page = len(self._names(page_1, "sponsor"))

        with patch("core.freeipa.user.FreeIPAUser.get", return_value=reviewer):
            page_2 = self._get_cards({"q_sponsor": "match", "page_sponsor": "2"})

        self.assertEqual(self._pagination(page_2, "sponsor")["page"], 2)
        expected_names = [f"Match Org {index:02d}" for index in range(26)]
        self.assertEqual(self._names(page_2, "sponsor"), expected_names[per_page:])

    def test_organizations_list_non_manager_shows_only_claimed_orgs(self) -> None:
        mirror_type, sponsor_type = self._ensure_org_membership_types()
        login_as_freeipa(self.client, "alice")

        claimed_mirror = Organization.objects.create(name="Claimed Mirror", representative="alice")
        claimed_sponsor = Organization.objects.create(name="Claimed Sponsor", representative="bob")
        Organization.objects.create(name="Claimed No Membership", representative="carol")
        unclaimed_mirror = Organization.objects.create(name="Unclaimed Mirror", representative="")

        Membership.objects.create(expires_at=FAR_FUTURE, target_organization=claimed_mirror, membership_type=mirror_type)
        Membership.objects.create(expires_at=FAR_FUTURE, target_organization=claimed_sponsor, membership_type=sponsor_type)
        Membership.objects.create(expires_at=FAR_FUTURE, target_organization=unclaimed_mirror, membership_type=mirror_type)

        representative = FreeIPAUser(
            "alice",
            {"uid": ["alice"], "memberof_group": [], "c": ["US"]},
        )

        with patch("core.freeipa.user.FreeIPAUser.get", return_value=representative):
            payload = self._get_cards()

        for card in ("sponsor", "mirror"):
            self.assertEqual(self._pagination(payload, card)["num_pages"], 1)
        self.assertEqual(self._names(payload, "sponsor"), ["Claimed Sponsor"])
        self.assertEqual(self._names(payload, "mirror"), ["Claimed Mirror"])

    def test_manager_can_filter_organizations_by_claimed_status_token(self) -> None:
        _, sponsor_type = self._ensure_org_membership_types()
        grant_permission("manager", ASTRA_CHANGE_MEMBERSHIP)
        login_as_freeipa(self.client, "manager")

        acme_claimed = Organization.objects.create(
            name="Acme Claimed",
            representative="acme-rep",
        )
        acme_unclaimed = Organization.objects.create(
            name="Acme Unclaimed",
            representative="",
        )
        bravo_claimed = Organization.objects.create(
            name="Bravo Claimed",
            representative="bravo-rep",
        )
        for organization in (acme_claimed, acme_unclaimed, bravo_claimed):
            Membership.objects.create(expires_at=FAR_FUTURE, target_organization=organization, membership_type=sponsor_type)

        manager = FreeIPAUser(
            "manager",
            {"uid": ["manager"], "memberof_group": [], "c": ["US"]},
        )

        with patch("core.freeipa.user.FreeIPAUser.get", return_value=manager):
            payload = self._get_cards({"q_sponsor": "is:claimed acme"})

        self.assertEqual(self._names(payload, "sponsor"), ["Acme Claimed"])

    def test_manager_can_filter_organizations_by_unclaimed_status_token(self) -> None:
        _, sponsor_type = self._ensure_org_membership_types()
        grant_permission("manager", ASTRA_CHANGE_MEMBERSHIP)
        login_as_freeipa(self.client, "manager")

        acme_claimed = Organization.objects.create(
            name="Acme Claimed",
            representative="acme-rep",
        )
        acme_unclaimed = Organization.objects.create(
            name="Acme Unclaimed",
            representative="",
        )
        bravo_unclaimed = Organization.objects.create(
            name="Bravo Unclaimed",
            representative="",
        )
        for organization in (acme_claimed, acme_unclaimed, bravo_unclaimed):
            Membership.objects.create(expires_at=FAR_FUTURE, target_organization=organization, membership_type=sponsor_type)

        manager = FreeIPAUser(
            "manager",
            {"uid": ["manager"], "memberof_group": [], "c": ["US"]},
        )

        with patch("core.freeipa.user.FreeIPAUser.get", return_value=manager):
            payload = self._get_cards({"q_sponsor": "is:unclaimed acme"})

        self.assertEqual(self._names(payload, "sponsor"), ["Acme Unclaimed"])

    def test_view_only_user_can_filter_by_claimed_status_token_only_query(self) -> None:
        _, sponsor_type = self._ensure_org_membership_types()
        grant_permission("reviewer", ASTRA_VIEW_MEMBERSHIP)
        login_as_freeipa(self.client, "reviewer")

        acme_claimed = Organization.objects.create(
            name="Acme Claimed",
            representative="acme-rep",
        )
        acme_unclaimed = Organization.objects.create(
            name="Acme Unclaimed",
            representative="",
        )
        bravo_claimed = Organization.objects.create(
            name="Bravo Claimed",
            representative="bravo-rep",
        )
        for organization in (acme_claimed, acme_unclaimed, bravo_claimed):
            Membership.objects.create(expires_at=FAR_FUTURE, target_organization=organization, membership_type=sponsor_type)

        reviewer = FreeIPAUser(
            "reviewer",
            {"uid": ["reviewer"], "memberof_group": [], "c": ["US"]},
        )

        with patch("core.freeipa.user.FreeIPAUser.get", return_value=reviewer):
            payload = self._get_cards({"q_sponsor": "is:claimed"})

        self.assertEqual(self._names(payload, "sponsor"), ["Acme Claimed", "Bravo Claimed"])

    def test_view_only_user_gets_no_results_for_conflicting_status_tokens(self) -> None:
        _, sponsor_type = self._ensure_org_membership_types()
        grant_permission("reviewer", ASTRA_VIEW_MEMBERSHIP)
        login_as_freeipa(self.client, "reviewer")

        acme_claimed = Organization.objects.create(
            name="Acme Claimed",
            representative="acme-rep",
        )
        acme_unclaimed = Organization.objects.create(
            name="Acme Unclaimed",
            representative="",
        )
        for organization in (acme_claimed, acme_unclaimed):
            Membership.objects.create(expires_at=FAR_FUTURE, target_organization=organization, membership_type=sponsor_type)

        reviewer = FreeIPAUser(
            "reviewer",
            {"uid": ["reviewer"], "memberof_group": [], "c": ["US"]},
        )

        with patch("core.freeipa.user.FreeIPAUser.get", return_value=reviewer):
            payload = self._get_cards({"q_sponsor": "is:claimed is:unclaimed"})

        self.assertEqual(self._names(payload, "sponsor"), [])

    def test_manager_treats_unknown_status_token_as_plain_text(self) -> None:
        _, sponsor_type = self._ensure_org_membership_types()
        grant_permission("manager", ASTRA_CHANGE_MEMBERSHIP)
        login_as_freeipa(self.client, "manager")

        organization = Organization.objects.create(
            name="Acme Claimed",
            representative="acme-rep",
        )
        Membership.objects.create(expires_at=FAR_FUTURE, target_organization=organization, membership_type=sponsor_type)

        manager = FreeIPAUser(
            "manager",
            {"uid": ["manager"], "memberof_group": [], "c": ["US"]},
        )

        with patch("core.freeipa.user.FreeIPAUser.get", return_value=manager):
            payload = self._get_cards({"q_sponsor": "is:pending acme"})

        self.assertEqual(self._names(payload, "sponsor"), [])

    def test_manager_can_filter_organizations_by_membership_type_tokens(self) -> None:
        grant_permission("manager", ASTRA_CHANGE_MEMBERSHIP)
        login_as_freeipa(self.client, "manager")

        MembershipTypeCategory.objects.update_or_create(
            pk="mirror",
            defaults={
                "is_individual": False,
                "is_organization": True,
                "sort_order": 0,
            },
        )
        MembershipTypeCategory.objects.update_or_create(
            pk="sponsorship",
            defaults={
                "is_individual": False,
                "is_organization": True,
                "sort_order": 1,
            },
        )
        MembershipTypeCategory.objects.update_or_create(
            pk="community",
            defaults={
                "is_individual": False,
                "is_organization": True,
                "sort_order": 2,
            },
        )
        MembershipType.objects.update_or_create(
            code="mirror",
            defaults={
                "name": "Mirror",
                "category_id": "mirror",
                "sort_order": 0,
                "enabled": True,
            },
        )
        MembershipType.objects.update_or_create(
            code="sponsor",
            defaults={
                "name": "Sponsor",
                "category_id": "sponsorship",
                "sort_order": 0,
                "enabled": True,
            },
        )
        MembershipType.objects.update_or_create(
            code="gold",
            defaults={
                "name": "Gold",
                "category_id": "community",
                "sort_order": 0,
                "enabled": True,
            },
        )

        mirror_org = Organization.objects.create(name="Acme Mirror", representative="rep-mirror")
        sponsor_org = Organization.objects.create(name="Acme Sponsor", representative="rep-sponsor")
        gold_org = Organization.objects.create(name="Acme Gold", representative="rep-gold")
        expired_org = Organization.objects.create(name="Acme Mirror Expired", representative="rep-expired")

        Membership.objects.create(expires_at=FAR_FUTURE, target_organization=mirror_org, membership_type_id="mirror")
        Membership.objects.create(expires_at=FAR_FUTURE, target_organization=sponsor_org, membership_type_id="sponsor")
        Membership.objects.create(expires_at=FAR_FUTURE, target_organization=gold_org, membership_type_id="gold")
        Membership.objects.create(
            target_organization=expired_org,
            membership_type_id="mirror",
            expires_at=timezone.now() - datetime.timedelta(days=1),
        )

        manager = FreeIPAUser(
            "manager",
            {"uid": ["manager"], "memberof_group": [], "c": ["US"]},
        )

        expected_results = {
            "is:mirror acme": ([], ["Acme Mirror"]),
            "is:sponsor acme": (["Acme Sponsor"], []),
            "is:gold acme": ([], ["Acme Gold"]),
        }

        with patch("core.freeipa.user.FreeIPAUser.get", return_value=manager):
            for query, (expected_sponsor_names, expected_mirror_names) in expected_results.items():
                with self.subTest(query=query):
                    payload = self._get_cards({"q_sponsor": query, "q_mirror": query})
                    self.assertEqual(self._names(payload, "sponsor"), expected_sponsor_names)
                    self.assertEqual(self._names(payload, "mirror"), expected_mirror_names)

    def test_each_card_searches_and_pages_independently(self) -> None:
        mirror_type, sponsor_type = self._ensure_org_membership_types()
        grant_permission("reviewer", ASTRA_VIEW_MEMBERSHIP)
        login_as_freeipa(self.client, "reviewer")

        for index in range(26):
            sponsor_org = Organization.objects.create(name=f"Sponsor Org {index:02d}", representative=f"s-{index}")
            mirror_org = Organization.objects.create(name=f"Mirror Org {index:02d}", representative=f"m-{index}")
            Membership.objects.create(expires_at=FAR_FUTURE, target_organization=sponsor_org, membership_type=sponsor_type)
            Membership.objects.create(expires_at=FAR_FUTURE, target_organization=mirror_org, membership_type=mirror_type)

        reviewer = FreeIPAUser(
            "reviewer",
            {"uid": ["reviewer"], "memberof_group": [], "c": ["US"]},
        )

        with patch("core.freeipa.user.FreeIPAUser.get", return_value=reviewer):
            payload = self._get_cards(
                {"q_sponsor": "Sponsor Org", "page_sponsor": "2", "q_mirror": "Mirror Org", "page_mirror": "2"}
            )

        self.assertEqual(payload["sponsor_card"]["q"], "Sponsor Org")
        self.assertEqual(payload["mirror_card"]["q"], "Mirror Org")
        self.assertEqual(self._pagination(payload, "sponsor")["page"], 2)
        self.assertEqual(self._pagination(payload, "mirror")["page"], 2)
        sponsor_pagination = self._pagination(payload, "sponsor")
        first_index = (sponsor_pagination["page"] - 1) * sponsor_pagination["page_size"]
        self.assertEqual(self._names(payload, "sponsor"), [f"Sponsor Org {index:02d}" for index in range(first_index, 26)])
        self.assertEqual(self._names(payload, "mirror"), [f"Mirror Org {index:02d}" for index in range(first_index, 26)])

    def test_mirror_search_filters_only_mirror_results(self) -> None:
        mirror_type, sponsor_type = self._ensure_org_membership_types()
        grant_permission("reviewer", ASTRA_VIEW_MEMBERSHIP)
        login_as_freeipa(self.client, "reviewer")

        sponsor_alpha = Organization.objects.create(name="Sponsor Alpha", representative="s-alpha")
        sponsor_beta = Organization.objects.create(name="Sponsor Beta", representative="s-beta")
        mirror_match = Organization.objects.create(name="Mirror Match", representative="m-match")
        mirror_other = Organization.objects.create(name="Mirror Other", representative="m-other")

        Membership.objects.create(expires_at=FAR_FUTURE, target_organization=sponsor_alpha, membership_type=sponsor_type)
        Membership.objects.create(expires_at=FAR_FUTURE, target_organization=sponsor_beta, membership_type=sponsor_type)
        Membership.objects.create(expires_at=FAR_FUTURE, target_organization=mirror_match, membership_type=mirror_type)
        Membership.objects.create(expires_at=FAR_FUTURE, target_organization=mirror_other, membership_type=mirror_type)

        reviewer = FreeIPAUser(
            "reviewer",
            {"uid": ["reviewer"], "memberof_group": [], "c": ["US"]},
        )

        with patch("core.freeipa.user.FreeIPAUser.get", return_value=reviewer):
            payload = self._get_cards({"q_mirror": "Match"})

        self.assertEqual(self._names(payload, "sponsor"), ["Sponsor Alpha", "Sponsor Beta"])
        self.assertEqual(self._names(payload, "mirror"), ["Mirror Match"])

    def test_sponsor_search_matches_representative_display_name(self) -> None:
        _mirror_type, sponsor_type = self._ensure_org_membership_types()
        grant_permission("alice", ASTRA_VIEW_USER_DIRECTORY)
        login_as_freeipa(self.client, "alice")

        matched_org = Organization.objects.create(name="Infra Services", representative="alice")
        other_org = Organization.objects.create(name="Other Services", representative="bob")
        Membership.objects.create(expires_at=FAR_FUTURE, target_organization=matched_org, membership_type=sponsor_type)
        Membership.objects.create(expires_at=FAR_FUTURE, target_organization=other_org, membership_type=sponsor_type)

        viewer = FreeIPAUser(
            "alice",
            {"uid": ["alice"], "memberof_group": [], "c": ["US"]},
        )

        with (
            patch("core.freeipa.user.FreeIPAUser.get", return_value=viewer),
            patch(
                "core.views_organizations.search_freeipa_users",
                return_value=[
                    FreeIPAUser(
                        "alice",
                        {
                            "uid": ["alice"],
                            "displayname": ["Alice Example"],
                            "mail": ["alice@example.org"],
                        },
                    )
                ],
            ),
        ):
            payload = self._get_cards({"q_sponsor": "Example"})

        self.assertEqual(self._names(payload, "sponsor"), ["Infra Services"])

    def test_sponsor_search_does_not_lookup_representatives_without_directory_access(self) -> None:
        _mirror_type, sponsor_type = self._ensure_org_membership_types()
        login_as_freeipa(self.client, "alice")

        matched_org = Organization.objects.create(name="Infra Services", representative="alice")
        Membership.objects.create(expires_at=FAR_FUTURE, target_organization=matched_org, membership_type=sponsor_type)

        viewer = FreeIPAUser(
            "alice",
            {"uid": ["alice"], "memberof_group": [], "c": ["US"]},
        )

        with (
            patch("core.freeipa.user.FreeIPAUser.get", return_value=viewer),
            patch(
                "core.views_organizations.search_freeipa_users",
                side_effect=AssertionError("directory lookup should not run without user-directory access"),
            ),
        ):
            payload = self._get_cards({"q_sponsor": "Example"})

        self.assertEqual(self._names(payload, "sponsor"), [])

    def test_filter_organization_queryset_by_search_is_input_driven_for_representatives(self) -> None:
        Organization.objects.create(name="Infra Services", representative="alice")

        with patch(
            "core.views_organizations.search_freeipa_users",
            side_effect=AssertionError("helper must not run implicit representative lookup"),
        ):
            unmatched = _filter_organization_queryset_by_search(
                Organization.objects.all(),
                q="Example",
                can_manage_memberships=False,
            )

        self.assertEqual([organization.name for organization in unmatched], [])

        with patch(
            "core.views_organizations.search_freeipa_users",
            side_effect=AssertionError("helper must not run implicit representative lookup"),
        ):
            matched = _filter_organization_queryset_by_search(
                Organization.objects.all(),
                q="Example",
                can_manage_memberships=False,
                matched_representative_usernames={"alice"},
            )

        self.assertEqual([organization.name for organization in matched], ["Infra Services"])

    def test_organizations_api_badges_show_sponsorship_before_mirror(self) -> None:
        self._ensure_org_membership_types()
        sponsor_priority = MembershipType.objects.create(
            code="sponsor-priority",
            name="Sponsor Priority Badge",
            category_id="sponsorship",
            sort_order=20,
            enabled=True,
        )
        mirror_priority = MembershipType.objects.create(
            code="mirror-priority",
            name="Mirror Priority Badge",
            category_id="mirror",
            sort_order=10,
            enabled=True,
        )

        grant_permission("reviewer", ASTRA_VIEW_MEMBERSHIP)
        login_as_freeipa(self.client, "reviewer")

        org = Organization.objects.create(name="Badge Order Org", representative="org-rep")
        Membership.objects.create(expires_at=FAR_FUTURE, target_organization=org, membership_type=mirror_priority)
        Membership.objects.create(expires_at=FAR_FUTURE, target_organization=org, membership_type=sponsor_priority)

        reviewer = FreeIPAUser(
            "reviewer",
            {"uid": ["reviewer"], "memberof_group": [], "c": ["US"]},
        )

        with patch("core.freeipa.user.FreeIPAUser.get", return_value=reviewer):
            response = self.client.get(reverse("api-organizations"), HTTP_ACCEPT="application/json")

        self.assertEqual(response.status_code, 200)
        payload = json.loads(response.content)
        sponsor_item = next(
            item for item in payload["sponsor_card"]["items"] if item["name"] == "Badge Order Org"
        )
        badge_labels = [badge["name"] for badge in sponsor_item["memberships"]]
        sponsor_position = badge_labels.index("Sponsor Priority Badge")
        mirror_position = badge_labels.index("Mirror Priority Badge")
        self.assertLess(
            sponsor_position,
            mirror_position,
            "Expected sponsorship badge to render before mirror badge.",
        )

    def test_organizations_api_keeps_membership_review_query_families_constant(self) -> None:
        mirror_type, sponsor_type = self._ensure_org_membership_types()
        grant_permission("reviewer", ASTRA_ADD_MEMBERSHIP)
        login_as_freeipa(self.client, "reviewer")

        MembershipRequest.objects.create(
            requested_username="pending-user",
            membership_type_id="mirror",
            status=MembershipRequest.Status.pending,
        )
        MembershipRequest.objects.create(
            requested_username="on-hold-user",
            membership_type_id="sponsor",
            status=MembershipRequest.Status.on_hold,
        )
        AccountInvitation.objects.create(
            email="accepted@example.com",
            full_name="Accepted User",
            invited_by_username="reviewer",
            accepted_at=timezone.now(),
        )

        def query_family_counts_for_org_pair_count(org_pair_count: int) -> tuple[int, int, int]:
            Organization.objects.all().delete()
            Membership.objects.all().delete()

            for index in range(org_pair_count):
                sponsor_org = Organization.objects.create(
                    name=f"Sponsor {index:02d}",
                    representative=f"s-{index:02d}",
                )
                mirror_org = Organization.objects.create(
                    name=f"Mirror {index:02d}",
                    representative=f"m-{index:02d}",
                )
                Membership.objects.create(expires_at=FAR_FUTURE, target_organization=sponsor_org, membership_type=sponsor_type)
                Membership.objects.create(expires_at=FAR_FUTURE, target_organization=mirror_org, membership_type=mirror_type)

            reviewer = FreeIPAUser(
                "reviewer",
                {"uid": ["reviewer"], "memberof_group": [], "c": ["US"]},
            )

            with (
                patch("core.freeipa.user.FreeIPAUser.get", return_value=reviewer),
                patch("core.freeipa.user.FreeIPAUser.all", return_value=[]),
                CaptureQueriesContext(connection) as query_context,
            ):
                response = self.client.get(reverse("api-organizations"), HTTP_ACCEPT="application/json")

            self.assertEqual(response.status_code, 200)
            executed_queries = [
                query
                for query in query_context.captured_queries
                if query["sql"].strip().lower().startswith("select")
            ]
            return (
                self._query_count_for_table(executed_queries, "core_membershiprequest"),
                self._query_count_for_table(executed_queries, "core_accountinvitation"),
                self._query_count_for_membership_family_c(executed_queries),
            )

        small_counts = query_family_counts_for_org_pair_count(4)
        large_counts = query_family_counts_for_org_pair_count(40)

        self.assertEqual(
            small_counts,
            large_counts,
            "Membership review query families should remain constant across small and large organization sets.",
        )
        # Counts statements that mention the table: each active-membership query also embeds the
        # open-request subquery, on top of the two request queries proper.
        self.assertLessEqual(small_counts[0], 5)
        self.assertLessEqual(small_counts[1], 1)
        self.assertLessEqual(small_counts[2], 3)
