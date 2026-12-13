import datetime
from unittest.mock import patch

from django.test import TestCase
from django.utils import timezone

from core.election_nominators import nominator_payloads
from core.forms_elections import CandidateWizardForm
from core.models import Candidate, Election, Organization


class ElectionsNominationSSOTTests(TestCase):
    def test_candidate_form_uses_self_nomination_ssot_validator(self) -> None:
        now = timezone.now()
        election = Election.objects.create(
            name="Nomination ssot",
            description="",
            start_datetime=now + datetime.timedelta(days=10),
            end_datetime=now + datetime.timedelta(days=11),
            number_of_seats=1,
            status=Election.Status.draft,
        )

        form = CandidateWizardForm(
            data={
                "freeipa_username": "alice",
                "nominated_by": "alice",
                "description": "",
                "url": "",
            },
            instance=Candidate(election=election),
        )
        form.fields["freeipa_username"].choices = [("alice", "alice")]
        form.fields["nominated_by"].choices = [("alice", "alice")]

        with patch("core.forms_elections.is_self_nomination") as validator_mock:
            validator_mock.return_value = True
            self.assertFalse(form.is_valid())

        validator_mock.assert_called_once_with(candidate_username="alice", nominator_username="alice")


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
