"""Two- or three-way match of an invoice against its purchase order."""

from dataclasses import dataclass, field
from decimal import Decimal

from rapidfuzz import fuzz

from app.checks import same_name
from app.config import Config
from app.models import Code, Finding, Invoice, Line
from app.sap import Order, OrderItem, OrderSource, Supplier

Billed = dict[str, Decimal]  # "order/item" -> quantity


@dataclass
class Match:
    findings: list[Finding] = field(default_factory=list)
    supplier_id: str | None = None
    quantities: Billed = field(default_factory=dict)

    def add(self, code: Code, message: str, name: str | None = None, line: int | None = None) -> None:
        self.findings.append(Finding(code=code, message=message, field=name, line=line))


def is_supplier(invoice: Invoice, supplier: Supplier, config: Config) -> bool:
    """Two known VAT IDs must be equal; the name only decides when one of them is missing."""
    if invoice.vat_id and supplier.vat_id:
        return invoice.vat_id == supplier.vat_id
    return same_name(invoice.supplier_name, supplier.name, config)


def match_order(invoice: Invoice, source: OrderSource, billed: Billed, config: Config) -> Match:
    """`billed` holds the quantities already approved, so part invoices cannot exceed the order together."""
    result = Match()
    order = source.order(invoice.po_number) if invoice.po_number else None
    if order is None:
        known = next((s for s in source.suppliers() if is_supplier(invoice, s, config)), None)
        result.supplier_id = known.id if known else None
        problem = f"Order {invoice.po_number} does not exist" if invoice.po_number else "No order number"
        candidates = _candidates(invoice, source.orders_of(known.id) if known else [], config)
        hint = f"; possible orders: {', '.join(candidates)}" if candidates else ""
        result.add(Code.NO_PO, problem + hint, "po_number")
        return result

    result.supplier_id = order.supplier_id
    supplier = source.supplier(order.supplier_id)
    if supplier is None or not is_supplier(invoice, supplier, config):
        result.add(Code.SUPPLIER_MISMATCH, f"Order {order.number} belongs to {supplier.name if supplier else 'nobody'}",
                   "supplier_name")  # fmt: skip
    if invoice.currency != "EUR" or order.currency != "EUR":
        result.add(Code.PROCESSING_ERROR, "Only EUR invoices and orders are supported", "currency")

    received = source.received(order.number)
    for i, line in enumerate(invoice.lines, 1):
        item = find_item(line, order, config)
        if item is None:
            result.add(Code.NO_PO, f"No single matching line on order {order.number}", "material", i)
        else:
            _compare(line, i, item, order, received, billed, invoice, result, config)
    return result


def find_item(line: Line, order: Order, config: Config) -> OrderItem | None:
    """By material number. Only a line without one is matched by description, and only if unambiguous."""
    if line.material:
        found = [i for i in order.items if i.material.upper() == line.material]
    else:
        text, minimum = (line.description or "").casefold(), config.matching.description_score
        found = [i for i in order.items if fuzz.ratio(text, i.description.casefold()) >= minimum]
    return found[0] if len(found) == 1 else None


def _compare(line: Line, number: int, item: OrderItem, order: Order, received: dict[str, Decimal] | None,
             billed: Billed, invoice: Invoice, result: Match, config: Config) -> None:  # fmt: skip
    rate = config.tax_codes.get(item.tax_code)
    if invoice.vat_rate is not None and rate != invoice.vat_rate:
        result.add(
            Code.VAT_MISMATCH,
            f"Order has tax code {item.tax_code}, invoice {invoice.vat_rate} %",
            "vat_rate",
            number,
        )
    if line.quantity is None or line.unit_price is None:
        return  # reported as missing

    key = f"{order.number}/{item.number}"
    result.quantities[key] = result.quantities.get(key, Decimal(0)) + line.quantity
    total = result.quantities[key] + billed.get(key, Decimal(0))
    limits = {"ordered": item.quantity}
    if received is not None:
        limits["received"] = received.get(item.number, Decimal(0))
    for name, limit in limits.items():
        if total > limit:
            result.add(Code.QTY_OVER, f"{total} billed including this invoice, {limit} {name}", "quantity", number)

    difference = abs(line.unit_price - item.unit_price)
    if (difference * 100 > item.unit_price * config.matching.price_percent
            and difference * line.quantity > config.matching.price_line_amount):  # fmt: skip
        result.add(
            Code.PRICE_VARIANCE,
            f"Order price {item.unit_price}, invoice {line.unit_price}",
            "unit_price",
            number,
        )


def _candidates(invoice: Invoice, orders: list[Order], config: Config) -> list[str]:
    net = invoice.net
    return [o.number for o in orders if net and abs(o.net - net) <= net * config.matching.price_percent / 100]
