"""Generate 200 synthetic German invoices (or `--scale` times as many), their purchase orders and the ground truth.

Never imports the pipeline in app/: the expected results come from the scenario alone.
"""

import argparse
import json
import random
import shutil
from collections import Counter, defaultdict
from collections.abc import Iterator
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from itertools import cycle
from pathlib import Path
from typing import Any

from catalog import BUYER, SUPPLIERS, Invoice, Line, Party, cents, materials
from invoice_pdf import render_pdf, scan
from invoice_xml import embed, render_cii, render_ubl

ROOT = Path(__file__).resolve().parent.parent
SEED = 2026
SOLE_TRADER = SUPPLIERS[-1]
STANDARD = [s for s in SUPPLIERS if s.vat_rate == 19]

# planted error: expected code, variants (one invoice each), how many of them are e-invoices
ERRORS: dict[str, tuple[str, list[str], int]] = {
    "price": ("PRICE_VARIANCE", ["plus_5_percent"] * 12, 4),
    "quantity": ("QTY_OVER", ["over_ordered", "over_received"] * 6, 4),
    "missing_po": ("NO_PO", ["no_number"] * 10, 3),
    "po_typo": ("NO_PO", ["wrong_digit"] * 8, 2),
    "vat": ("VAT_MISMATCH", ["rate_16", "amount", "reduced_rate"] * 3 + ["rate_16"], 3),
    "duplicate": ("DUPLICATE", ["same_amount", "same_number"] * 6, 3),
    "total": ("TOTAL_MISMATCH", ["gross"] * 6, 2),
    "missing_field": ("MISSING_MANDATORY_FIELD", ["delivery_date", "tax_id", "invoice_number"] * 2, 2),
    "supplier": ("SUPPLIER_MISMATCH", ["other_suppliers_po"] * 4, 1),
}
CLEAN, CLEAN_EINVOICES, SOLE_TRADER_INVOICES, SPLIT_ORDERS = 120, 36, 4, 6
E_CHANNELS = ("zugferd", "xrechnung_cii", "xrechnung_ubl")


class Generator:
    def __init__(self, seed: int = SEED) -> None:
        self.rng = random.Random(seed)
        self.orders: list[dict[str, Any]] = []
        self.receipts: list[dict[str, Any]] = []
        self.amounts: set[tuple[str, Decimal]] = set()
        self.numbers: set[tuple[str, str]] = set()  # never two invoices with one number by chance
        self.billed: dict[str, list[tuple[Decimal, date]]] = defaultdict(list)  # gross and date per supplier
        self.electronic = cycle(["zugferd", "xrechnung_cii", "zugferd", "xrechnung_ubl"])
        self.paper = cycle(["digital", "scan"])

    def order_lines(self, supplier: Party) -> list[Line]:
        count = self.rng.randint(10, 13) if supplier.layout == "twopage" else self.rng.randint(1, 6)
        picked = self.rng.sample(materials(supplier), count)
        if all(price <= 20 for _, _, price in picked):  # every order has a line where 5% is clearly over 1 EUR
            picked[0] = self.rng.choice([m for m in materials(supplier) if m[2] > 20 and m not in picked])
        return [Line(m, text, self.rng.randint(1, 10) * (2 if price > 5 else 50), price)
                for m, text, price in picked]  # fmt: skip

    def add_order(self, supplier: Party, lines: list[Line], day: date, short: int = 0) -> str:
        """Store a PO and its goods receipt in SAP OData shape. `short` pieces of line 1 never arrived."""
        number = str(4500001000 + 37 * len(self.orders))
        stamp = f"/Date({int(datetime(day.year, day.month, day.day, tzinfo=UTC).timestamp()) * 1000})/"
        items = [
            {"PurchaseOrder": number, "PurchaseOrderItem": str(i * 10), "Material": line.material,
             "PurchaseOrderItemText": line.description, "OrderQuantity": str(line.quantity),
             "PurchaseOrderQuantityUnit": "ST", "NetPriceAmount": str(line.unit_price),
             "NetPriceQuantity": "1", "DocumentCurrency": "EUR",
             "TaxCode": {19: "V1", 7: "V2", 0: "V0"}[supplier.vat_rate]}
            for i, line in enumerate(lines, 1)
        ]  # fmt: skip
        self.orders.append({"PurchaseOrder": number, "CompanyCode": BUYER.id, "Supplier": supplier.id,
                            "PurchaseOrderDate": stamp, "DocumentCurrency": "EUR",
                            "to_PurchaseOrderItem": {"results": items}})  # fmt: skip
        if short or len(self.orders) % 10:  # every tenth order has no goods receipt (two-way match)
            self.receipts += [
                {"MaterialDocument": str(5000000000 + len(self.orders)), "MaterialDocumentItem": str(i),
                 "MaterialDocumentYear": str(day.year), "GoodsMovementType": "101", "EntryUnit": "ST",
                 "PurchaseOrder": number, "PurchaseOrderItem": str(i * 10), "Material": line.material,
                 "QuantityInEntryUnit": str(line.quantity - (short if i == 1 else 0))}
                for i, line in enumerate(lines, 1)
            ]  # fmt: skip
        return number

    def invoice(self, supplier: Party, po: str | None, lines: list[Line], day: date) -> Invoice:
        net = sum((line.total for line in lines), Decimal(0))
        vat = cents(net * supplier.vat_rate / 100)
        while True:
            number = f"{supplier.prefix}-{day.year}-{self.rng.randint(10000, 99999)}"
            if (supplier.id, number) not in self.numbers:
                break
        self.numbers.add((supplier.id, number))
        return Invoice(supplier, number, day, day - timedelta(days=self.rng.randint(1, 6)), po, lines,
                       supplier.vat_rate, net, vat, net + vat)  # fmt: skip

    def clashes(self, inv: Invoice) -> bool:
        """Same supplier and gross within 30 days of another invoice: it would rightly look like a duplicate."""
        return any(g == inv.gross and abs((d - inv.issued).days) <= 30 for g, d in self.billed[inv.supplier.id])

    def bill(self, inv: Invoice) -> Invoice:
        self.billed[inv.supplier.id].append((inv.gross, inv.issued))
        return inv

    def order_and_invoice(self, supplier: Party, short: bool = False) -> Invoice:
        day = date(2026, 9, 1) + timedelta(days=self.rng.randrange(90))
        while True:
            lines = self.order_lines(supplier)
            if (supplier.id, sum(line.total for line in lines)) not in self.amounts:
                break  # two unrelated invoices must never look like duplicates
        self.amounts.add((supplier.id, sum((line.total for line in lines), Decimal(0))))
        missing = max(1, lines[0].quantity // 4) if short else 0
        po = self.add_order(supplier, lines, day - timedelta(days=20), missing)
        return self.bill(self.invoice(supplier, po, lines, day))

    def split_deliveries(self, scale: int = 1) -> Iterator[Invoice]:
        """One order, two part invoices: must not be flagged as duplicates."""
        for supplier in STANDARD[:SPLIT_ORDERS] * scale:
            while True:  # the parts must not repeat another invoice's amount either
                first = self.order_and_invoice(supplier)
                self.billed[supplier.id].pop()  # only the two parts are billed
                part = [replace(x, quantity=max(1, x.quantity // 4)) for x in first.lines]
                rest = [replace(x, quantity=x.quantity - p.quantity) for x, p in zip(first.lines, part, strict=True)]
                bills = [self.invoice(supplier, first.po_number, lines, first.issued + timedelta(days=delay))
                         for lines, delay in ((part, 0), (rest, 12))]  # fmt: skip
                if bills[0].gross != bills[1].gross and not any(self.clashes(inv) for inv in bills):
                    break
            yield from map(self.bill, bills)

    def plant(self, error: str, variant: str, clean: list[Invoice]) -> Invoice:
        if error == "duplicate":
            original = clean.pop()
            if variant == "same_number":
                return self.bill(replace(original, original=original))
            day = original.issued + timedelta(days=self.rng.randint(3, 20))
            again = self.invoice(original.supplier, original.po_number, original.lines, day)
            return self.bill(replace(again, original=original))
        while True:  # an error must not make the invoice look like a duplicate as well
            inv = self.modified(error, variant)
            if not self.clashes(inv):
                return self.bill(inv)

    def modified(self, error: str, variant: str) -> Invoice:
        taxed = error in ("vat", "supplier")
        inv = self.order_and_invoice(
            self.rng.choice(STANDARD if taxed else SUPPLIERS[:-1]), short=variant == "over_received"
        )
        self.billed[inv.supplier.id].pop()  # billed once the error is in
        match error, variant:
            case "price", _:
                i = next(i for i, line in enumerate(inv.lines) if line.unit_price > 20)
                raised = cents(inv.lines[i].unit_price * Decimal("1.05"))
                self.reprice(inv, i, replace(inv.lines[i], unit_price=raised))
            case "quantity", "over_ordered":
                first = inv.lines[0]
                self.reprice(inv, 0, replace(first, quantity=first.quantity + max(1, first.quantity // 5)))
            case "missing_po", _:
                inv.po_number = None
            case "po_typo", _:  # orders are 37 apart, so one changed digit never hits another order
                po = str(inv.po_number)
                inv.po_number = po[:-1] + str((int(po[-1]) + 3) % 10)
            case "vat", "amount":
                inv.vat += Decimal("7.40")
                inv.gross += Decimal("7.40")
            case "vat", _:
                inv.vat_rate = 16 if variant == "rate_16" else 7
                inv.vat = cents(inv.net * inv.vat_rate / 100)
                inv.gross = inv.net + inv.vat
            case "total", _:
                inv.gross += self.rng.choice([Decimal("0.90"), Decimal("9.00"), Decimal("-1.80")])
            case "missing_field", "delivery_date":
                inv.delivered = None
            case "missing_field", "tax_id":
                inv.supplier = replace(inv.supplier, vat_id=None)
            case "missing_field", _:
                inv.number = None
            case "supplier", _:
                other = self.rng.choice([s for s in STANDARD if s.id != inv.supplier.id])
                inv = self.invoice(other, inv.po_number, inv.lines, inv.issued)
        return inv

    @staticmethod
    def reprice(inv: Invoice, index: int, line: Line) -> None:
        inv.lines = [line if i == index else old for i, old in enumerate(inv.lines)]
        inv.net = sum((x.total for x in inv.lines), Decimal(0))
        inv.vat = cents(inv.net * inv.vat_rate / 100)
        inv.gross = inv.net + inv.vat

    def set_channels(self, invoices: list[Invoice], electronic: int) -> None:
        for i, inv in enumerate(invoices):
            inv.channel = next(self.electronic if i < electronic else self.paper)

    def scenarios(self, scale: int = 1, paper: bool = True) -> list[Invoice]:
        """The 200-invoice mix, `scale` times over. Without paper every invoice is an e-invoice (no OCR needed)."""
        suppliers = cycle(SUPPLIERS[:-1])
        single = [self.order_and_invoice(next(suppliers)) for _ in range(scale * (CLEAN - 2 * SPLIT_ORDERS - 4))]
        clean = single + list(self.split_deliveries(scale))
        self.rng.shuffle(clean)
        clean += [self.order_and_invoice(SOLE_TRADER) for _ in range(scale * SOLE_TRADER_INVOICES)]
        self.set_channels(clean, len(clean) if not paper else scale * CLEAN_EINVOICES)

        originals = self.rng.sample(single, 12 * scale)
        planted: list[Invoice] = []
        for error, (code, variants, electronic) in ERRORS.items():
            if not paper and error == "missing_field":  # an e-invoice without a number fails the schema itself
                variants = ["delivery_date", "tax_id"] * 3
            # stable sort: a missing invoice number and an exact copy only make sense on paper
            ordered = sorted(variants * scale, key=lambda v: v in ("same_number", "invoice_number"))
            group = [self.plant(error, variant, originals) for variant in ordered]
            for inv, variant in zip(group, ordered, strict=True):
                inv.error, inv.variant, inv.codes = error, variant, [code]
            self.set_channels(group, len(group) if not paper else scale * electronic)
            for inv in group:  # an electronic copy in the same format would be the same file, skipped as such
                if inv.variant == "same_number" and inv.original and inv.channel == inv.original.channel in E_CHANNELS:
                    inv.channel = E_CHANNELS[(E_CHANNELS.index(inv.channel) + 1) % len(E_CHANNELS)]
            planted += group

        result = clean + [inv for inv in planted if not inv.original]
        self.rng.shuffle(result)
        for inv in (inv for inv in planted if inv.original):  # a duplicate always arrives after its original
            after = next(i for i, other in enumerate(result) if other is inv.original)
            result.insert(self.rng.randint(after + 1, len(result)), inv)
        width = max(4, len(str(len(result))))
        for i, inv in enumerate(result, 1):
            inv.file = f"{i:0{width}d}.{'xml' if inv.channel.startswith('xrechnung') else 'pdf'}"
        return result


def render(inv: Invoice) -> bytes:
    match inv.channel:
        case "xrechnung_ubl":
            return render_ubl(inv)
        case "xrechnung_cii":
            return render_cii(inv, xrechnung=True)
        case "zugferd":
            return embed(render_pdf(inv), render_cii(inv, xrechnung=False))
        case "scan":
            return scan(render_pdf(inv), seed=inv.file)
        case _:
            return render_pdf(inv)


def truth(inv: Invoice) -> dict[str, Any]:
    supplier = inv.supplier
    return {
        "file": inv.file,
        "channel": inv.channel,
        "layout": None if inv.channel.startswith("xrechnung") else supplier.layout,
        "fields": {
            "supplier_name": supplier.name, "supplier_address": supplier.address,
            "vat_id": supplier.vat_id, "tax_number": supplier.tax_number,
            "buyer_name": BUYER.name, "buyer_address": BUYER.address,
            "invoice_number": inv.number, "invoice_date": inv.issued.isoformat(),
            "delivery_date": inv.delivered.isoformat() if inv.delivered else None,
            "po_number": inv.po_number,
            "lines": [{"material": x.material, "description": x.description, "quantity": str(x.quantity),
                       "unit_price": str(x.unit_price)} for x in inv.lines],
            "net": str(inv.net), "vat_rate": str(inv.vat_rate), "vat_amount": str(inv.vat),
            "gross": str(inv.gross), "exemption_note": inv.note,
        },
        "planted_error": {"type": inv.error, "variant": inv.variant,
                          "duplicate_of": inv.original.file if inv.original else None} if inv.error else None,
        "expected": {"decision": "review" if inv.codes else "auto_approve", "codes": inv.codes},
    }  # fmt: skip


def write_json(path: Path, content: Any) -> None:
    path.write_text(json.dumps(content, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")


def main(root: Path = ROOT, scale: int = 1, paper: bool | None = None) -> None:
    generator = Generator()
    invoices = generator.scenarios(scale, scale == 1 if paper is None else paper)  # Azure answers: the 200 PDFs only
    inbox, truths, sap = root / "data/inbox", root / "data/truth", root / "fixtures/sap"
    for folder in (inbox, truths):
        shutil.rmtree(folder, ignore_errors=True)
    for folder in (inbox, truths, sap):
        folder.mkdir(parents=True, exist_ok=True)
    for inv in invoices:
        (inbox / inv.file).write_bytes(render(inv))
        write_json(truths / f"{Path(inv.file).stem}.json", truth(inv))
    write_json(sap / "local.json", {
        "A_Supplier": [{"Supplier": s.id, "SupplierName": s.name, "VATRegistration": s.vat_id or ""}
                       for s in SUPPLIERS],
        "A_PurchaseOrder": generator.orders,
        "A_MaterialDocumentItem": generator.receipts,
    })  # fmt: skip
    print(f"{len(invoices)} invoices, {len(generator.orders)} orders")
    print(dict(Counter(inv.channel for inv in invoices)))
    print(dict(Counter(inv.error or "clean" for inv in invoices)))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--scale", type=int, default=1, help="times the 200-invoice mix; above 1, e-invoices only")
    parser.add_argument("--root", type=Path, default=ROOT, help="where data/ and fixtures/sap/ are written")
    args = parser.parse_args()
    main(args.root, args.scale)
