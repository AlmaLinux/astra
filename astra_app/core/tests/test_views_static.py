
import tempfile

from django.test import TestCase, override_settings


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
