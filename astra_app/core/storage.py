import posixpath
from typing import override

from django.conf import settings
from django.utils.http import content_disposition_header
from storages.backends.s3 import S3Storage

INVOICE_STORAGE_DIR = "invoices"
ELECTION_ARTIFACT_STORAGE_DIR = "elections"


class AstraS3Storage(S3Storage):
    """S3 storage that sets the response headers Astra's objects need when served straight from the bucket.

    Invoices and avatars are rewritten under the same key so links already sent or
    rendered keep working. Without a Cache-Control header, Cloudflare (and browsers,
    through the TTL Cloudflare adds) keep serving the old copy after a rewrite.

    Election artifacts are downloads for the verification scripts, which read them by file name.
    The bucket is on another origin, where browsers ignore a link's ``download`` attribute.
    """

    @override
    def get_object_parameters(self, name: str) -> dict[str, str]:
        params = super().get_object_parameters(name)
        if name.startswith((f"{INVOICE_STORAGE_DIR}/", f"{settings.AVATAR_STORAGE_DIR}/")):
            params["CacheControl"] = "no-cache"
        if name.startswith(f"{ELECTION_ARTIFACT_STORAGE_DIR}/"):
            params["ContentDisposition"] = content_disposition_header(True, posixpath.basename(name))
        return params
