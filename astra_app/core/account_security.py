import logging
from collections.abc import Iterable

from django.conf import settings

from core.email_context import user_email_context
from core.logging_extras import current_exception_log_fields, log_security_event
from core.rate_limit import allow_request
from core.templated_email import queue_templated_email

logger = logging.getLogger(__name__)


def send_account_security_notice(
    *, username: str, change: str, also_notify: Iterable[str] = (), replaced_address: str = ""
) -> None:
    """Tell the owner that a security-relevant setting of their account changed.

    `change` is a full sentence for the email. The notice goes to the account's primary address and
    to `also_notify` (e.g. the address an email change replaced), one message per distinct address
    so recipients never see each other. Never raises: the change is already applied, and a mail
    failure must not turn it into an error for the user. An identical notice to the same user is
    skipped for `ACCOUNT_SECURITY_NOTICE_COALESCE_SECONDS`; the text is part of the key, so
    notices naming different values (such as address changes) are never merged.

    Password resets no longer reach `replaced_address`, the former primary address, so the copy
    sent there does not advise one.
    """
    # Before the coalescing, so that every change is logged.
    log_security_event(
        logger,
        logging.INFO,
        "Account security change",
        event="astra.security.auth.account_changed",
        change=change,
        username=username,
        stacklevel=2,
    )
    try:
        if not allow_request(
            scope="mail.security_notice",
            key_parts=[username, change],
            limit=1,
            window_seconds=settings.ACCOUNT_SECURITY_NOTICE_COALESCE_SECONDS,
        ):
            logger.info("Account security notice coalesced username=%s", username)
            return
        context = {**user_email_context(username=username, respect_privacy=False), "change": change}
        recipients = {address.lower(): address for address in (context["email"], *also_notify) if address}
        for address in recipients.values():
            queue_templated_email(
                recipients=[address],
                sender=settings.DEFAULT_FROM_EMAIL,
                template_name=settings.ACCOUNT_SECURITY_CHANGE_EMAIL_TEMPLATE_NAME,
                context={**context, "sent_to_replaced_address": address.lower() == replaced_address.lower()},
            )
    except Exception:
        logger.exception(
            "Failed to queue account security notice username=%s", username, extra=current_exception_log_fields()
        )


def send_email_change_notice(*, username: str, attr: str, old: str, new: str) -> None:
    """Notice for an applied change of the primary (`mail`) or Red Hat Bugzilla (`fasRHBZEmail`) address.

    A replaced primary address is told too, as it may be the only way the real owner learns of a
    takeover. No link in a notice carries a token: nothing may undo a change without authentication.
    """
    if attr == "mail":
        send_account_security_notice(
            username=username,
            change=f"The primary email address of your account was changed from {old} to {new}.",
            also_notify=[old, new],
            # A change of letter case only still delivers to the same mailbox.
            replaced_address=old if old.lower() != new.lower() else "",
        )
    else:
        change = f"The Red Hat Bugzilla email address of your account was changed to {new}." if new else (
            "The Red Hat Bugzilla email address of your account was removed."
        )
        send_account_security_notice(username=username, change=change)
