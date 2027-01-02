import json
import subprocess
import sys
import textwrap
import unittest
from pathlib import Path


def _run_with_sentry_settings(
    body: str, extra_env: dict[str, str] | None = None
) -> subprocess.CompletedProcess[str]:
    """Import the settings with SENTRY_DSN set, then run `body`, in a fresh interpreter."""
    project_dir = Path(__file__).resolve().parents[2]
    env = {
        "DEBUG": "0",
        "DATABASE_HOST": "db.example.internal",
        "DATABASE_NAME": "astra",
        "DATABASE_USER": "astra",
        "DATABASE_PASSWORD": "supersecret",
        # Unroutable on purpose: init must not need to reach Sentry.
        "SENTRY_DSN": "http://public@127.0.0.1:9/1",
        **(extra_env or {}),
    }
    code = textwrap.dedent(
        f"""
        import sys

        sys.path.insert(0, {str(project_dir)!r})
        # `migrate` skips the web-runtime secrets this test doesn't care about.
        sys.argv = ["manage.py", "migrate", "--noinput"]

        import config.settings  # noqa: F401
        import sentry_sdk
        """
    ).strip()
    return subprocess.run(
        [sys.executable, "-c", f"{code}\n{textwrap.dedent(body).strip()}"],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )


# Serves one crashing request through the real WSGI handler and prints everything the SDK would send.
# Needs no database server or middleware, only the settings-time Sentry setup.
_CRASHING_REQUEST = """
import json
import logging
import os
import types

os.environ["DJANGO_SETTINGS_MODULE"] = "config.settings"
project = config.settings
project.DATABASES = {"default": {"ENGINE": "django.db.backends.sqlite3", "NAME": ":memory:"}}
project.INSTALLED_APPS, project.MIDDLEWARE, project.ALLOWED_HOSTS = [], [], ["*"]
project.ROOT_URLCONF = "crash_urls"

from django.core.wsgi import get_wsgi_application
from django.db import connection
from django.http import HttpResponse
from django.test import RequestFactory
from django.urls import re_path


def crash(request):
    logger = logging.getLogger("core.crash")
    new_password = request.POST["new_password"]
    pending = {"nonce": "NONCE-SECRET", "label": "kept-local"}
    addattrs = ["ipasshpubkey=ssh-ed25519 KEYTEXT-SECRET someone@example.test"]
    with connection.cursor() as cursor:
        cursor.execute("SELECT %s", ["SQL-SECRET"])
    logger.info("crumb", extra={"details": {"ballot_hash": "CRUMB-SECRET"}, "note": "kept-crumb"})
    logger.error("no exception", extra={"payload": "EXTRA-SECRET", "event_key": "kept-extra"})
    logger.error("with stack", stack_info=True)
    raise RuntimeError("crash")


urls = types.ModuleType("crash_urls")
urls.urlpatterns = [re_path("", crash)]
urls.handler500 = lambda request: HttpResponse(status=500)
sys.modules["crash_urls"] = urls

sent = []
client = sentry_sdk.get_client()
client.transport.capture_envelope = lambda envelope: sent.extend(
    [item.type, item.get_bytes().decode()] for item in envelope.items
)
request = RequestFactory().post(
    "/organizations/claim/CLAIM-SECRET/?token=TOKEN-SECRET&receipt=RECEIPT-SECRET"
    "&next=/organizations/claim/NEXT-SECRET/&page=kept-query",
    data={
        "username": "kept-user",
        "new_password": "BODY-SECRET",
        "first_code": "OTP-SECRET",
        "reason_text": "REASON-SECRET",
    },
    headers={
        "Referer": "https://h/password-reset/confirm/?token=REFERER-SECRET",
        "Authorization": "Bearer AUTH-SECRET",
        "X-CSRFToken": "CSRF-SECRET",
        "X-Forwarded-For": "203.0.113.50",
        "X-Real-IP": "203.0.113.51",
        "User-Agent": "kept-agent",
        "Cookie": "sessionid=SESSION-SECRET; astra_device_ab=DEVICE-SECRET; theme=dark",
    },
)
response = get_wsgi_application()(request.environ, lambda *args: None)
response.close()
client.flush()
print(json.dumps(sent))
"""


# Makes FreeIPA-style calls over real HTTP inside a traced request. The suite and the E2E stack fake
# FreeIPA below the HTTP layer, so nothing else runs the SDK's HTTP hooks together with ours.
_TRACED_FREEIPA_CALLS = """
import http.server
import json
import os
import threading

os.environ["DJANGO_SETTINGS_MODULE"] = "config.settings"
from core.freeipa.client import _FreeIPATimeoutSession


class FreeIPA(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def do_POST(self):
        self.rfile.read(int(self.headers["Content-Length"]))
        body = b'{"result": {"uid": ["alice"]}}'
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), FreeIPA)
threading.Thread(target=server.serve_forever, daemon=True).start()

sent = []
client = sentry_sdk.get_client()
client.transport.capture_envelope = lambda envelope: sent.extend(
    [item.type, item.get_bytes().decode()] for item in envelope.items
)
session = _FreeIPATimeoutSession(5)
body = json.dumps({"method": "user_mod", "params": [["alice"], {"userpassword": "IPA-SECRET"}]})
with sentry_sdk.start_span(name="request") as request_span:
    # Repeated on one kept-alive connection, as a worker thread does.
    for _ in range(3):
        # "localhost", because the SDK does not trace calls to the DSN's host (127.0.0.1 here).
        reply = session.post(f"http://localhost:{server.server_port}/ipa/session/json", data=body)
        assert reply.json() == {"result": {"uid": ["alice"]}}
        # A call must leave no span behind, or the next one nests inside it.
        assert sentry_sdk.get_current_span() is request_span
client.flush()
print(json.dumps(sent))
"""


# Runs FreeIPA calls that carry credentials over a connection that breaks, and prints what would be sent.
# Only the socket is fake: the leaks to look for are in the locals of the frames above it.
_FAILING_FREEIPA_CALLS = """
import io
import json
import logging
import os

os.environ["DJANGO_SETTINGS_MODULE"] = "config.settings"
project = config.settings
project.CACHES = {
    name: {"BACKEND": "django.core.cache.backends.locmem.LocMemCache", "LOCATION": name} for name in project.CACHES
}
project.FREEIPA_HOST = "ipa.example.test"
project.FREEIPA_SERVICE_USER, project.FREEIPA_SERVICE_PASSWORD = "svc", "SERVICE-SECRET"

from urllib3.connection import HTTPSConnection

from core.freeipa import client as freeipa_client

BROKEN_JSON = b'{"result": {"ipatokenotpkey": "SEED-SECRET", "uri": "otpauth://totp/x?secret=SEED-SECRET'
OK = b'{"result": {}}'


class Socket:
    def __init__(self, failure):
        self.failure = failure
        self.failing = False

    def sendall(self, data):
        self.failing = b"SECRET" in bytes(data)
        # Or this frame would hold what only the library's own frames should.
        del data
        if self.failing and self.failure == "send":
            raise TimeoutError("write timed out")

    def makefile(self, *args, **kwargs):
        if self.failing and self.failure == "read":
            raise TimeoutError("read timed out")
        body = BROKEN_JSON if self.failure == "answer" else OK
        return io.BytesIO(b"HTTP/1.1 200 OK\\r\\nContent-Length: %d\\r\\n\\r\\n" % len(body) + body)

    def settimeout(self, timeout):
        pass

    def close(self):
        pass


def connect(connection):
    connection.sock, connection.is_verified = Socket(failure), True


HTTPSConnection.connect = connect

sent = []
client = sentry_sdk.get_client()
client.transport.capture_envelope = lambda envelope: sent.extend(
    item.get_bytes().decode() for item in envelope.items if item.type == "event"
)


def service_call():
    freeipa_client.clear_freeipa_service_client_cache()
    freeipa_client.with_freeipa_service_client_retry(freeipa_client._get_freeipa_service_client_cached, lambda _: None)


calls = {
    "login": lambda: freeipa_client.get_freeipa_client("alice", "LOGIN-SECRET"),
    "service login": service_call,
    "password change": lambda: freeipa_client.build_freeipa_client().change_password(
        "alice", "NEW-SECRET", "OLD-SECRET", "OTP-SECRET"
    ),
    "new token": lambda: freeipa_client.build_freeipa_client().otptoken_add(o_ipatokenotpkey="SEED-SECRET"),
}
results = {}
for call, failure in (
    ("login", "read"),
    ("login", "send"),
    ("service login", "read"),
    ("service login", "send"),
    ("password change", "read"),
    ("password change", "send"),
    ("new token", "send"),
    ("new token", "answer"),
):
    sent.clear()
    try:
        calls[call]()
    except Exception:
        logging.getLogger("core.example").exception("call failed")
    client.flush()
    results[f"{call}, {failure}"] = list(sent)
print(json.dumps(results))
"""


# Breaks each library under the two-factor setup steps while it holds the secret, and prints what
# would be sent. The apps are real, the database is not used.
_CRASHING_OTP_STEPS = """
import io
import json
import os
import time
import types

os.environ["DJANGO_SETTINGS_MODULE"] = "config.settings"
project = config.settings
project.DATABASES = {"default": {"ENGINE": "django.db.backends.sqlite3", "NAME": ":memory:"}}
project.MIDDLEWARE, project.ALLOWED_HOSTS = [], ["*"]
project.ROOT_URLCONF = "crash_urls"
project.FREEIPA_HOST = "ipa.example.test"

from django.core.wsgi import get_wsgi_application
from django.http import HttpResponse
from django.test import RequestFactory
from django.urls import re_path

application = get_wsgi_application()

import base64
import urllib.parse

import PIL.PngImagePlugin
import qrcode.util

from core.views_settings import otp

SECRET = "JBSWY3DPEHPK3PXP" * 3 + "JBSWY3DP"
otp._reauthenticate = lambda request, form: None
otp.get_username = lambda request: "alice"
otp.b32encode = lambda _raw: SECRET.encode()


def crash(request, step):
    pending = {"secret": SECRET, "description": "phone", "issued_at": time.time()}
    request.session = {"_otp_pending": pending} if step == "confirm" else {}
    return (otp.settings_otp_confirm_api if step == "confirm" else otp.settings_otp_add_api)(request)


urls = types.ModuleType("crash_urls")
urls.urlpatterns = [re_path("^(?P<step>.+)$", crash)]
urls.handler500 = lambda request: HttpResponse(status=500)
sys.modules["crash_urls"] = urls

sent = []
client = sentry_sdk.get_client()
client.transport.capture_envelope = lambda envelope: sent.extend(
    [item.type, item.get_bytes().decode()] for item in envelope.items
)


def failing(real, holds_secret):
    def stand_in(*args, **kwargs):
        if holds_secret(*args):
            # Or this frame would hold what only the library's own frames should.
            del args, kwargs
            raise RuntimeError("library failure")
        return real(*args, **kwargs)

    return stand_in


class FailingImage(io.BytesIO):
    pixels_next = False

    def write(self, data):
        # A PNG chunk is written as its length and type, then its content.
        if self.pixels_next:
            image_chunks.append(repr(bytes(data))[2:50])
            del data
            raise RuntimeError("library failure")
        self.pixels_next = bytes(data[4:8]) == b"IDAT"
        return super().write(data)


def always(*args):
    return True


image_chunks = []
results = {}
for name, step, module, attribute, replacement in (
    (
        "pyotp",
        "add",
        urllib.parse,
        "quote_from_bytes",
        failing(urllib.parse.quote_from_bytes, lambda value, *_: SECRET.encode() in value),
    ),
    ("qrcode_add_data", "add", qrcode.util, "_optimal_split", failing(qrcode.util._optimal_split, always)),
    ("qrcode_make", "add", qrcode.util, "create_bytes", failing(qrcode.util.create_bytes, always)),
    ("image_save", "add", otp.io, "BytesIO", FailingImage),
    ("confirm", "confirm", base64.binascii, "a2b_base32", failing(base64.binascii.a2b_base32, always)),
):
    real = getattr(module, attribute)
    sent.clear()
    setattr(module, attribute, replacement)
    request = RequestFactory().post(
        f"/{step}", data={"add-description": "phone", "add-password": "pw", "confirm-code": "735914"}
    )
    statuses = []
    response = application(request.environ, lambda status, headers, *args: statuses.append(status))
    setattr(module, attribute, real)
    response.close()
    client.flush()
    results[name] = {"status": int(statuses[0].split()[0]), "sent": list(sent)}
print(json.dumps({"secret": SECRET, "image_chunks": image_chunks, "results": results}))
"""


def _strings(value: object) -> list[str]:
    if isinstance(value, dict):
        return [string for item in value.values() for string in _strings(item)]
    if isinstance(value, list):
        return [string for item in value for string in _strings(item)]
    return [value] if isinstance(value, str) else []

class TestSentryWirePayload(unittest.TestCase):
    """What leaves the process, whatever SDK option or hook is responsible for it."""

    def _sent(self, extra_env: dict[str, str] | None = None) -> list[tuple[str, str]]:
        result = _run_with_sentry_settings(_CRASHING_REQUEST, extra_env)
        self.assertEqual(result.returncode, 0, msg=result.stderr)
        return [(kind, payload) for kind, payload in json.loads(result.stdout.strip().splitlines()[-1])]

    def test_a_crashing_request_sends_no_secret_anywhere(self) -> None:
        sent = self._sent()

        self.assertLessEqual({"event", "log", "span"}, {kind for kind, _payload in sent})
        for secret in (
            "CLAIM-SECRET",
            "TOKEN-SECRET",
            "RECEIPT-SECRET",
            "NEXT-SECRET",
            "BODY-SECRET",
            "OTP-SECRET",
            # Why someone leaves or asks to be deleted: only Astra administrators may read it.
            "REASON-SECRET",
            "REFERER-SECRET",
            "AUTH-SECRET",
            "CSRF-SECRET",
            "SESSION-SECRET",
            "DEVICE-SECRET",
            "NONCE-SECRET",
            # The keys being added to an account, in a frame of a failed save.
            "KEYTEXT-SECRET",
            "SQL-SECRET",
            "CRUMB-SECRET",
            "EXTRA-SECRET",
            # Client-supplied, so not the address; core.middleware tags the trusted one.
            "203.0.113.50",
            "203.0.113.51",
        ):
            leaks = [
                f"{kind}: ...{payload[max(0, payload.index(secret) - 120) : payload.index(secret) + 40]}..."
                for kind, payload in sent
                if secret in payload
            ]
            with self.subTest(secret):
                self.assertEqual(leaks, [])

    def test_a_crashing_request_still_sends_what_debugging_needs(self) -> None:
        events = "".join(payload for kind, payload in self._sent() if kind == "event")

        for kept in ("kept-user", "kept-query", "kept-agent", "kept-local", "kept-crumb", "kept-extra", "dark"):
            with self.subTest(kept):
                self.assertIn(kept, events)

    def test_a_library_failure_in_the_two_factor_steps_sends_neither_secret_nor_setup_link(self) -> None:
        result = _run_with_sentry_settings(_CRASHING_OTP_STEPS)

        self.assertEqual(result.returncode, 0, msg=result.stderr)
        run = json.loads(result.stdout.strip().splitlines()[-1])
        secrets = [run["secret"], "otpauth://totp/", "otpauth%3A%2F%2Ftotp", *run["image_chunks"]]
        self.assertEqual(len(run["image_chunks"]), 1)
        for step, outcome in run["results"].items():
            with self.subTest(step):
                self.assertEqual(outcome["status"], 500)
                events = [json.loads(payload) for kind, payload in outcome["sent"] if kind == "event"]
                self.assertTrue(events)
                strings = _strings([json.loads(payload) for _kind, payload in outcome["sent"]])
                leaks = [
                    f"{secret[:20]} in {string[:120]}" for secret in secrets for string in strings if secret in string
                ]
                self.assertEqual(leaks, [])

    def test_prefixed_form_fields_are_filtered_like_their_plain_names(self) -> None:
        result = _run_with_sentry_settings(
            """
            import json

            data = {"confirm-code": "735914", "confirm-label": "kept-label", "country_code": "CH"}
            event = {"request": {"data": data}}
            print(json.dumps(sentry_sdk.get_client().options["before_send"](event, {})))
            """
        )

        self.assertEqual(result.returncode, 0, msg=result.stderr)
        self.assertEqual(
            json.loads(result.stdout.strip().splitlines()[-1])["request"]["data"],
            {"confirm-code": "[Filtered]", "confirm-label": "kept-label", "country_code": "CH"},
        )

    def test_traced_freeipa_calls_work_and_send_the_rpc_method_only(self) -> None:
        result = _run_with_sentry_settings(_TRACED_FREEIPA_CALLS)

        self.assertEqual(result.returncode, 0, msg=result.stderr)
        spans = [
            span
            for kind, payload in json.loads(result.stdout.strip().splitlines()[-1])
            if kind == "span"
            for span in json.loads(payload)["items"]
            if "freeipa.rpc_method" in span["attributes"]
        ]
        self.assertEqual(len(spans), 3)
        for span in spans:
            self.assertTrue(span["name"].endswith("/ipa/session/json [user_mod]"), msg=span["name"])
            self.assertEqual(span["attributes"]["freeipa.rpc_method"]["value"], "user_mod")
            self.assertEqual(span["attributes"]["freeipa.rpc_option_keys"]["value"], ["userpassword"])
        self.assertNotIn("IPA-SECRET", result.stdout)

    def test_a_failing_freeipa_call_sends_no_password_or_token_seed(self) -> None:
        result = _run_with_sentry_settings(_FAILING_FREEIPA_CALLS)

        self.assertEqual(result.returncode, 0, msg=result.stderr)
        for call, events in json.loads(result.stdout.strip().splitlines()[-1]).items():
            with self.subTest(call):
                self.assertTrue(events)
                leaks = [
                    f"{frame['module']}.{frame['function']}: {name}"
                    for event in events
                    for exception in json.loads(event)["exception"]["values"]
                    for frame in exception["stacktrace"]["frames"]
                    for name, value in frame.get("vars", {}).items()
                    if "SECRET" in json.dumps(value)
                ]
                self.assertEqual(leaks, [])
                self.assertNotIn("-SECRET", "".join(events))

    def test_without_default_pii_no_user_or_cookies_are_sent(self) -> None:
        payloads = "".join(payload for _kind, payload in self._sent({"SENTRY_SEND_DEFAULT_PII": "0"}))

        self.assertNotIn('"theme"', payloads)
        self.assertNotIn("ip_address", payloads)


class TestSettingsSentryInit(unittest.TestCase):
    def test_error_events_and_spans_drop_passwords_and_link_tokens(self) -> None:
        # Request bodies are sent in full, so every password field and secret link must be
        # scrubbed, on traced requests (spans) as well as on errors.
        result = _run_with_sentry_settings(
            """
            import json

            options = sentry_sdk.get_client().options
            scrubbed = {"before_send": [], "before_send_span": []}
            for url, query_string in (
                ("https://accounts.example/register/activate/", "token=ACTIVATE-SECRET&x=1"),
                ("https://accounts.example/organizations/claim/CLAIM-SECRET/", ""),
                ("https://accounts.example/login/", "next=/organizations/claim/NEXT-SECRET/"),
            ):
                event = {
                    "request": {
                        "url": url,
                        "query_string": query_string,
                        "data": {
                            "username": "alice",
                            "password": "PW-PLAIN",
                            "password_confirm": "PW-CONFIRM",
                            "current_password": "PW-CURRENT",
                            "new_password": "PW-NEW",
                            "confirm_new_password": "PW-NEW-CONFIRM",
                            "otp": "OTP-CODE",
                            "first_code": "OTP-FIRST",
                            "second_code": "OTP-SECOND",
                        },
                    },
                }
                scrubbed["before_send"].append(options["before_send"](event, {}))
                span = {
                    "name": f"GET {url}?{query_string}",
                    "attributes": {
                        "url.full": f"{url}?{query_string}",
                        "http.query": query_string,
                        "http.request.header.referer": [f"{url}?{query_string}"],
                        "client.address": "203.0.113.50",
                        "http.request.method": "GET",
                    },
                }
                scrubbed["before_send_span"].append(options["before_send_span"](span, {}))
            print(json.dumps(scrubbed))
            """
        )

        self.assertEqual(result.returncode, 0, msg=result.stderr)
        output = result.stdout.strip().splitlines()[-1]
        for secret in (
            "ACTIVATE-SECRET",
            "CLAIM-SECRET",
            "NEXT-SECRET",
            "PW-PLAIN",
            "PW-CONFIRM",
            "PW-CURRENT",
            "PW-NEW",
            "OTP-CODE",
            "OTP-FIRST",
            "OTP-SECOND",
            "203.0.113.50",
        ):
            self.assertNotIn(secret, output)
        scrubbed = json.loads(output)
        self.assertEqual(scrubbed["before_send"][0]["request"]["data"]["username"], "alice")
        self.assertEqual(scrubbed["before_send"][0]["request"]["query_string"], "token=[redacted]&x=1")
        self.assertEqual(scrubbed["before_send_span"][0]["attributes"]["http.request.method"], "GET")

    def test_a_span_that_cannot_be_scrubbed_is_sent_empty(self) -> None:
        # The SDK sends the original span when the hook raises.
        result = _run_with_sentry_settings(
            """
            import json

            span = {"name": None, "attributes": {"url.path": "PATH-SECRET"}}
            print(json.dumps(sentry_sdk.get_client().options["before_send_span"](span, {})))
            """
        )

        self.assertEqual(result.returncode, 0, msg=result.stderr)
        self.assertEqual(
            json.loads(result.stdout.strip().splitlines()[-1]), {"name": "[scrubbing failed]", "attributes": {}}
        )

    def test_referer_device_cookie_and_invite_never_reach_sentry(self) -> None:
        # The token pages call their API from the address bar, so the Referer of that request is the live link.
        fixture = Path(__file__).resolve().parent / "data" / "url_secret_redaction.json"
        result = _run_with_sentry_settings(
            f"""
            import json
            from pathlib import Path

            options = sentry_sdk.get_client().options
            cases = json.loads(Path({str(fixture)!r}).read_text())["cases"]
            event = {{
                "request": {{
                    "headers": {{"Referer": "https://h/password-reset/confirm/?token=REFERER-SECRET", "Host": "h"}},
                    "cookies": {{"astra_device_ab": "DEVICE-SECRET", "other": "kept"}},
                    "data": {{"invite": "INVITE-SECRET", "username": "alice"}},
                }},
            }}
            out = {{"event": options["before_send"](event, {{}})}}
            out["cases"] = [
                [
                    case["expected"],
                    options["before_send"]({{"request": {{"headers": {{"referer": case["input"]}}}}}}, {{}})[
                        "request"
                    ]["headers"]["referer"],
                ]
                for case in cases
            ]
            print(json.dumps(out))
            """
        )

        self.assertEqual(result.returncode, 0, msg=result.stderr)
        output = result.stdout.strip().splitlines()[-1]
        for secret in ("REFERER-SECRET", "DEVICE-SECRET", "INVITE-SECRET"):
            self.assertNotIn(secret, output)
        out = json.loads(output)
        request = out["event"]["request"]
        self.assertEqual(request["headers"]["Host"], "h")
        self.assertEqual(request["cookies"], {"other": "kept"})
        self.assertEqual(request["data"]["username"], "alice")
        for expected, actual in out["cases"]:
            self.assertEqual(actual, expected)

    def test_freeipa_error_frames_send_no_passwords_otp_codes_or_totp_seeds(self) -> None:
        # A FreeIPA outage during a password change reports the traceback with every frame's locals.
        result = _run_with_sentry_settings(
            """
            import json

            options = sentry_sdk.get_client().options
            event = {
                "exception": {"values": [{"stacktrace": {"frames": [
                    {
                        "module": "core.views_settings.password",
                        "vars": {
                            "username": "alice",
                            "attempt": 3,
                            "new_password": "NEW-PW",
                            "current_password": "CUR-PW",
                            "otp": "123456",
                            "o_ipatokenotpkey": "TOTP-SEED",
                            "pending": {"secret": "SEED-2", "label": "phone"},
                            "election_payload": {"has_voted": "HAS-VOTED", "has_voted_by_election_id": "VOTED-IN"},
                            "verify_url": "https://h/elections/ballot/verify/?receipt=RECEIPT-SECRET",
                        },
                    },
                    {
                        "module": "python_freeipa.client",
                        "vars": {"method": "change_password", "data": {"old_password": "LIB-PW", "x": "LIB-X"}},
                    },
                    {"module": "urllib3.connectionpool", "vars": {"body": "user=a&old_password=BODY-PW"}},
                ]}}]},
            }
            print(json.dumps(options["before_send"](event, {})))
            """
        )

        self.assertEqual(result.returncode, 0, msg=result.stderr)
        output = result.stdout.strip().splitlines()[-1]
        for secret in (
            "NEW-PW",
            "CUR-PW",
            "123456",
            "TOTP-SEED",
            "SEED-2",
            "RECEIPT-SECRET",
            "LIB-PW",
            "LIB-X",
            "BODY-PW",
            # Whether someone voted.
            "HAS-VOTED",
            "VOTED-IN",
        ):
            self.assertNotIn(secret, output)
        app_vars = json.loads(output)["exception"]["values"][0]["stacktrace"]["frames"][0]["vars"]
        self.assertEqual((app_vars["username"], app_vars["attempt"]), ("alice", 3))
        self.assertEqual(app_vars["pending"]["label"], "phone")

    def test_ballot_receipt_in_request_body_is_filtered(self) -> None:
        # The verify API takes the receipt in its JSON body; request bodies are sent in full.
        result = _run_with_sentry_settings(
            """
            import json

            options = sentry_sdk.get_client().options
            event = {"request": {"data": {"receipt": "RECEIPT-SECRET"}}}
            print(json.dumps(options["before_send"](event, {})))
            """
        )

        self.assertEqual(result.returncode, 0, msg=result.stderr)
        output = result.stdout.strip().splitlines()[-1]
        self.assertNotIn("RECEIPT-SECRET", output)

    def test_access_lines_reach_sentry_logs_with_their_structured_fields(self) -> None:
        # The access fields (user, client IP, path, query, user agent) are how attacks get
        # identified, so they must be searchable in Sentry Logs.
        result = _run_with_sentry_settings(
            """
            import json
            import logging

            client = sentry_sdk.get_client()
            sent_logs = []
            client.transport.capture_envelope = lambda envelope: sent_logs.extend(
                log
                for item in envelope.items
                if item.type == "log"
                for log in item.payload.json["items"]
            )
            access_logger = logging.getLogger("astra.access")
            access_logger.setLevel(logging.INFO)
            access_logger.info(
                "ACCESS-INFO",
                extra={
                    "user_id": "alice",
                    "client_ip": "198.51.100.7",
                    "request_path": "/elections/ballot/verify/",
                    "request_query": "receipt=[redacted]",
                    "user_agent": "attack-tool/1.0",
                },
            )
            client.flush()
            print(json.dumps(sent_logs))
            """
        )

        self.assertEqual(result.returncode, 0, msg=result.stderr)
        sent_logs = json.loads(result.stdout.strip().splitlines()[-1])
        self.assertEqual([log["body"] for log in sent_logs], ["ACCESS-INFO"])
        attributes = {name: attribute["value"] for name, attribute in sent_logs[0]["attributes"].items()}
        self.assertEqual(
            {
                name: attributes.get(name)
                for name in ("user_id", "client_ip", "request_path", "request_query", "user_agent")
            },
            {
                "user_id": "alice",
                "client_ip": "198.51.100.7",
                "request_path": "/elections/ballot/verify/",
                "request_query": "receipt=[redacted]",
                "user_agent": "attack-tool/1.0",
            },
        )

    def test_a_security_message_leaves_with_what_was_typed_as_fields(self) -> None:
        # The SDK and the log filter would both name the signed-in user, who here isn't the one it is about.
        result = _run_with_sentry_settings(
            """
            import json
            import logging

            from config.logging_context import RequestLogContext, set_request_log_context
            from core.logging_extras import log_security_event, remember_typed_identifier

            client = sentry_sdk.get_client()
            sent_logs = []
            client.transport.capture_envelope = lambda envelope: sent_logs.extend(
                log
                for item in envelope.items
                if item.type == "log"
                for log in item.payload.json["items"]
            )
            set_request_log_context(
                RequestLogContext(
                    client_ip="198.51.100.7", user_id="root", request_id=None, request_path="/", request_method="POST"
                )
            )
            sentry_sdk.set_user({"id": "root", "username": "root"})
            remember_typed_identifier("Alice@example.org", username="alice")
            logger = logging.getLogger("core.auth_throttle")
            logger.setLevel(logging.INFO)
            log_security_event(
                logger,
                logging.INFO,
                "Login failed",
                event="astra.security.auth.login_failed",
                endpoint="login",
                reason="invalid_credentials",
                username="alice",
            )
            client.flush()
            print(json.dumps(sent_logs))
            """
        )

        self.assertEqual(result.returncode, 0, msg=result.stderr)
        (sent,) = json.loads(result.stdout.strip().splitlines()[-1])
        expected = {
            "event": "astra.security.auth.login_failed",
            "component": "auth",
            "endpoint": "login",
            "reason": "invalid_credentials",
            "client_ip": "198.51.100.7",
            "user_id": "alice",
            "user.id": "alice",
            "actor": "root",
            "typed": "alice@example.org",
        }
        self.assertEqual({name: sent["attributes"][name]["value"] for name in expected}, expected)
        self.assertTrue(sent["body"].endswith("user_id=alice typed=alice@example.org"), sent["body"])

    def test_client_error_responses_are_not_sentry_logs_but_server_errors_are(self) -> None:
        # Django logs every 404, 403 and 429 as a django.request warning; scanners would fill Sentry Logs.
        result = _run_with_sentry_settings(
            """
            import json
            import logging

            client = sentry_sdk.get_client()
            sent_logs = []
            client.transport.capture_envelope = lambda envelope: sent_logs.extend(
                log["body"]
                for item in envelope.items
                if item.type == "log"
                for log in item.payload.json["items"]
            )
            request_logger = logging.getLogger("django.request")
            for status_code, message in ((404, "NOT-FOUND"), (429, "TOO-MANY"), (500, "SERVER-ERROR")):
                log = request_logger.warning if status_code < 500 else request_logger.error
                log(message, extra={"status_code": status_code})
            logging.getLogger("core.example").warning("OTHER-WARNING")
            client.flush()
            print(json.dumps(sent_logs))
            """
        )

        self.assertEqual(result.returncode, 0, msg=result.stderr)
        self.assertEqual(json.loads(result.stdout.strip().splitlines()[-1]), ["SERVER-ERROR", "OTHER-WARNING"])


class TestSettingsContentSecurityPolicy(unittest.TestCase):
    def _policy(self, extra_env: dict[str, str] | None = None) -> dict[str, object]:
        """Return which CSP setting carries the policy and its report-uri."""
        result = _run_with_sentry_settings(
            """
            import json

            module_settings = vars(config.settings)
            print(json.dumps({
                name: module_settings[setting]["report-uri"] if setting in module_settings else "off"
                for name, setting in (("enforced", "SECURE_CSP"), ("report_only", "SECURE_CSP_REPORT_ONLY"))
            }))
            """,
            extra_env,
        )
        self.assertEqual(result.returncode, 0, msg=result.stderr)
        return json.loads(result.stdout.strip().splitlines()[-1])

    def test_report_uri_is_derived_from_the_sentry_dsn(self) -> None:
        self.assertEqual(
            self._policy(),
            {"enforced": "off", "report_only": "http://127.0.0.1:9/api/1/security/?sentry_key=public"},
        )

    def test_csp_enforce_moves_the_policy_to_the_enforcing_setting(self) -> None:
        self.assertEqual(
            self._policy({"CSP_ENFORCE": "1"}),
            {"enforced": "http://127.0.0.1:9/api/1/security/?sentry_key=public", "report_only": "off"},
        )
