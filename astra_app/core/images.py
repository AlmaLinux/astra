import warnings
from collections.abc import Iterator
from contextlib import contextmanager
from io import BytesIO
from math import isqrt
from typing import Final

from django.conf import settings
from django.core.files.uploadedfile import UploadedFile
from PIL import Image, ImageFile, ImageOps

# Pillow opens every format it was built with by default; this keeps the parser surface small.
ALLOWED_IMAGE_FORMATS: Final[list[str]] = ["PNG", "JPEG", "GIF", "WEBP"]


class InvalidImageError(ValueError):
    """The upload is not an image we accept; the message is safe to show to the user."""


@contextmanager
def _strict_decoding() -> Iterator[None]:
    with warnings.catch_warnings():
        # Pillow only warns between 1x and 2x its own pixel limit; treat that as a bomb too.
        warnings.simplefilter("error", Image.DecompressionBombWarning)
        # WeasyPrint sets this globally at import, which would let corrupt uploads decode "successfully".
        truncated_allowed = ImageFile.LOAD_TRUNCATED_IMAGES
        ImageFile.LOAD_TRUNCATED_IMAGES = False
        try:
            yield
        finally:
            ImageFile.LOAD_TRUNCATED_IMAGES = truncated_allowed


def _pixel_limit_text(pixels: int) -> str:
    """The pixel limit as people think of image sizes: the square it amounts to, when it is one."""
    side = isqrt(pixels)
    if side * side != pixels:
        return f"at most {pixels:,} pixels"
    return f"at most {side} x {side} pixels, or the same area in another shape"


def normalized_png(upload: UploadedFile, *, max_edge: int | None = None) -> bytes:
    """Validate an uploaded image and return it re-encoded as a PNG.

    The byte size, format and declared dimensions are checked before any pixel is decoded, so a
    small "decompression bomb" file is refused without allocating memory for it.
    """
    if upload.size > settings.IMAGE_UPLOAD_MAX_BYTES:
        raise InvalidImageError(f"Image is too large (maximum {settings.IMAGE_UPLOAD_MAX_BYTES // 1024} KB).")

    try:
        with _strict_decoding():
            img = Image.open(upload, formats=ALLOWED_IMAGE_FORMATS)
            if img.width * img.height > settings.IMAGE_UPLOAD_MAX_PIXELS:
                raise InvalidImageError(
                    f"Image dimensions are too large: {_pixel_limit_text(settings.IMAGE_UPLOAD_MAX_PIXELS)}."
                )

            img = ImageOps.exif_transpose(img)
            if img.mode not in {"RGB", "RGBA"}:
                img = img.convert("RGBA")
            if max_edge is not None and max(img.size) > max_edge:
                img.thumbnail((max_edge, max_edge), Image.Resampling.LANCZOS)

            out = BytesIO()
            img.save(out, format="PNG")
    except InvalidImageError:
        raise
    except Exception as error:
        # Pillow raises a wide mix (OSError, SyntaxError, struct.error, ...) for truncated or hostile files.
        raise InvalidImageError("Invalid image file.") from error
    return out.getvalue()
