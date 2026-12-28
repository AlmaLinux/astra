
from types import SimpleNamespace

from django.test import RequestFactory, TestCase

from core.debug_views import cache_debug_view, sankey_debug_view


class SankeyDebugViewTests(TestCase):
    def setUp(self) -> None:
        self.factory = RequestFactory()

    def _superuser(self) -> SimpleNamespace:
        return SimpleNamespace(
            is_authenticated=True,
            is_superuser=True,
            get_username=lambda: "admin",
        )

    def _user(self) -> SimpleNamespace:
        return SimpleNamespace(
            is_authenticated=True,
            is_superuser=False,
            get_username=lambda: "viewer",
        )

    def test_superuser_can_view_sankey_debug_page(self) -> None:
        request = self.factory.get("/__debug__/sankey/")
        request.user = self._superuser()

        response = sankey_debug_view(request)

        self.assertEqual(response.status_code, 200)
        html = response.content.decode("utf-8")
        self.assertIn('data-debug-sankey-root', html)
        self.assertIn("src/entrypoints/debugSankey.ts", html)
        self.assertIn("debug-sankey-data", html)
        self.assertIn("debug-sankey-elected", html)
        self.assertIn("debug-sankey-eliminated", html)
        self.assertIn("Pear", html)
        self.assertIn("Voters", html)
        self.assertIn("Round 1", html)
        self.assertIn("Wikipedia", html)
        self.assertIn("Tally completed", html)
        self.assertIn("Tally round 1", html)
        # Numbers are shown as published: Pear's retention factor in the round that eliminates Chocolate.
        self.assertIn("0.718750001", html)
        # The page's scripts must extend base.html's block once, not re-render it inside content.
        self.assertEqual(html.count("vendor/adminlte/js/adminlte.min.js"), 1)
        self.assertEqual(html.count('<script id="debug-sankey-data"'), 1)

    def test_non_superuser_is_redirected(self) -> None:
        # The cache page dumps stored values, so it matters more than the sample tally.
        for view in (sankey_debug_view, cache_debug_view):
            with self.subTest(view=view.__name__):
                request = self.factory.get("/__debug__/")
                request.user = self._user()

                response = view(request)

                self.assertEqual(response.status_code, 302)
                self.assertIn("/admin/login/", response["Location"])
