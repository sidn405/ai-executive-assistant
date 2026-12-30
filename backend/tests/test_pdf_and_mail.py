"""The PDF renderer fetches nothing, and a business's name can't change an email's sender."""

import base64
import io
import os
from pathlib import Path

import pytest

from app.integrations.resend.mailer import sender
from app.integrations.weasyprint import UnusableImage, clean_logo, render_pdf


def test_a_business_name_never_adds_a_header_or_changes_the_address() -> None:
    app = "Assistant <mail@app.example>"
    assert sender(app, "Bright Harbor Cleaning") == "Bright Harbor Cleaning <mail@app.example>"
    for name in (
        "Evil\r\nBcc: victim@example.com",
        'Shop" <attacker@example.com>',
        "Shop <attacker@example.com>, x",
    ):
        made = sender(app, name)
        assert made.endswith(" <mail@app.example>"), made
        assert "\r" not in made and "\n" not in made and "attacker@example.com>" not in made
    assert sender(app, None) == app and sender(app, " <> ") == app


def test_the_renderer_fetches_nothing_outside_the_page(tmp_path: Path) -> None:
    """A file the page names is not read: the PDF is no bigger than one without it."""
    picture = tmp_path / "noise.png"
    pytest.importorskip("PIL")
    from PIL import Image

    Image.frombytes("L", (400, 400), os.urandom(160_000)).save(picture)  # incompressible
    plain = render_pdf("<p>Quote</p>")
    named = render_pdf(f'<p>Quote</p><img src="{picture.as_uri()}">')
    assert len(named) < len(plain) + 20_000
    data = base64.b64encode(picture.read_bytes()).decode()
    embedded = render_pdf(f'<p>Quote</p><img src="data:image/png;base64,{data}">')
    assert len(embedded) > len(plain) + 100_000  # the same picture, embedded, is drawn


def test_logos_are_png_or_jpeg_only() -> None:
    from PIL import Image

    for other in ("GIF", "TIFF", "WEBP", "BMP", "PPM"):
        file = io.BytesIO()
        Image.new("RGB", (10, 10)).save(file, format=other)
        with pytest.raises(UnusableImage):
            clean_logo(file.getvalue())
    with pytest.raises(UnusableImage):
        clean_logo(b"<svg/>")
