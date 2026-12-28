"""Build small PDFs for tests. Core fonts are latin-1: use 'EUR', not the euro sign."""

from fpdf import FPDF


def make_text_pdf(lines: list[str]) -> bytes:
    pdf = FPDF()
    pdf.add_page()
    pdf.set_font("Helvetica", size=11)
    for line in lines:
        pdf.cell(text=line, new_x="LMARGIN", new_y="NEXT")
    return bytes(pdf.output())


def make_partly_scanned_pdf(second_page_has_graphics: bool = True) -> bytes:
    """Page 1 has text; page 2 has none, as in a scan (or is simply empty)."""
    pdf = FPDF()
    pdf.set_font("Helvetica", size=11)
    pdf.add_page()
    pdf.cell(text="FACTURA PC-2026-0412, page 1 of 2")
    pdf.add_page()
    if second_page_has_graphics:
        pdf.rect(10, 10, 50, 50)
    return bytes(pdf.output())


def make_blank_pdf() -> bytes:
    pdf = FPDF()
    pdf.add_page()
    pdf.rect(10, 10, 50, 50)
    return bytes(pdf.output())


def make_two_column_pdf(left: list[str], right: list[str]) -> bytes:
    """Two blocks side by side, as in 'issuer | customer' headers."""
    pdf = FPDF()
    pdf.set_font("Helvetica", size=9)
    pdf.add_page()
    for x, lines in ((10, left), (110, right)):
        for row, line in enumerate(lines):
            pdf.set_xy(x, 20 + 5 * row)
            pdf.cell(text=line)
    return bytes(pdf.output())
