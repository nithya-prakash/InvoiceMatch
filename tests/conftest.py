"""Shared helpers. Scans are 'read' from the ground truth, written the way a German invoice prints them."""

import hashlib
import json
import re
from collections import Counter
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from app.config import ROOT, load_config
from app.models import Decision, Invoice, RawInvoice, Result
from app.normalize import normalize
from app.pipeline import Pipeline
from app.sap import LocalOrders

INBOX = ROOT / "data/inbox"
TRUTHS: dict[str, Any] = {
    t["file"]: t for t in (json.loads(p.read_text("utf-8")) for p in sorted((ROOT / "data/truth").glob("*.json")))
}
_ORDERS = Counter(t["fields"]["po_number"] for t in TRUTHS.values())
CLEAN_XML = next(  # not a part delivery
    f for f, t in TRUTHS.items()
    if t["channel"] == "xrechnung_cii" and not t["planted_error"] and _ORDERS[t["fields"]["po_number"]] == 1
)  # fmt: skip


def german(value: str | None) -> str | None:
    if value and re.fullmatch(r"\d{4}-\d\d-\d\d", value):
        return ".".join(reversed(value.split("-")))
    return re.sub(r"(?<=\d)(?=(\d{3})+(,|$))", ".", value.replace(".", ",")) if value else value


def raw_from_truth(truth: dict[str, Any]) -> RawInvoice:
    converted = {"invoice_date", "delivery_date", "net", "vat_rate", "vat_amount", "gross"}
    fields = {k: german(v) if k in converted else v for k, v in truth["fields"].items() if k != "lines"}
    lines = [{k: german(v) if k in ("quantity", "unit_price") else v for k, v in line.items()}
             for line in truth["fields"]["lines"]]  # fmt: skip
    return RawInvoice(fields | {"currency": "EUR"}, lines, dict.fromkeys([*fields, "lines"], 0.99), german=True)


class TruthExtractor:
    """Perfect stand-in for the PDF reader, so these tests measure the rules and not the OCR."""

    def __init__(self) -> None:
        self.known = {hashlib.sha256((INBOX / f).read_bytes()).digest(): t for f, t in TRUTHS.items()}

    def extract(self, pdf: bytes) -> RawInvoice:
        return raw_from_truth(self.known[hashlib.sha256(pdf).digest()])


@pytest.fixture
def pipeline() -> Pipeline:
    return Pipeline(load_config(), LocalOrders(ROOT / "fixtures/sap/local.json"), TruthExtractor())


@pytest.fixture
def clean() -> Invoice:
    return normalize(raw_from_truth(TRUTHS[CLEAN_XML]))


@pytest.fixture
def judge(pipeline: Pipeline, clean: Invoice) -> Callable[..., Result]:
    """Evaluate the clean invoice with some fields changed; `keep` remembers the invoices before it."""

    def run(keep: bool = False, **changes: Any) -> Result:
        if not keep:
            pipeline.seen.clear()
            pipeline.billed.clear()
        result = Result("test", Decision.REVIEW)
        pipeline.evaluate(clean.model_copy(update=changes, deep=True), result)
        return result

    return run


@pytest.fixture
def xml_file(tmp_path: Path) -> Callable[..., Path]:
    """The clean e-invoice with text replacements, as a new file."""

    def write(*replacements: tuple[str, str], name: str = "invoice.xml") -> Path:
        text = (INBOX / CLEAN_XML).read_text("utf-8")
        for old, new in replacements:
            assert old in text
            text = text.replace(old, new)
        path = tmp_path / name
        path.write_text(text, "utf-8")
        return path

    return write
