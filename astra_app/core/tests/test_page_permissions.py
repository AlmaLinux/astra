import datetime
from unittest.mock import patch

from django.test import TestCase
from django.urls import reverse
from django.utils import timezone
from post_office.models import EmailTemplate

from core.freeipa.user import FreeIPAUser
from core.models import Election
from core.tests.utils_test_data import login_as_freeipa


class StaffPagePermissionTests(TestCase):
    def test_staff_pages_answer_users_without_permission_with_404(self) -> None:
        # Same answer as the rest of the app gives users who may not see a page: a 404, never a
        # redirect to another page they may not see either.
        now = timezone.now()
        election = Election.objects.create(
            name="Draft",
            description="",
            start_datetime=now + datetime.timedelta(days=1),
            end_datetime=now + datetime.timedelta(days=2),
            number_of_seats=1,
            status=Election.Status.draft,
        )
        template = EmailTemplate.objects.create(name="t-perm", subject="s", content="c")
        urls = [
            reverse("send-mail"),
            reverse("email-templates"),
            reverse("email-template-create"),
            reverse("email-template-edit", args=[template.pk]),
            reverse("email-images"),
            reverse("account-invitations"),
            reverse("account-invitations-upload"),
            reverse("membership-requests"),
            reverse("membership-audit-log"),
            reverse("membership-minutes"),
            reverse("membership-stats"),
            reverse("membership-sponsors"),
            reverse("elections-turnout-report"),
            reverse("election-edit", args=[election.pk]),
        ]

        login_as_freeipa(self.client, "alice")
        alice = FreeIPAUser("alice", {"uid": ["alice"], "memberof_group": []})
        with patch("core.freeipa.user.FreeIPAUser.get", return_value=alice):
            for url in urls:
                with self.subTest(url=url):
                    self.assertEqual(self.client.get(url).status_code, 404)
