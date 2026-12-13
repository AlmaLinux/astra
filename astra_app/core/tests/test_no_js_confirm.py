import re
from pathlib import Path

from django.conf import settings
from django.test import SimpleTestCase

# AGENTS.md: confirmations use the Vue ConfirmModal/VueModal (or the admin `_modal_*.html` partials),
# never the browser's blocking `confirm()` dialog. A repo-wide lint, so it reads source on purpose.
_BROWSER_CONFIRM_CALL = re.compile(r"(?<![\w.$])confirm\s*\(|\bwindow\.confirm\s*\(")


class NoBrowserConfirmTests(SimpleTestCase):
    def test_no_source_calls_the_browser_confirm_dialog(self) -> None:
        app_dir = Path(settings.BASE_DIR)
        roots_and_patterns = [
            (app_dir.parent / "frontend" / "src", ("*.vue", "*.ts")),
            (app_dir / "core" / "static" / "core" / "js", ("*.js",)),
            (app_dir / "core" / "templates", ("*.html",)),
        ]

        offenders: list[str] = []
        for root, patterns in roots_and_patterns:
            self.assertTrue(root.is_dir(), f"{root} is missing")
            for pattern in patterns:
                for path in root.rglob(pattern):
                    if "__tests__" in path.parts:
                        continue
                    for line_number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
                        if _BROWSER_CONFIRM_CALL.search(line):
                            offenders.append(f"{path}:{line_number}: {line.strip()}")

        self.assertEqual(offenders, [])
