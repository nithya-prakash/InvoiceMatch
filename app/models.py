"""Data passed between the pipeline stages."""

from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
from enum import StrEnum
from typing import Protocol

from pydantic import BaseModel


class Code(StrEnum):
    NO_PO = "NO_PO"
    PRICE_VARIANCE = "PRICE_VARIANCE"
    QTY_OVER = "QTY_OVER"
    VAT_MISMATCH = "VAT_MISMATCH"
    TOTAL_MISMATCH = "TOTAL_MISMATCH"
    DUPLICATE = "DUPLICATE"
    MISSING_MANDATORY_FIELD = "MISSING_MANDATORY_FIELD"
    LOW_CONFIDENCE = "LOW_CONFIDENCE"
    SUPPLIER_MISMATCH = "SUPPLIER_MISMATCH"
    PROCESSING_ERROR = "PROCESSING_ERROR"  # unreadable file, service down, unsupported document


class Decision(StrEnum):
    AUTO_APPROVE = "auto_approve"
    REVIEW = "review"
    APPROVED = "approved"  # by a reviewer
    REJECTED = "rejected"
    SKIPPED = "skipped"  # the same file was already processed


APPROVED = (Decision.AUTO_APPROVE, Decision.APPROVED)


class Line(BaseModel):
    material: str | None = None
    description: str | None = None
    quantity: Decimal | None = None
    unit_price: Decimal | None = None
    total: Decimal | None = None


class Invoice(BaseModel):
    """Normalised invoice. None means the value is missing or could not be read safely."""

    supplier_name: str | None = None
    supplier_address: str | None = None
    vat_id: str | None = None
    tax_number: str | None = None
    buyer_name: str | None = None
    buyer_address: str | None = None
    invoice_number: str | None = None
    invoice_date: date | None = None
    delivery_date: date | None = None
    po_number: str | None = None
    lines: list[Line] = []
    net: Decimal | None = None
    vat_rate: Decimal | None = None
    vat_amount: Decimal | None = None
    gross: Decimal | None = None
    currency: str | None = None
    exemption_note: str | None = None
    confidence: dict[str, float] = {}


class Finding(BaseModel):
    code: Code
    message: str
    field: str | None = None
    line: int | None = None  # 1-based invoice line


@dataclass
class RawInvoice:
    """Text exactly as a reader found it. `german` tells how to parse its numbers."""

    fields: dict[str, str | None]
    lines: list[dict[str, str | None]]
    confidence: dict[str, float]
    german: bool


class Extractor(Protocol):
    def extract(self, pdf: bytes) -> RawInvoice: ...


class ReadError(Exception):
    """The document cannot be read safely; the message is shown to the reviewer."""


@dataclass
class Result:
    file: str
    decision: Decision
    sha256: str = ""
    channel: str = ""
    invoice: Invoice | None = None
    supplier_id: str | None = None
    findings: list[Finding] = field(default_factory=list)
    quantities: dict[str, Decimal] = field(default_factory=dict)  # order item -> quantity on this invoice
    seconds: float = 0.0
    batch: int = 0  # DATEV export this invoice was booked in, 0 = not yet
    comment: str = ""
    reviewer: str = ""

    @property
    def key(self) -> str:
        """Files refused before hashing (too large, a link) are known by name only."""
        return self.sha256 or self.file

    @property
    def codes(self) -> list[str]:
        return sorted({f.code.value for f in self.findings})
