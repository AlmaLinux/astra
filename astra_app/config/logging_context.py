from contextvars import ContextVar, Token
from typing import NotRequired, TypedDict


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
