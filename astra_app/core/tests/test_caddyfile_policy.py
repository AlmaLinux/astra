import re
from pathlib import Path

from django.test import SimpleTestCase

# Repo-wide policy lint (not a name pin): scanner probes must be dropped before anything reaches the app
# or a redirect. Wording, comments and upstream addresses in the template are free to change.
_CADDYFILE = Path(__file__).resolve().parents[3] / "infra/systemd/Caddyfile.j2"

_SCANNER_PATHS = "/.env /.git/config /phpinfo.php /vendor/phpunit* /wp-admin /wp-admin/* /wp-login.php /xmlrpc.php"
_ABORT = "abort @blocked_scanners"
_PROXY_OR_REDIRECT = re.compile(r"^(reverse_proxy|import astra_upstream|redir)\b")


def _site_blocks(caddyfile: str) -> dict[str, list[str]]:
    """Map each site block's header line to its body lines (stripped, without Jinja tags or comments)."""
    blocks: dict[str, list[str]] = {}
    header: str | None = None
    for line in caddyfile.splitlines():
        stripped = line.strip()
        if stripped.startswith(("{%", "{#", "#")) or not stripped:
            continue
        if header is None:
            # Site blocks open at column 0; the global options block (`{`) and snippets (`(name) {`) are not sites.
            if not line.startswith((" ", "(")) and stripped.endswith("{") and stripped != "{":
                header = stripped
                blocks[header] = []
        elif line == "}":
            header = None
        else:
            blocks[header].append(stripped)
    return blocks


class CaddyfileScannerBlockPolicyTests(SimpleTestCase):
    def test_every_site_block_that_proxies_or_redirects_drops_scanners_first(self) -> None:
        blocks = _site_blocks(_CADDYFILE.read_text(encoding="utf-8"))
        # Guard against the parser silently finding nothing: the template has the app site and the HTTP redirect.
        self.assertGreaterEqual(len(blocks), 2)

        for header, body in blocks.items():
            first_use = next((i for i, line in enumerate(body) if _PROXY_OR_REDIRECT.match(line)), None)
            # Alias hostnames only redirect to the canonical hostname, where the scanner block applies.
            if first_use is None or "redirect_hostname" in header:
                continue
            with self.subTest(site=header):
                self.assertIn(_ABORT, body)
                self.assertLess(body.index(_ABORT), first_use)

    def test_scanner_matcher_lists_the_known_probe_paths(self) -> None:
        caddyfile = _CADDYFILE.read_text(encoding="utf-8")

        matchers = re.findall(r"@blocked_scanners \{\s*path ([^\n]+)", caddyfile)
        self.assertGreaterEqual(len(matchers), 2)
        for paths in matchers:
            self.assertEqual(paths.strip(), _SCANNER_PATHS)
