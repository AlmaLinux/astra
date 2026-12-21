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


class TestSettingsSentryInit(unittest.TestCase):
    def test_settings_initialize_sentry_when_dsn_is_set(self) -> None:
        # The test suite runs without SENTRY_DSN, so the settings-time sentry_sdk.init()
        # (and the scrubbing it configures) is otherwise only exercised in production.
        result = _run_with_sentry_settings(
            'print("active" if sentry_sdk.get_client().is_active() else "inactive")'
        )

        self.assertEqual(
            result.returncode,
            0,
            msg=f"settings import failed:\nstdout:\n{result.stdout}\nstderr:\n{result.stderr}",
        )
        self.assertEqual(result.stdout.strip().splitlines()[-1], "active")

    def test_error_and_transaction_events_drop_passwords_and_link_tokens(self) -> None:
        # Request bodies are sent in full, so every password field and secret link must be
        # scrubbed, on traced requests (transactions) as well as on errors.
        result = _run_with_sentry_settings(
            """
            import json

            options = sentry_sdk.get_client().options
            scrubbed = {}
            for hook_name in ("before_send", "before_send_transaction"):
                for url, query_string in (
                    ("https://accounts.example/register/activate/", "token=ACTIVATE-SECRET&x=1"),
                    ("https://accounts.example/organizations/claim/CLAIM-SECRET/", ""),
                    ("https://accounts.example/login/", "next=/organizations/claim/NEXT-SECRET/"),
                ):
                    event = {
                        "type": "transaction" if hook_name == "before_send_transaction" else None,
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
                    scrubbed.setdefault(hook_name, []).append(options[hook_name](event, {}))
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
        ):
            self.assertNotIn(secret, output)
        events = json.loads(output)
        self.assertEqual(events["before_send_transaction"][0]["request"]["data"]["username"], "alice")
        self.assertEqual(events["before_send"][0]["request"]["query_string"], "token=[redacted]&x=1")

    def test_referer_device_cookie_and_invite_never_reach_sentry(self) -> None:
        # The token pages call their API from the address bar, so the Referer of that request is the live link.
        fixture = Path(__file__).resolve().parent / "data" / "url_secret_redaction.json"
        result = _run_with_sentry_settings(
            f"""
            import json
            from pathlib import Path

            options = sentry_sdk.get_client().options
            cases = json.loads(Path({str(fixture)!r}).read_text())["cases"]
            out = {{}}
            for hook_name in ("before_send", "before_send_transaction"):
                event = {{
                    "request": {{
                        "headers": {{"Referer": "https://h/password-reset/confirm/?token=REFERER-SECRET", "Host": "h"}},
                        "cookies": {{"astra_device_ab": "DEVICE-SECRET", "other": "kept"}},
                        "data": {{"invite": "INVITE-SECRET", "username": "alice"}},
                    }},
                }}
                out[hook_name] = options[hook_name](event, {{}})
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
        request = out["before_send_transaction"]["request"]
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
        ):
            self.assertNotIn(secret, output)
        app_vars = json.loads(output)["exception"]["values"][0]["stacktrace"]["frames"][0]["vars"]
        self.assertEqual((app_vars["username"], app_vars["attempt"]), ("alice", 3))
        self.assertEqual(app_vars["pending"]["label"], "phone")

    def test_receipt_query_parameter_is_redacted_from_request_urls(self) -> None:
        # The ballot receipt links a voter to their ballot in the public export.
        result = _run_with_sentry_settings(
            """
            import json

            options = sentry_sdk.get_client().options
            event = {
                "request": {
                    "url": "https://accounts.example/elections/ballot/verify/?receipt=RECEIPT-SECRET",
                    "query_string": "receipt=RECEIPT-SECRET",
                },
            }
            print(json.dumps(options["before_send"](event, {})))
            """
        )

        self.assertEqual(result.returncode, 0, msg=result.stderr)
        output = result.stdout.strip().splitlines()[-1]
        self.assertNotIn("RECEIPT-SECRET", output)
        self.assertEqual(json.loads(output)["request"]["query_string"], "receipt=[redacted]")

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

    def test_csp_report_uri_overrides_the_derived_address(self) -> None:
        policy = self._policy({"CSP_REPORT_URI": "https://reports.example/csp"})

        self.assertEqual(policy["report_only"], "https://reports.example/csp")

    def test_csp_enforce_moves_the_policy_to_the_enforcing_setting(self) -> None:
        self.assertEqual(
            self._policy({"CSP_ENFORCE": "1"}),
            {"enforced": "http://127.0.0.1:9/api/1/security/?sentry_key=public", "report_only": "off"},
        )
