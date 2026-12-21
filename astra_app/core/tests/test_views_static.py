
from django.contrib.staticfiles.storage import staticfiles_storage
from django.test import TestCase, override_settings


class StaticViewsTests(TestCase):
    def test_robots_txt_disallows_all(self) -> None:
        resp = self.client.get("/robots.txt")
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp["Content-Type"], "text/plain")
        self.assertEqual(resp.content.decode("utf-8"), "User-agent: *\nDisallow: /\n")

    @override_settings(
        SECURITY_TXT_CONTACT="security@example.org",
        SECURITY_TXT_EXPIRES="2027-12-31T00:00:00Z",
        PUBLIC_BASE_URL="https://accounts.example.org",
    )
    def test_security_txt_is_public_and_names_contact_expiry_and_canonical_url(self) -> None:
        resp = self.client.get("/.well-known/security.txt")

        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp["Content-Type"], "text/plain; charset=utf-8")
        self.assertEqual(
            resp.content.decode("utf-8").splitlines(),
            [
                "Contact: mailto:security@example.org",
                "Expires: 2027-12-31T00:00:00Z",
                "Preferred-Languages: en",
                "Canonical: https://accounts.example.org/.well-known/security.txt",
            ],
        )

    @override_settings(SECURITY_TXT_EXPIRES="")
    def test_security_txt_is_not_served_without_an_expiry(self) -> None:
        self.assertEqual(self.client.get("/.well-known/security.txt").status_code, 404)

    def test_favicon_redirects_to_static(self) -> None:
        resp = self.client.get("/favicon.ico")
        self.assertEqual(resp.status_code, 301)
        expected = staticfiles_storage.url("core/images/fav/favicon.ico")
        self.assertEqual(resp["Location"], expected)
