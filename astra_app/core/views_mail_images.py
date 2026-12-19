import logging
import posixpath

from django.core.files.base import ContentFile
from django.core.files.storage import default_storage
from django.core.files.uploadedfile import UploadedFile
from django.http import HttpRequest, HttpResponse, JsonResponse
from django.shortcuts import render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_safe

from core.images import InvalidImageError, normalized_png
from core.logging_extras import current_exception_log_fields
from core.permissions import ASTRA_ADD_SEND_MAIL, json_permission_required, page_permission_required_any
from core.templated_email import MAIL_IMAGES_DIR
from core.text import normalize_str
from core.views_utils import json_error, json_get_only, json_post_only

logger = logging.getLogger(__name__)

_MAIL_IMAGES_PREFIX = f"{MAIL_IMAGES_DIR}/"


def _normalize_relative_path(raw: str) -> str:
    path = normalize_str(raw).replace("\\", "/")
    path = path.strip("/")
    if not path:
        return ""

    normalized = posixpath.normpath(path)

    if normalized in {".", ".."}:
        return ""
    if normalized.startswith("../") or "/../" in normalized or normalized.endswith("/.."):
        raise ValueError("Invalid path")
    if normalized.startswith("/"):
        raise ValueError("Invalid path")

    return normalized


def _join_under_prefix(*parts: str) -> str:
    joined = posixpath.join(*[p for p in parts if p])
    if not joined.startswith(_MAIL_IMAGES_PREFIX):
        raise ValueError("Invalid key")
    return joined


def _store_uploaded_image(upload: UploadedFile, *, upload_path: str, overwrite: bool) -> str | None:
    """Store the picked file under the mail-images prefix; returns why it was refused, or None."""
    filename = posixpath.basename(normalize_str(upload.name))
    if not filename:
        return "A file without a name was skipped."

    try:
        png = normalized_png(upload)
    except InvalidImageError as error:
        return f"{filename}: {error}"

    # The key's extension decides the Content-Type S3 serves, so it must match the re-encoded bytes.
    key_name = f"{posixpath.splitext(filename)[0]}.png"
    try:
        key = _join_under_prefix(MAIL_IMAGES_DIR, upload_path, key_name)
    except ValueError:
        return f"{filename}: invalid upload path."

    try:
        key_exists = default_storage.exists(key)
    except Exception:
        logger.exception("Failed to check if file exists for %s", filename, extra=current_exception_log_fields())
        return f"{filename}: failed to check if file exists."

    if key_exists:
        if not overwrite:
            return f"{key_name}: already exists (enable overwrite to replace it)."
        try:
            default_storage.delete(key)
        except Exception:
            logger.exception("Failed to delete existing file %s", filename, extra=current_exception_log_fields())
            return f"{filename}: failed to delete existing file."

    try:
        default_storage.save(key, ContentFile(png))
    except Exception:
        logger.exception("Failed to upload image %s", filename, extra=current_exception_log_fields())
        return f"{filename}: failed to upload."
    return None


@json_post_only
@json_permission_required(ASTRA_ADD_SEND_MAIL)
def email_images_upload_api(request: HttpRequest) -> JsonResponse:
    try:
        upload_path = _normalize_relative_path(str(request.POST.get("upload_path") or ""))
    except ValueError:
        return JsonResponse({"ok": False, "errors": {"upload_path": ["Upload path must not contain '..'."]}}, status=400)

    # One image per request: the upload field takes a single file, and the proxy body cap assumes it.
    files = request.FILES.getlist("file")
    if len(files) != 1:
        message = "Choose a file to upload." if not files else "Upload one image at a time."
        return JsonResponse({"ok": False, "errors": {"file": [message]}}, status=400)

    refusal = _store_uploaded_image(
        files[0], upload_path=upload_path, overwrite=normalize_str(request.POST.get("overwrite")) == "1"
    )
    if refusal is not None:
        return JsonResponse({"ok": False, "errors": {"file": [refusal]}}, status=400)
    return JsonResponse({"ok": True})


@json_post_only
@json_permission_required(ASTRA_ADD_SEND_MAIL)
def email_images_delete_api(request: HttpRequest) -> JsonResponse:
    raw_key = normalize_str(request.POST.get("key")).lstrip("/")
    if not raw_key.startswith(_MAIL_IMAGES_PREFIX):
        return json_error("Invalid image key.", status=400)

    # S3 storage collapses ".." segments, so a key must be resolved here before it can leave the prefix.
    try:
        key = _join_under_prefix(MAIL_IMAGES_DIR, _normalize_relative_path(raw_key.removeprefix(_MAIL_IMAGES_PREFIX)))
    except ValueError:
        return json_error("Invalid image key.", status=400)

    default_storage.delete(key)
    return JsonResponse({"ok": True})


@require_safe
@page_permission_required_any({ASTRA_ADD_SEND_MAIL})
def email_images(request: HttpRequest) -> HttpResponse:
    return render(
        request,
        "core/mail_images.html",
        {
            "mail_images_api_url": reverse("api-email-images-detail"),
            "mail_images_upload_url": reverse("api-email-images-upload"),
            "mail_images_delete_url": reverse("api-email-images-delete"),
        },
    )


@json_get_only
@json_permission_required(ASTRA_ADD_SEND_MAIL)
def email_images_detail_api(request: HttpRequest) -> JsonResponse:
    # One ListObjectsV2 call already carries size and mtime; size()/get_modified_time() would HEAD each object.
    summaries = sorted(default_storage.bucket.objects.filter(Prefix=_MAIL_IMAGES_PREFIX), key=lambda obj: obj.key)
    images: list[dict[str, object]] = [
        {
            "key": obj.key,
            "relative_key": obj.key.removeprefix(_MAIL_IMAGES_PREFIX),
            "url": default_storage.url(obj.key),
            "size_bytes": obj.size,
            "modified_at": timezone.localtime(obj.last_modified).isoformat(),
        }
        for obj in summaries
        if not obj.key.endswith("/")
    ]

    return JsonResponse(
        {
            "mail_images_prefix": _MAIL_IMAGES_PREFIX,
            "example_image_url": default_storage.url(f"{MAIL_IMAGES_DIR}/path/to/image.png"),
            "images": images,
        }
    )
