import logging
import time

from django.contrib.auth.backends import BaseBackend
from django.contrib.sessions.backends.base import SessionBase
from python_freeipa import exceptions

from core.freeipa.circuit_breaker import FREEIPA_AVAILABILITY_ERRORS
from core.freeipa.client import freeipa_user_call, get_freeipa_client
from core.freeipa.user import FreeIPAUser
from core.freeipa.utils import invalidate_user_cache
from core.logging_extras import log_security_event
from core.password_reset import normalize_last_password_change

logger = logging.getLogger("core.backends")

# The one answer for a login that fails on credentials, whether or not the identifier names an account.
INVALID_CREDENTIALS_MESSAGE = "Wrong username, password or one-time password."

SESSION_USERNAME_KEY ="_freeipa_username"
SESSION_CREDENTIAL_FINGERPRINT_KEY = "_freeipa_credential_fingerprint"
# When the session last passed the credential check against FreeIPA; an outage only trusts recent ones.
SESSION_CHECKED_AT_KEY = "_freeipa_session_checked_at"


def credential_fingerprint(user: FreeIPAUser) -> str:
    """The credential state a session is valid for.

    A user who never set a password has no krbLastPwdChange; that is the empty
    fingerprint, a value like any other.
    """
    return normalize_last_password_change(user.last_password_change)


def stamp_freeipa_session(session: SessionBase, username: str) -> FreeIPAUser | None:
    """Bind a session to a user and to the credentials it was issued under.

    The fingerprint comes from the service-account view (what the session-restore
    middleware compares against), read fresh so a just-changed password is included.
    Returns that view, for callers that need the new password date too.
    """
    invalidate_user_cache(username)
    user = FreeIPAUser.get(username, respect_privacy=False)
    session[SESSION_USERNAME_KEY] = username
    session[SESSION_CREDENTIAL_FINGERPRINT_KEY] = credential_fingerprint(user)
    session[SESSION_CHECKED_AT_KEY] = int(time.time())
    return user


class FreeIPAAuthBackend(BaseBackend):
    def authenticate(self, request, username=None, password=None, **kwargs):
        if not username or not password:
            return None

        normalized_username = str(username).strip().lower()

        logger.debug("authenticate: username=%s", username)

        try:
            with freeipa_user_call():
                client = get_freeipa_client(username, password)
                user_data = FreeIPAUser._fetch_full_user(client, username)
            if user_data:
                logger.debug("authenticate: success username=%s", username)
                # No viewer exists yet at login; the user is authenticating as themselves.
                return FreeIPAUser(normalized_username, user_data, respect_privacy=False)
            return None
        except exceptions.PasswordExpired:
            logger.debug("authenticate: password expired username=%s", username)
            if request is not None:
                request._freeipa_password_expired = True
                request.session["_freeipa_pwexp_username"] = normalized_username
            return None
        except exceptions.UserLocked:
            logger.debug("authenticate: user locked username=%s", username)
            if request is not None:
                # Generic so the form does not confirm that the account exists; FreeIPA reports the
                # lock before it checks the password. The login log carries the real reason.
                request._freeipa_auth_error = INVALID_CREDENTIALS_MESSAGE
                request._freeipa_auth_outcome = "account_locked"
                request._freeipa_guess_failed = True
            return None
        except exceptions.KrbPrincipalExpired:
            logger.debug("authenticate: principal expired username=%s", username)
            if request is not None:
                request._freeipa_auth_error = "Your account credentials have expired. Please contact support."
                request._freeipa_guess_failed = True
            return None
        except exceptions.InvalidSessionPassword:
            logger.debug("authenticate: invalid session password username=%s", username)
            if request is not None:
                request._freeipa_auth_error = INVALID_CREDENTIALS_MESSAGE
                request._freeipa_guess_failed = True
            return None
        except exceptions.Denied:
            logger.debug("authenticate: denied username=%s", username)
            if request is not None:
                request._freeipa_auth_error = INVALID_CREDENTIALS_MESSAGE
                request._freeipa_auth_outcome = "account_disabled"
                request._freeipa_guess_failed = True
            return None
        except exceptions.Unauthorized:
            logger.debug("authenticate: unauthorized username=%s", username)
            if request is not None:
                request._freeipa_auth_error = INVALID_CREDENTIALS_MESSAGE
                request._freeipa_guess_failed = True
            return None
        except exceptions.BadRequest as e:
            log_security_event(
                logger,
                logging.WARNING,
                "authenticate: bad request",
                event="astra.security.auth.backend_error",
                username=username,
                error=e,
            )
            if request is not None:
                request._freeipa_auth_error = "Login failed due to a FreeIPA error."
            return None
        except FREEIPA_AVAILABILITY_ERRORS:
            log_security_event(
                logger,
                logging.WARNING,
                "authenticate: FreeIPA unavailable",
                event="astra.security.auth.backend_error",
                username=username,
            )
            if request is not None:
                request._freeipa_auth_error = "We cannot sign you in right now because AlmaLinux Accounts is temporarily unavailable. " "Please try again in a few minutes."
            return None
        except Exception as error:  # noqa: BLE001  logged
            log_security_event(
                logger,
                logging.ERROR,
                "FreeIPA authentication error",
                event="astra.security.auth.backend_error",
                username=username,
                error=error,
                traceback=True,
            )
            if request is not None:
                request._freeipa_auth_error = "Login failed due to an internal error."
            return None

    def get_user(self, user_id):
        return None


__all__ = ["FreeIPAAuthBackend"]
