"""Load an untrusted file, hash it and route it: XML and ZUGFeRD directly, other PDFs to the extractor."""

import hashlib
import io
from dataclasses import dataclass
from pathlib import Path

from pypdf import PdfReader

from app.models import ReadError

EMBEDDED_NAMES = {"factur-x.xml", "zugferd-invoice.xml", "xrechnung.xml"}


@dataclass(frozen=True)
class Document:
    name: str
    data: bytes
    sha256: str


def load(path: Path, max_mb: int) -> Document:
    if path.is_symlink() or not path.is_file():
        raise ReadError("Not a regular file")
    if path.stat().st_size > max_mb * 1024 * 1024:
        raise ReadError(f"File is larger than {max_mb} MB")
    data = path.read_bytes()
    return Document(path.name, data, hashlib.sha256(data).hexdigest())


def route(document: Document, max_mb: int) -> tuple[str, bytes]:
    """Return the channel (xrechnung, zugferd or scan) and the bytes to read."""
    if document.name.lower().endswith(".xml"):
        return "xrechnung", document.data
    if not document.data.startswith(b"%PDF-"):
        raise ReadError("Neither a PDF nor an XML file")
    try:
        attachments = PdfReader(io.BytesIO(document.data)).attachments
        found = [data for name, files in attachments.items() if name.lower() in EMBEDDED_NAMES for data in files]
    except Exception as error:
        raise ReadError("Damaged PDF") from error
    if len(found) > 1:
        raise ReadError("PDF contains several embedded invoices")
    if found and len(found[0]) > max_mb * 1024 * 1024:
        raise ReadError(f"Embedded XML is larger than {max_mb} MB")
    return ("zugferd", found[0]) if found else ("scan", document.data)
