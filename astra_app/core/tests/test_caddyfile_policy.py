import json
import os
import re
import runpy
import subprocess
import sys
from pathlib import Path
from unittest import mock

from django.test import SimpleTestCase

from core.logging_extras import redact_url_secrets

_FIXTURE = Path(__file__).resolve().parent / "data" / "url_secret_redaction.json"

# Repo-wide policy lint (not a name pin): scanner probes must be dropped before anything reaches the app
# or a redirect. Wording, comments and upstream addresses in the template are free to change.
_CADDYFILE = Path(__file__).resolve().parents[3] / "infra/systemd/Caddyfile.j2"

_GUNICORN_CONF = Path(__file__).resolve().parents[3] / "gunicorn.conf.py"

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


class CaddyOriginExposurePolicyTests(SimpleTestCase):
    """The app site is for Cloudflare only; the DNS-only redirect hostnames must stay reachable by browsers."""

    @staticmethod
    def _sites() -> tuple[list[str], dict[str, list[str]]]:
        """Return the app site's body and the redirect hostname blocks' bodies."""
        blocks = _site_blocks(_CADDYFILE.read_text(encoding="utf-8"))
        redirects = {h: b for h, b in blocks.items() if "redirect_hostname" in h}
        app = [b for h, b in blocks.items() if "site_addrs" in h]
        assert len(redirects) == 1
        assert len(app) == 1
        return app[0], redirects

    def test_app_site_drops_peers_outside_the_trusted_proxies_and_loopback(self) -> None:
        app, _ = self._sites()

        self.assertIn(
            "@not_cloudflare not remote_ip {{ caddy_trusted_proxies_value | join(' ') }} 127.0.0.0/8 ::1",
            app,
        )
        self.assertIn("abort @not_cloudflare", app)

    def test_filter_runs_before_the_routes_that_answer(self) -> None:
        caddyfile = _CADDYFILE.read_text(encoding="utf-8")

        # `handle` blocks (the Sentry tunnel) sort before `abort` unless abort is ordered first.
        match = re.search(r"\{% if caddy_cloudflare_only_value %\}[^{]*\n    order abort first\n\{% endif %\}", caddyfile)
        self.assertIsNotNone(match)

    def test_redirect_hostnames_never_get_the_filter_or_the_client_certificate(self) -> None:
        app, redirects = self._sites()

        for header, body in redirects.items():
            with self.subTest(site=header):
                self.assertFalse([line for line in body if "not_cloudflare" in line or "origin_pull_auth" in line])
                # The only TLS setting a redirect site takes is the shared Origin CA certificate, never a policy block.
                self.assertFalse([line for line in body if line.startswith("tls") and line != "tls{{ origin_certificate_args }}"])
        self.assertIn("import origin_pull_auth", app)

    def test_origin_pull_is_imported_only_in_the_app_site(self) -> None:
        caddyfile = _CADDYFILE.read_text(encoding="utf-8")

        self.assertEqual(len(re.findall(r"^\s*import origin_pull_auth$", caddyfile, re.MULTILINE)), 1)


class CaddyBodyCapPolicyTests(SimpleTestCase):
    """Caddy holds each request body in memory (request_buffers), so every cap is a memory cost."""

    @staticmethod
    def _megabytes(size: str) -> int:
        return int(size.removesuffix("MB"))

    def test_buffers_match_the_body_caps_and_the_default_stays_small(self) -> None:
        caddyfile = _CADDYFILE.read_text(encoding="utf-8")
        caps = dict(re.findall(r"request_body (@\w+) \{\s*max_size (\d+MB)", caddyfile))
        buffers = re.findall(r"^\s*import astra_upstream (\S+) (\d+MB) \d+s\b", caddyfile, re.MULTILINE)
        self.assertGreaterEqual(len(buffers), 2)

        default_buffer = None
        for matcher, size in buffers:
            if matcher == "*":
                default_buffer = self._megabytes(size)
                continue
            with self.subTest(matcher=matcher):
                # Routes without a cap of their own fall under the default one.
                self.assertEqual(size, caps.get(matcher, caps["@small_bodies"]))
        # The catch-all route is the one every anonymous request can reach.
        assert default_buffer is not None
        self.assertLessEqual(default_buffer, 1)
        self.assertEqual(default_buffer, self._megabytes(caps["@small_bodies"]))


class GunicornWorkerCountTests(SimpleTestCase):
    """The worker count follows WEB_CONCURRENCY so a bigger host can be used without an image change."""

    @staticmethod
    def _workers(web_concurrency: str | None) -> int:
        env = {} if web_concurrency is None else {"WEB_CONCURRENCY": web_concurrency}
        with mock.patch.dict(os.environ, env):
            if web_concurrency is None:
                os.environ.pop("WEB_CONCURRENCY", None)
            return runpy.run_path(str(_GUNICORN_CONF))["workers"]

    def test_defaults_to_two_workers(self) -> None:
        self.assertEqual(self._workers(None), 2)

    def test_uses_web_concurrency(self) -> None:
        self.assertEqual(self._workers("3"), 3)


class GunicornAccessLogTests(SimpleTestCase):
    def test_gunicorn_emits_no_access_records(self) -> None:
        # Sentry's logging integration ships every INFO record it sees, even one no handler prints.
        # Gunicorn's access line bypasses the app's URL redaction and monitor filters (astra.access logs
        # requests), so it must never be created. A subprocess, because gunicorn reconfigures global logging.
        script = f"""
import datetime
import logging
import runpy
from types import SimpleNamespace

from gunicorn.config import Config
from gunicorn.glogging import Logger

cfg = Config()
for name, value in runpy.run_path({str(_GUNICORN_CONF)!r}).items():
    if name in cfg.settings:
        cfg.set(name, value)
glog = Logger(cfg)

seen = []
original = logging.Logger.callHandlers
def capture(self, record):
    seen.append(record.name)
    return original(self, record)
logging.Logger.callHandlers = capture

resp = SimpleNamespace(status="200 OK", headers=[], response_length=5, sent=5)
req = SimpleNamespace(headers=[], method="GET", path="/login/", query="next=/", uri="/login/?next=/", version=(1, 1))
environ = {{"REMOTE_ADDR": "10.88.0.1", "REQUEST_METHOD": "GET", "RAW_URI": "/login/?next=/",
           "SERVER_PROTOCOL": "HTTP/1.1", "PATH_INFO": "/login/", "QUERY_STRING": "next=/"}}
glog.access(resp, req, environ, datetime.timedelta(seconds=0.1))
print(",".join(seen))
"""
        result = subprocess.run([sys.executable, "-I", "-c", script], capture_output=True, text=True)

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn("gunicorn.access", result.stdout)


class ImageSigningBranchPolicyTests(SimpleTestCase):
    def test_images_are_built_and_signed_only_from_the_release_branches(self) -> None:
        # The host accepts any signed digest, so a signature has to mean "built from master or staging".
        workflow = (Path(__file__).resolve().parents[3] / ".github/workflows/deploy.yml").read_text(encoding="utf-8")
        match = re.search(r"^  build:\n(?:    .*\n|\n)*?    if: (.+)\n", workflow, re.MULTILINE)
        assert match is not None
        condition = match.group(1)

        self.assertIn("refs/heads/master", condition)
        self.assertIn("refs/heads/staging", condition)
        self.assertIn("pull_request", condition)


class CaddySentryTunnelPrivacyTests(SimpleTestCase):
    def test_tunnel_strips_credentials_page_url_and_visitor_address_headers(self) -> None:
        # The Referer is the full page URL (reset/activation tokens included); the CDN headers carry the visitor's IP.
        caddyfile = _CADDYFILE.read_text(encoding="utf-8")
        match = re.search(r"handle /_ci/envelope/ \{(.*?)\n    \}\n", caddyfile, re.DOTALL)
        assert match is not None
        removed = set(re.findall(r"^\s*header_up -(\S+)$", match.group(1), re.MULTILINE))

        self.assertGreaterEqual(
            removed,
            {
                "Cookie",
                "Authorization",
                "X-Forwarded-For",
                "X-Forwarded-Host",
                "Referer",
                "CF-Connecting-IP",
                "CF-IPCountry",
                "True-Client-IP",
                "X-Real-IP",
            },
        )


class CaddyAccessLogRedactionTests(SimpleTestCase):
    """The Caddy access log must redact exactly what the app's log does (core.logging_extras)."""

    @staticmethod
    def _caddy_redact(url: str) -> str:
        match = re.search(r"\{% set secret_re = '([^']+)' %\}", _CADDYFILE.read_text(encoding="utf-8"))
        assert match is not None
        # Caddy expands Go-style ${n} in the replacement; Python expands unmatched groups to "" the same way.
        return re.sub(match.group(1), r"\g<1>\g<2>\g<3>\g<4>[redacted]", url)

    def test_matches_the_shared_redaction_fixture(self) -> None:
        for case in json.loads(_FIXTURE.read_text(encoding="utf-8"))["cases"]:
            with self.subTest(case=case["name"]):
                self.assertEqual(self._caddy_redact(case["input"]), case["expected"])

    def test_matches_the_app_on_chained_and_malformed_secrets(self) -> None:
        # RE2 has no lookahead, so Caddy spells out "not %26"; these are the inputs where that could diverge.
        for url in (
            "/x?a=1&token=S1&token=S2&z=ok",
            "/x?receipt=S1%26credential=S2&z=1",
            "/x?next=%2Fa%3Ftoken%3DS1%26invite%3DS2%26k%3D1",
            "/x?token=S1%",
            "/x?token=S1%2",
            "/x?token=a%zzb&x=1",
            "/x?TOKEN=S1&x=1",
            "/organizations/claim/S1/?x=1",
        ):
            with self.subTest(url=url):
                self.assertEqual(self._caddy_redact(url), redact_url_secrets(url))
