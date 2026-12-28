from dataclasses import dataclass
from io import BytesIO

import pdfplumber

MIN_TEXT_CHARS = 20
MAX_PAGES = 20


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


def read_pdf_text(data: bytes) -> PdfText:
    try:
        with pdfplumber.open(BytesIO(data)) as pdf:
            if len(pdf.pages) > MAX_PAGES:
                raise PdfReadError(f"{len(pdf.pages)} pages, the limit is {MAX_PAGES}")
            pages = [page.extract_text() or "" for page in pdf.pages]
            unread = tuple(
                number
                for number, (page, text) in enumerate(zip(pdf.pages, pages, strict=True), start=1)
                if not text.strip() and page.objects
            )
    except PdfReadError:
        raise
    except Exception as exc:  # pdfminer raises several unrelated exception types
        raise PdfReadError(str(exc)) from exc
    return PdfText(page_count=len(pages), text="\n\n".join(pages).strip(), unread_pages=unread)
