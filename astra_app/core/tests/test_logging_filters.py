
import logging

from django.conf import settings
from django.test import SimpleTestCase, TestCase

from config.logging_context import RequestLogContext, reset_request_log_context, set_request_log_context
from core.logging_extras import exception_log_fields

_HETRIX_UA = "HetrixTools Uptime Monitoring Bot. https://hetrix.tools/uptime-monitoring-bot.html"


def _access_record(
    method: str,
    path: str,
    status: int,
    *,
    user_agent: str = "Mozilla/5.0",
    query: str = "",
    referer: str = "-",
) -> logging.LogRecord:
    """Build a record the way StructuredAccessLogMiddleware does: the line is client-controlled text,
    the `extra` fields are what the server saw."""
    target = f"{path}?{query}" if query else path
    record = logging.LogRecord(
        name="astra.access",
        level=logging.INFO,
        pathname=__file__,
        lineno=1,
        msg=f'203.0.113.8 - - [27/Jan/2026:10:49:08 +0000] "{method} {target} HTTP/1.1" {status} 37 "{referer}" "{user_agent}"',
        args=(),
        exc_info=None,
    )
    record.request_method = method
    record.request_path = path
    record.http_status = status
    record.user_agent = user_agent
    return record


class AccessLogSuppressionTests(TestCase):
    """The middleware's real records go through the configured logger filters."""

    def _access_lines(self, method: str, path: str, **headers: str) -> list[str]:
        logger = logging.getLogger("astra.access")
        captured: list[logging.LogRecord] = []

        class _Capture(logging.Handler):
            def emit(self, record: logging.LogRecord) -> None:
                captured.append(record)

        handler = _Capture()
        logger.addHandler(handler)
        self.addCleanup(logger.removeHandler, handler)
        self.client.generic(method, path, **headers)
        return [record.getMessage() for record in captured]

    def test_client_cannot_hide_a_request_with_the_health_path_in_its_query(self) -> None:
        self.assertTrue(self._access_lines("GET", "/login/?x=/healthz"))

    def test_client_cannot_hide_a_login_post_with_the_monitor_user_agent(self) -> None:
        self.assertTrue(self._access_lines("POST", "/login/", HTTP_USER_AGENT=_HETRIX_UA))

    def test_monitor_probe_of_the_login_page_is_still_dropped(self) -> None:
        self.assertEqual(self._access_lines("GET", "/login/", HTTP_USER_AGENT=_HETRIX_UA), [])


class LoggingFilterTests(SimpleTestCase):
    def test_astra_access_logger_uses_access_and_context_filters(self) -> None:
        configured_filters = settings.LOGGING["loggers"]["astra.access"]["filters"]
        self.assertEqual(
            configured_filters,
            ["health_endpoint", "hetrix_access", "request_context"],
        )

    def test_django_server_logger_suppresses_info_access_lines(self) -> None:
        self.assertEqual(settings.LOGGING["loggers"]["django.server"]["level"], "WARNING")

    def test_health_endpoint_filter_drops_only_successful_probes(self) -> None:
        from config.logging_filters import HealthEndpointFilter

        filt = HealthEndpointFilter()

        self.assertFalse(filt.filter(_access_record("GET", "/healthz", 200)))
        self.assertFalse(filt.filter(_access_record("GET", "/readyz", 200, user_agent="Go-http-client/1.1")))
        self.assertTrue(filt.filter(_access_record("GET", "/healthz", 503)))
        self.assertTrue(filt.filter(_access_record("GET", "/users", 200)))

    def test_health_endpoint_filter_ignores_client_controlled_text(self) -> None:
        from config.logging_filters import HealthEndpointFilter

        filt = HealthEndpointFilter()

        self.assertTrue(filt.filter(_access_record("GET", "/users/x", 200, query="y=/healthz")))
        self.assertTrue(filt.filter(_access_record("GET", "/users/x", 200, user_agent="curl/healthz")))
        self.assertTrue(filt.filter(_access_record("GET", "/users/x", 200, referer="https://x.test/readyz")))
        # A 200-byte body must not look like a 200 status.
        self.assertTrue(filt.filter(_access_record("GET", "/healthz", 500)))
        self.assertTrue(filt.filter(_access_record("POST", "/healthz", 200)))

    def test_hetrix_access_filter_drops_root_and_login_checks(self) -> None:
        from config.logging_filters import HetrixAccessFilter

        filt = HetrixAccessFilter()

        for method, path in (("GET", "/"), ("HEAD", "/"), ("GET", "/login"), ("GET", "/login/")):
            with self.subTest(method=method, path=path):
                self.assertFalse(filt.filter(_access_record(method, path, 200, user_agent=_HETRIX_UA)))
        self.assertFalse(filt.filter(_access_record("GET", "/login/", 200, user_agent=_HETRIX_UA, query="next=/")))

    def test_hetrix_access_filter_keeps_everything_else(self) -> None:
        from config.logging_filters import HetrixAccessFilter

        filt = HetrixAccessFilter()

        # A password guesser can send the monitor's user agent too.
        self.assertTrue(filt.filter(_access_record("POST", "/login/", 302, user_agent=_HETRIX_UA)))
        self.assertTrue(filt.filter(_access_record("GET", "/register", 200, user_agent=_HETRIX_UA)))
        self.assertTrue(filt.filter(_access_record("GET", "/", 200, user_agent="Mozilla/5.0")))
        # The monitor's string anywhere else in the line must not hide a request.
        self.assertTrue(filt.filter(_access_record("GET", "/login/", 200, referer=_HETRIX_UA)))
        self.assertTrue(filt.filter(_access_record("GET", "/login/", 200, query=f"x={_HETRIX_UA}")))

    def test_access_filters_keep_records_without_structured_fields(self) -> None:
        from config.logging_filters import HealthEndpointFilter, HetrixAccessFilter

        record = logging.LogRecord(
            name="astra.access",
            level=logging.INFO,
            pathname=__file__,
            lineno=1,
            msg=f'- - - [x] "GET /healthz HTTP/1.1" 200 37 "-" "{_HETRIX_UA}"',
            args=(),
            exc_info=None,
        )
        self.assertTrue(HealthEndpointFilter().filter(record))
        self.assertTrue(HetrixAccessFilter().filter(record))

    def test_request_context_filter_populates_searchable_log_fields(self) -> None:
        from config.logging_filters import RequestContextFilter

        token = set_request_log_context(
            RequestLogContext(
                client_ip="203.0.113.8",
                user_id="alice",
                request_id="req-42",
                request_path="/organizations/",
                request_method="GET",
            )
        )
        self.addCleanup(reset_request_log_context, token)

        filt = RequestContextFilter()
        record = logging.LogRecord(
            name="core.views",
            level=logging.INFO,
            pathname=__file__,
            lineno=1,
            msg="membership lookup",
            args=(),
            exc_info=None,
        )

        self.assertTrue(filt.filter(record))
        self.assertEqual(record.client_ip, "203.0.113.8")
        self.assertEqual(record.user_id, "alice")
        self.assertEqual(record.request_id, "req-42")
        self.assertEqual(record.request_path, "/organizations/")
        self.assertEqual(record.request_method, "GET")

    def test_request_context_filter_keeps_existing_extra_fields(self) -> None:
        from config.logging_filters import RequestContextFilter

        token = set_request_log_context(
            RequestLogContext(
                client_ip="203.0.113.8",
                user_id="alice",
                request_id="req-42",
                request_path="/organizations/",
                request_method="GET",
            )
        )
        self.addCleanup(reset_request_log_context, token)

        filt = RequestContextFilter()
        record = logging.LogRecord(
            name="core.views",
            level=logging.INFO,
            pathname=__file__,
            lineno=1,
            msg="membership lookup",
            args=(),
            exc_info=None,
        )
        record.user_id = "explicit-user"
        record.client_ip = "198.51.100.9"

        self.assertTrue(filt.filter(record))
        self.assertEqual(record.user_id, "explicit-user")
        self.assertEqual(record.client_ip, "198.51.100.9")

    def test_request_context_filter_adds_exception_fields_from_exc_info(self) -> None:
        from config.logging_filters import RequestContextFilter

        filt = RequestContextFilter()
        try:
            raise ValueError("boom")
        except ValueError as error:
            record = logging.LogRecord(
                name="core.views",
                level=logging.ERROR,
                pathname=__file__,
                lineno=1,
                msg="request failed",
                args=(),
                exc_info=(type(error), error, error.__traceback__),
            )

        self.assertTrue(filt.filter(record))
        self.assertEqual(record.error_type, "ValueError")
        self.assertEqual(record.error_message, "boom")
        self.assertEqual(record.error_repr, "ValueError('boom')")
        self.assertEqual(record.error_args, "('boom',)")

    def test_request_context_filter_adds_exception_fields_from_record_args(self) -> None:
        from config.logging_filters import RequestContextFilter

        filt = RequestContextFilter()
        error = RuntimeError("arg failure")
        record = logging.LogRecord(
            name="core.views",
            level=logging.ERROR,
            pathname=__file__,
            lineno=1,
            msg="request failed: %s",
            args=(error,),
            exc_info=None,
        )

        self.assertTrue(filt.filter(record))
        self.assertEqual(record.error_type, "RuntimeError")
        self.assertEqual(record.error_message, "arg failure")
        self.assertEqual(record.error_repr, "RuntimeError('arg failure')")
        self.assertEqual(record.error_args, "('arg failure',)")

    def test_request_context_filter_keeps_explicit_exception_fields(self) -> None:
        from config.logging_filters import RequestContextFilter

        filt = RequestContextFilter()
        error = RuntimeError("arg failure")
        record = logging.LogRecord(
            name="core.views",
            level=logging.ERROR,
            pathname=__file__,
            lineno=1,
            msg="request failed: %s",
            args=(error,),
            exc_info=None,
        )
        explicit = {
            "error_type": "ExplicitError",
            "error_message": "explicit-message",
            "error_repr": "ExplicitError('explicit-message')",
            "error_args": "('explicit-message',)",
        }
        for key, value in explicit.items():
            setattr(record, key, value)

        self.assertTrue(filt.filter(record))
        self.assertEqual(
            {
                "error_type": record.error_type,
                "error_message": record.error_message,
                "error_repr": record.error_repr,
                "error_args": record.error_args,
            },
            explicit,
        )
        self.assertNotEqual(
            {
                "error_type": record.error_type,
                "error_message": record.error_message,
                "error_repr": record.error_repr,
                "error_args": record.error_args,
            },
            exception_log_fields(error),
        )
