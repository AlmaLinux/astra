from types import SimpleNamespace
from typing import override
from unittest.mock import patch

from django.conf import settings
from django.core.cache import cache
from django.test import TestCase, override_settings

from core import signals as astra_signals
from core.freeipa.client import clear_current_viewer_username, set_current_viewer_username
from core.freeipa.utils import _user_cache_key
from core.membership_notes import CUSTOS, add_note
from core.models import MembershipRequest, MembershipType, MembershipTypeCategory, Note, Organization
from core.tests.utils_test_data import ensure_membership_type, make_freeipa_user, patch_freeipa_users


@override_settings(MEMBERSHIP_EMBARGOED_COUNTRY_CODES=["IR", "CU"])
class MembershipNotesReceiversEmbargoedTests(TestCase):
    @override
    def setUp(self) -> None:
        super().setUp()
        MembershipTypeCategory.objects.update_or_create(
            pk="individual",
            defaults={"is_individual": True, "is_organization": False, "sort_order": 0},
        )
        MembershipTypeCategory.objects.update_or_create(
            pk="organization",
            defaults={"is_individual": False, "is_organization": True, "sort_order": 1},
        )
        ensure_membership_type("individual")
        MembershipType.objects.update_or_create(
            code="organization",
            defaults={
                "name": "Organization",
                "group_cn": "almalinux-organization",
                "category_id": "organization",
                "sort_order": 1,
                "enabled": True,
            },
        )

        from core import membership_notes_receivers

        membership_notes_receivers.connect_membership_notes_receivers()
        self.mattermost_patch = patch("core.mattermost_webhooks.dispatch_mattermost_event", autospec=True)
        self.mattermost_patch.start()
        self.addCleanup(self.mattermost_patch.stop)

    def _create_user_request(self, *, username: str = "alice") -> MembershipRequest:
        return MembershipRequest.objects.create(
            requested_username=username,
            membership_type_id="individual",
        )

    def _create_org_request(
        self,
        *,
        representative: str = "orgrep",
        country_code: str = "US",
    ) -> MembershipRequest:
        organization = Organization.objects.create(
            name="Example Org",
            representative=representative,
            country_code=country_code,
        )
        return MembershipRequest.objects.create(
            requested_username="",
            requested_organization=organization,
            membership_type_id="organization",
        )

    def test_user_signal_embargo_note_created_for_private_applicant_non_self_viewer(self) -> None:
        """Compliance embargo checks must bypass fasIsPrivate redaction.

        A private applicant's country attribute is stripped by anonymize() for
        any viewer other than the applicant. If the request is submitted by
        someone else (committee/admin), the compliance receiver must still see
        the declared country and create the warning note.
        """
        request = self._create_user_request(username="kinan-wehba")

        cache_key = _user_cache_key("kinan-wehba")
        cache.set(
            cache_key,
            {
                "uid": ["kinan-wehba"],
                settings.SELF_SERVICE_ADDRESS_COUNTRY_ATTR: ["IR"],
                "fasIsPrivate": ["TRUE"],
            },
        )
        self.addCleanup(cache.delete, cache_key)

        set_current_viewer_username("committee-admin")
        try:
            astra_signals.membership_request_submitted.send(
                sender=MembershipRequest,
                membership_request=request,
                actor="committee-admin",
            )
        finally:
            clear_current_viewer_username()

        notes = list(Note.objects.filter(membership_request=request, username=CUSTOS).order_by("pk"))
        self.assertEqual(len(notes), 1)
        self.assertEqual(
            notes[0].content,
            "This user's declared country of residence, Iran (IR), is on the list of embargoed countries.",
        )

    def test_org_signal_rep_embargo_note_created_for_private_rep_non_self_viewer(self) -> None:
        """Org representative embargo checks must also bypass privacy redaction."""
        request = self._create_org_request(representative="kinan-wehba", country_code="US")
        organization = request.requested_organization
        assert organization is not None

        cache_key = _user_cache_key("kinan-wehba")
        cache.set(
            cache_key,
            {
                "uid": ["kinan-wehba"],
                settings.SELF_SERVICE_ADDRESS_COUNTRY_ATTR: ["IR"],
                "fasIsPrivate": ["TRUE"],
            },
        )
        self.addCleanup(cache.delete, cache_key)

        set_current_viewer_username("committee-admin")
        try:
            astra_signals.organization_membership_request_submitted.send(
                sender=MembershipRequest,
                membership_request=request,
                actor="committee-admin",
                organization_id=organization.pk,
            )
        finally:
            clear_current_viewer_username()

        notes = list(Note.objects.filter(membership_request=request, username=CUSTOS).order_by("pk"))
        self.assertEqual(len(notes), 1)
        self.assertEqual(
            notes[0].content,
            "This organization's representative's declared country of residence, Iran (IR), is on the list of embargoed countries.",
        )

    def test_user_signal_freeipa_raises_logs_and_does_not_crash(self) -> None:
        request = self._create_user_request(username="alice")

        with (
            patch(
                "core.membership_notes_receivers.FreeIPAUser.get",
                side_effect=RuntimeError("freeipa user lookup failed"),
            ),
            self.assertLogs("core.membership_notes_receivers", level="ERROR") as captured,
        ):
            astra_signals.membership_request_submitted.send(
                sender=MembershipRequest,
                membership_request=request,
                actor="alice",
            )

        self.assertEqual(Note.objects.filter(membership_request=request, username=CUSTOS).count(), 0)
        self.assertTrue(
            any(record.getMessage() == "membership_request.note.error" for record in captured.records),
        )

    def test_org_signal_still_checks_the_representative_when_the_first_note_cannot_be_saved(self) -> None:
        request = self._create_org_request(representative="kinan", country_code="CU")
        representative = make_freeipa_user("kinan")
        representative._user_data[settings.SELF_SERVICE_ADDRESS_COUNTRY_ATTR] = ["IR"]
        real_add_note = add_note

        def fail_the_organization_note(**kwargs: object) -> Note:
            if str(kwargs["content"]).startswith("This organization's declared"):
                raise RuntimeError("note write failed")
            return real_add_note(**kwargs)  # type: ignore[arg-type]

        with (
            patch_freeipa_users(representative),
            patch("core.membership_notes_receivers.add_note", side_effect=fail_the_organization_note),
            self.assertLogs("core.membership_notes_receivers", level="ERROR"),
        ):
            astra_signals.organization_membership_request_submitted.send(
                sender=MembershipRequest,
                membership_request=request,
                actor="kinan",
                organization_id=request.requested_organization_id,
            )

        self.assertEqual(
            Note.objects.get().content,
            "This organization's representative's declared country of residence, Iran (IR), is on the list of embargoed countries.",
        )

    def test_org_signal_writes_nothing_when_the_applicant_cannot_be_found(self) -> None:
        unknown_representative = self._create_org_request(representative="gone")
        orphaned = self._create_org_request()
        organization = orphaned.requested_organization
        assert organization is not None
        deleted_organization_id = organization.pk
        organization.delete()
        orphaned.refresh_from_db()
        cases = (
            (
                "the representative is not in FreeIPA",
                unknown_representative,
                unknown_representative.requested_organization_id,
            ),
            ("the organization is deleted", orphaned, deleted_organization_id),
            ("no organization is named", orphaned, None),
        )

        for case, request, organization_id in cases:
            # A receiver that fails is only logged, so silence is part of what is checked.
            with self.subTest(case=case), patch_freeipa_users(), self.assertNoLogs("core", level="ERROR"):
                astra_signals.organization_membership_request_submitted.send(
                    sender=MembershipRequest,
                    membership_request=request,
                    actor="alice",
                    organization_id=organization_id,
                )

                self.assertFalse(Note.objects.exists())

    def test_org_signal_org_country_match_creates_org_note(self) -> None:
        request = self._create_org_request(representative="", country_code="CU")
        organization = request.requested_organization
        assert organization is not None

        with (
            patch("core.membership_notes_receivers.Organization.objects.get", return_value=organization),
            patch(
                "core.membership_notes_receivers.embargoed_country_match_from_country_code",
                return_value=SimpleNamespace(label="Cuba"),
            ),
        ):
            astra_signals.organization_membership_request_submitted.send(
                sender=MembershipRequest,
                membership_request=request,
                actor="alice",
                organization_id=organization.pk,
            )

        notes = list(Note.objects.filter(membership_request=request, username=CUSTOS).order_by("pk"))
        self.assertEqual(len(notes), 1)
        self.assertEqual(
            notes[0].content,
            "This organization's declared country, Cuba, is on the list of embargoed countries.",
        )
