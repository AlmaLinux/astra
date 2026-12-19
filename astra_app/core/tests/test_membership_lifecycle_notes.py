import datetime
import re
from pathlib import Path

from django.conf import settings
from django.contrib.staticfiles import finders
from django.core.exceptions import ValidationError
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from core.freeipa.user import FreeIPAUser
from core.models import Membership, MembershipLog, MembershipRequest, MembershipType, Note
from core.permissions import ASTRA_CHANGE_MEMBERSHIP, ASTRA_DELETE_MEMBERSHIP, ASTRA_VIEW_MEMBERSHIP
from core.tests.test_membership_dues import MembershipDuesTestMixin
from core.tests.utils_test_data import grant_permission, login_as_freeipa, patch_freeipa_users

# Inside the allowed range (two terms from today), beyond the memberships these tests create.
NEW_EXPIRY = timezone.now().astimezone(datetime.UTC).date() + datetime.timedelta(days=400)


class LifecycleNotesTestMixin(MembershipDuesTestMixin):
    def _active_individual(self, username: str = "rep1") -> Membership:
        from core.membership_request_workflow import create_approved_membership_request

        self.individual, _ = MembershipType.objects.update_or_create(
            code="individual",
            defaults={"name": "Individual", "group_cn": "almalinux-individual", "category_id": "individual", "enabled": True},
        )
        membership_request = create_approved_membership_request(
            actor_username="committee",
            membership_type=self.individual,
            decided_at=timezone.now(),
            target_username=username,
        )
        MembershipLog.create_for_approval(
            actor_username="committee",
            membership_type=self.individual,
            target_username=username,
            membership_request=membership_request,
        )
        return Membership.objects.get(target_username=username, membership_type=self.individual)

    def _notes(self, action_type: str) -> list[Note]:
        return [note for note in Note.objects.order_by("pk") if (note.action or {}).get("type") == action_type]


class LifecycleNoteTests(LifecycleNotesTestMixin, TestCase):
    """Expiry changes and terminations leave a committee note on the term's request."""

    def test_sponsorship_expiry_change_notes_old_and_new_dates_with_the_reason(self) -> None:
        membership = self._active_gold()
        term_request = MembershipRequest.objects.get(requested_organization=self.organization)
        new_expires_at = datetime.datetime(2031, 1, 31, 23, 59, 59, tzinfo=datetime.UTC)

        MembershipLog.create_for_expiry_change(
            actor_username="committee",
            membership_type=self.gold,
            expires_at=new_expires_at,
            target_organization=self.organization,
            reason="Grace period agreed with the sponsor",
        )

        [note] = self._notes("expiry_changed")
        self.assertEqual(note.membership_request, term_request)
        self.assertEqual(note.username, "committee")
        self.assertEqual(note.content, "Grace period agreed with the sponsor")
        self.assertEqual(
            note.action,
            {
                "type": "expiry_changed",
                "membership_type": "gold",
                "old_expires_at": membership.expires_at.isoformat(),
                "new_expires_at": new_expires_at.isoformat(),
            },
        )

    def test_individual_expiry_change_without_a_reason_notes_only_the_action(self) -> None:
        membership = self._active_individual()

        MembershipLog.create_for_expiry_change(
            actor_username="committee",
            membership_type=self.individual,
            expires_at=membership.expires_at + datetime.timedelta(days=10),
            target_username="rep1",
        )

        [note] = self._notes("expiry_changed")
        self.assertEqual(note.membership_request, MembershipRequest.objects.get(requested_username="rep1"))
        self.assertIsNone(note.content)
        self.assertEqual(note.action["old_expires_at"], membership.expires_at.isoformat())

    def test_expiry_change_to_the_current_date_is_rejected(self) -> None:
        membership = self._active_gold()
        logs_before = MembershipLog.objects.count()

        with self.assertRaises(ValidationError):
            MembershipLog.create_for_expiry_change(
                actor_username="committee",
                membership_type=self.gold,
                expires_at=membership.expires_at,
                target_organization=self.organization,
            )

        self.assertEqual(MembershipLog.objects.count(), logs_before)
        self.assertEqual(self._notes("expiry_changed"), [])

    def test_termination_note_outlives_the_membership_and_the_organization(self) -> None:
        membership = self._active_gold()

        MembershipLog.create_for_termination(
            actor_username="committee",
            membership_type=self.gold,
            target_organization=self.organization,
        )
        self.assertFalse(Membership.objects.filter(pk=membership.pk).exists())
        self.organization.delete()

        [note] = self._notes("terminated")
        self.assertEqual(note.username, "committee")
        self.assertIsNone(note.content)
        self.assertEqual(
            note.action,
            {"type": "terminated", "membership_type": "gold", "expires_at": membership.expires_at.isoformat()},
        )

    def test_self_termination_note_records_the_reason_category(self) -> None:
        self._active_individual()

        MembershipLog.create_for_termination(
            actor_username="rep1",
            membership_type=self.individual,
            target_username="rep1",
            reason_category="no_longer_needed",
        )

        [note] = self._notes("terminated")
        self.assertEqual(note.username, "rep1")
        self.assertEqual(note.action["reason_category"], "no_longer_needed")


class LifecycleNoteIconTests(TestCase):
    def test_every_note_action_icon_exists_in_bundled_font_awesome(self) -> None:
        # Font Awesome Pro-only names (like fa-calendar-pen) render as a blank square. The labels and
        # icons live in the frontend (noteActions.test.ts), but only Django serves the bundled CSS.
        fontawesome_css = Path(finders.find("vendor/fontawesome-free/css/all.min.css")).read_text(encoding="utf-8")
        note_actions_ts = (
            settings.BASE_DIR.parent / "frontend" / "src" / "membership-requests" / "noteActions.ts"
        ).read_text(encoding="utf-8")
        icons = set(re.findall(r'"(fa-[a-z0-9-]+)"', note_actions_ts))
        self.assertGreater(len(icons), 10)
        for icon in icons:
            with self.subTest(icon=icon):
                found = re.search(rf"\.{re.escape(icon)}[,{{]", fontawesome_css)
                self.assertIsNotNone(found, f"{icon} is not in the bundled Font Awesome Free")


class LifecycleNoteViewTests(LifecycleNotesTestMixin, TestCase):
    def setUp(self) -> None:
        super().setUp()
        for permission in (ASTRA_CHANGE_MEMBERSHIP, ASTRA_DELETE_MEMBERSHIP, ASTRA_VIEW_MEMBERSHIP):
            grant_permission("committee", permission)
        self.enterContext(
            patch_freeipa_users(
                *(
                    FreeIPAUser(username, {"uid": [username], "mail": [f"{username}@example.com"], "memberof_group": []})
                    for username in ("committee", "rep1")
                )
            )
        )
        login_as_freeipa(self.client, "committee")

    def test_committee_expiry_reason_becomes_the_note_content(self) -> None:
        # One endpoint serves sponsorships and individual memberships alike.
        for membership in (self._active_gold(), self._active_individual()):
            with self.subTest(membership=membership):
                self.client.post(
                    reverse("api-membership-update", args=[membership.pk]),
                    data={"expires_on": NEW_EXPIRY.isoformat(), "expiration_reason": "  Paid late  "},
                )

        self.assertEqual([note.content for note in self._notes("expiry_changed")], ["Paid late", "Paid late"])

    def test_committee_expiry_change_to_the_current_date_records_nothing(self) -> None:
        membership = self._active_gold()
        # The form sets an end-of-day UTC date, so give the membership one.
        Membership.objects.filter(pk=membership.pk).update(
            expires_at=datetime.datetime.combine(NEW_EXPIRY, datetime.time(23, 59, 59), tzinfo=datetime.UTC)
        )
        logs_before = MembershipLog.objects.count()

        response = self.client.post(
            reverse("api-membership-update", args=[membership.pk]),
            data={"expires_on": NEW_EXPIRY.isoformat()},
        )

        self.assertEqual(response.json(), {"ok": True, "changed": False})
        self.assertEqual(MembershipLog.objects.count(), logs_before)
