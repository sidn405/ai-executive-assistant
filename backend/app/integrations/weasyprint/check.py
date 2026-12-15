"""`python -m app.integrations.weasyprint.check`: makes one PDF, so a missing library shows."""

from app.integrations.weasyprint import render_pdf

if __name__ == "__main__":
    pdf = render_pdf("<h1>Quote</h1><p>Checking that PDFs can be made.</p>")
    assert pdf.startswith(b"%PDF-"), "not a PDF"  # noqa: S101
    print(f"PDF made: {len(pdf)} bytes")
