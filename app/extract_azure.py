"""Read PDF scans with Azure Document Intelligence (prebuilt-invoice), or from recorded answers."""

import hashlib
import io
import json
import logging
import re
from collections.abc import Callable
from pathlib import Path
from typing import Any

from azure.ai.documentintelligence import DocumentIntelligenceClient
from azure.core.credentials import AzureKeyCredential

from app.config import ROOT, secret
from app.models import RawInvoice, ReadError

FIXTURES = ROOT / "fixtures/azure"
Answer = dict[str, Any]  # {"pages": 1, "content": "full text", "fields": {...}}

FIELDS = {
    "supplier_name": "VendorName", "supplier_address": "VendorAddress", "buyer_name": "CustomerName",
    "buyer_address": "CustomerAddress", "invoice_number": "InvoiceId", "invoice_date": "InvoiceDate",
    "po_number": "PurchaseOrder", "net": "SubTotal", "vat_amount": "TotalTax", "gross": "InvoiceTotal",
}  # fmt: skip
LINE = {"material": "ProductCode", "description": "Description", "quantity": "Quantity", "unit_price": "UnitPrice",
        "total": "Amount"}  # fmt: skip
# German details the model has no field for, taken from its full text
DELIVERY = re.compile(r"(?:Lieferdatum|Leistungsdatum|Tag der Lieferung)\W+(\d{1,2}\.\d{1,2}\.\d{4})")
VAT_RATE = re.compile(r"Umsatzsteuer\s+(\d{1,2}(?:,\d+)?)\s*%")
SMALL_BUSINESS = re.compile(r"[^\n.]*§\s*19\s+UStG[^\n.]*\.?")


def live() -> Callable[[bytes], Answer]:
    logging.getLogger("azure").setLevel(logging.WARNING)
    client = DocumentIntelligenceClient(secret("AZURE_DI_ENDPOINT"), AzureKeyCredential(secret("AZURE_DI_KEY")))

    def analyze(pdf: bytes) -> Answer:
        poller = client.begin_analyze_document("prebuilt-invoice", io.BytesIO(pdf), locale="de-DE", polling_interval=2)
        result: Answer = poller.result(timeout=120).as_dict()
        return result

    return analyze


def slim(result: Answer) -> Answer:
    """Keep the text and confidence of every field; word positions would make the fixtures 20 times larger."""

    def field(value: Any) -> Any:
        if "valueArray" in value:
            return [field(item) for item in value["valueArray"]]
        if "valueObject" in value:
            return {name: field(item) for name, item in value["valueObject"].items()}
        return {"content": value.get("content"), "confidence": value.get("confidence")}

    documents = result.get("documents") or []
    fields = {name: field(value) for name, value in documents[0]["fields"].items()} if len(documents) == 1 else {}
    return {"pages": len(result["pages"]), "content": result["content"], "fields": fields}


def fixture(pdf: bytes, folder: Path = FIXTURES) -> Path:
    return folder / f"{hashlib.sha256(pdf).hexdigest()}.json"


class AzureExtractor:
    """Recorded answer if there is one, otherwise the service. Without either, the invoice goes to review."""

    def __init__(self, analyze: Callable[[bytes], Answer] | None = None, folder: Path = FIXTURES) -> None:
        self.analyze, self.folder = analyze, folder

    def extract(self, pdf: bytes) -> RawInvoice:
        path = fixture(pdf, self.folder)
        if path.exists():
            return to_raw(json.loads(path.read_text(encoding="utf-8")))
        if self.analyze is None:
            raise ReadError("No recorded answer for this scan and no Azure key is set")
        return to_raw(slim(self.analyze(pdf)))


def to_raw(answer: Answer) -> RawInvoice:
    """Amounts are taken from the printed text (`content`), never from the parsed float the service adds."""
    found, text = answer["fields"], answer["content"]
    if not found:
        raise ReadError("Azure found no invoice, or more than one, in this file")

    def content(source: Answer, name: str) -> str | None:
        return (source.get(name) or {}).get("content")

    fields: dict[str, str | None] = {
        name: (content(found, azure) or "").replace("\n", ", ") for name, azure in FIELDS.items()
    }
    confidence = {name: found[azure].get("confidence") or 0.0 for name, azure in FIELDS.items() if azure in found}

    tax_id = re.sub(r"\s", "", content(found, "VendorTaxId") or "")
    tax_field = "vat_id" if re.match(r"[A-Z]{2}", tax_id) else "tax_number"
    fields[tax_field] = tax_id
    confidence[tax_field] = (found.get("VendorTaxId") or {}).get("confidence") or 0.0

    delivery, rate, note = DELIVERY.search(text), VAT_RATE.search(text), SMALL_BUSINESS.search(text)
    fields["delivery_date"] = delivery[1] if delivery else None
    fields["vat_rate"] = rate[1] if rate else None
    fields["exemption_note"] = note[0].strip() if note else None
    if note and not rate and not fields["vat_amount"]:  # small business: no VAT line is printed at all
        fields["vat_rate"], fields["vat_amount"], fields["net"] = "0", "0,00", fields["net"] or fields["gross"]
        confidence["vat_amount"] = confidence["net"] = confidence.get("gross", 0.0)
    fields["currency"] = "EUR" if re.search(r"€|\bEUR\b", text) and not re.search(r"\$|\bUSD\b|\bCHF\b", text) else None

    lines, scores = [], []
    for item in found.get("Items") or []:
        lines.append({name: content(item, azure) for name, azure in LINE.items()})
        scores += [
            item[azure].get("confidence") or 0.0 for azure in ("Quantity", "UnitPrice", "Amount") if azure in item
        ]
    confidence["lines"] = min(scores, default=0.0)
    return RawInvoice(fields, lines, confidence, german=True)
