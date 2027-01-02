from contextvars import ContextVar, Token
from typing import NamedTuple, NotRequired, TypedDict


class Count(NamedTuple):
    """How much of a limit is used; logged as `name=count/limit`."""

    count: int
    limit: int


class RequestLogContext(TypedDict):
    client_ip: str | None
    user_id: str | None
    request_id: str | None
    request_path: str
    request_method: str
    # Learned while the request is served, for its security messages (see core.logging_extras).
    # What the visitor typed to name an account, and the account it stands for (None: no account).
    typed: NotRequired[str]
    typed_account: NotRequired[str | None]
    # Why an account that was looked up gets no recovery link.
    recovery_refusal: NotRequired[str]
    # The route's name, once the URL is resolved.
    endpoint: NotRequired[str]
    # What the request was charged, by counter.
    charged: NotRequired[dict[str, Count]]


_REQUEST_LOG_CONTEXT: ContextVar[RequestLogContext | None] = ContextVar(
    "astra_request_log_context",
    default=None,
)


def set_request_log_context(context: RequestLogContext) -> Token[RequestLogContext | None]:
    return _REQUEST_LOG_CONTEXT.set(context)


def reset_request_log_context(token: Token[RequestLogContext | None]) -> None:
    _REQUEST_LOG_CONTEXT.reset(token)


def get_request_log_context() -> RequestLogContext | None:
    return _REQUEST_LOG_CONTEXT.get()
