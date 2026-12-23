"""App pictures. Uploads are decoded and written again, so only pixels are kept."""

from __future__ import annotations

import io
import secrets
import warnings
from pathlib import Path

from PIL import Image, ImageOps, UnidentifiedImageError

from .errors import Invalid

MAX_BYTES = 5 * 1024 * 1024
MAX_PIXELS = 40_000_000
SIZE = (780, 396)  # the shape of the picture on a card, at three times its size


def save(folder: Path, data: bytes) -> str:
    """Store an upload and return its new file name."""
    if len(data) > MAX_BYTES:
        raise Invalid("Use a picture smaller than 5 MB.")
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error", Image.DecompressionBombWarning)
            with Image.open(io.BytesIO(data), formats=["PNG", "JPEG", "WEBP"]) as opened:
                if opened.width * opened.height > MAX_PIXELS:
                    raise Invalid("This picture has too many pixels.")
                upright = ImageOps.exif_transpose(opened).convert("RGB")
        picture = ImageOps.fit(upright, SIZE)
    except (UnidentifiedImageError, OSError, ValueError, SyntaxError,
            Image.DecompressionBombError, Image.DecompressionBombWarning):
        raise Invalid("This is not a PNG, JPEG or WebP picture.") from None
    name = f"{secrets.token_hex(16)}.webp"
    picture.save(folder / name, "WEBP", quality=88)
    return name


def path(folder: Path, name: str) -> Path | None:
    """The stored file for a name from the database, if it is one of ours."""
    stem, _, ending = name.partition(".")
    if ending != "webp" or len(stem) != 32 or not all(c in "0123456789abcdef" for c in stem):
        return None
    file = folder / name
    return file if file.is_file() else None


def prune(folder: Path, used: set[str]) -> None:
    """Remove pictures that no app uses any more."""
    for file in folder.glob("*.webp"):
        if file.name not in used:
            file.unlink(missing_ok=True)
