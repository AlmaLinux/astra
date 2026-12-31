"""The statistics page's shell: what it hands the browser."""

from django.conf import settings
from django.urls import reverse

from core.models import FreeIPAPermissionGrant
from core.permissions import ASTRA_ADD_MEMBERSHIP
from core.tests.membership_statistics_case import StatisticsTestCase


class StatisticsPageTests(StatisticsTestCase):
    def _attributes(self) -> str:
        with self.freeipa():
            response = self.client.get(reverse("membership-stats"))
        self.assertEqual(response.status_code, 200)
        return response.content.decode()

    def test_the_page_names_the_four_apis(self) -> None:
        page = self._attributes()

        for name in ("today", "renewals", "period", "accounts"):
            self.assertIn(
                f'data-membership-stats-{name}-url="{reverse(f"api-stats-membership-{name}")}"', page
            )

    def test_the_requests_page_is_named_to_who_may_open_it(self) -> None:
        link = f'data-membership-stats-requests-url="{reverse("membership-requests")}"'

        self.assertIn(link, self._attributes())

    def test_a_viewer_is_given_no_requests_page(self) -> None:
        FreeIPAPermissionGrant.objects.filter(
            permission=ASTRA_ADD_MEMBERSHIP, principal_name=settings.FREEIPA_MEMBERSHIP_COMMITTEE_GROUP
        ).delete()

        self.assertIn('data-membership-stats-requests-url=""', self._attributes())
