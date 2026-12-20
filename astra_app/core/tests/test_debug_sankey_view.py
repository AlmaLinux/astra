
from types import SimpleNamespace
from unittest.mock import patch

from django.shortcuts import render
from django.test import RequestFactory, TestCase

from core.debug_views import sankey_debug_view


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

    def test_round_tables_keep_candidates_out_of_the_count_marked_eliminated(self) -> None:
        request = self.factory.get("/__debug__/sankey/")
        request.user = self._superuser()

        with patch("core.debug_views.render", wraps=render) as rendered:
            sankey_debug_view(request)

        tables = [
            {row["candidate_username"]: row for row in r["rows"]} for r in rendered.call_args.args[2]["debug_rounds"]
        ]
        first_out = next(i for i, rows in enumerate(tables) if rows["Chocolate"]["is_eliminated"])
        # Chocolate leaves the count in the middle of the count, so later rounds still list it.
        self.assertLess(first_out, len(tables) - 1)
        for rows in tables[first_out:]:
            self.assertTrue(rows["Chocolate"]["is_eliminated"])
            self.assertFalse(rows["Chocolate"]["is_elected"])

    def test_non_superuser_is_redirected(self) -> None:
        request = self.factory.get("/__debug__/sankey/")
        request.user = self._user()

        response = sankey_debug_view(request)

        self.assertEqual(response.status_code, 302)
        self.assertIn("/admin/login/", response["Location"])
