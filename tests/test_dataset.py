"""Checks the generated files with separate arithmetic and plain XPath, not with generator or app code."""

import hashlib
import io
import json
import re
from collections import Counter, defaultdict
from datetime import date
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path
from typing import Any

import facturx
import make_invoices
import pypdfium2 as pdfium
import pytest
from lxml import etree

ROOT = Path(__file__).resolve().parent.parent
INBOX = ROOT / "data/inbox"
TRUTHS = [json.loads(p.read_text(encoding="utf-8")) for p in sorted((ROOT / "data/truth").glob("*.json"))]
SAP = json.loads((ROOT / "fixtures/sap/local.json").read_text(encoding="utf-8"))
SUPPLIERS = {s["SupplierName"]: s for s in SAP["A_Supplier"]}
ORDERS = {o["PurchaseOrder"]: o for o in SAP["A_PurchaseOrder"]}


def index(sap: dict[str, Any]) -> dict[str, Any]:
    received: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for receipt in sap["A_MaterialDocumentItem"]:
        received[receipt["PurchaseOrder"]].append(receipt)
    return {"suppliers": {s["SupplierName"]: s for s in sap["A_Supplier"]},
            "orders": {o["PurchaseOrder"]: o for o in sap["A_PurchaseOrder"]}, "received": received}  # fmt: skip


SAP_INDEX = index(SAP)
RATES = {"V1": 19, "V2": 7, "V0": 0}
D = Decimal


def cents(value: Decimal) -> Decimal:
    return value.quantize(D("0.01"), ROUND_HALF_UP)


def problems(truth: dict[str, Any], seen: list[dict[str, Any]], sap: dict[str, Any] = SAP_INDEX) -> set[str]:
    """Everything wrong with an invoice, judged only from its printed fields, the POs and earlier invoices."""
    f, found = truth["fields"], set()
    net, vat, gross, rate = (D(f[k]) for k in ("net", "vat_amount", "gross", "vat_rate"))
    optional = {"po_number", "exemption_note", "vat_id", "tax_number"}
    if any(v is None for k, v in f.items() if k not in optional) or not (f["vat_id"] or f["tax_number"]):
        found.add("MISSING_MANDATORY_FIELD")
    assert sum(cents(D(x["quantity"]) * D(x["unit_price"])) for x in f["lines"]) == net
    if rate not in (0, 7, 19) or abs(cents(net * rate / 100) - vat) > D("0.02"):
        found.add("VAT_MISMATCH")
    if abs(net + vat - gross) > D("0.02"):
        found.add("TOTAL_MISMATCH")
    for old in (t["fields"] for t in seen if t["fields"]["supplier_name"] == f["supplier_name"]):
        days = abs((date.fromisoformat(old["invoice_date"]) - date.fromisoformat(f["invoice_date"])).days)
        same_number = f["invoice_number"] and old["invoice_number"] == f["invoice_number"]
        if same_number or (old["gross"] == f["gross"] and days <= 30):
            found.add("DUPLICATE")

    order = sap["orders"].get(f["po_number"])
    if not order:
        return found | {"NO_PO"}
    if order["Supplier"] != sap["suppliers"][f["supplier_name"]]["Supplier"]:
        found.add("SUPPLIER_MISMATCH")
    items = {i["Material"]: i for i in order["to_PurchaseOrderItem"]["results"]}
    received = {r["Material"]: D(r["QuantityInEntryUnit"]) for r in sap["received"][f["po_number"]]}
    for line in f["lines"]:
        item, price, quantity = items[line["material"]], D(line["unit_price"]), D(line["quantity"])
        ordered = D(item["NetPriceAmount"])
        if RATES[item["TaxCode"]] != rate:
            found.add("VAT_MISMATCH")
        if price != ordered:  # must fail the 2% rule and both readings of the 1 EUR rule
            assert abs(price - ordered) > max(ordered * D("0.02"), D(1))
            found.add("PRICE_VARIANCE")
        if quantity > min(D(item["OrderQuantity"]), received.get(line["material"], quantity)):
            found.add("QTY_OVER")
    return found


def test_mix() -> None:
    assert len(TRUTHS) == len(list(INBOX.iterdir())) == 200
    assert Counter(t["channel"] for t in TRUTHS) == {
        "digital": 70, "scan": 70, "zugferd": 30, "xrechnung_cii": 15, "xrechnung_ubl": 15}  # fmt: skip
    codes = Counter(c for t in TRUTHS for c in t["expected"]["codes"])
    assert codes == {"PRICE_VARIANCE": 12, "QTY_OVER": 12, "NO_PO": 18, "VAT_MISMATCH": 10, "DUPLICATE": 12,
                     "TOTAL_MISMATCH": 6, "MISSING_MANDATORY_FIELD": 6, "SUPPLIER_MISMATCH": 4}  # fmt: skip
    assert len({hashlib.sha256(p.read_bytes()).digest() for p in INBOX.iterdir()}) == 200


def test_every_invoice_has_exactly_the_expected_problems() -> None:
    for i, truth in enumerate(TRUTHS):
        expected = truth["expected"]
        assert problems(truth, TRUTHS[:i]) == set(expected["codes"]), truth["file"]
        assert expected["decision"] == ("review" if expected["codes"] else "auto_approve")


def test_clean_invoices_never_exceed_their_order() -> None:
    billed: Counter[tuple[str, str]] = Counter()
    for f in (t["fields"] for t in TRUTHS if not t["planted_error"]):
        billed.update({(f["po_number"], x["material"]): int(x["quantity"]) for x in f["lines"]})
    for (po, material), quantity in billed.items():
        items = ORDERS[po]["to_PurchaseOrderItem"]["results"]
        assert quantity <= int(next(i["OrderQuantity"] for i in items if i["Material"] == material))


@pytest.mark.parametrize("channel", ["digital", "zugferd"])
def test_printed_text_matches_truth(channel: str) -> None:
    for truth in (t for t in TRUTHS if t["channel"] == channel):
        pdf, f = pdfium.PdfDocument(INBOX / truth["file"]), truth["fields"]
        text = "\n".join(page.get_textpage().get_text_range() for page in pdf)

        def euro(value: str) -> str:
            return re.sub(r"(?<=\d)(?=(\d{3})+,)", ".", value.replace(".", ","))

        amounts = [f["net"], f["gross"], *(x["unit_price"] for x in f["lines"])]
        days = [d and ".".join(reversed(d.split("-"))) for d in (f["invoice_date"], f["delivery_date"])]
        for value in [*map(euro, amounts), *days, *(x["material"] for x in f["lines"]), f["supplier_name"],
                      f["vat_id"], f["tax_number"], f["invoice_number"], f["po_number"]]:  # fmt: skip
            assert value is None or value in text, (truth["file"], value)


def test_scans_are_image_only_and_all_pdfs_fit_the_free_tier() -> None:
    for truth in (t for t in TRUTHS if t["file"].endswith("pdf")):
        path = INBOX / truth["file"]
        pdf = pdfium.PdfDocument(path)
        assert len(pdf) <= 2 and path.stat().st_size < 4_000_000
        if truth["channel"] == "scan":
            assert not any(page.get_textpage().get_text_range().strip() for page in pdf)


CII = {
    "invoice_number": "//rsm:ExchangedDocument/ram:ID",
    "supplier_name": "//ram:SellerTradeParty/ram:Name",
    "vat_id": "//ram:SellerTradeParty/ram:SpecifiedTaxRegistration/ram:ID",
    "invoice_date": "//ram:IssueDateTime/*",
    "delivery_date": "//ram:OccurrenceDateTime/*",
    "po_number": "//ram:BuyerOrderReferencedDocument/ram:IssuerAssignedID",
    "net": "//ram:TaxBasisTotalAmount",
    "vat_amount": "//ram:TaxTotalAmount",
    "gross": "//ram:GrandTotalAmount",
    "vat_rate": "//ram:ApplicableTradeSettlement/ram:ApplicableTradeTax/ram:RateApplicablePercent"
    "|//ram:ApplicableHeaderTradeSettlement/ram:ApplicableTradeTax/ram:RateApplicablePercent",
}
CII_LINES = (
    "//ram:BuyerAssignedID",
    "//ram:BilledQuantity",
    "//ram:NetPriceProductTradePrice/ram:ChargeAmount",
)
UBL = {
    "invoice_number": "/*/cbc:ID",
    "supplier_name": "//cac:AccountingSupplierParty//cbc:RegistrationName",
    "vat_id": "//cac:AccountingSupplierParty//cac:PartyTaxScheme/cbc:CompanyID",
    "invoice_date": "/*/cbc:IssueDate",
    "delivery_date": "//cbc:ActualDeliveryDate",
    "po_number": "//cac:OrderReference/cbc:ID",
    "net": "//cbc:TaxExclusiveAmount",
    "vat_amount": "/*/cac:TaxTotal/cbc:TaxAmount",
    "gross": "//cbc:TaxInclusiveAmount",
    "vat_rate": "//cac:TaxSubtotal//cbc:Percent",
}
UBL_LINES = ("//cac:BuyersItemIdentification/cbc:ID", "//cbc:InvoicedQuantity", "//cbc:PriceAmount")


def test_xml_matches_truth_and_cii_is_schema_valid() -> None:
    for truth in (t for t in TRUTHS if t["channel"] not in ("digital", "scan")):
        raw, f = (INBOX / truth["file"]).read_bytes(), truth["fields"]
        ubl = truth["channel"] == "xrechnung_ubl"
        if truth["channel"] == "zugferd":
            _, raw = facturx.get_xml_from_pdf(io.BytesIO(raw), check_xsd=False)
        if not ubl:
            facturx.xml_check_xsd(raw, flavor="factur-x", level="en16931")
        root = etree.fromstring(raw)
        spaces = {k: v for e in root.iter() for k, v in e.nsmap.items() if k}

        def values(path: str, root: Any = root, spaces: dict[str, str] = spaces) -> list[str]:
            return [e.text for e in root.xpath(path, namespaces=spaces)]

        for name, path in (UBL if ubl else CII).items():
            value = next(iter(values(path)), None)
            if value and name in ("vat_rate", "net", "vat_amount", "gross"):
                assert D(value) == D(f[name]), (truth["file"], name)
            else:
                wanted = f[name] and (f[name] if ubl or "date" not in name else f[name].replace("-", ""))
                assert value == wanted, (truth["file"], name)
        materials, quantities, prices = (values(path) for path in (UBL_LINES if ubl else CII_LINES))
        lines = [(m, D(q), D(p)) for m, q, p in zip(materials, quantities, prices, strict=True)]
        assert lines == [(x["material"], D(x["quantity"]), D(x["unit_price"])) for x in f["lines"]]


def test_vat_ids_cannot_belong_to_a_real_company() -> None:
    from stdnum.de import vat

    ids = {f[k] for f in (t["fields"] for t in TRUTHS) for k in ("vat_id",) if f[k]}
    assert len(ids) == 9 and not any(vat.is_valid(i) for i in ids)


def test_generator_is_repeatable() -> None:
    invoices = make_invoices.Generator().scenarios()
    assert [json.loads(json.dumps(make_invoices.truth(i))) for i in invoices] == TRUTHS
    first = {inv.channel: inv for inv in reversed(invoices)}
    assert all(make_invoices.render(inv) == make_invoices.render(inv) for inv in first.values())


def test_generator_never_imports_the_pipeline() -> None:
    for script in (ROOT / "scripts").glob("*.py"):
        if not script.name.startswith("record_"):  # recorders save service responses, they produce no truth
            assert not re.search(r"^\s*(from|import) (app|record_\w+)\b", script.read_text(encoding="utf-8"), re.M)
