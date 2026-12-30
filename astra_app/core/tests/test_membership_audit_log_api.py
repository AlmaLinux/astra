import datetime
from unittest.mock import Mock, patch

from django.conf import settings
from django.core.cache import cache
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from core.models import FreeIPAPermissionGrant, MembershipLog, MembershipRequest, MembershipType, Organization
from core.permissions import ASTRA_ADD_MEMBERSHIP, ASTRA_VIEW_MEMBERSHIP
from core.tests.utils_test_data import (
    FAR_FUTURE,
    ensure_core_categories,
    ensure_membership_type,
    grant_permission,
    login_as_freeipa,
    make_freeipa_user,
    patch_freeipa_users,
)


class MembershipAuditLogApiTests(TestCase):
    def setUp(self) -> None:
        super().setUp()
        ensure_core_categories()
        grant_permission(
            settings.FREEIPA_MEMBERSHIP_COMMITTEE_GROUP,
            ASTRA_VIEW_MEMBERSHIP,
            principal_type=FreeIPAPermissionGrant.PrincipalType.group,
        )
        ensure_membership_type("individual")

    def _page_query(self, *, length: int = 50) -> dict[str, str]:
        return {"page": "1", "page_size": str(length)}

    def test_membership_audit_log_api_requires_permission(self) -> None:
        login_as_freeipa(self.client, "unprivileged")
        unprivileged = make_freeipa_user("unprivileged", groups=[])

        with patch_freeipa_users(unprivileged):
            response = self.client.get(
                reverse("api-membership-audit-log-detail"),
                data=self._page_query(),
                HTTP_ACCEPT="application/json",
            )

        self.assertEqual(response.status_code, 403)
        self.assertEqual(response.json()["error"], "Permission denied.")

    def test_membership_audit_log_api_returns_paginated_envelope_and_row_contract(self) -> None:
        req = MembershipRequest.objects.create(
            requested_username="alice",
            membership_type_id="individual",
            responses=[{"Contributions": "Patch submissions"}],
        )
        MembershipLog.objects.create(
            actor_username="reviewer",
            target_username="alice",
            membership_type_id="individual",
            membership_request=req,
            action=MembershipLog.Action.requested,
            created_at=timezone.now(),
        )

        login_as_freeipa(self.client, "reviewer")
        reviewer = make_freeipa_user(
            "reviewer",
            email="reviewer@example.com",
            groups=[settings.FREEIPA_MEMBERSHIP_COMMITTEE_GROUP],
        )

        with patch_freeipa_users(reviewer):
            response = self.client.get(
                reverse("api-membership-audit-log-detail"),
                data=self._page_query(),
                HTTP_ACCEPT="application/json",
            )

        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertEqual(payload["pagination"], {"count": 1, "page": 1, "num_pages": 1, "page_size": 50})
        row = payload["data"][0]
        self.assertIn("log_id", row)
        self.assertEqual(row["actor_username"], "reviewer")
        self.assertEqual(row["membership_name"], "Individual")
        self.assertEqual(row["action"], MembershipLog.Action.requested)
        self.assertEqual(row["target"], {"kind": "user", "id": None, "name": "alice", "deleted": False})
        self.assertEqual(row["request"]["request_id"], req.pk)
        self.assertNotIn("url", row["request"])
        self.assertEqual(row["request"]["responses"][0]["question"], "Contributions")
        self.assertEqual(row["request"]["responses"][0]["answer_text"], "Patch submissions")

    def test_membership_audit_log_is_available_to_manage_only_committee_members(self) -> None:
        # Any manage permission counts as membership view (membership_review_permissions), as on the sidebar.
        grant_permission(
            "membership-adders",
            ASTRA_ADD_MEMBERSHIP,
            principal_type=FreeIPAPermissionGrant.PrincipalType.group,
        )
        login_as_freeipa(self.client, "adder")
        adder = make_freeipa_user("adder", groups=["membership-adders"])

        with patch_freeipa_users(adder):
            page_response = self.client.get(reverse("membership-audit-log"))
            api_response = self.client.get(reverse("api-membership-audit-log-detail"), data=self._page_query())

        self.assertEqual(page_response.status_code, 200)
        self.assertEqual(api_response.status_code, 200)

    def test_membership_audit_log_api_filters_by_username_org_and_query(self) -> None:
        org = Organization.objects.create(name="Example Org", business_contact_email="contact@example.com")
        MembershipLog.objects.create(
            actor_username="reviewer",
            target_username="alice",
            membership_type_id="individual",
            action=MembershipLog.Action.approved,
            expires_at=FAR_FUTURE,
            created_at=timezone.now(),
        )
        MembershipLog.objects.create(
            actor_username="reviewer",
            target_organization=org,
            membership_type_id="individual",
            action=MembershipLog.Action.terminated,
            created_at=timezone.now() + datetime.timedelta(seconds=1),
        )

        login_as_freeipa(self.client, "reviewer")
        reviewer = make_freeipa_user(
            "reviewer",
            email="reviewer@example.com",
            groups=[settings.FREEIPA_MEMBERSHIP_COMMITTEE_GROUP],
        )

        cache.clear()
        with patch_freeipa_users(reviewer), patch("core.freeipa_directory._user_find_rows", return_value=[]):
            resp_username = self.client.get(
                reverse("api-membership-audit-log-detail"),
                data={**self._page_query(), "username": "alice"},
                HTTP_ACCEPT="application/json",
            )
            resp_org = self.client.get(
                reverse("api-membership-audit-log-detail"),
                data={**self._page_query(), "organization": str(org.pk)},
                HTTP_ACCEPT="application/json",
            )
            resp_query = self.client.get(
                reverse("api-membership-audit-log-detail"),
                data={**self._page_query(), "q": "terminated"},
                HTTP_ACCEPT="application/json",
            )

        self.assertEqual(resp_username.status_code, 200)
        self.assertEqual(resp_username.json()["pagination"]["count"], 1)
        self.assertEqual(resp_username.json()["data"][0]["target"]["kind"], "user")

        self.assertEqual(resp_org.status_code, 200)
        self.assertEqual(resp_org.json()["pagination"]["count"], 1)
        self.assertEqual(resp_org.json()["data"][0]["target"]["kind"], "organization")

        self.assertEqual(resp_query.status_code, 200)
        self.assertEqual(resp_query.json()["pagination"]["count"], 1)
        self.assertEqual(resp_query.json()["data"][0]["action"], MembershipLog.Action.terminated)

    def _search(self, *, q: str, directory: list[dict[str, object]]) -> tuple[dict[str, object], Mock]:
        """The audit log API's answer to `q`, with `directory` as the FreeIPA user listing."""
        cache.clear()
        login_as_freeipa(self.client, "reviewer")
        reviewer = make_freeipa_user("reviewer", groups=[settings.FREEIPA_MEMBERSHIP_COMMITTEE_GROUP])
        with (
            patch_freeipa_users(reviewer),
            patch("core.freeipa_directory._user_find_rows", return_value=directory) as user_find,
        ):
            response = self.client.get(
                reverse("api-membership-audit-log-detail"), data={**self._page_query(), "q": q}
            )
        self.assertEqual(response.status_code, 200)
        return response.json(), user_find

    def test_membership_audit_log_search_finds_people_and_organizations_by_name(self) -> None:
        org = Organization.objects.create(name="Acme Hosting")
        for actor, target in (("reviewer", "regular32"), ("regular32", "other"), ("reviewer", "private32")):
            MembershipLog.objects.create(
                actor_username=actor,
                target_username=target,
                membership_type_id="individual",
                action=MembershipLog.Action.approved,
                expires_at=FAR_FUTURE,
            )
        MembershipLog.objects.create(
            actor_username="reviewer",
            target_organization=org,
            membership_type_id="individual",
            action=MembershipLog.Action.representative_changed,
            new_representative="regular32",
        )
        directory = [
            {"uid": ["regular32"], "displayname": ["Regular Thirtytwo"]},
            # Their name is not shown to anyone else, so searching it must not reveal them.
            {"uid": ["private32"], "displayname": ["Regular Thirtytwo"], "fasIsPrivate": ["TRUE"]},
        ]

        by_name, user_find = self._search(q="regular thirtytwo", directory=directory)

        self.assertTrue(by_name["names_searched"])
        self.assertEqual(
            sorted((row["actor_username"], row["target"]["name"]) for row in by_name["data"]),
            [("regular32", "other"), ("reviewer", "Acme Hosting"), ("reviewer", "regular32")],
        )
        # One listing for the whole search, not a lookup per row.
        user_find.assert_called_once()

        self.assertEqual(self._search(q="acme", directory=directory)[0]["pagination"]["count"], 1)
        self.assertEqual(self._search(q="private32", directory=directory)[0]["pagination"]["count"], 1)
        self.assertEqual(self._search(q="nobody here", directory=directory)[0]["pagination"]["count"], 0)

    def test_membership_audit_log_search_still_takes_usernames_without_a_directory(self) -> None:
        MembershipLog.objects.create(
            actor_username="reviewer",
            target_username="regular32",
            membership_type_id="individual",
            action=MembershipLog.Action.approved,
            expires_at=FAR_FUTURE,
        )

        payload, _user_find = self._search(q="regular32", directory=[])

        self.assertFalse(payload["names_searched"])
        self.assertEqual(payload["pagination"]["count"], 1)

    def test_membership_audit_log_detail_api_gives_each_action_its_own_details(self) -> None:
        from core.models import MembershipTerminationFeedback

        gold, _ = MembershipType.objects.update_or_create(
            code="gold",
            defaults={
                "name": "Gold", "group_cn": "almalinux-gold", "category_id": "sponsorship", "enabled": True,
                "annual_dues_usd": 20000,
            },
        )
        org = Organization.objects.create(name="Acme", representative="bob")
        req = MembershipRequest.objects.create(
            requested_organization=org,
            membership_type=gold,
            responses=[{"Why": "We ship AlmaLinux"}],
        )
        old_expiry = FAR_FUTURE - datetime.timedelta(days=30)

        def log(action: str, **fields: object) -> MembershipLog:
            return MembershipLog.objects.create(
                actor_username="committee", target_organization=org, membership_type=gold,
                membership_request=req, action=action, **fields,
            )

        requested = log(MembershipLog.Action.requested)
        approved = log(MembershipLog.Action.approved, expires_at=old_expiry)
        on_hold = log(MembershipLog.Action.on_hold, rejection_reason="Which products?")
        rejected = log(MembershipLog.Action.rejected, rejection_reason="Not a sponsor")
        expiry = log(MembershipLog.Action.expiry_changed, expires_at=FAR_FUTURE, previous_expires_at=old_expiry)
        # previous_dues_usd None: the sponsor was paying the tier's standard price.
        dues = log(MembershipLog.Action.dues_changed, expires_at=FAR_FUTURE, dues_usd=5000)
        terminated = MembershipLog.objects.create(
            actor_username="alice", target_username="alice", membership_type_id="individual",
            action=MembershipLog.Action.terminated, expires_at=FAR_FUTURE,
        )
        MembershipTerminationFeedback.objects.create(
            membership_log=terminated,
            reason_category=MembershipTerminationFeedback.ReasonCategory.privacy,
        )

        login_as_freeipa(self.client, "reviewer")
        reviewer = make_freeipa_user("reviewer", groups=[settings.FREEIPA_MEMBERSHIP_COMMITTEE_GROUP])
        with patch_freeipa_users(reviewer):
            response = self.client.get(
                reverse("api-membership-audit-log-detail"),
                data=self._page_query(),
                HTTP_ACCEPT="application/json",
            )

        rows = {row["log_id"]: row for row in response.json()["data"]}
        details = ("expires_at", "reason", "previous_expires_at", "dues", "termination_reason_category")

        def row_details(entry: MembershipLog) -> dict[str, object]:
            row = rows[entry.pk]
            return {
                "responses": row["request"]["responses"] if row["request"] else None,
                **{key: row[key] for key in details},
            }

        empty = {
            "expires_at": None, "reason": None, "previous_expires_at": None, "dues": None,
            "termination_reason_category": None,
        }
        responses = [{"question": "Why", "answer_text": "We ship AlmaLinux", "segments": [{"kind": "text", "text": "We ship AlmaLinux"}]}]
        expected = {
            # Only the request's own actions carry its answers; later actions just link to it.
            requested: {**empty, "responses": responses},
            # The term end only matters where a term is set; a dues change keeps it and a
            # termination's expires_at is just when it happened.
            approved: {**empty, "responses": [], "expires_at": old_expiry.isoformat()},
            on_hold: {**empty, "responses": [], "reason": "Which products?"},
            rejected: {**empty, "responses": [], "reason": "Not a sponsor"},
            expiry: {
                **empty, "responses": [], "expires_at": FAR_FUTURE.isoformat(), "previous_expires_at": old_expiry.isoformat(),
            },
            dues: {**empty, "responses": [], "dues": {"old_usd": 20000, "new_usd": 5000, "default_usd": 20000}},
            terminated: {**empty, "responses": None, "termination_reason_category": "privacy"},
        }
        for entry, entry_details in expected.items():
            with self.subTest(action=entry.action):
                self.assertEqual(row_details(entry), entry_details)

    def test_membership_audit_log_search_finds_invoice_numbers_and_representatives(self) -> None:
        gold, _ = MembershipType.objects.update_or_create(
            code="gold",
            defaults={"name": "Gold", "group_cn": "almalinux-gold", "category_id": "sponsorship", "enabled": True},
        )
        org = Organization.objects.create(name="Acme", representative="bob")
        invoice_log = MembershipLog.objects.create(
            actor_username="committee",
            target_organization=org,
            membership_type=gold,
            action=MembershipLog.Action.invoice_generated,
            invoice_number="0001-2026-123456",
        )
        representative_log = MembershipLog.objects.create(
            actor_username="committee",
            target_organization=org,
            membership_type=gold,
            action=MembershipLog.Action.representative_changed,
            old_representative="carol",
            new_representative="bob",
        )

        login_as_freeipa(self.client, "reviewer")
        reviewer = make_freeipa_user("reviewer", groups=[settings.FREEIPA_MEMBERSHIP_COMMITTEE_GROUP])
        # A sponsor quoting an invoice number, or a former representative, must lead back to the log.
        cache.clear()
        for q, expected in (("2026-123456", invoice_log), ("carol", representative_log)):
            with (
                self.subTest(q=q),
                patch_freeipa_users(reviewer),
                patch("core.freeipa_directory._user_find_rows", return_value=[]),
            ):
                response = self.client.get(
                    reverse("api-membership-audit-log-detail"),
                    data={**self._page_query(), "q": q},
                    HTTP_ACCEPT="application/json",
                )
                self.assertEqual([row["log_id"] for row in response.json()["data"]], [expected.pk])

    def test_membership_audit_log_api_rejects_invalid_query_parameters(self) -> None:
        login_as_freeipa(self.client, "reviewer")
        reviewer = make_freeipa_user(
            "reviewer",
            email="reviewer@example.com",
            groups=[settings.FREEIPA_MEMBERSHIP_COMMITTEE_GROUP],
        )

        for query in ({"unexpected": "1"}, {"organization": "acme"}):
            with self.subTest(query=query), patch_freeipa_users(reviewer):
                response = self.client.get(
                    reverse("api-membership-audit-log-detail"),
                    data={**self._page_query(), **query},
                    HTTP_ACCEPT="application/json",
                )

                self.assertEqual(response.status_code, 400)
                self.assertEqual(response.json()["error"], "Invalid query parameters.")

    def test_history_outlives_a_deleted_organization_and_links_only_usable_web_addresses(self) -> None:
        ensure_membership_type("mirror")
        organization = Organization.objects.create(name="Gone Org", representative="bob")
        membership_request = MembershipRequest.objects.create(
            requested_organization=organization,
            membership_type_id="mirror",
            # Imported rows can repeat a question, name none or not be a question at all.
            responses=[
                {"Domain": "old.example.org"},
                "junk",
                {" ": "unnamed"},
                {"Domain": "ftp://mirror.example.org"},
                {"Pull request": "github.com/AlmaLinux/mirrors/pull/1"},
            ],
        )
        MembershipLog.objects.create(
            actor_username="bob",
            target_organization=organization,
            membership_type_id="mirror",
            membership_request=membership_request,
            action=MembershipLog.Action.requested,
        )
        organization.delete()
        login_as_freeipa(self.client, "reviewer")
        reviewer = make_freeipa_user("reviewer", groups=[settings.FREEIPA_MEMBERSHIP_COMMITTEE_GROUP])

        with patch_freeipa_users(reviewer):
            response = self.client.get(reverse("api-membership-audit-log-detail"), data=self._page_query())

        [row] = response.json()["data"]
        self.assertEqual(
            row["target"], {"kind": "organization", "id": None, "name": "Gone Org", "deleted": True}
        )
        self.assertEqual(
            [item["segments"] for item in row["request"]["responses"]],
            [
                [{"kind": "text", "text": "ftp://mirror.example.org"}],
                [
                    {
                        "kind": "link",
                        "text": "github.com/AlmaLinux/mirrors/pull/1",
                        "url": "https://github.com/AlmaLinux/mirrors/pull/1",
                    }
                ],
            ],
        )

    def test_membership_audit_log_detail_api_links_generated_invoices(self) -> None:

        gold, _ = MembershipType.objects.update_or_create(
            code="gold",
            defaults={"name": "Gold", "group_cn": "almalinux-gold", "category_id": "sponsorship", "enabled": True},
        )
        org = Organization.objects.create(name="Acme", representative="rep1")
        MembershipLog.objects.create(
            actor_username="rep1",
            target_organization=org,
            membership_type=gold,
            action=MembershipLog.Action.invoice_regenerated,
            invoice_number="0001-2026-123456",
        )
        MembershipLog.objects.create(
            actor_username="reviewer",
            target_organization=org,
            membership_type=gold,
            action=MembershipLog.Action.requested,
        )

        login_as_freeipa(self.client, "reviewer")
        reviewer = make_freeipa_user("reviewer", groups=[settings.FREEIPA_MEMBERSHIP_COMMITTEE_GROUP])
        with patch_freeipa_users(reviewer):
            response = self.client.get(
                reverse("api-membership-audit-log-detail"),
                data=self._page_query(),
                HTTP_ACCEPT="application/json",
            )

        self.assertEqual(response.status_code, 200)
        invoice_by_action = {row["action"]: row["invoice"] for row in response.json()["data"]}
        self.assertEqual(
            invoice_by_action,
            {
                MembershipLog.Action.invoice_regenerated: {
                    "number": "0001-2026-123456",
                    "organization_id": org.pk,
                    "available": True,
                },
                MembershipLog.Action.requested: None,
            },
        )

    def test_membership_audit_log_detail_api_includes_representative_change(self) -> None:
        gold, _ = MembershipType.objects.update_or_create(
            code="gold",
            defaults={"name": "Gold", "group_cn": "almalinux-gold", "category_id": "sponsorship", "enabled": True},
        )
        org = Organization.objects.create(name="Acme", representative="bob")
        MembershipLog.objects.create(
            actor_username="committee",
            target_organization=org,
            membership_type=gold,
            action=MembershipLog.Action.representative_changed,
            old_representative="carol",
            new_representative="bob",
        )
        MembershipLog.objects.create(
            actor_username="reviewer",
            target_organization=org,
            membership_type=gold,
            action=MembershipLog.Action.requested,
        )

        login_as_freeipa(self.client, "reviewer")
        reviewer = make_freeipa_user("reviewer", groups=[settings.FREEIPA_MEMBERSHIP_COMMITTEE_GROUP])
        with patch_freeipa_users(reviewer):
            response = self.client.get(
                reverse("api-membership-audit-log-detail"),
                data=self._page_query(),
                HTTP_ACCEPT="application/json",
            )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            {row["action"]: row["representative"] for row in response.json()["data"]},
            {
                MembershipLog.Action.representative_changed: {"old": "carol", "new": "bob"},
                MembershipLog.Action.requested: None,
            },
        )

    @override_settings(
        DJANGO_VITE={
            "default": {
                "dev_mode": True,
                "dev_server_protocol": "http",
                "dev_server_host": "localhost",
                "dev_server_port": 5173,
                "static_url_prefix": "",
            }
        },
    )
    def test_membership_audit_log_page_renders_vue_shell_contract(self) -> None:
        login_as_freeipa(self.client, "reviewer")
        reviewer = make_freeipa_user(
            "reviewer",
            email="reviewer@example.com",
            groups=[settings.FREEIPA_MEMBERSHIP_COMMITTEE_GROUP],
        )

        with patch_freeipa_users(reviewer):
            response = self.client.get(f"{reverse('membership-audit-log')}?q=alice")

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "data-membership-audit-log-root")
        self.assertContains(response, f'data-membership-audit-log-api-url="{reverse("api-membership-audit-log-detail")}"')
        self.assertContains(response, 'data-membership-audit-log-page-size="50"')
        self.assertContains(response, 'data-membership-audit-log-initial-q="alice"')
        self.assertContains(response, 'src="http://localhost:5173/src/entrypoints/membershipAuditLog.ts"')

        for query, label in (({"username": "alice"}, "alice"), ({"organization": "7"}, "org:7")):
            with self.subTest(query=query), patch_freeipa_users(reviewer):
                response = self.client.get(reverse("membership-audit-log"), query)

                self.assertEqual(response.context["filter_label"], label)
