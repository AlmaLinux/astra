from unittest.mock import patch

from django.test import TestCase

from core.election_nominators import nominator_payloads
from core.models import Organization


class NominatorPayloadsTests(TestCase):
    def test_names_every_nominator_with_one_lookup_each_for_users_and_organizations(self) -> None:
        acme = Organization.objects.create(name="Acme", representative="")
        globex = Organization.objects.create(name="Globex", representative="")
        values = ["bob", "carol", f"org:{acme.id}", f"org:{globex.id}", "org:999999", "bob"]

        with (
            patch("core.election_nominators.full_names_by_username", return_value={"bob": "Bob Example"}) as full_names,
            self.assertNumQueries(1),
        ):
            payloads = nominator_payloads(values)

        full_names.assert_called_once_with({"bob", "carol"})
        self.assertEqual(
            payloads,
            {
                "bob": {"nominated_by": "bob", "nominator_kind": "user", "nominator_name": "Bob Example"},
                # Names FreeIPA or the database don't know are blank; callers show `nominated_by`.
                "carol": {"nominated_by": "carol", "nominator_kind": "user", "nominator_name": ""},
                f"org:{acme.id}": {"nominated_by": f"org:{acme.id}", "nominator_kind": "organization", "nominator_name": "Acme"},
                f"org:{globex.id}": {
                    "nominated_by": f"org:{globex.id}",
                    "nominator_kind": "organization",
                    "nominator_name": "Globex",
                },
                "org:999999": {"nominated_by": "org:999999", "nominator_kind": "organization", "nominator_name": ""},
            },
        )
