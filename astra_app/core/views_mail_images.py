import logging
import posixpath

from django.contrib.auth.decorators import permission_required
from django.core.files.storage import default_storage
from django.core.files.uploadedfile import UploadedFile
from django.http import HttpRequest, HttpResponse, JsonResponse
from django.shortcuts import render
from django.urls import reverse, reverse_lazy
from django.utils import timezone
from django.views.decorators.http import require_safe

from core.permissions import ASTRA_ADD_SEND_MAIL, json_permission_required
from core.views_utils import json_error, json_get_only, json_post_only

_MAIL_IMAGES_DIR = "mail-images"
_MAIL_IMAGES_PREFIX = f"{_MAIL_IMAGES_DIR}/"


def _normalize_relative_path(raw: str) -> str:
    path = str(raw or "").strip().replace("\\", "/")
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


def _iter_image_keys(*, base_dir: str) -> list[str]:
    keys: list[str] = []

    def walk(dir_path: str) -> None:
        subdirs, files = default_storage.listdir(dir_path)
        for name in files:
            keys.append(posixpath.join(dir_path, name))
        for subdir in subdirs:
            walk(posixpath.join(dir_path, subdir))

    walk(base_dir)
    return sorted(keys)


def _store_uploaded_image(upload: UploadedFile, *, upload_path: str, overwrite: bool) -> str | None:
    """Store one picked file under the mail-images prefix; returns why it was refused, or None."""
    filename = posixpath.basename(str(upload.name or "").strip())
    if not filename:
        return "A file without a name was skipped."

    if not str(upload.content_type or "").strip().lower().startswith("image/"):
        return f"{filename}: only image uploads are allowed."

    try:
        key = _join_under_prefix(_MAIL_IMAGES_DIR, upload_path, filename)
    except ValueError:
        return f"{filename}: invalid upload path."

    try:
        key_exists = default_storage.exists(key)
    except Exception as e:
        logging.exception(f"Failed to check if file exists for {filename}: {e}")
        return f"{filename}: failed to check if file exists."

    if key_exists:
        if not overwrite:
            return f"{filename}: already exists (enable overwrite to replace it)."
        try:
            default_storage.delete(key)
        except Exception as e:
            logging.exception(f"Failed to delete existing file {filename}: {e}")
            return f"{filename}: failed to delete existing file."

    try:
        default_storage.save(key, upload)
    except Exception as e:
        logging.exception(f"Failed to upload image {filename}: {e}")
        return f"{filename}: failed to upload."
    return None


@json_post_only
@json_permission_required(ASTRA_ADD_SEND_MAIL)
def email_images_upload_api(request: HttpRequest) -> JsonResponse:
    try:
        upload_path = _normalize_relative_path(str(request.POST.get("upload_path") or ""))
    except ValueError:
        return JsonResponse({"ok": False, "errors": {"upload_path": ["Upload path must not contain '..'."]}}, status=400)

    files = request.FILES.getlist("files")
    if not files:
        return JsonResponse({"ok": False, "errors": {"files": ["Choose one or more files to upload."]}}, status=400)

    overwrite = str(request.POST.get("overwrite") or "").strip() == "1"
    refusals = [
        refusal
        for upload in files
        if (refusal := _store_uploaded_image(upload, upload_path=upload_path, overwrite=overwrite)) is not None
    ]
    uploaded = len(files) - len(refusals)
    if refusals:
        # Each file is stored on its own, so the ones that went through are reported too.
        return JsonResponse({"ok": False, "uploaded": uploaded, "errors": {"files": refusals}}, status=400)
    return JsonResponse({"ok": True, "uploaded": uploaded})


@json_post_only
@json_permission_required(ASTRA_ADD_SEND_MAIL)
def email_images_delete_api(request: HttpRequest) -> JsonResponse:
    key = str(request.POST.get("key") or "").strip().lstrip("/")
    if not key.startswith(_MAIL_IMAGES_PREFIX):
        return json_error("Invalid image key.", status=400)

    default_storage.delete(key)
    return JsonResponse({"ok": True})


@require_safe
@permission_required(ASTRA_ADD_SEND_MAIL, login_url=reverse_lazy("users"))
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
    images: list[dict[str, object]] = []
    for key in _iter_image_keys(base_dir=_MAIL_IMAGES_DIR):
        modified_dt = default_storage.get_modified_time(key)
        if timezone.is_naive(modified_dt):
            modified_dt = timezone.make_aware(modified_dt, timezone=timezone.utc)
        images.append(
            {
                "key": key,
                "relative_key": key.removeprefix(_MAIL_IMAGES_PREFIX),
                "url": default_storage.url(key),
                "size_bytes": int(default_storage.size(key)),
                "modified_at": timezone.localtime(modified_dt).isoformat(),
            }
        )

    return JsonResponse(
        {
            "mail_images_prefix": _MAIL_IMAGES_PREFIX,
            "example_image_url": default_storage.url(f"{_MAIL_IMAGES_DIR}/path/to/image.png"),
            "images": images,
        }
    )
