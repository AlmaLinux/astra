import logging

from django.contrib.auth.models import User
from django.http import HttpRequest, JsonResponse
from python_freeipa import exceptions

from core.account_security import send_account_security_notice
from core.auth_throttle import record_password_failure, set_device_cookie
from core.form_payloads import form_errors_response
from core.forms_selfservice import PasswordChangeFreeIPAForm
from core.freeipa.auth_backend import stamp_freeipa_session
from core.freeipa.circuit_breaker import FREEIPA_AVAILABILITY_ERRORS
from core.freeipa.client import build_freeipa_client
from core.freeipa.utils import invalidate_users_list_cache
from core.logging_extras import log_security_event
from core.text import normalize_str
from core.views_settings._helpers import _country_code_missing, _password_recheck_throttle_error, _settings_user
from core.views_utils import MSG_SERVICE_UNAVAILABLE, get_username, json_error, json_post_only

logger = logging.getLogger(__name__)


def _log_failure(username: str, reason: str, error: Exception, *, level: int = logging.INFO) -> None:
    log_security_event(
        logger,
        level,
        "Password change failed",
        event="astra.security.auth.password_change.failed",
        reason=reason,
        username=username,
        error=error,
        traceback=level == logging.ERROR,
        stacklevel=2,
    )


@json_post_only
def settings_password_api(request: HttpRequest) -> JsonResponse:
    fu = _settings_user(request)
    if isinstance(fu, JsonResponse):
        return fu

    username = get_username(request)
    password_form = PasswordChangeFreeIPAForm(
        request.POST, password_user=User(username=username, email=request.user.email)
    )
    if not password_form.is_valid():
        return form_errors_response(password_form)

    blocked = _country_code_missing(fu._user_data)
    if blocked is not None:
        return blocked

    throttled = _password_recheck_throttle_error(request, username)
    if throttled is not None:
        return throttled
    try:
        build_freeipa_client().change_password(
            username,
            password_form.cleaned_data["new_password"],
            password_form.cleaned_data["current_password"],
            otp=normalize_str(password_form.cleaned_data.get("otp")) or None,
        )
    except exceptions.PWChangePolicyError as error:
        _log_failure(username, "policy", error)
        return json_error("Password change rejected by policy. Please choose a stronger password.", status=400)
    except exceptions.PWChangeInvalidPassword as error:
        # Most commonly: wrong/missing OTP for OTP-enabled accounts.
        record_password_failure(request, username)
        _log_failure(username, "invalid_credentials", error)
        return json_error("Incorrect current password or OTP.", status=400)
    except exceptions.PasswordExpired as error:
        _log_failure(username, "password_expired", error)
        return json_error("Password is expired; please change it below.", status=400)
    except (exceptions.InvalidSessionPassword, exceptions.Unauthorized) as error:
        # Treat auth failures as a normal user error, not a crash.
        record_password_failure(request, username)
        _log_failure(username, "unauthorized", error)
        return json_error("Incorrect current password or OTP.", status=400)
    except FREEIPA_AVAILABILITY_ERRORS as error:
        _log_failure(username, "freeipa_unavailable", error, level=logging.WARNING)
        return json_error(MSG_SERVICE_UNAVAILABLE, status=503)
    except exceptions.FreeIPAError as error:
        _log_failure(username, "freeipa_error", error, level=logging.WARNING)
        return json_error("Unable to change password due to a FreeIPA error.", status=502)
    except Exception as error:  # noqa: BLE001  logged
        _log_failure(username, "unexpected_error", error, level=logging.ERROR)
        return json_error("Failed to change password due to an internal error.", status=500)

    log_security_event(
        logger,
        logging.INFO,
        "Password changed",
        event="astra.security.auth.password_change.changed",
        username=username,
    )
    # The new password date ends every other session; this one keeps working under the new fingerprint.
    # The directory list is dropped so it cannot re-seed the per-user entry with the old date.
    invalidate_users_list_cache()
    # A new key, so a copy of this browser's old session cookie dies with the old password.
    request.session.cycle_key()
    user = stamp_freeipa_session(request.session, username)
    send_account_security_notice(username=username, change="Your password was changed.")
    response = JsonResponse({"ok": True})
    # The new password revoked every device cookie, this browser's included.
    if user is not None:
        set_device_cookie(response, user)
    return response
