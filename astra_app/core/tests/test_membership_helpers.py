import datetime
from types import SimpleNamespace
from unittest.mock import patch

from django.test import TestCase, override_settings
from django.utils import timezone

from core.freeipa.user import FreeIPAUser
from core.membership import (
    FreeIPACallerMode,
    FreeIPAGroupRemovalOutcome,
    FreeIPAMissingUserPolicy,
    FreeIPARepresentativeSyncError,
    FreeIPARepresentativeSyncJournal,
    build_pending_request_context,
    compute_membership_requestability_context,
    expiring_soon_cutoff,
    get_expiring_memberships,
    get_membership_request_eligibility,
    get_valid_memberships,
    membership_target_filter,
    remove_user_from_group,
    remove_user_from_group_if_present,
    resolve_request_ids_by_membership_type,
    rollback_organization_representative_groups,
    sync_organization_representative_groups,
)
from core.models import (
    Membership,
    MembershipLog,
    MembershipRequest,
    MembershipType,
    MembershipTypeCategory,
    Organization,
)
from core.tests.utils_test_data import FAR_FUTURE


class MembershipHelperTests(TestCase):
    def setUp(self) -> None:
        super().setUp()
        MembershipTypeCategory.objects.update_or_create(
            pk="individual",
            defaults={"is_individual": True, "is_organization": False, "sort_order": 0},
        )
        MembershipTypeCategory.objects.update_or_create(
            pk="sponsorship",
            defaults={"is_individual": False, "is_organization": True, "sort_order": 1},
        )
        MembershipTypeCategory.objects.update_or_create(
            pk="mirror",
            defaults={"is_individual": True, "is_organization": True, "sort_order": 2},
        )

    def test_membership_target_filter_enforces_exactly_one_target(self) -> None:
        org = Organization.objects.create(name="Acme", representative="bob")

        with self.assertRaises(ValueError):
            membership_target_filter()

        with self.assertRaises(ValueError):
            membership_target_filter(username="alice", organization=org)

        self.assertIsNone(membership_target_filter(username=""))
        self.assertEqual(
            membership_target_filter(username="alice"),
            {"target_username": "alice"},
        )
        self.assertEqual(
            membership_target_filter(organization=org),
            {"target_organization": org},
        )

    def test_compute_membership_requestability_context_blocks_held_types_and_hides_request_any_for_held_categories(
        self,
    ) -> None:
        MembershipType.objects.update(enabled=False)

        MembershipType.objects.update_or_create(
            code="silver",
            defaults={
                "name": "Silver",
                "category_id": "sponsorship",
                "sort_order": 1,
                "enabled": True,
                "group_cn": "almalinux-silver",
            },
        )
        MembershipType.objects.update_or_create(
            code="gold",
            defaults={
                "name": "Gold",
                "category_id": "sponsorship",
                "sort_order": 0,
                "enabled": True,
                "group_cn": "almalinux-gold",
            },
        )
        MembershipType.objects.update_or_create(
            code="ruby",
            defaults={
                "name": "Ruby",
                "category_id": "sponsorship",
                "sort_order": 2,
                "enabled": True,
                "group_cn": "almalinux-ruby",
            },
        )
        MembershipType.objects.update_or_create(
            code="platinum",
            defaults={
                "name": "Platinum",
                "category_id": "sponsorship",
                "sort_order": 3,
                "enabled": True,
                "group_cn": "almalinux-platinum",
            },
        )
        MembershipType.objects.update_or_create(
            code="mirror",
            defaults={
                "name": "Mirror",
                "category_id": "mirror",
                "sort_order": 4,
                "enabled": True,
                "group_cn": "almalinux-mirror",
            },
        )

        eligibility = {
            "valid_membership_type_codes": set(),
            "extendable_membership_type_codes": set(),
            "blocked_membership_type_codes": {"gold"},
            "pending_membership_category_ids": set(),
        }
        org = Organization.objects.create(name="Req Org", representative="bob")

        context = compute_membership_requestability_context(
            organization=org,
            eligibility=SimpleNamespace(**eligibility),
            held_category_ids={"sponsorship", "mirror"},
        )
        # Other tiers stay requestable (the tier-change CTA uses them), but every one sits in a
        # held category, so there is nothing for the generic "Request membership" button to offer.
        self.assertFalse(context.membership_can_request_any)
        self.assertEqual(
            context.requestable_codes_by_category,
            {
                "sponsorship": {"platinum", "ruby", "silver"},
                "mirror": {"mirror"},
            },
        )

        context_with_open_category = compute_membership_requestability_context(
            organization=org,
            eligibility=SimpleNamespace(**eligibility),
            held_category_ids={"sponsorship"},
        )
        self.assertTrue(context_with_open_category.membership_can_request_any)
        self.assertEqual(
            context_with_open_category.requestable_codes_by_category,
            {
                "sponsorship": {"platinum", "ruby", "silver"},
                "mirror": {"mirror"},
            },
        )

        user_context = compute_membership_requestability_context(
            username="alice",
            eligibility=SimpleNamespace(
                valid_membership_type_codes=set(),
                extendable_membership_type_codes=set(),
                blocked_membership_type_codes={"individual"},
                pending_membership_category_ids=set(),
            ),
            held_category_ids={"individual"},
        )
        self.assertTrue(user_context.membership_can_request_any)
        self.assertEqual(user_context.requestable_codes_by_category, {"mirror": {"mirror"}})

    def test_compute_membership_requestability_context_uses_effective_category_when_denorm_drifts(self) -> None:
        MembershipTypeCategory.objects.update_or_create(
            pk="sponsorship",
            defaults={"is_individual": False, "is_organization": True, "sort_order": 0},
        )
        MembershipTypeCategory.objects.update_or_create(
            pk="mirror",
            defaults={"is_individual": True, "is_organization": True, "sort_order": 1},
        )

        MembershipType.objects.update(enabled=False)

        MembershipType.objects.update_or_create(
            code="silver",
            defaults={
                "name": "Silver",
                "category_id": "sponsorship",
                "sort_order": 1,
                "enabled": True,
                "group_cn": "almalinux-silver",
            },
        )

        org = Organization.objects.create(name="Drift Org", representative="bob")
        Membership.objects.create(
            target_organization=org,
            membership_type_id="silver",
            expires_at=FAR_FUTURE,
        )

        context = compute_membership_requestability_context(
            organization=org,
            eligibility=SimpleNamespace(
                valid_membership_type_codes=set(),
                extendable_membership_type_codes=set(),
                blocked_membership_type_codes={"silver"},
                pending_membership_category_ids=set(),
            ),
        )

        self.assertFalse(context.membership_can_request_any)

    def test_sync_representative_groups_raise_mode_exposes_partial_journal(self) -> None:
        old_user = FreeIPAUser("old", {"uid": ["old"], "memberof_group": ["g1", "g2"]})
        new_user = FreeIPAUser("new", {"uid": ["new"], "memberof_group": []})

        def _failing_add(user: FreeIPAUser, *, group_name: str) -> None:
            if group_name == "g2":
                raise RuntimeError("add failure")

        with (
            patch("core.membership.FreeIPAUser.get", side_effect=[old_user, new_user]),
            patch.object(FreeIPAUser, "remove_from_group", autospec=True) as remove_mock,
            patch.object(FreeIPAUser, "add_to_group", autospec=True, side_effect=_failing_add),
        ):
            with self.assertRaises(FreeIPARepresentativeSyncError) as ctx:
                sync_organization_representative_groups(
                    old_representative="old",
                    new_representative="new",
                    group_cns=("g1", "g2"),
                    caller_mode=FreeIPACallerMode.raise_on_error,
                    missing_user_policy=FreeIPAMissingUserPolicy.treat_as_error,
                )

        self.assertEqual(remove_mock.call_count, 2)
        self.assertIn("g2", ctx.exception.result.failed_group_cns)
        self.assertIn("g1", ctx.exception.result.journal.new_added_group_cns)
        self.assertIn("g2", ctx.exception.result.journal.old_removed_group_cns)

    def test_rollback_representative_groups_scoped_to_journal_only(self) -> None:
        old_user = FreeIPAUser("old", {"uid": ["old"], "memberof_group": []})
        new_user = FreeIPAUser("new", {"uid": ["new"], "memberof_group": []})
        journal = FreeIPARepresentativeSyncJournal(
            targeted_group_cns=("g1", "g2", "g3"),
            skipped_group_cns=(),
            old_removed_group_cns=("g2",),
            new_added_group_cns=("g1",),
        )

        with (
            patch("core.membership.FreeIPAUser.get", side_effect=[old_user, new_user]),
            patch.object(FreeIPAUser, "remove_from_group", autospec=True) as remove_mock,
            patch.object(FreeIPAUser, "add_to_group", autospec=True) as add_mock,
        ):
            rollback_organization_representative_groups(
                old_representative="old",
                new_representative="new",
                journal=journal,
            )

        remove_mock.assert_called_once()
        self.assertEqual(remove_mock.call_args.kwargs["group_name"], "g1")
        add_mock.assert_called_once()
        self.assertEqual(add_mock.call_args.kwargs["group_name"], "g2")

    def test_remove_user_from_group_if_present_blank_is_noop(self) -> None:
        outcome = remove_user_from_group_if_present(
            username="",
            group_cn="",
            caller_mode=FreeIPACallerMode.best_effort,
            missing_user_policy=FreeIPAMissingUserPolicy.treat_as_noop,
        )
        self.assertEqual(outcome, FreeIPAGroupRemovalOutcome.noop_blank_input)

    def test_sync_organization_representative_membership_groups_continues_after_cleanup_failure(self) -> None:
        from core.membership import sync_organization_representative_membership_groups

        with (
            patch(
                "core.membership.remove_user_from_group_if_present",
                return_value=FreeIPAGroupRemovalOutcome.failed,
            ) as remove_mock,
            patch(
                "core.membership.sync_organization_representative_groups",
                autospec=True,
            ) as sync_mock,
        ):
            sync_organization_representative_membership_groups(
                representative_username="bob",
                group_cns=("almalinux-platinum",),
                old_group_cn_to_remove="almalinux-gold",
                membership_request_id=42,
                log_prefix="test_sync",
                caller_mode=FreeIPACallerMode.raise_on_error,
                missing_user_policy=FreeIPAMissingUserPolicy.treat_as_error,
            )

        remove_mock.assert_called_once_with(
            username="bob",
            group_cn="almalinux-gold",
            caller_mode=FreeIPACallerMode.raise_on_error,
            missing_user_policy=FreeIPAMissingUserPolicy.treat_as_error,
        )
        sync_mock.assert_called_once_with(
            old_representative="",
            new_representative="bob",
            group_cns=("almalinux-platinum",),
            caller_mode=FreeIPACallerMode.raise_on_error,
            missing_user_policy=FreeIPAMissingUserPolicy.treat_as_error,
        )

    def test_build_pending_request_context_returns_entries_and_category_index(self) -> None:
        MembershipTypeCategory.objects.update_or_create(
            pk="sponsorship",
            defaults={"is_organization": True, "sort_order": 1},
        )
        MembershipTypeCategory.objects.update_or_create(
            pk="mirror",
            defaults={"is_organization": True, "sort_order": 2},
        )

        MembershipType.objects.update_or_create(
            code="gold",
            defaults={
                "name": "Gold",
                "category_id": "sponsorship",
                "sort_order": 1,
                "enabled": True,
            },
        )
        MembershipType.objects.update_or_create(
            code="silver",
            defaults={
                "name": "Silver",
                "category_id": "sponsorship",
                "sort_order": 2,
                "enabled": True,
            },
        )
        MembershipType.objects.update_or_create(
            code="mirror",
            defaults={
                "name": "Mirror",
                "category_id": "mirror",
                "sort_order": 3,
                "enabled": True,
            },
        )

        org = Organization.objects.create(name="Context Org", representative="bob")
        first = MembershipRequest.objects.create(
            requested_username="",
            requested_organization=org,
            membership_type_id="gold",
            status=MembershipRequest.Status.pending,
        )
        MembershipRequest.objects.create(
            requested_username="",
            requested_organization=org,
            membership_type_id="silver",
            status=MembershipRequest.Status.on_hold,
        )
        mirror = MembershipRequest.objects.create(
            requested_username="",
            requested_organization=org,
            membership_type_id="mirror",
            status=MembershipRequest.Status.pending,
        )

        ordered = list(
            MembershipRequest.objects.select_related("membership_type", "requested_organization")
            .filter(requested_organization=org)
            .order_by("requested_at", "pk")
        )

        context = build_pending_request_context(ordered, is_organization=True)

        self.assertEqual(len(context.entries), 3)
        self.assertEqual(context.category_ids, {"sponsorship", "mirror"})
        self.assertEqual(context.by_category["sponsorship"]["request_id"], first.pk)
        self.assertEqual(context.by_category["mirror"]["request_id"], mirror.pk)

    def test_membership_queryset_active_excludes_exact_expiry_boundary(self) -> None:
        MembershipType.objects.update_or_create(
            code="basic",
            defaults={
                "name": "Basic",
                "category_id": "individual",
                "sort_order": 0,
                "enabled": True,
            },
        )
        MembershipType.objects.update_or_create(
            code="timed",
            defaults={
                "name": "Timed",
                "category_id": "individual",
                "sort_order": 1,
                "enabled": True,
            },
        )
        MembershipType.objects.update_or_create(
            code="expired",
            defaults={
                "name": "Expired",
                "category_id": "individual",
                "sort_order": 2,
                "enabled": True,
            },
        )
        MembershipType.objects.update_or_create(
            code="exact",
            defaults={
                "name": "Exact",
                "category_id": "individual",
                "sort_order": 3,
                "enabled": True,
            },
        )

        now = datetime.datetime(2026, 2, 2, 12, 0, 0, tzinfo=datetime.UTC)
        Membership.objects.create(
            target_username="alice",
            membership_type_id="basic",
            expires_at=FAR_FUTURE,
        )
        Membership.objects.create(
            target_username="bob",
            membership_type_id="timed",
            expires_at=now + datetime.timedelta(days=1),
        )
        Membership.objects.create(
            target_username="carol",
            membership_type_id="expired",
            expires_at=now - datetime.timedelta(days=1),
        )
        Membership.objects.create(
            target_username="dave",
            membership_type_id="exact",
            expires_at=now,
        )

        with patch("django.utils.timezone.now", autospec=True, return_value=now):
            memberships = list(Membership.objects.active())

        membership_ids = {m.membership_type_id for m in memberships}

        self.assertEqual(membership_ids, {"basic", "timed"})
    @override_settings(MEMBERSHIP_EXPIRING_SOON_DAYS=30)
    def test_expiring_soon_cutoff_covers_the_whole_last_utc_day(self) -> None:
        frozen_now = datetime.datetime(2026, 2, 1, 12, 0, 0, tzinfo=datetime.UTC)
        with patch("django.utils.timezone.now", autospec=True, return_value=frozen_now):
            cutoff = expiring_soon_cutoff()

        self.assertGreaterEqual(cutoff, datetime.datetime(2026, 3, 3, 23, 59, 59, 999999, tzinfo=datetime.UTC))
        self.assertLess(cutoff, datetime.datetime(2026, 3, 4, tzinfo=datetime.UTC))

    @override_settings(MEMBERSHIP_EXPIRING_SOON_DAYS=90)
    def test_membership_is_renewable_on_the_day_its_first_expiring_soon_email_goes_out(self) -> None:
        # The expiration command emails on whole UTC days left, and approvals
        # expire at end of day, so the 90-day email is sent before now + 90 days
        # reaches the expiry timestamp.
        MembershipType.objects.update_or_create(
            code="basic",
            defaults={"name": "Basic", "category_id": "individual", "sort_order": 0, "enabled": True},
        )
        expires_at = MembershipLog.expiry_for_approval_at(
            approved_at=datetime.datetime(2026, 3, 12, 9, 0, 0, tzinfo=datetime.UTC),
        )
        Membership.objects.create(target_username="alice", membership_type_id="basic", expires_at=expires_at)

        email_sent_at = datetime.datetime(2026, 12, 12, 6, 0, 0, tzinfo=datetime.UTC)
        self.assertEqual((expires_at.date() - email_sent_at.date()).days, 90)
        with patch("django.utils.timezone.now", autospec=True, return_value=email_sent_at):
            eligibility = get_membership_request_eligibility(username="alice")

        self.assertEqual(eligibility.extendable_membership_type_codes, {"basic"})
        self.assertEqual(eligibility.blocked_membership_type_codes, set())

    def test_get_expiring_memberships_filters_by_window(self) -> None:
        MembershipType.objects.update_or_create(
            code="basic",
            defaults={
                "name": "Basic",
                "category_id": "individual",
                "sort_order": 0,
                "enabled": True,
            },
        )

        now = datetime.datetime(2026, 2, 2, 12, 0, 0, tzinfo=datetime.UTC)
        Membership.objects.create(
            target_username="alice",
            membership_type_id="basic",
            expires_at=FAR_FUTURE,
        )
        Membership.objects.create(
            target_username="bob",
            membership_type_id="basic",
            expires_at=now,
        )
        Membership.objects.create(
            target_username="carol",
            membership_type_id="basic",
            expires_at=now + datetime.timedelta(days=1),
        )
        Membership.objects.create(
            target_username="dave",
            membership_type_id="basic",
            expires_at=now + datetime.timedelta(days=2),
        )
        Membership.objects.create(
            target_username="erin",
            membership_type_id="basic",
            expires_at=now + datetime.timedelta(days=3),
        )
        Membership.objects.create(
            target_username="frank",
            membership_type_id="basic",
            expires_at=now - datetime.timedelta(days=1),
        )

        with patch("django.utils.timezone.now", autospec=True, return_value=now):
            memberships = get_expiring_memberships(days=2)

        self.assertEqual(
            [membership.target_username for membership in memberships],
            ["carol", "dave"],
        )

    def test_get_valid_memberships_requires_single_target(self) -> None:
        org = Organization.objects.create(name="Acme", representative="bob")

        with self.assertRaises(ValueError):
            get_valid_memberships()

        with self.assertRaises(ValueError):
            get_valid_memberships(username="alice", organization=org)

    def test_get_valid_memberships_for_organization_filters_expired(self) -> None:
        MembershipTypeCategory.objects.update_or_create(
            pk="sponsorship",
            defaults={
                "is_organization": True,
                "sort_order": 1,
            },
        )
        MembershipTypeCategory.objects.update_or_create(
            pk="mirror",
            defaults={
                "is_organization": True,
                "sort_order": 2,
            },
        )
        MembershipTypeCategory.objects.update_or_create(
            pk="community",
            defaults={
                "is_organization": True,
                "sort_order": 3,
            },
        )

        MembershipType.objects.update_or_create(
            code="gold",
            defaults={
                "name": "Gold",
                "category_id": "sponsorship",
                "sort_order": 1,
                "enabled": True,
            },
        )
        MembershipType.objects.update_or_create(
            code="silver",
            defaults={
                "name": "Silver",
                "category_id": "mirror",
                "sort_order": 2,
                "enabled": True,
            },
        )
        MembershipType.objects.update_or_create(
            code="expired",
            defaults={
                "name": "Expired",
                "category_id": "community",
                "sort_order": 0,
                "enabled": True,
            },
        )

        org = Organization.objects.create(name="Acme", representative="bob")
        now = datetime.datetime(2026, 2, 2, 12, 0, 0, tzinfo=datetime.UTC)

        Membership.objects.create(
            target_organization=org,
            membership_type_id="gold",
            expires_at=FAR_FUTURE,
        )
        Membership.objects.create(
            target_organization=org,
            membership_type_id="silver",
            expires_at=now + datetime.timedelta(days=10),
        )
        Membership.objects.create(
            target_organization=org,
            membership_type_id="expired",
            expires_at=now - datetime.timedelta(days=1),
        )

        with patch("django.utils.timezone.now", autospec=True, return_value=now):
            memberships = get_valid_memberships(organization=org)

        self.assertEqual([m.membership_type_id for m in memberships], ["gold", "silver"])

    def test_get_valid_memberships_for_username_excludes_exact_expiry(self) -> None:
        MembershipType.objects.update_or_create(
            code="basic",
            defaults={
                "name": "Basic",
                "category_id": "individual",
                "sort_order": 0,
                "enabled": True,
            },
        )
        MembershipType.objects.update_or_create(
            code="exact",
            defaults={
                "name": "Exact",
                "category_id": "contributor",
                "sort_order": 1,
                "enabled": True,
            },
        )

        now = datetime.datetime(2026, 2, 2, 12, 0, 0, tzinfo=datetime.UTC)
        Membership.objects.create(
            target_username="alice",
            membership_type_id="basic",
            expires_at=FAR_FUTURE,
        )
        Membership.objects.create(
            target_username="alice",
            membership_type_id="exact",
            expires_at=now,
        )

        with patch("django.utils.timezone.now", autospec=True, return_value=now):
            memberships = get_valid_memberships(username="alice")

        self.assertEqual([m.membership_type_id for m in memberships], ["basic"])

    def _revocable_memberships(self) -> dict[str, Membership]:
        for code, category_id, group_cn in (
            ("individual", "individual", "almalinux-individual"),
            ("gold", "sponsorship", "almalinux-gold"),
            ("groupless", "individual", ""),
        ):
            MembershipType.objects.update_or_create(
                code=code,
                defaults={"name": code.title(), "group_cn": group_cn, "category_id": category_id, "enabled": True},
            )
        return {
            "member": Membership.objects.create(target_username="alice", membership_type_id="individual", expires_at=FAR_FUTURE),
            "sponsor": Membership.objects.create(
                target_organization=Organization.objects.create(name="Acme", representative="bob"),
                membership_type_id="gold",
                expires_at=FAR_FUTURE,
            ),
            "groupless": Membership.objects.create(target_username="carol", membership_type_id="groupless", expires_at=FAR_FUTURE),
            "no_representative": Membership.objects.create(
                target_organization=Organization.objects.create(name="Unclaimed", representative=""),
                membership_type_id="gold",
                expires_at=FAR_FUTURE,
            ),
        }

    def _freeipa_users(self, groups_by_username: dict[str, list[str]]):
        users = {
            username: FreeIPAUser(username, {"uid": [username], "memberof_group": groups})
            for username, groups in groups_by_username.items()
        }
        return patch("core.membership.FreeIPAUser.get", side_effect=lambda username, **_kwargs: users.get(username))

    def test_revoke_membership_group_access_removes_the_member_or_the_representative(self) -> None:
        from core.membership import revoke_membership_group_access

        memberships = self._revocable_memberships()
        for key, holder, group_cn in (("member", "alice", "almalinux-individual"), ("sponsor", "bob", "almalinux-gold")):
            with (
                self.subTest(key),
                self._freeipa_users({holder: [group_cn]}),
                patch.object(FreeIPAUser, "remove_from_group", autospec=True) as remove_mock,
            ):
                self.assertTrue(revoke_membership_group_access(memberships[key]))
                remove_mock.assert_called_once()
                self.assertEqual(remove_mock.call_args.args[0].username, holder)
                self.assertEqual(remove_mock.call_args.kwargs["group_name"], group_cn)

    def test_revoke_membership_group_access_succeeds_when_there_is_nothing_to_revoke(self) -> None:
        from core.membership import revoke_membership_group_access

        memberships = self._revocable_memberships()
        # alice already left the group, and bob is not in FreeIPA at all.
        with (
            self._freeipa_users({"alice": [], "carol": ["almalinux-individual"]}),
            patch.object(FreeIPAUser, "remove_from_group", autospec=True) as remove_mock,
        ):
            for key in ("member", "sponsor", "groupless", "no_representative"):
                with self.subTest(key):
                    self.assertTrue(revoke_membership_group_access(memberships[key]))
        remove_mock.assert_not_called()

    def test_revoke_membership_group_access_reports_freeipa_failures(self) -> None:
        from core.membership import revoke_membership_group_access

        memberships = self._revocable_memberships()
        with (
            self._freeipa_users({"alice": ["almalinux-individual"]}),
            patch.object(FreeIPAUser, "remove_from_group", autospec=True, side_effect=RuntimeError("FreeIPA down")),
        ):
            self.assertFalse(revoke_membership_group_access(memberships["member"]))

    def test_remove_user_from_group_handles_missing_user(self) -> None:
        with patch("core.membership.FreeIPAUser.get", return_value=None):
            self.assertFalse(remove_user_from_group(username="alice", group_cn="example"))

    def test_remove_user_from_group_returns_false_on_error(self) -> None:
        mock_user = SimpleNamespace(remove_from_group=lambda *args, **kwargs: None)

        def _raise(*_args, **_kwargs) -> None:
            raise RuntimeError("Boom")

        mock_user.remove_from_group = _raise

        with patch("core.membership.FreeIPAUser.get", return_value=mock_user):
            self.assertFalse(remove_user_from_group(username="alice", group_cn="example"))

    def test_remove_user_from_group_returns_true_on_success(self) -> None:
        def _ok(*_args, **_kwargs) -> None:
            return None

        mock_user = SimpleNamespace(remove_from_group=_ok)

        with patch("core.membership.FreeIPAUser.get", return_value=mock_user):
            self.assertTrue(remove_user_from_group(username="alice", group_cn="example"))

    def test_resolve_request_ids_by_membership_type_for_user(self) -> None:
        MembershipType.objects.update_or_create(
            code="individual",
            defaults={
                "name": "Individual",
                "category_id": "individual",
                "sort_order": 0,
                "enabled": True,
            },
        )
        MembershipType.objects.update_or_create(
            code="mirror",
            defaults={
                "name": "Mirror",
                "category_id": "mirror",
                "sort_order": 1,
                "enabled": True,
            },
        )

        req_individual = MembershipRequest.objects.create(
            requested_username="alice",
            membership_type_id="individual",
            status=MembershipRequest.Status.approved,
            decided_at=timezone.now(),
        )
        MembershipLog.objects.create(
            actor_username="reviewer",
            target_username="alice",
            membership_type_id="individual",
            membership_request=req_individual,
            action=MembershipLog.Action.approved,
            expires_at=FAR_FUTURE,
        )

        req_mirror = MembershipRequest.objects.create(
            requested_username="alice",
            membership_type_id="mirror",
            status=MembershipRequest.Status.approved,
            decided_at=timezone.now(),
        )

        mapping = resolve_request_ids_by_membership_type(
            username="alice",
            membership_type_ids={"individual", "mirror"},
        )

        self.assertEqual(
            mapping,
            {
                "individual": req_individual.pk,
                "mirror": req_mirror.pk,
            },
        )

    def test_resolve_request_ids_by_membership_type_for_organization(self) -> None:
        MembershipType.objects.update_or_create(
            code="gold",
            defaults={
                "name": "Gold",
                "category_id": "sponsorship",
                "sort_order": 0,
                "enabled": True,
            },
        )

        org = Organization.objects.create(name="CERN", representative="carol")
        req = MembershipRequest.objects.create(
            requested_username="",
            requested_organization=org,
            membership_type_id="gold",
            status=MembershipRequest.Status.approved,
            decided_at=timezone.now(),
        )
        MembershipLog.objects.create(
            actor_username="reviewer",
            target_username="",
            target_organization=org,
            membership_type_id="gold",
            membership_request=req,
            action=MembershipLog.Action.approved,
            expires_at=FAR_FUTURE,
        )

        mapping = resolve_request_ids_by_membership_type(
            organization=org,
            membership_type_ids={"gold"},
        )

        self.assertEqual(mapping, {"gold": req.pk})
