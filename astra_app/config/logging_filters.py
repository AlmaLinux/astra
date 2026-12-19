import logging

from config.logging_context import get_request_log_context
from core.logging_extras import exception_log_fields

_HETRIX_USER_AGENT = "HetrixTools Uptime Monitoring Bot. https://hetrix.tools/uptime-monitoring-bot.html"


def _is_probe(
    record: logging.LogRecord,
    *,
    methods: set[str],
    paths: set[str],
    status: int | None = None,
    user_agent: str | None = None,
) -> bool:
    """Whether an `astra.access` record is a routine monitor request.

    Decided from the structured fields the middleware sets, never from the message: the message
    carries the query string, Referer and User-Agent, so a client could plant a monitor's markers in it
    to keep its own requests out of the log. Records without the fields (anything but the access
    middleware's) are never probes.
    """
    # Only access records carry these extras, so direct attribute access would raise on other loggers.
    return (
        getattr(record, "request_method", None) in methods
        and getattr(record, "request_path", None) in paths
        and (status is None or getattr(record, "http_status", None) == status)
        and (user_agent is None or getattr(record, "user_agent", None) == user_agent)
    )


def _extract_exception_from_args(args: object) -> BaseException | None:
    if isinstance(args, BaseException):
        return args

    if isinstance(args, tuple | list):
        for value in args:
            if isinstance(value, BaseException):
                return value
        return None

    if isinstance(args, dict):
        for value in args.values():
            if isinstance(value, BaseException):
                return value

    return None


def _extract_record_exception(record: logging.LogRecord) -> BaseException | None:
    exc_info = record.exc_info
    if exc_info and isinstance(exc_info[1], BaseException):
        return exc_info[1]

    return _extract_exception_from_args(record.args)


def _set_missing_exception_log_fields(record: logging.LogRecord, error: BaseException) -> None:
    for key, value in exception_log_fields(error).items():
        if not hasattr(record, key):
            setattr(record, key, value)


class HealthEndpointFilter(logging.Filter):
    """Drops successful health probes; failures stay visible."""

    def filter(self, record: logging.LogRecord) -> bool:
        return not _is_probe(record, methods={"GET"}, paths={"/healthz", "/readyz"}, status=200)


class HetrixAccessFilter(logging.Filter):
    """Drops the uptime monitor's page checks, whatever their status."""

    def filter(self, record: logging.LogRecord) -> bool:
        return not _is_probe(
            record,
            methods={"GET", "HEAD"},
            paths={"/", "/login", "/login/"},
            user_agent=_HETRIX_USER_AGENT,
        )


class RequestContextFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        context = get_request_log_context()
        if context:
            # Keep explicit logger-provided fields when present.
            if not hasattr(record, "client_ip") and context["client_ip"] is not None:
                record.client_ip = context["client_ip"]
            if not hasattr(record, "user_id") and context["user_id"] is not None:
                record.user_id = context["user_id"]
            if not hasattr(record, "request_id") and context["request_id"] is not None:
                record.request_id = context["request_id"]
            if not hasattr(record, "request_path"):
                record.request_path = context["request_path"]
            if not hasattr(record, "request_method"):
                record.request_method = context["request_method"]

        error = _extract_record_exception(record)
        if error is not None:
            _set_missing_exception_log_fields(record, error)

        return True