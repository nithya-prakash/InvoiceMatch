"""Mapping of Azure answers. The sample has the service's real shape, floats included."""

from decimal import Decimal as D
from pathlib import Path
from typing import Any

import pytest
from conftest import INBOX, TRUTHS

from app.config import ROOT, load_config
from app.extract_azure import AzureExtractor, slim
from app.models import Decision, ReadError
from app.normalize import normalize
from app.pipeline import Pipeline
from app.sap import LocalOrders


def text(content: str, **value: Any) -> dict[str, Any]:
    return {"type": "string", "content": content, "confidence": 0.95, **value}


def answer(**fields: Any) -> dict[str, Any]:
    item = {"ProductCode": text("MB-110"), "Description": text("Stahlwinkel"), "Quantity": text("1.000 Stk"),
            "UnitPrice": text("1,005", valueCurrency={"amount": 1.0049999}), "Amount": text("1.005,00")}  # fmt: skip
    found = {
        "VendorName": text("Muster GmbH"), "VendorTaxId": text("DE 999001011"), "InvoiceDate": text("24.12.2026"),
        "SubTotal": text("1.005,00", valueCurrency={"amount": 1.005}), "TotalTax": text("190,95 €"),
        "InvoiceTotal": text("1.195,95 €"), "Items": {"type": "array", "valueArray": [{"valueObject": item}]},
    }  # fmt: skip
    content = "Lieferdatum:\n20.12.2026\nUmsatzsteuer 19 % 190,95 €"
    return {"pages": [{}], "content": content, "documents": [{"fields": found | fields}]}


def test_amounts_come_from_the_printed_text(tmp_path: Path) -> None:
    invoice = normalize(AzureExtractor(lambda _: answer(), tmp_path).extract(b"x"))
    line = invoice.lines[0]
    assert [str(v) for v in (invoice.net, invoice.vat_amount, invoice.gross)] == ["1005.00", "190.95", "1195.95"]
    assert (str(line.quantity), str(line.unit_price)) == ("1000", "1.005")
    assert (invoice.vat_id, str(invoice.delivery_date), str(invoice.vat_rate)) == ("DE999001011", "2026-12-20", "19")
    assert invoice.confidence["lines"] == 0.95 and invoice.currency == "EUR"


def test_small_business_invoice_has_no_vat_line(tmp_path: Path) -> None:
    result = answer()
    result["content"] = "Gemäß § 19 UStG wird keine Umsatzsteuer berechnet. €"
    for name in ("TotalTax", "SubTotal"):
        del result["documents"][0]["fields"][name]
    invoice = normalize(AzureExtractor(lambda _: result, tmp_path).extract(b"x"))
    assert (invoice.vat_rate, invoice.vat_amount, invoice.net) == (D(0), D(0), invoice.gross)


def test_unusable_answers_and_missing_key_raise(tmp_path: Path) -> None:
    for count in (0, 2):
        result = answer()
        result["documents"] *= count
        with pytest.raises(ReadError):
            AzureExtractor(lambda _, r=result: r, tmp_path).extract(b"x")  # type: ignore[misc]
    with pytest.raises(ReadError, match="no Azure key"):
        AzureExtractor(None, tmp_path).extract(b"x")
    assert slim(answer())["pages"] == 1


def test_recorded_answers_give_no_false_approval_and_miss_no_planted_error() -> None:
    results = Pipeline(load_config(), LocalOrders(ROOT / "fixtures/sap/local.json"), AzureExtractor()).run(INBOX)
    approved = {r.file for r in results if r.decision == Decision.AUTO_APPROVE}
    clean = {f for f, t in TRUTHS.items() if t["expected"]["decision"] == "auto_approve"}
    assert approved <= clean and len(approved) >= 115
    for r in results:
        assert set(TRUTHS[r.file]["expected"]["codes"]) <= set(r.codes), r.file
        assert "PROCESSING_ERROR" not in r.codes, r.file
