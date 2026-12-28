from unittest.mock import patch

from django.db import IntegrityError
from django.test import TestCase
from django.utils import timezone

from core.freeipa.user import FreeIPAUser
from core.membership import FreeIPARepresentativeSyncError, FreeIPARepresentativeSyncJournal
from core.models import Membership, MembershipLog, MembershipRequest, MembershipType, Note, Organization
from core.organization_representative_transition import apply_organization_representative_transition
from core.tests.utils_test_data import (
    FAR_FUTURE,
    ensure_core_categories,
    ensure_membership_type,
    make_freeipa_user,
)


class OrganizationRepresentativeTransitionTests(TestCase):
    def setUp(self) -> None:
        ensure_core_categories()

    def test_freeipa_sync_failure_aborts_before_persistence(self) -> None:
        MembershipType.objects.update_or_create(
            code="gold",
            defaults={
                "name": "Gold Sponsor Member",
                "category_id": "sponsorship",
                "sort_order": 1,
                "enabled": True,
                "group_cn": "almalinux-gold",
            },
        )
        organization = Organization.objects.create(name="Failure Org", representative="bob")
        Membership.objects.create(expires_at=FAR_FUTURE, target_organization=organization, membership_type_id="gold")
        callback_calls: list[int] = []
        failure = FreeIPARepresentativeSyncError(
            journal=FreeIPARepresentativeSyncJournal(old_removed_group_cns=(), new_added_group_cns=()),
            failure_details={"almalinux-gold": "boom"},
        )

        def persist_changes(locked_organization: Organization) -> None:
            callback_calls.append(locked_organization.pk)
            locked_organization.save(update_fields=["representative"])

        with patch(
            "core.organization_representative_transition.sync_organization_representative_groups",
            side_effect=failure,
        ):
            with self.assertRaises(FreeIPARepresentativeSyncError):
                apply_organization_representative_transition(
                    organization_id=organization.pk,
                    new_representative="alice",
                    caller_label="test",
                    actor_username="committee",
                    persist_changes=persist_changes,
                )

        self.assertEqual(callback_calls, [])
        organization.refresh_from_db()
        self.assertEqual(organization.representative, "bob")

    def test_persistence_failure_rolls_back_synced_groups_and_reraises(self) -> None:
        MembershipType.objects.update_or_create(
            code="gold",
            defaults={
                "name": "Gold Sponsor Member",
                "category_id": "sponsorship",
                "sort_order": 1,
                "enabled": True,
                "group_cn": "almalinux-gold",
            },
        )
        organization = Organization.objects.create(name="Rollback Org", representative="bob")
        Membership.objects.create(expires_at=FAR_FUTURE, target_organization=organization, membership_type_id="gold")
        journal = FreeIPARepresentativeSyncJournal(
            old_removed_group_cns=("almalinux-gold",),
            new_added_group_cns=("almalinux-gold",),
        )

        def persist_changes(locked_organization: Organization) -> None:
            locked_organization.save(update_fields=["representative"])
            raise IntegrityError("db exploded")

        with (
            patch(
                "core.organization_representative_transition.sync_organization_representative_groups",
                return_value=journal,
            ),
            patch(
                "core.organization_representative_transition.rollback_organization_representative_groups"
            ) as rollback_mock,
        ):
            with self.assertRaises(IntegrityError):
                apply_organization_representative_transition(
                    organization_id=organization.pk,
                    new_representative="alice",
                    caller_label="test",
                    actor_username="committee",
                    persist_changes=persist_changes,
                )

        rollback_mock.assert_called_once_with(
            old_representative="bob",
            new_representative="alice",
            journal=journal,
        )
        organization.refresh_from_db()
        self.assertEqual(organization.representative, "bob")

    def test_a_change_moves_every_sponsorship_group_or_puts_back_what_it_moved(self) -> None:
        gold, mirror = "almalinux-gold", "almalinux-mirror"
        MembershipType.objects.update_or_create(
            code="gold",
            defaults={"name": "Gold", "category_id": "sponsorship", "enabled": True, "group_cn": gold},
        )
        ensure_membership_type("mirror", group_cn=mirror)
        organization = Organization.objects.create(name="Moving Org", representative="bob")
        for code in ("gold", "mirror"):
            Membership.objects.create(expires_at=FAR_FUTURE, target_organization=organization, membership_type_id=code)

        both = {gold, mirror}
        # (case, new representative, groups before, refused (action, user, group), users who disappear after
        # their first lookup, groups after, failed groups)
        cases = (
            ("the representative is cleared", "", {"bob": {gold}}, (), (), {"bob": set()}, set()),
            (
                "the new representative is already in one group",
                "carol",
                {"bob": {gold}, "carol": {mirror}},
                (),
                (),
                {"bob": set(), "carol": both},
                set(),
            ),
            (
                "one group refuses the new representative",
                "carol",
                {"bob": both, "carol": set()},
                (("add", "carol", mirror),),
                (),
                {"bob": both, "carol": set()},
                {mirror},
            ),
            ("the new representative is unknown", "carol", {"bob": both}, (), (), {"bob": both}, both),
            ("the old representative is unknown", "carol", {"carol": set()}, (), (), {"carol": set()}, both),
            (
                "undoing fails as well",
                "carol",
                {"bob": both, "carol": set()},
                (("add", "carol", mirror), ("remove", "carol", gold), ("add", "bob", gold)),
                (),
                {"bob": {mirror}, "carol": {gold}},
                {mirror},
            ),
            (
                "both are gone by the time of undoing",
                "carol",
                {"bob": both, "carol": set()},
                (("add", "carol", mirror),),
                ("bob", "carol"),
                {"bob": set(), "carol": {gold}},
                {mirror},
            ),
        )

        for case, new_representative, before, refused, vanishing, after, failed in cases:
            with self.subTest(case=case):
                Organization.objects.filter(pk=organization.pk).update(representative="bob")

                groups, failure_details = self._change_representative(
                    organization, new_representative, before=before, refused=refused, vanishing=vanishing
                )

                self.assertEqual(set(failure_details), failed)
                self.assertEqual(groups, after)
                organization.refresh_from_db()
                self.assertEqual(organization.representative, "bob" if failed else new_representative)

    def _change_representative(
        self,
        organization: Organization,
        new_representative: str,
        *,
        before: dict[str, set[str]],
        refused: tuple[tuple[str, str, str], ...],
        vanishing: tuple[str, ...],
    ) -> tuple[dict[str, set[str]], dict[str, str]]:
        """Change the representative against FreeIPA stand-ins holding *before*.

        Returns the groups held afterwards and, per group, why the change failed.
        """
        groups = {username: set(held) for username, held in before.items()}
        seen: set[str] = set()

        def get_user(username: str, **_kwargs: object) -> FreeIPAUser | None:
            if username not in groups or (username in vanishing and username in seen):
                return None
            seen.add(username)
            return make_freeipa_user(username, groups=sorted(groups[username]))

        def add(user: FreeIPAUser, group_name: str) -> None:
            if ("add", user.username, group_name) in refused:
                raise RuntimeError("refused")
            groups[user.username].add(group_name)

        def remove(user: FreeIPAUser, group_name: str) -> None:
            if ("remove", user.username, group_name) in refused:
                raise RuntimeError("refused")
            groups[user.username].remove(group_name)

        with (
            patch("core.freeipa.user.FreeIPAUser.get", side_effect=get_user),
            patch.object(FreeIPAUser, "add_to_group", autospec=True, side_effect=add),
            patch.object(FreeIPAUser, "remove_from_group", autospec=True, side_effect=remove),
        ):
            try:
                apply_organization_representative_transition(
                    organization_id=organization.pk,
                    new_representative=new_representative,
                    caller_label="test",
                    actor_username="committee",
                    persist_changes=lambda locked: locked.save(),
                )
            except FreeIPARepresentativeSyncError as exc:
                return groups, exc.failure_details
        return groups, {}

    def test_noop_transition_skips_freeipa_sync_and_still_runs_persistence(self) -> None:
        MembershipType.objects.update_or_create(
            code="gold",
            defaults={
                "name": "Gold Sponsor Member",
                "category_id": "sponsorship",
                "sort_order": 1,
                "enabled": True,
                "group_cn": "almalinux-gold",
            },
        )
        organization = Organization.objects.create(
            name="Noop Org",
            representative="bob",
            business_contact_name="Before",
        )
        Membership.objects.create(expires_at=FAR_FUTURE, target_organization=organization, membership_type_id="gold")
        callback_calls: list[int] = []

        def persist_changes(locked_organization: Organization) -> None:
            callback_calls.append(locked_organization.pk)
            locked_organization.business_contact_name = "After"
            locked_organization.save(update_fields=["business_contact_name"])

        with patch(
            "core.organization_representative_transition.sync_organization_representative_groups"
        ) as sync_mock:
            apply_organization_representative_transition(
                organization_id=organization.pk,
                new_representative="bob",
                caller_label="test",
                actor_username="committee",
                persist_changes=persist_changes,
            )

        self.assertFalse(sync_mock.called)
        self.assertEqual(callback_calls, [organization.pk])
        organization.refresh_from_db()
        self.assertEqual(organization.business_contact_name, "After")
        self.assertFalse(MembershipLog.objects.exists())

    def test_change_is_logged_and_noted_on_active_sponsorships_and_open_requests(self) -> None:
        from core.membership_request_workflow import create_approved_membership_request

        gold, _ = MembershipType.objects.update_or_create(
            code="gold",
            defaults={"name": "Gold", "category_id": "sponsorship", "enabled": True, "group_cn": "almalinux-gold"},
        )
        mirror, _ = MembershipType.objects.update_or_create(
            code="mirror",
            defaults={"name": "Mirror", "category_id": "mirror", "enabled": True},
        )
        organization = Organization.objects.create(name="Logged Org", representative="bob")
        Membership.objects.create(expires_at=FAR_FUTURE, target_organization=organization, membership_type=gold)
        term_request = create_approved_membership_request(
            actor_username="committee",
            membership_type=gold,
            decided_at=timezone.now(),
            target_organization=organization,
        )
        open_request = MembershipRequest.objects.create(
            requested_organization=organization,
            membership_type=mirror,
            status=MembershipRequest.Status.pending,
        )
        # Decided requests of lapsed terms are history: nothing about them changed.
        MembershipRequest.objects.create(
            requested_organization=organization,
            membership_type=mirror,
            status=MembershipRequest.Status.rejected,
        )
        journal = FreeIPARepresentativeSyncJournal(
            old_removed_group_cns=("almalinux-gold",),
            new_added_group_cns=("almalinux-gold",),
        )

        with patch(
            "core.organization_representative_transition.sync_organization_representative_groups",
            return_value=journal,
        ):
            apply_organization_representative_transition(
                organization_id=organization.pk,
                new_representative="alice",
                caller_label="test",
                actor_username="committee",
                persist_changes=lambda locked: locked.save(update_fields=["representative"]),
            )

        self.assertCountEqual(
            MembershipLog.objects.values_list(
                "action", "actor_username", "target_organization_id", "membership_type_id", "membership_request_id",
                "old_representative", "new_representative",
            ),
            [
                ("representative_changed", "committee", organization.pk, "gold", term_request.pk, "bob", "alice"),
                ("representative_changed", "committee", organization.pk, "mirror", open_request.pk, "bob", "alice"),
            ],
        )
        self.assertCountEqual(
            Note.objects.values_list("membership_request_id", "username", "action"),
            [
                (request.pk, "committee", {"type": "representative_changed", "old": "bob", "new": "alice"})
                for request in (term_request, open_request)
            ],
        )
