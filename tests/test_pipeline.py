"""Rules and fail-closed behaviour, end to end on the real files."""

import os
from collections.abc import Callable
from decimal import Decimal as D
from pathlib import Path
from typing import Any

import pytest
from conftest import CLEAN_XML, INBOX, TRUTHS

from app import pipeline as pipeline_module
from app.decide import REQUIRED, decide
from app.models import Decision, Invoice, Line, RawInvoice, Result
from app.normalize import cents, normalize, parse_date, parse_number
from app.pipeline import Pipeline
from app.sap import sum_receipts

Judge = Callable[..., Result]
XmlFile = Callable[..., Path]


def line(price: str, quantity: str = "1", like: Line | None = None) -> Line:
    base = like or Line(description="x")
    return base.model_copy(update={"unit_price": D(price), "quantity": D(quantity), "total": None})


def with_lines(lines: list[Line]) -> dict[str, Any]:
    """Lines plus totals that fit them, so only the line rule under test can fail."""
    net = sum((cents((x.quantity or D(0)) * (x.unit_price or D(0))) for x in lines), D(0))
    vat = cents(net * 19 / 100)
    return {"lines": lines, "net": net, "vat_amount": vat, "gross": net + vat}


def test_all_200_invoices_get_exactly_the_expected_decision(pipeline: Pipeline) -> None:
    results = pipeline.run(INBOX)
    assert len(results) == 200
    for result in results:
        expected = TRUTHS[result.file]["expected"]
        assert (result.decision, result.codes) == (expected["decision"], expected["codes"]), result.file


def test_every_e_invoice_field_is_read_correctly(pipeline: Pipeline) -> None:
    for result in pipeline.run(INBOX):
        if result.channel == "scan":
            continue
        assert result.invoice
        got, want = result.invoice.model_dump(mode="json"), TRUTHS[result.file]["fields"]
        for name in want.keys() - {"lines", "net", "vat_rate", "vat_amount", "gross"}:
            assert got[name] == want[name], (result.file, name)
        for name in ("net", "vat_rate", "vat_amount", "gross"):
            assert getattr(result.invoice, name) == D(want[name]), (result.file, name)
        assert [(x.material, x.description, x.quantity, x.unit_price) for x in result.invoice.lines] == [
            (x["material"], x["description"], D(x["quantity"]), D(x["unit_price"])) for x in want["lines"]
        ]


# --- fail closed -------------------------------------------------------------------------------------------------


def test_the_unchanged_clean_invoice_is_approved(judge: Judge) -> None:
    assert judge().decision is Decision.AUTO_APPROVE


class Broken:
    def __getattr__(self, name: str) -> Any:
        raise ConnectionError("service unavailable")


def test_sap_down_means_review(pipeline: Pipeline) -> None:
    pipeline.orders = Broken()
    results = [pipeline.process(INBOX / name) for name in TRUTHS if name.endswith(".xml")]
    assert {r.decision for r in results} == {Decision.REVIEW}
    assert all("PROCESSING_ERROR" in r.codes for r in results)


def test_extractor_down_means_review_also_for_a_later_duplicate(pipeline: Pipeline) -> None:
    pipeline.extractor = Broken()
    results = pipeline.run(INBOX)
    wrong = [r.file for r in results if r.decision is Decision.AUTO_APPROVE and TRUTHS[r.file]["planted_error"]]
    assert not wrong
    assert all(r.decision is Decision.REVIEW for r in results if r.channel == "scan")


@pytest.mark.parametrize("name", REQUIRED)
def test_any_check_that_did_not_run_means_review(name: str) -> None:
    complete: dict[str, Any] = {check: [] for check in REQUIRED}
    assert decide(complete)[0] is Decision.AUTO_APPROVE
    assert decide(complete | {name: None})[0] is Decision.REVIEW
    assert decide({k: v for k, v in complete.items() if k != name})[0] is Decision.REVIEW


@pytest.mark.parametrize(
    "check", ["check_mandatory", "check_confidence", "check_vat", "check_totals", "check_duplicate", "match_order",
              "check_booking"],
)  # fmt: skip
def test_a_crashing_check_means_review(check: str, judge: Judge, monkeypatch: pytest.MonkeyPatch) -> None:
    def crash(*_: Any) -> None:
        raise RuntimeError

    monkeypatch.setattr(pipeline_module, check, crash)
    assert judge().codes == ["PROCESSING_ERROR"]


@pytest.mark.parametrize("name", ["supplier_name", "supplier_address", "vat_id", "buyer_name", "buyer_address",
                                  "invoice_number", "invoice_date", "delivery_date", "net", "vat_rate", "vat_amount",
                                  "gross", "currency"])  # fmt: skip
def test_missing_mandatory_field(name: str, judge: Judge) -> None:
    assert "MISSING_MANDATORY_FIELD" in judge(**{name: None}).codes


def test_missing_lines(judge: Judge, clean: Invoice) -> None:
    assert "MISSING_MANDATORY_FIELD" in judge(lines=[]).codes
    for name in ("description", "quantity", "unit_price"):
        broken = [clean.lines[0].model_copy(update={name: None}), *clean.lines[1:]]
        assert "MISSING_MANDATORY_FIELD" in judge(lines=broken).codes


def test_low_line_confidence_needs_arithmetic_proof(judge: Judge, clean: Invoice) -> None:
    low = clean.confidence | {"lines": 0.1}
    proven = [x.model_copy(update={"total": cents((x.quantity or D(0)) * (x.unit_price or D(0)))}) for x in clean.lines]
    assert judge(confidence=low, lines=proven).codes == []
    assert judge(confidence=low, lines=clean.lines).codes == ["LOW_CONFIDENCE"]  # no line totals to compare
    assert judge(confidence=low | {"net": 0.5}, lines=proven).codes == ["LOW_CONFIDENCE"]
    misread = [proven[0].model_copy(update={"quantity": (proven[0].quantity or D(0)) + 1}), *proven[1:]]
    assert "LOW_CONFIDENCE" in judge(confidence=low, lines=misread).codes


def test_low_or_absent_confidence(judge: Judge, clean: Invoice) -> None:
    assert judge(confidence=clean.confidence | {"gross": 0.79}).codes == ["LOW_CONFIDENCE"]
    assert judge(confidence={}).codes == ["LOW_CONFIDENCE"]


# --- untrusted files ---------------------------------------------------------------------------------------------

XML_START = "<rsm:CrossIndustryInvoice"


@pytest.mark.parametrize("doctype", [
    '<!DOCTYPE a [<!ENTITY x SYSTEM "file:///etc/passwd">]>',
    '<!DOCTYPE a SYSTEM "http://127.0.0.1:9/evil.dtd">',
    '<!DOCTYPE a [<!ENTITY a "ha"><!ENTITY b "&a;&a;&a;&a;"><!ENTITY c "&b;&b;&b;&b;">]>',
])  # fmt: skip
def test_entities_are_refused(doctype: str, pipeline: Pipeline, xml_file: XmlFile) -> None:
    result = pipeline.process(xml_file((XML_START, doctype + XML_START)))
    assert (result.decision, result.codes, result.invoice) == (Decision.REVIEW, ["PROCESSING_ERROR"], None)


@pytest.mark.parametrize("content", [b"", b"<a", b"<a/>", b"\x00\xff", b"%PDF-1.7 broken"])
@pytest.mark.parametrize("suffix", ["xml", "pdf"])
def test_malformed_files(content: bytes, suffix: str, pipeline: Pipeline, tmp_path: Path) -> None:
    path = tmp_path / f"bad.{suffix}"
    path.write_bytes(content)
    result = pipeline.process(path)
    assert (result.decision, result.codes) == (Decision.REVIEW, ["PROCESSING_ERROR"])


def test_large_files_and_links_are_refused(pipeline: Pipeline, tmp_path: Path) -> None:
    big, link = tmp_path / "big.xml", tmp_path / "link.xml"
    with big.open("wb") as file:
        file.truncate(11 * 1024 * 1024)
    os.symlink(INBOX / CLEAN_XML, link)
    assert "larger than 10 MB" in pipeline.process(big).findings[0].message
    assert pipeline.process(link).codes == ["PROCESSING_ERROR"]


def test_credit_note_and_mixed_vat_rates_go_to_review(pipeline: Pipeline, xml_file: XmlFile) -> None:
    code = "<ram:TypeCode>380<"
    assert pipeline.process(xml_file((code, "<ram:TypeCode>381<"))).codes == ["PROCESSING_ERROR"]
    terms = "<ram:SpecifiedTradePaymentTerms>"
    second = "<ram:ApplicableTradeTax><ram:RateApplicablePercent>7</ram:RateApplicablePercent></ram:ApplicableTradeTax>"
    pipeline.unread.clear()
    result = pipeline.process(xml_file((terms, second + terms), name="mixed.xml"))
    assert result.codes == ["MISSING_MANDATORY_FIELD"]


def test_same_file_is_skipped_and_same_invoice_in_another_file_is_a_duplicate(
    pipeline: Pipeline, xml_file: XmlFile
) -> None:
    first, again = xml_file(name="a.xml"), xml_file(name="b.xml")
    changed = xml_file(("Zahlbar", "Bitte zahlbar"), name="c.xml")
    assert [pipeline.process(p).decision for p in (first, again)] == [Decision.AUTO_APPROVE, Decision.SKIPPED]
    assert pipeline.process(changed).codes == ["DUPLICATE"]


# --- rules and boundaries ----------------------------------------------------------------------------------------


@pytest.mark.parametrize(("text", "value"), [
    ("1.234,56 €", "1234.56"), ("0,08", "0.08"),
    ("1.234", "1234"), ("12.345.678,9", "12345678.9"), ("EUR 5,00", "5.00"),
    ("20 Stk", "20"), ("19 %", "19"), ("-3,50", "-3.50"), ("1\u00a0234,00", "1234.00"),
    ("12.34", None), ("1,234.56", None), ("1.23,4", None), ("10l,00", None), ("NaN", None), ("", None), (None, None),
])  # fmt: skip
def test_german_numbers(text: str | None, value: str | None) -> None:
    assert parse_number(text, german=True) == (D(value) if value else None)


@pytest.mark.parametrize("text", ["1e5", "NaN", "Infinity", "1,5", "1.234.5"])
def test_xml_numbers_are_strict(text: str) -> None:
    assert parse_number(text, german=False) is None


def test_dates_and_rounding() -> None:
    assert {str(parse_date(t)) for t in ("24.12.2026", "2026-12-24", "20261224")} == {"2026-12-24"}
    assert [parse_date(t) for t in ("31.02.2026", "12/24/2026", "24.12.26", None)] == [None] * 4
    assert [cents(D(x)) for x in ("0.005", "2.675", "-0.005")] == [D("0.01"), D("2.68"), D("-0.01")]


def test_price_for_several_pieces_is_divided() -> None:
    item: dict[str, str | None] = {"unit_price": "12,50", "price_per": "100", "quantity": "400"}
    assert normalize(RawInvoice({}, [item], {}, german=True)).lines[0].unit_price == D("0.125")


def test_price_tolerance_is_inclusive(judge: Judge, clean: Invoice, pipeline: Pipeline) -> None:
    order = pipeline.orders.order(clean.po_number or "")
    assert order
    item = next(i for i in order.items if i.unit_price > 50)
    like = Line(material=item.material, description=item.description)

    def codes(price: D, quantity: str) -> list[str]:
        return judge(**with_lines([line(str(price), quantity, like)])).codes

    assert codes(item.unit_price * D("1.02"), "2") == []
    assert codes(item.unit_price * D("1.02") + D("0.01"), "2") == ["PRICE_VARIANCE"]
    assert codes(item.unit_price * D("0.97"), "2") == ["PRICE_VARIANCE"]


def test_one_euro_applies_to_the_whole_line_not_to_each_piece(judge: Judge, pipeline: Pipeline) -> None:
    order, item = next(
        (o, i)
        for s in pipeline.orders.suppliers()
        for o in pipeline.orders.orders_of(s.id)
        for i in o.items
        if i.unit_price < D("0.2") and i.quantity >= 100 and i.tax_code == "V1"
    )
    supplier = next(s for s in pipeline.orders.suppliers() if s.id == order.supplier_id)

    def codes(price: D) -> list[str]:
        lines = [line(str(price), "100", Line(material=item.material, description=item.description))]
        return judge(
            po_number=order.number, supplier_name=supplier.name, vat_id=supplier.vat_id, **with_lines(lines)
        ).codes

    assert codes(item.unit_price + D("0.01")) == []  # exactly 1.00 EUR on 100 pieces
    assert codes(item.unit_price + D("0.02")) == ["PRICE_VARIANCE"]
    assert codes(item.unit_price + D("0.95")) == ["PRICE_VARIANCE"]


def test_total_and_vat_tolerance_is_inclusive(judge: Judge, clean: Invoice) -> None:
    assert clean.gross and clean.vat_amount
    assert judge(gross=clean.gross + D("0.02")).codes == []
    assert judge(gross=clean.gross + D("0.03")).codes == ["TOTAL_MISMATCH"]
    changed = {"vat_amount": clean.vat_amount + D("0.03"), "gross": clean.gross + D("0.03")}
    assert judge(**changed).codes == ["VAT_MISMATCH"]


def test_zero_vat_needs_the_small_business_note(judge: Judge, clean: Invoice) -> None:
    result = judge(vat_rate=D(0), vat_amount=D(0), gross=clean.net, exemption_note="Reverse charge, § 13b UStG")
    assert "VAT_MISMATCH" in result.codes


def test_part_invoices_cannot_exceed_the_order_together(judge: Judge, clean: Invoice) -> None:
    first = clean.lines[0]
    assert first.quantity
    part = [line(str(first.unit_price), str(first.quantity // 2 + 1), first)]
    assert judge(**with_lines(part)).codes == []
    less = [line(str(first.unit_price), str(first.quantity // 2), first)]
    assert judge(keep=True, invoice_number="OTHER-1", **with_lines(less)).codes == ["QTY_OVER"]


def test_supplier_rules(judge: Judge) -> None:
    assert judge(vat_id="DE999999999").codes == ["SUPPLIER_MISMATCH"]  # the right name does not help
    assert judge(vat_id=None, tax_number="12/345/67890").codes == []  # falls back to the name
    assert judge(vat_id=None, tax_number="1", supplier_name="Ganz Andere GmbH").codes == ["SUPPLIER_MISMATCH"]


def test_unknown_material_wrong_buyer_and_currency(judge: Judge, clean: Invoice) -> None:
    other = [clean.lines[0].model_copy(update={"material": "XX-1"}), *clean.lines[1:]]
    assert judge(lines=other).codes == ["NO_PO"]
    assert judge(buyer_name="Jemand Anders AG").codes == ["MISSING_MANDATORY_FIELD"]
    assert judge(currency="USD").codes == ["PROCESSING_ERROR"]


def test_missing_po_number_suggests_the_order(judge: Judge, clean: Invoice) -> None:
    result = judge(po_number=None)
    assert result.codes == ["NO_PO"]
    assert clean.po_number and clean.po_number in result.findings[0].message


def test_reversed_goods_receipts_are_subtracted() -> None:
    row = {"PurchaseOrderItem": "10", "QuantityInEntryUnit": "8", "GoodsMovementType": "101"}
    assert sum_receipts([row, row | {"QuantityInEntryUnit": "3", "GoodsMovementType": "102"}]) == {"10": D(5)}
    assert sum_receipts([]) is None
