import logging

from django.conf import settings
from django.http import HttpRequest, JsonResponse

from core.agreements import get_agreement_for_user, has_enabled_agreements
from core.freeipa.agreement import FreeIPAFASAgreement
from core.logging_extras import exception_log_fields
from core.text import normalize_str
from core.views_settings._helpers import _settings_user
from core.views_utils import get_username, json_error, json_post_only

logger = logging.getLogger(__name__)


@json_post_only
def settings_agreement_sign_api(request: HttpRequest) -> JsonResponse:
    fu = _settings_user(request)
    if isinstance(fu, JsonResponse):
        return fu

    cn = normalize_str(request.POST.get("cn"))
    if not cn:
        return json_error("Agreement not found.", status=400)
    if not has_enabled_agreements():
        return json_error("Agreement not found.", status=404)

    username = get_username(request)
    already_signed = JsonResponse({"ok": True, "already_signed": True})
    shared_agreement = get_agreement_for_user(
        username,
        cn,
        user_groups=fu.groups_list,
    )
    # Only listed agreements are looked up: a miss is cached per name, so looking up whatever was
    # posted would cost a FreeIPA call for every new name.
    if shared_agreement is None:
        return json_error("Agreement not found.", status=404)
    if shared_agreement.signed:
        return already_signed

    # The listed spelling, so casing variants of one cn share a cached entry.
    cn = shared_agreement.cn
    agreement_obj = FreeIPAFASAgreement.get(cn)
    if not agreement_obj or not agreement_obj.enabled:
        return json_error("Agreement not found.", status=404)
    if username in agreement_obj.users:
        return already_signed

    try:
        agreement_obj.add_user(username)
    except Exception as error:
        # A failed add (e.g. racing a double submit) is only "already signed" if FreeIPA now lists the user.
        try:
            refreshed_agreement = FreeIPAFASAgreement.get(cn)
        except Exception:  # noqa: BLE001  the original failure is logged below
            refreshed_agreement = None
        if refreshed_agreement is not None and username in refreshed_agreement.users:
            return already_signed

        logger.exception(
            "Failed to sign agreement username=%s agreement=%s",
            username,
            cn,
            extra=exception_log_fields(error),
        )
        if settings.DEBUG:
            return json_error(f"Failed to sign agreement (debug): {error}", status=500)
        return json_error("Failed to sign agreement due to an internal error.", status=500)

    return JsonResponse({"ok": True, "already_signed": False})
