"""Checks that need only the invoice itself and the invoices seen before it."""

import re
from decimal import Decimal

from rapidfuzz import fuzz

from app.config import Config
from app.models import Code, Finding, Invoice
from app.normalize import cents

# § 14 (4) UStG; the VAT ID or tax number and the exemption note are handled separately
MANDATORY = ("supplier_name", "supplier_address", "buyer_name", "buyer_address", "invoice_number", "invoice_date",
             "delivery_date", "net", "vat_rate", "vat_amount", "gross", "currency")  # fmt: skip


def check_mandatory(invoice: Invoice, config: Config) -> list[Finding]:
    missing = [name for name in MANDATORY if getattr(invoice, name) is None]
    if not (invoice.vat_id or invoice.tax_number):
        missing.append("vat_id")
    if not invoice.lines:
        missing.append("lines")
    found = [Finding(code=Code.MISSING_MANDATORY_FIELD, message=f"{name} is missing or unreadable", field=name)
             for name in missing]  # fmt: skip
    for i, line in enumerate(invoice.lines, 1):
        for name in ("description", "quantity", "unit_price"):
            value = getattr(line, name)
            if value is None or (isinstance(value, Decimal) and value <= 0):
                found.append(Finding(code=Code.MISSING_MANDATORY_FIELD, field=name, line=i,
                                     message=f"{name} is missing, unreadable or not positive"))  # fmt: skip
    if invoice.buyer_name and not same_name(invoice.buyer_name, config.buyer_name, config):
        found.append(Finding(code=Code.MISSING_MANDATORY_FIELD, field="buyer_name",
                             message=f"Invoice is addressed to {invoice.buyer_name}"))  # fmt: skip
    return found


def check_confidence(invoice: Invoice, config: Config) -> list[Finding]:
    """A key field that has a value but no confidence counts as low."""
    low = {
        name: score
        for name in config.confidence.key_fields
        if getattr(invoice, name) and (score := invoice.confidence.get(name, 0.0)) < config.confidence.minimum
    }
    if "net" not in low and _lines_prove_net(invoice):
        low.pop("lines", None)
    return [Finding(code=Code.LOW_CONFIDENCE, message=f"{name} was read with confidence {score:.2f}", field=name)
            for name, score in low.items()]  # fmt: skip


def _lines_prove_net(invoice: Invoice) -> bool:
    """Quantity x price gives every printed line total, and these add up to the net amount, to the cent.

    Readers score table cells low even when they are right. A misread digit would break this arithmetic.
    A misread material number is caught by the order match instead."""
    amounts = [cents(x.quantity * x.unit_price) for x in invoice.lines if x.quantity and x.unit_price]
    return bool(amounts) and amounts == [x.total for x in invoice.lines] and sum(amounts) == invoice.net


def check_vat(invoice: Invoice, config: Config) -> list[Finding]:
    rate, net, vat = invoice.vat_rate, invoice.net, invoice.vat_amount
    if rate is None or net is None or vat is None:
        return []  # reported as missing
    messages = []
    if rate not in config.datev.accounts:
        messages.append(f"VAT rate {rate} % is not allowed")
    if rate == 0 and "§19" not in (invoice.exemption_note or "").replace(" ", ""):
        messages.append("0 % VAT is only supported with a § 19 UStG note")
    if abs(cents(net * rate / 100) - vat) > config.matching.amount_tolerance:
        messages.append(f"VAT should be {cents(net * rate / 100)}, invoice says {vat}")
    return [Finding(code=Code.VAT_MISMATCH, message=message, field="vat_rate") for message in messages]


def check_totals(invoice: Invoice, config: Config) -> list[Finding]:
    tolerance, found = config.matching.amount_tolerance, []
    total = Decimal(0)
    for i, line in enumerate(invoice.lines, 1):
        if line.quantity is None or line.unit_price is None:
            return []  # reported as missing
        amount = cents(line.quantity * line.unit_price)
        if line.total is not None and abs(amount - line.total) > tolerance:
            found.append(Finding(code=Code.TOTAL_MISMATCH, message=f"Line should be {amount}, not {line.total}",
                                 field="total", line=i))  # fmt: skip
        total += amount
    if invoice.net is None or invoice.vat_amount is None or invoice.gross is None:
        return found
    if abs(total - invoice.net) > tolerance:
        found.append(Finding(code=Code.TOTAL_MISMATCH, message=f"Lines add up to {total}, net is {invoice.net}",
                             field="net"))  # fmt: skip
    if abs(total + invoice.vat_amount - invoice.gross) > tolerance or invoice.gross <= 0:
        found.append(Finding(code=Code.TOTAL_MISMATCH, field="gross",
                             message=f"Lines + VAT is {total + invoice.vat_amount}, not {invoice.gross}"))  # fmt: skip
    return found


def check_duplicate(
    invoice: Invoice, seen: list[tuple[str, Invoice]], unread: list[str], config: Config
) -> list[Finding]:
    """Compares with every earlier invoice, whatever was decided about it. Unread files leave the answer open."""
    for file, old in seen:
        if not _same_supplier(invoice, old, config):
            continue
        same_number = bool(invoice.invoice_number) and _key(invoice.invoice_number) == _key(old.invoice_number)
        same_amount = (
            invoice.gross is not None and invoice.gross == old.gross
            and invoice.invoice_date is not None and old.invoice_date is not None
            and abs((invoice.invoice_date - old.invoice_date).days) <= config.matching.duplicate_days
        )  # fmt: skip
        if same_number or same_amount:
            reason = "invoice number" if same_number else "amount within the duplicate window"
            return [Finding(code=Code.DUPLICATE, message=f"Same supplier and {reason} as {file}")]
    if unread:
        message = f"Cannot rule out a duplicate of {unread[0]}, which could not be read ({len(unread)} unread)"
        return [Finding(code=Code.PROCESSING_ERROR, message=message)]
    return []


def same_name(a: str | None, b: str | None, config: Config) -> bool:
    return bool(a and b) and fuzz.ratio(str(a).casefold(), str(b).casefold()) >= config.matching.name_score


def _same_supplier(a: Invoice, b: Invoice, config: Config) -> bool:
    return bool(a.vat_id and a.vat_id == b.vat_id) or same_name(a.supplier_name, b.supplier_name, config)


def _key(number: str | None) -> str:
    return re.sub(r"\W|_", "", number or "").casefold()
