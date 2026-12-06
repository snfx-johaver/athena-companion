"""Bounded local raster reads; never forward provider image URLs."""

from io import BytesIO
import os
from pathlib import Path
import stat
import warnings

from PIL import Image, UnidentifiedImageError

MAX_IMAGE_BYTES = 5 * 1024 * 1024
MEDIA_TYPES = {"PNG": "image/png", "JPEG": "image/jpeg", "WEBP": "image/webp", "GIF": "image/gif"}


class VehicleImageError(ValueError):
    """A public-safe image read failure."""

    def __init__(self, code: str, message: str, status: int):
        super().__init__(message)
        self.code = code
        self.status = status


def picture_parts(value: str) -> tuple[str, ...]:
    if not isinstance(value, str) or not value.startswith("/local/"):
        raise VehicleImageError("invalid_image_path", "Choose a /local/ image path", 400)
    parts = value[len("/local/"):].split("/")
    if any(not part or part in {".", ".."} or
           any(char in part for char in "\\%?#:") or
           any(ord(char) < 32 or ord(char) == 127 for char in part) or
           part.endswith((" ", ".")) for part in parts):
        raise VehicleImageError("invalid_image_path", "Unsafe local image path", 400)
    if Path(parts[-1]).suffix.lower() not in {".png", ".jpg", ".jpeg", ".webp", ".gif"}:
        raise VehicleImageError("unsupported_image", "Choose a PNG, JPEG, WebP or GIF image", 415)
    return tuple(parts)


def _image_path(www: Path, parts: tuple[str, ...]) -> Path:
    root = www.resolve(strict=True)
    candidate = root.joinpath(*parts)
    for path in (candidate, *candidate.parents):
        if path == root:
            break
        metadata = path.lstat()
        if stat.S_ISLNK(metadata.st_mode) or (
            getattr(metadata, "st_file_attributes", 0) & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0)
        ):
            raise VehicleImageError("invalid_image_path", "Linked image paths are not supported", 400)
    resolved = candidate.resolve(strict=True)
    if not resolved.is_relative_to(root) or not resolved.is_file():
        raise VehicleImageError("invalid_image_path", "Image must be a regular file inside www", 400)
    return resolved


def read_vehicle_image(www: Path, picture: str) -> tuple[bytes, str]:
    parts = picture_parts(picture)
    try:
        path = _image_path(www, parts)
        fd = os.open(path, os.O_RDONLY | getattr(os, "O_BINARY", 0) |
                     getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0))
        with os.fdopen(fd, "rb") as handle:
            before = os.fstat(handle.fileno())
            if not stat.S_ISREG(before.st_mode) or not os.path.samestat(before, _image_path(www, parts).stat()):
                raise VehicleImageError("invalid_image_path", "Image changed during read", 400)
            if before.st_size > MAX_IMAGE_BYTES:
                raise VehicleImageError("image_too_large", "Image exceeds 5 MiB", 413)
            data = handle.read(MAX_IMAGE_BYTES + 1)
            after = os.fstat(handle.fileno())
            if (before.st_size, before.st_mtime_ns) != (after.st_size, after.st_mtime_ns) or not os.path.samestat(
                after, _image_path(www, parts).stat()
            ):
                raise VehicleImageError("image_changed", "Image changed during read; retry", 409)
    except FileNotFoundError as err:
        raise VehicleImageError("image_not_found", "Vehicle image is missing", 404) from err
    except OSError as err:
        raise VehicleImageError("image_unavailable", "Vehicle image cannot be read", 503) from err
    return validate_image(data)


def validate_image(data: bytes) -> tuple[bytes, str]:
    """Validate bytes obtained from an explicitly selected image source."""
    if not isinstance(data, bytes):
        raise VehicleImageError("unsupported_image", "Invalid raster image", 415)
    if len(data) > MAX_IMAGE_BYTES:
        raise VehicleImageError("image_too_large", "Image exceeds 5 MiB", 413)
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error", Image.DecompressionBombWarning)
            with Image.open(BytesIO(data), formats=list(MEDIA_TYPES)) as image:
                media = MEDIA_TYPES.get(image.format)
                if media is None or image.width * image.height > 25_000_000:
                    raise VehicleImageError("unsupported_image", "Unsupported or oversized raster image", 415)
                image.verify()
            with Image.open(BytesIO(data), formats=list(MEDIA_TYPES)) as image:
                image.load()
    except (UnidentifiedImageError, OSError, SyntaxError, ValueError,
            Image.DecompressionBombError, Image.DecompressionBombWarning) as err:
        raise VehicleImageError("unsupported_image", "Invalid or unsupported raster image", 415) from err
    return data, media
