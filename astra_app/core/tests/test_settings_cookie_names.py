from django.test import SimpleTestCase

from config.settings import _cookie_name


class CookieNameTests(SimpleTestCase):
    def test_secure_cookies_get_the_host_prefix_and_plain_http_ones_do_not(self) -> None:
        # Browsers refuse a __Host- cookie that is not Secure, so the dev stack (plain http) keeps the plain name.
        self.assertEqual(_cookie_name("sessionid", secure=True), "__Host-sessionid")
        self.assertEqual(_cookie_name("csrftoken", secure=False), "csrftoken")
