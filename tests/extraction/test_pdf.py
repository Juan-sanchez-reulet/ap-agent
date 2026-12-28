import pytest

from apagent.extraction.pdf import MAX_PAGES, PdfReadError, read_pdf_text
from tests.pdf_factory import (
    make_blank_pdf,
    make_partly_scanned_pdf,
    make_text_pdf,
    make_two_column_pdf,
)


def test_reads_text_layer() -> None:
    result = read_pdf_text(make_text_pdf(["FACTURA Nº PC-2026-0412", "Total: 258,94 EUR"]))
    assert result.page_count == 1
    assert "PC-2026-0412" in result.text
    assert result.has_text_layer


def test_blank_pdf_has_no_text_layer() -> None:
    result = read_pdf_text(make_blank_pdf())
    assert result.page_count == 1
    assert not result.has_text_layer


def test_non_pdf_raises() -> None:
    with pytest.raises(PdfReadError):
        read_pdf_text(b"this is not a pdf")


def test_pages_with_graphics_but_no_text_are_reported() -> None:
    assert read_pdf_text(make_partly_scanned_pdf()).unread_pages == (2,)
    assert read_pdf_text(make_partly_scanned_pdf(second_page_has_graphics=False)).unread_pages == ()


def test_too_many_pages_raises() -> None:
    long_pdf = make_text_pdf(["line"] * 80 * (MAX_PAGES + 1))
    with pytest.raises(PdfReadError, match="limit is 20"):
        read_pdf_text(long_pdf)


def test_side_by_side_blocks_stay_in_their_own_column() -> None:
    # The customer's tax ID is one row higher than the issuer's: read without the layout, it
    # looks like the issuer's.
    pdf = make_two_column_pdf(
        [
            "EMISOR",
            "Catering Turia S.L.",
            "Avenida de Blasco Ibanez 145, escalera B, 46022 Valencia",
            "B46555660",
        ],
        ["CLIENTE", "Rivera S.L.", "B46123451"],
    )
    rows = read_pdf_text(pdf).text.splitlines()
    customer_column = rows[0].index("CLIENTE")
    recipient_row = next(row for row in rows if "B46123451" in row)
    issuer_row = next(row for row in rows if "B46555660" in row)
    assert recipient_row.index("B46123451") == customer_column
    assert issuer_row.index("B46555660") < customer_column
    assert issuer_row.split() == ["B46555660"]
