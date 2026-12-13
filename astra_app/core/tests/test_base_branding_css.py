from pathlib import Path

from django.conf import settings
from django.test import SimpleTestCase

# Brand style-book lints: these read source on purpose, because the rules are about the source itself.
_CORE_DIR = Path(settings.BASE_DIR) / "core"
_BASE_CSS = _CORE_DIR / "static" / "core" / "css" / "base.css"


class BaseBrandingCssTests(SimpleTestCase):
    def test_shared_shell_css_does_not_use_linear_gradients(self) -> None:
        self.assertNotIn("linear-gradient(", _BASE_CSS.read_text(encoding="utf-8"))

    def test_shared_shell_css_uses_system_body_font_and_local_montserrat_for_shell_typography(self) -> None:
        css = _BASE_CSS.read_text(encoding="utf-8")

        self.assertNotIn("fonts.googleapis.com", css)
        self.assertNotIn("fonts.gstatic.com", css)
        self.assertIn('@font-face {\n  font-family: "Montserrat";', css)
        for weight in ("400", "600", "700", "800"):
            self.assertIn(f'src: url("../fonts/montserrat-{weight}.ttf") format("truetype");', css)
        self.assertIn(
            'font-family: system-ui, -apple-system, "Segoe UI", Roboto, "Helvetica Neue", Arial, sans-serif;',
            css,
        )
        self.assertIn(
            'h1,\nh2,\nh3,\nh4,\nh5,\nh6 {\n  font-family: Montserrat, system-ui, -apple-system, "Segoe UI", Roboto, "Helvetica Neue", Arial, sans-serif;',
            css,
        )
        self.assertNotIn(
            'body {\n  color: var(--alx-ink);\n  background: var(--al-c-soft-peach);\n  font-family: Montserrat, system-ui, -apple-system, "Segoe UI", Roboto, "Helvetica Neue", Arial, sans-serif;',
            css,
        )
        self.assertIn(
            '.app-header .nav-link,\n.app-header .navbar-nav .nav-link,\n.app-header .navbar-brand,\n.alx-brand-product {\n  font-family: Montserrat, system-ui, -apple-system, "Segoe UI", Roboto, "Helvetica Neue", Arial, sans-serif;',
            css,
        )

    def test_debug_and_email_preview_font_stacks_follow_style_book(self) -> None:
        css = _BASE_CSS.read_text(encoding="utf-8")
        js = (_CORE_DIR / "static" / "core" / "js" / "templated_email.js").read_text(encoding="utf-8")
        template = (_CORE_DIR / "templates" / "core" / "debug_signals_log.html").read_text(encoding="utf-8")

        self.assertIn("font-family: var(--bs-font-monospace);", css)
        self.assertIn(
            'font-family:system-ui,-apple-system,"Segoe UI",Roboto,"Helvetica Neue",Arial,sans-serif',
            js,
        )
        self.assertNotIn("BlinkMacSystemFont", js)
        self.assertIn('style="font-family: var(--bs-font-monospace); font-size: 0.85em;"', template)

    def test_membership_standard_uses_brand_token_not_bootstrap_success_green(self) -> None:
        css = _BASE_CSS.read_text(encoding="utf-8")

        self.assertIn(
            '.membership-standard {\n  color: var(--al-c-black-pearl-dark);\n  background-color: var(--al-c-atlantis);\n}',
            css,
        )
        self.assertNotIn("background-color: #28a745;", css)

    def test_user_visible_sources_do_not_use_long_dashes(self) -> None:
        frontend_src = Path(settings.BASE_DIR).parent / "frontend" / "src"
        self.assertTrue(frontend_src.is_dir(), f"{frontend_src} is missing")
        paths = [
            *(_CORE_DIR / "templates").rglob("*.html"),
            *frontend_src.rglob("*.vue"),
            *frontend_src.rglob("*.ts"),
        ]

        offenders = [
            str(path)
            for path in sorted(paths)
            if "__tests__" not in path.parts and ("—" in (text := path.read_text(encoding="utf-8")) or "–" in text)
        ]
        self.assertEqual(offenders, [])
