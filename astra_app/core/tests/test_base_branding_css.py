import re
from pathlib import Path

from django.conf import settings
from django.test import SimpleTestCase

# Brand style-book lints: these read source on purpose, because the rules are about the source itself.
_CORE_DIR = Path(settings.BASE_DIR) / "core"
_BASE_CSS = _CORE_DIR / "static" / "core" / "css" / "base.css"


def _declarations(css: str, selector: str) -> dict[str, str]:
    """Merged declarations of every flat rule whose selector list includes `selector`, ignoring formatting."""
    merged: dict[str, str] = {}
    for selectors, body in re.findall(r"([^{}]+)\{([^{}]*)\}", re.sub(r"/\*.*?\*/", "", css, flags=re.DOTALL)):
        if selector in (part.strip() for part in selectors.split(",")):
            for declaration in body.split(";"):
                name, _, value = declaration.partition(":")
                if value:
                    merged[name.strip()] = value.strip()
    return merged


class BaseBrandingCssTests(SimpleTestCase):
    def test_shared_shell_css_does_not_use_linear_gradients(self) -> None:
        self.assertNotIn("linear-gradient(", _BASE_CSS.read_text(encoding="utf-8"))

    def test_shared_shell_css_uses_system_body_font_and_local_montserrat_for_shell_typography(self) -> None:
        css = _BASE_CSS.read_text(encoding="utf-8")

        self.assertNotIn("fonts.googleapis.com", css)
        self.assertNotIn("fonts.gstatic.com", css)
        self.assertRegex(css, r'@font-face\s*\{[^}]*font-family:\s*"Montserrat"')
        for weight in ("400", "600", "700", "800"):
            self.assertIn(f'src: url("../fonts/montserrat-{weight}.ttf") format("truetype");', css)
        self.assertTrue(_declarations(css, "body")["font-family"].startswith("system-ui,"))
        for selector in ("h1", "h6", ".app-header .nav-link", ".app-header .navbar-brand", ".alx-brand-product"):
            with self.subTest(selector=selector):
                self.assertTrue(_declarations(css, selector)["font-family"].startswith("Montserrat,"))

    def test_debug_and_email_preview_font_stacks_follow_style_book(self) -> None:
        css = _BASE_CSS.read_text(encoding="utf-8")
        preview_source = (Path(settings.BASE_DIR).parent / "frontend" / "src" / "email-tools" / "previewDocument.ts").read_text(
            encoding="utf-8"
        )
        template = (_CORE_DIR / "templates" / "core" / "debug_signals_log.html").read_text(encoding="utf-8")

        self.assertIn("font-family: var(--bs-font-monospace);", css)
        self.assertIn(
            'font-family:system-ui,-apple-system,"Segoe UI",Roboto,"Helvetica Neue",Arial,sans-serif',
            preview_source,
        )
        self.assertNotIn("BlinkMacSystemFont", preview_source)
        self.assertIn('style="font-family: var(--bs-font-monospace); font-size: 0.85em;"', template)

    def test_membership_standard_uses_brand_token_not_bootstrap_success_green(self) -> None:
        css = _BASE_CSS.read_text(encoding="utf-8")

        self.assertEqual(_declarations(css, ".membership-standard")["background-color"], "var(--al-c-atlantis)")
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
