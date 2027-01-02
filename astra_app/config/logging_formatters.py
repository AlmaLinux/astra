import logging
import re
from typing import override

from config.logging_context import RequestLogContext, get_request_log_context

# A message about a ballot or a voting credential must not name the voter, unless it does so itself.
_ELECTION_LOGGER_PREFIXES = ("core.elections", "core.views_elections")


def _request_context(record: logging.LogRecord) -> RequestLogContext | None:
    context = get_request_log_context()
    if context is not None:
        return context
    # Django reports a 4xx once the request is over, with the request on the record. Other records have
    # none, and neither does a request refused before the middleware could set its context.
    return getattr(getattr(record, "request", None), "log_context", None)


class RequestConsoleFormatter(logging.Formatter):
    """Ends each message logged while serving a request with who sent it: `[client_ip=... user_id=...]`.

    The journal prints only the message; Sentry has both as fields of their own.
    """

    @override
    def formatMessage(self, record: logging.LogRecord) -> str:
        line = super().formatMessage(record)
        context = _request_context(record)
        if context is None or record.name.startswith(_ELECTION_LOGGER_PREFIXES):
            return line
        who = []
        ip = context["client_ip"]
        if ip is not None:
            # Some messages name the address themselves.
            if re.search(rf"(?<!\S)client_ip={re.escape(ip)}(?!\S)", line, re.IGNORECASE):
                return line
            who.append(f"client_ip={ip}")
        if context["user_id"] is not None:
            who.append(f"user_id={context['user_id']}")
        return f"{line} [{' '.join(who)}]" if who else line
