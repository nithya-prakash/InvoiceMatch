"""Excel report: summary, exceptions by type, one row per invoice."""

import io
from collections import Counter
from decimal import Decimal
from pathlib import Path
from typing import Any

from openpyxl import Workbook
from openpyxl.cell.cell import ILLEGAL_CHARACTERS_RE
from openpyxl.styles import Font
from openpyxl.utils import get_column_letter

from app.files import write_atomic
from app.models import Code, Decision, Invoice, Result

LABELS = {Decision.AUTO_APPROVE: "Auto-approved", Decision.REVIEW: "Review",
          Decision.APPROVED: "Approved by reviewer", Decision.REJECTED: "Rejected"}  # fmt: skip


def _sheet(book: Workbook, title: str, rows: list[list[Any]]) -> None:
    sheet = book.create_sheet(title)
    for i, row in enumerate(rows, 1):
        for j, value in enumerate(row, 1):
            cell = sheet.cell(i, j, ILLEGAL_CHARACTERS_RE.sub("", value) if isinstance(value, str) else value)
            if isinstance(value, str):
                cell.data_type = "s"  # invoice text is untrusted: never let Excel read it as a formula
            elif isinstance(value, Decimal):
                cell.number_format = "#,##0.00"
            if i == 1:
                cell.font = Font(bold=True)
    for j, column in enumerate(zip(*rows, strict=True), 1):
        sheet.column_dimensions[get_column_letter(j)].width = min(60, 2 + max(len(str(v or "")) for v in column))
    sheet.freeze_panes = "A2"


def write_report(results: list[Result], path: Path) -> None:
    summary: list[list[Any]] = [["Decision", "Invoices", "Gross amount (EUR)"]]
    for decision, label in LABELS.items():
        group = [r for r in results if r.decision is decision]
        amounts = [r.invoice.gross for r in group if r.invoice and r.invoice.gross]
        summary.append([label, len(group), sum(amounts, Decimal(0))])
    codes = Counter(code for r in results for code in r.codes)
    invoices: list[list[Any]] = [["File", "Channel", "Supplier", "Invoice number", "Invoice date", "Order", "Net",
                                  "VAT", "Gross", "Decision", "Codes", "Reasons",
                                  "Reviewer", "Comment", "DATEV export"]]  # fmt: skip
    for r in results:
        i = r.invoice or Invoice()
        reasons = "; ".join(f"line {f.line}: {f.message}" if f.line else f.message for f in r.findings)
        invoices.append([r.file, r.channel, i.supplier_name, i.invoice_number, i.invoice_date, i.po_number, i.net,
                         i.vat_amount, i.gross, LABELS[r.decision], ", ".join(r.codes), reasons,
                         r.reviewer, r.comment, r.batch or None])  # fmt: skip
    book = Workbook()
    book.remove(book.worksheets[0])
    _sheet(book, "Summary", summary)
    _sheet(book, "Exceptions", [["Code", "Invoices"], *([code.value, codes[code.value]] for code in Code)])
    _sheet(book, "Invoices", invoices)
    buffer = io.BytesIO()
    book.save(buffer)
    write_atomic(path, buffer.getvalue())
