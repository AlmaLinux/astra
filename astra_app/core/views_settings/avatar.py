import logging
from types import SimpleNamespace
from typing import Final

from django.conf import settings
from django.core.files.base import ContentFile
from django.core.files.storage import default_storage
from django.http import HttpRequest, JsonResponse
from django.utils.module_loading import import_string

from core.avatar_storage import avatar_path_handler
from core.images import InvalidImageError, normalized_png
from core.logging_extras import current_exception_log_fields
from core.rate_limit import allow_request
from core.views_utils import get_username, json_error, json_post_only

logger = logging.getLogger(__name__)

AVATAR_MAX_SIZE: Final[int] = 512


def _detect_avatar_provider(user: object, *, size: int = 140) -> tuple[str | None, str | None]:
    """Return (provider_path, avatar_url) for the first provider that yields a URL."""

    for provider_path in settings.AVATAR_PROVIDERS:
        try:
            provider_cls = import_string(provider_path)
        except ImportError:
            logger.warning("Avatar provider %s cannot be imported", provider_path, exc_info=True)
            continue

        get_url = getattr(provider_cls, "get_avatar_url", None)
        if not callable(get_url):
            continue

        try:
            url = str(get_url(user, size, size)).strip()
        except Exception:  # noqa: BLE001  logged; a failing provider falls through to the next one
            # A provider that fails (e.g. Libravatar DNS) falls through to the next one.
            logger.warning("Avatar provider %s failed", provider_path, exc_info=True)
            continue

        if url:
            return provider_path, url

    return None, None


def _avatar_provider_code(provider_path: str | None) -> str:
    """The provider as a code the Vue maps to a label and a management link; "" when none yields an avatar."""
    if not provider_path:
        return ""
    if provider_path.endswith("LocalS3AvatarProvider"):
        return "local"
    if provider_path.endswith("LibRAvatarProvider"):
        return "libravatar"
    if provider_path.endswith("GravatarAvatarProvider"):
        return "gravatar"
    if provider_path.endswith("DefaultAvatarProvider"):
        return "default"
    return provider_path.rsplit(".", 1)[-1]


def _invalidate_avatar_cache(user: object) -> None:
    try:
        from avatar.utils import invalidate_cache

        invalidate_cache(user)
    except Exception:  # noqa: BLE001  logged; must not block the avatar change
        # Cache keys depend on the django-avatar runtime; a failure must not block the avatar change.
        logger.warning("Avatar cache invalidation failed", exc_info=True)


@json_post_only
def settings_avatar_upload_api(request: HttpRequest) -> JsonResponse:
    upload = request.FILES.get("avatar")
    if not upload:
        return json_error("No avatar file provided.", status=400)

    # Decoding is the expensive part, so throttle every attempt, not only the successful ones.
    if not allow_request(
        scope="settings.avatar_upload",
        key_parts=[get_username(request)],
        limit=settings.AVATAR_UPLOAD_RATE_LIMIT_LIMIT,
        window_seconds=settings.AVATAR_UPLOAD_RATE_LIMIT_WINDOW_SECONDS,
    ):
        return json_error("Too many avatar uploads. Please try again later.", status=429)

    try:
        png_bytes = normalized_png(upload, max_edge=AVATAR_MAX_SIZE)
    except InvalidImageError as error:
        return json_error(str(error), status=400)

    key = avatar_path_handler(instance=SimpleNamespace(user=request.user), ext="png")

    # Ensure deterministic overwrite even with storages that would otherwise
    # auto-rename on collisions (e.g. FileSystemStorage).
    try:
        default_storage.delete(key)
    except Exception:  # noqa: BLE001  logged; the save below overwrites or reports the real storage problem
        logger.warning("Removing the previous avatar failed key=%s", key, exc_info=True)

    default_storage.save(key, ContentFile(png_bytes, name="avatar.png"))
    _invalidate_avatar_cache(request.user)
    return JsonResponse({"ok": True})


@json_post_only
def settings_avatar_delete_api(request: HttpRequest) -> JsonResponse:
    key = avatar_path_handler(instance=SimpleNamespace(user=request.user), ext="png")
    try:
        default_storage.delete(key)
    except Exception:
        logger.exception("Failed to delete avatar key=%s", key, extra=current_exception_log_fields())
        return json_error("Failed to delete avatar.", status=500)

    _invalidate_avatar_cache(request.user)
    return JsonResponse({"ok": True})
