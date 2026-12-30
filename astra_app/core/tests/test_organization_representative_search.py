"""The representative picker lists people who already represent an organization, as taken."""

from django.test import TestCase
from django.urls import reverse

from core.models import Organization
from core.permissions import ASTRA_ADD_MEMBERSHIP, ASTRA_CHANGE_MEMBERSHIP, ASTRA_VIEW_MEMBERSHIP
from core.tests.fake_freeipa_client import FakeFreeIPAClient, fake_freeipa_client
from core.tests.utils_test_data import grant_permission, login_as_freeipa


class RepresentativeSearchTests(TestCase):
    def _search(self, freeipa: FakeFreeIPAClient, **params: str):
        freeipa.add_user("viewer")
        login_as_freeipa(self.client, "viewer")
        return self.client.get(reverse("api-organization-representatives-search"), params)

    def test_a_taken_person_is_listed_with_their_organization_except_for_that_organizations_own_form(self) -> None:
        own = Organization.objects.create(name="Own Org", representative="regular01")
        Organization.objects.create(name="Other Org", representative="regular02")
        grant_permission("viewer", ASTRA_CHANGE_MEMBERSHIP)

        with fake_freeipa_client() as freeipa:
            for username in ("regular01", "regular02", "regular03"):
                freeipa.add_user(username)
            response = self._search(freeipa, q="regular", organization_id=str(own.pk))

        self.assertEqual(
            [(user["username"], user["represented_organization_name"]) for user in response.json()["users"]],
            [("regular01", ""), ("regular02", "Other Org"), ("regular03", "")],
        )

    def test_taken_people_do_not_push_free_ones_out_of_the_results(self) -> None:
        for number in range(30):
            Organization.objects.create(name=f"Org {number}", representative=f"regular{number:02d}")
        grant_permission("viewer", ASTRA_ADD_MEMBERSHIP)

        with fake_freeipa_client() as freeipa:
            for number in range(32):
                freeipa.add_user(f"regular{number:02d}")
            response = self._search(freeipa, q="regular")

        users = response.json()["users"]
        free = [user["username"] for user in users if not user["represented_organization_name"]]
        self.assertEqual(free, ["regular30", "regular31"])
        self.assertEqual(len(users) - len(free), 20)

    def test_somebody_who_cannot_pick_a_representative_learns_nothing(self) -> None:
        Organization.objects.create(name="Secret Org", representative="regular01")

        for permission in (None, ASTRA_VIEW_MEMBERSHIP):
            with self.subTest(permission=permission), fake_freeipa_client() as freeipa:
                if permission:
                    grant_permission("viewer", permission)
                freeipa.add_user("regular01")
                response = self._search(freeipa, q="regular")

                self.assertEqual(response.status_code, 403)
                self.assertNotIn("Secret Org", response.content.decode())
