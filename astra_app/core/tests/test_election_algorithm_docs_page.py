import datetime

from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from core.elections_services.manifest import (
    ELECTION_ALGORITHM_NAMES,
    ELECTION_TALLY_ALGORITHM_VERSION,
    election_algorithm,
)
from core.models import Election


class ElectionAlgorithmDocsPageTests(TestCase):
    def test_every_documented_version_is_public_with_and_without_the_trailing_slash(self) -> None:
        for version, name in ELECTION_ALGORITHM_NAMES.items():
            with self.subTest(version=version):
                response = self.client.get(reverse("election-algorithm-version", args=[version]))
                self.assertEqual(response.status_code, 200)
                self.assertContains(response, f'data-election-algorithm-version="{version}"')
                self.assertContains(response, f'data-election-algorithm-name="{name}"')

                response = self.client.get(f"/elections/algorithm/{version}", follow=True)
                self.assertEqual(response.status_code, 200)

    def test_an_undocumented_version_is_not_found(self) -> None:
        self.assertEqual(self.client.get("/elections/algorithm/3.0/").status_code, 404)
        self.assertEqual(self.client.get("/elections/algorithm/9/").status_code, 404)

    def test_bare_url_redirects_to_the_current_version(self) -> None:
        """Both production tallies carry the bare URL in their attested payload, so it must keep working."""
        response = self.client.get(reverse("election-algorithm"))

        self.assertRedirects(
            response,
            reverse("election-algorithm-version", args=[ELECTION_TALLY_ALGORITHM_VERSION]),
            fetch_redirect_response=False,
        )
        self.assertEqual(response.status_code, 302)

    def test_the_version_the_code_tallies_with_has_a_page(self) -> None:
        # A version bump without a page would leave new tallies linking to a 404.
        self.assertIn(ELECTION_TALLY_ALGORITHM_VERSION, ELECTION_ALGORITHM_NAMES)


class ElectionAlgorithmVersionTests(TestCase):
    def _election(self, **fields: object) -> Election:
        now = timezone.now()
        return Election.objects.create(
            name="Versioned",
            description="",
            start_datetime=now - datetime.timedelta(days=2),
            end_datetime=now - datetime.timedelta(days=1),
            number_of_seats=1,
            **fields,
        )

    def test_a_tallied_election_reports_the_version_that_counted_it(self) -> None:
        election = self._election(
            status=Election.Status.tallied, tally_result={"algorithm": {"name": "Meek STV", "version": "1.0"}}
        )
        self.assertEqual(election_algorithm(election=election)["version"], "1.0")

    def test_a_tallied_election_whose_result_has_no_version_was_counted_with_1_0(self) -> None:
        election = self._election(status=Election.Status.tallied, tally_result={"elected": []})
        self.assertEqual(election_algorithm(election=election)["version"], "1.0")

    def test_an_untallied_chain_version_2_election_reports_its_attested_manifest(self) -> None:
        election = self._election(
            status=Election.Status.closed,
            chain_version=2,
            config_manifest={"tally_rule": {"algorithm": "Meek STV", "algorithm_version": "7.1"}},
        )
        self.assertEqual(election_algorithm(election=election)["version"], "7.1")

    def test_an_untallied_older_election_will_be_counted_with_the_current_version(self) -> None:
        election = self._election(status=Election.Status.closed)
        self.assertEqual(election_algorithm(election=election)["version"], ELECTION_TALLY_ALGORITHM_VERSION)
