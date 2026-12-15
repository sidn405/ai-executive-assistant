"""HTML to PDF with WeasyPrint, which needs Pango from the system.

Loaded on first use, so the app still starts where Pango is missing; only PDFs then fail.
Nothing outside the page is fetched: the only resources allowed are `data:` URIs, such as an
embedded logo. A page can never make the server request another address.
"""

import io
import os
import sys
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
    weasyprint = _weasyprint()
    fetcher = weasyprint.urls.URLFetcher(allowed_protocols={"data"}, allow_redirects=False)
    pdf: bytes = weasyprint.HTML(string=html, url_fetcher=fetcher).write_pdf()
    return pdf


LOGO_MAX_PIXELS = 400  # longest side, after shrinking


class UnusableImage(ValueError):
    pass


def clean_logo(data: bytes) -> bytes:
    """A PNG or JPEG, decoded and saved again as a PNG of at most 400 pixels a side, so nothing
    but pixels is kept: no metadata, and no file that only claims to be an image."""
    from PIL import Image, UnidentifiedImageError

    Image.MAX_IMAGE_PIXELS = 25_000_000  # refuses decompression bombs
    try:
        with Image.open(io.BytesIO(data)) as image:
            if image.format not in ("PNG", "JPEG"):
                raise UnusableImage("Use a PNG or JPEG image.")
            image.load()
            picture = image.convert("RGBA")
    except (UnidentifiedImageError, OSError, Image.DecompressionBombError) as error:
        raise UnusableImage("This file isn't a PNG or JPEG image we can read.") from error
    picture.thumbnail((LOGO_MAX_PIXELS, LOGO_MAX_PIXELS))
    out = io.BytesIO()
    picture.save(out, format="PNG", optimize=True)
    return out.getvalue()
