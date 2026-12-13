
from unittest.mock import patch

from django.test import TestCase
from django.urls import reverse

from core.freeipa.user import FreeIPAUser
from core.tests.utils_test_data import login_as_freeipa


class ElectionAlgorithmDocsPageTests(TestCase):
    def test_algorithm_docs_page_renders(self) -> None:
        login_as_freeipa(self.client, "alice")

        user = FreeIPAUser("alice", {"uid": ["alice"], "memberof_group": []})
        with patch("core.freeipa.user.FreeIPAUser.get", return_value=user):
            resp = self.client.get(reverse("election-algorithm"))
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, "Meek STV (High-Precision Variant)")
        self.assertContains(resp, "80-digit precision")

    def test_algorithm_docs_page_is_public(self) -> None:
        """Anonymous visitors must reach the page without hitting the login wall."""
        resp = self.client.get(reverse("election-algorithm"))

        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, "Meek STV (High-Precision Variant)")

    def test_algorithm_docs_page_is_public_without_trailing_slash(self) -> None:
        resp = self.client.get("/elections/algorithm", follow=True)

        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, "Meek STV (High-Precision Variant)")
