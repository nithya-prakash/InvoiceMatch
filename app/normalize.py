"""Turn raw text into typed values. Anything ambiguous becomes None, so it ends in review."""

import re
from datetime import date
from decimal import ROUND_HALF_UP, Decimal

from app.models import Invoice, Line, RawInvoice

GERMAN_NUMBER = re.compile(r"-?(\d{1,3}(\.\d{3})+|\d+)(,\d+)?")
PLAIN_NUMBER = re.compile(r"-?\d+(\.\d+)?")
DATES = (  # 24.12.2026, 2026-12-24, 20261224
    re.compile(r"(?P<d>\d{1,2})\.(?P<m>\d{1,2})\.(?P<y>\d{4})"),
    re.compile(r"(?P<y>\d{4})-(?P<m>\d{2})-(?P<d>\d{2})"),
    re.compile(r"(?P<y>\d{4})(?P<m>\d{2})(?P<d>\d{2})"),
)


def cents(value: Decimal) -> Decimal:
    return value.quantize(Decimal("0.01"), ROUND_HALF_UP)


def parse_text(text: str | None) -> str | None:
    return " ".join("".join(c if c.isprintable() else " " for c in text or "").split()) or None


def parse_number(text: str | None, german: bool) -> Decimal | None:
    if german:  # drop currency and unit: "1.234,56 €", "20 Stk", "19 %"
        text = re.sub(r"^(€|EUR)|(€|EUR|%|Stk\.?|Stück|ST)$", "", re.sub(r"\s", "", text or ""))
    text = (text or "").strip()
    if not (GERMAN_NUMBER if german else PLAIN_NUMBER).fullmatch(text):
        return None
    return Decimal(text.replace(".", "").replace(",", ".") if german else text)


def parse_date(text: str | None) -> date | None:
    for pattern in DATES:
        if match := pattern.fullmatch((text or "").strip()):
            try:
                return date(int(match["y"]), int(match["m"]), int(match["d"]))
            except ValueError:
                return None
    return None


def parse_id(text: str | None) -> str | None:
    return re.sub(r"\s", "", text or "").upper() or None


def normalize(raw: RawInvoice) -> Invoice:
    def number(source: dict[str, str | None], name: str) -> Decimal | None:
        return parse_number(source.get(name), raw.german)

    lines = []
    for item in raw.lines:
        price, per = number(item, "unit_price"), item.get("price_per")
        if price is not None and per:  # price for e.g. 100 pieces
            base = number(item, "price_per")
            price = price / base if base else None
        lines.append(
            Line(
                material=parse_id(item.get("material")),
                description=parse_text(item.get("description")),
                quantity=number(item, "quantity"),
                unit_price=price,
                total=number(item, "total"),
            )
        )

    texts = (
        "supplier_name",
        "supplier_address",
        "buyer_name",
        "buyer_address",
        "invoice_number",
        "exemption_note",
    )
    return Invoice(
        **{name: parse_text(raw.fields.get(name)) for name in texts},
        **{name: parse_id(raw.fields.get(name)) for name in ("vat_id", "tax_number", "po_number", "currency")},
        **{name: parse_date(raw.fields.get(name)) for name in ("invoice_date", "delivery_date")},
        **{name: number(raw.fields, name) for name in ("net", "vat_rate", "vat_amount", "gross")},
        lines=lines,
        confidence=raw.confidence,
    )
