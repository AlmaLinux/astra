
import tempfile
from unittest.mock import patch

from django.test import TestCase, override_settings
from django.urls import reverse

from core.freeipa.agreement import FreeIPAFASAgreement


class StaticViewsTests(TestCase):
    def test_privacy_policy_missing_from_the_deployment_is_not_found(self) -> None:
        with tempfile.TemporaryDirectory() as directory, override_settings(BASE_DIR=f"{directory}/app"):
            response = self.client.get("/privacy-policy/")

        self.assertEqual(response.status_code, 404)

    def test_robots_txt_disallows_all(self) -> None:
        resp = self.client.get("/robots.txt")
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp["Content-Type"], "text/plain")
        self.assertEqual(resp.content.decode("utf-8"), "User-agent: *\nDisallow: /\n")

    def test_an_agreement_page_has_one_main_heading(self) -> None:
        # The description is free Markdown; a first-level heading in it must not compete with the page's.
        agreement = FreeIPAFASAgreement(
            "terms", {"cn": ["terms"], "description": ["# Terms\n\nBe kind."], "ipaenabledflag": ["TRUE"]}
        )
        with patch("core.freeipa.agreement.FreeIPAFASAgreement.get", return_value=agreement):
            response = self.client.get(reverse("agreement-detail", args=["terms"]))

        self.assertContains(response, "<h1", count=1)
        self.assertContains(response, "<h2>Terms</h2>", html=True)
