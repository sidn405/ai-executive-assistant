"""HTML to PDF with WeasyPrint, which needs Pango from the system.

Loaded on first use, so the app still starts where Pango is missing; only PDFs then fail.
Nothing outside the page is fetched: the only resources allowed are `data:` URIs, such as an
embedded logo. A page can never make the server request another address.
"""

import io
import os
import sys
from collections.abc import Iterable
from functools import cache
from typing import Any

HOMEBREW = "/opt/homebrew/lib"


@cache
def _weasyprint() -> Any:
    if sys.platform == "darwin" and os.path.isdir(HOMEBREW):
        return _with_homebrew_libraries()
    import weasyprint

    return weasyprint


def _with_homebrew_libraries() -> Any:
    """For development on a Mac. uv's signed launcher drops DYLD_* settings, so the loader would
    not look in Homebrew's folder; while WeasyPrint loads, its library names are looked up there."""
    import cffi

    original = cffi.FFI.dlopen

    def dlopen(self: Any, name: Any, flags: int = 0) -> Any:
        path = os.path.join(HOMEBREW, name) if isinstance(name, str) else ""
        return original(self, path if path and os.path.exists(path) else name, flags)

    cffi.FFI.dlopen = dlopen
    try:
        import weasyprint
    finally:
        cffi.FFI.dlopen = original
    return weasyprint


def render_pdf(html: str) -> bytes:
    """Blocking: run it in a thread."""
    pdf: bytes = _laid_out(html).write_pdf()
    return pdf


def render_one_page(versions: Iterable[str]) -> bytes:
    """The first version that fits on one page, or else the last. Blocking, like `render_pdf`."""
    for html in versions:
        found = _laid_out(html)
        if len(found.pages) == 1:
            break
    pdf: bytes = found.write_pdf()
    return pdf


def _laid_out(html: str) -> Any:
    weasyprint = _weasyprint()
    fetcher = weasyprint.urls.URLFetcher(allowed_protocols={"data"}, allow_redirects=False)
    return weasyprint.HTML(string=html, url_fetcher=fetcher).render()


LOGO_MAX_PIXELS = 400  # longest side, after shrinking
PHOTO_MAX_PIXELS = 1200


class UnusableImage(ValueError):
    pass


def clean_logo(data: bytes) -> bytes:
    """A PNG or JPEG, decoded and saved again as a PNG of at most 400 pixels a side, so nothing
    but pixels is kept: no metadata, and no file that only claims to be an image."""
    picture = _decoded(data).convert("RGBA")
    picture.thumbnail((LOGO_MAX_PIXELS, LOGO_MAX_PIXELS))
    out = io.BytesIO()
    picture.save(out, format="PNG", optimize=True)
    return out.getvalue()


def clean_photo(data: bytes) -> bytes:
    """As `clean_logo`, but larger and as a JPEG, for newsletters. Without the metadata a phone
    adds, such as where a photo was taken."""
    from PIL import Image

    picture = _decoded(data).convert("RGBA")
    picture.thumbnail((PHOTO_MAX_PIXELS, PHOTO_MAX_PIXELS))
    flat = Image.new("RGB", picture.size, "white")
    flat.paste(picture, mask=picture.getchannel("A"))
    out = io.BytesIO()
    flat.save(out, format="JPEG", quality=82, optimize=True)
    return out.getvalue()


def _decoded(data: bytes) -> Any:
    from PIL import Image, ImageOps, UnidentifiedImageError

    Image.MAX_IMAGE_PIXELS = 25_000_000  # refuses decompression bombs
    try:
        # Only these two readers ever see an uploaded file, so a fault in another can't be reached.
        with Image.open(io.BytesIO(data), formats=("PNG", "JPEG")) as image:
            image.load()
            return ImageOps.exif_transpose(image)  # the way up that a phone says it was held
    except (UnidentifiedImageError, OSError, Image.DecompressionBombError) as error:
        raise UnusableImage("This file isn't a PNG or JPEG image we can read.") from error
