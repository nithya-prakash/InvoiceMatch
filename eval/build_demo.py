"""Build the static demo page's data: run the pipeline on data/inbox with the recorded Azure answers and
write site/data.json plus a first-page image of every PDF. Usage: uv run python eval/build_demo.py [out]"""

import json
import shutil
import sys
from decimal import Decimal
from pathlib import Path
from typing import Any

import pypdfium2 as pdfium

from app.config import ROOT, load_config
from app.extract_azure import AzureExtractor
from app.models import APPROVED, Result
from app.pipeline import Pipeline
from app.sap import LocalOrders

INBOX = ROOT / "data/inbox"
TRUTH = ROOT / "data/truth"
PAGE = ROOT / "docs/demo/index.html"
FIELDS = ("supplier_name", "vat_id", "tax_number", "invoice_number", "invoice_date", "delivery_date", "po_number",
          "net", "vat_rate", "vat_amount", "gross", "currency")  # fmt: skip


def _text(value: object) -> str | None:
    return None if value is None else str(value)


def _image(pdf: Path, out: Path) -> str:
    page = pdfium.PdfDocument(pdf)[0]
    page.render(scale=1.1).to_pil().convert("RGB").save(out / "img" / f"{pdf.stem}.jpg", quality=65, optimize=True)
    return f"img/{pdf.stem}.jpg"


def _entry(result: Result, orders: LocalOrders, truth: dict[str, Any], out: Path) -> dict[str, Any]:
    invoice = result.invoice
    entry: dict[str, Any] = {
        "id": Path(result.file).stem,
        "file": result.file,
        "channel": truth["channel"],
        "decision": result.decision.value,
        "codes": result.codes,
        "expected": truth["expected"],
        "planted": truth["planted_error"],
        "findings": [{"code": f.code.value, "message": f.message, "line": f.line} for f in result.findings],
        "fields": {name: _text(getattr(invoice, name)) for name in FIELDS} if invoice else {},
        "lines": [{k: _text(v) for k, v in line.model_dump().items()} for line in invoice.lines] if invoice else [],
        "order": None,
        "image": _image(INBOX / result.file, out) if result.file.endswith(".pdf") else None,
    }
    order = orders.order(invoice.po_number) if invoice and invoice.po_number else None
    if order:
        received = orders.received(order.number) or {}
        entry["order"] = {"number": order.number, "items": [
            {"material": i.material, "description": i.description, "ordered": str(i.quantity),
             "received": str(received.get(i.number, Decimal(0))), "unit_price": str(i.unit_price)}
            for i in order.items]}  # fmt: skip
    return entry


def main(out: Path) -> None:
    shutil.rmtree(out, ignore_errors=True)
    (out / "img").mkdir(parents=True)
    orders = LocalOrders(ROOT / "fixtures/sap/local.json")
    results = Pipeline(load_config(), orders, AzureExtractor()).run(INBOX)
    truths = {path.stem: json.loads(path.read_text("utf-8")) for path in TRUTH.glob("*.json")}
    entries = [_entry(r, orders, truths[Path(r.file).stem], out) for r in sorted(results, key=lambda r: r.file)]
    faulty = [e for e in entries if e["planted"]]
    clean = [e for e in entries if not e["planted"]]
    approved = {d.value for d in APPROVED}
    summary = {
        "invoices": len(entries),
        "faulty": len(faulty),
        "false_approvals": sum(e["decision"] in approved for e in faulty),
        "clean": len(clean),
        "clean_approved": sum(e["decision"] in approved for e in clean),
        "exact": sum(
            e["decision"] == e["expected"]["decision"] and e["codes"] == sorted(e["expected"]["codes"]) for e in entries
        ),
    }
    (out / "data.json").write_text(json.dumps({"summary": summary, "invoices": entries}, ensure_ascii=False), "utf-8")
    shutil.copy(PAGE, out / "index.html")
    print(json.dumps(summary))


if __name__ == "__main__":
    main(Path(sys.argv[1]) if len(sys.argv) > 1 else ROOT / "site")
