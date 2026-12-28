from dataclasses import dataclass
from io import BytesIO

import pdfplumber
from pdfplumber.page import Page

MIN_TEXT_CHARS = 20
MAX_PAGES = 20
# Points per text column. Narrower than most printed characters: with a coarser grid, long text
# in the left block pushes the right block out of its column.
COLUMN_WIDTH = 4


class PdfReadError(Exception):
    """The bytes could not be parsed as a PDF, or the document is too long."""


@dataclass(frozen=True)
class PdfText:
    page_count: int
    text: str
    unread_pages: tuple[int, ...] = ()  # pages with graphics but no text, e.g. a scan

    @property
    def has_text_layer(self) -> bool:
        return len(self.text.strip()) >= MIN_TEXT_CHARS


def _page_text(page: Page) -> str:
    """Text with its columns kept apart.

    Without the layout, side-by-side blocks (issuer | customer) are merged line by line and
    the customer's tax ID can come before the issuer's.
    """
    lines = (
        line.rstrip()
        for line in page.extract_text(layout=True, x_density=COLUMN_WIDTH).splitlines()
    )
    return "\n".join(line for line in lines if line)


def read_pdf_text(data: bytes) -> PdfText:
    try:
        with pdfplumber.open(BytesIO(data)) as pdf:
            if len(pdf.pages) > MAX_PAGES:
                raise PdfReadError(f"{len(pdf.pages)} pages, the limit is {MAX_PAGES}")
            pages = [_page_text(page) for page in pdf.pages]
            unread = tuple(
                number
                for number, (page, text) in enumerate(zip(pdf.pages, pages, strict=True), start=1)
                if not text.strip() and page.objects
            )
    except PdfReadError:
        raise
    except Exception as exc:  # pdfminer raises several unrelated exception types
        raise PdfReadError(str(exc)) from exc
    return PdfText(page_count=len(pages), text="\n\n".join(pages), unread_pages=unread)
