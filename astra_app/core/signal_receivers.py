"""Signal receiver registry.

Import this module in CoreConfig.ready() to connect all receivers.
"""

import functools
import logging
import time
from collections.abc import Callable
from typing import Any

from django.contrib.auth.signals import user_logged_in
from django.dispatch import receiver
from django.http import HttpRequest

from core import signal_debug  # noqa: F401
from core.freeipa.auth_backend import stamp_freeipa_session
from core.freeipa.user import FreeIPAUser

logger = logging.getLogger("core.signal_receivers")


@receiver(user_logged_in)
def bind_session_to_freeipa_user(sender: object, request: HttpRequest | None, user: object, **kwargs: object) -> None:
    """Make the login real only once Django has finished it.

    The backend can accept a password that the login form then rejects, and login() cycles the
    session key; writing the key here, after both, keeps a rejected or pre-cycle session anonymous.
    Not wrapped in safe_receiver: swallowing a failure would leave a login that silently doesn't stick.
    """
    if request is not None and isinstance(user, FreeIPAUser):
        stamp_freeipa_session(request.session, user.username)


def safe_receiver(event_key: str) -> Callable[[Callable[..., Any]], Callable[..., None]]:
    """Wrap a signal receiver so failures are logged and never propagated."""

    def decorator(fn: Callable[..., Any]) -> Callable[..., None]:
        @functools.wraps(fn)
        def wrapper(*args: Any, **kwargs: Any) -> None:
            started_at = time.monotonic()
            try:
                fn(*args, **kwargs)
            except Exception as exc:
                duration_ms = round((time.monotonic() - started_at) * 1000, 1)

                extra: dict[str, object] = {
                    "receiver": fn.__qualname__,
                    "event_key": event_key,
                    "exc_type": type(exc).__name__,
                    "exc_message": str(exc),
                    "duration_ms": duration_ms,
                }
                membership_request = kwargs.get("membership_request")
                if membership_request is not None:
                    try:
                        membership_request_id = membership_request.pk
                    except AttributeError:
                        membership_request_id = None
                    if membership_request_id is not None:
                        extra["membership_request_id"] = membership_request_id

                organization_id = kwargs.get("organization_id")
                if organization_id is not None:
                    extra["organization_id"] = organization_id

                logger.error(
                    "receiver.error",
                    extra=extra,
                    exc_info=True,
                )
                return

            duration_ms = round((time.monotonic() - started_at) * 1000, 1)
            logger.debug(
                "receiver.ok",
                extra={
                    "receiver": fn.__qualname__,
                    "event_key": event_key,
                    "duration_ms": duration_ms,
                },
            )

        return wrapper

    return decorator


def connect_once(fn: Callable[[], None]) -> Callable[[], None]:
    """Ensure a receiver-connect function only executes once (idempotent)."""
    connected = False

    @functools.wraps(fn)
    def wrapper() -> None:
        nonlocal connected
        if connected:
            return
        fn()
        connected = True

    return wrapper


from core import country_change_receivers as _country_change_receivers  # noqa: E402
from core import mattermost_webhooks as _mattermost_webhooks  # noqa: E402
from core import membership_notes_receivers as _membership_notes_receivers  # noqa: E402
from core import mirror_membership_validation_receivers as _mirror_membership_validation_receivers  # noqa: E402

_mattermost_webhooks.connect_mattermost_receivers()
_country_change_receivers.connect_country_change_receivers()
_mirror_membership_validation_receivers.connect_mirror_membership_validation_receivers()
_membership_notes_receivers.connect_membership_notes_receivers()
