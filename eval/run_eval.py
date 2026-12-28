"""Compare the pipeline with the ground truth, using the recorded service answers. Writes eval/results/results.json."""

import json
import logging
from collections import Counter
from decimal import Decimal
from itertools import zip_longest
from pathlib import Path
from statistics import median
from typing import Any

from app.config import ROOT, load_config
from app.extract_azure import AzureExtractor, fixture
from app.models import Decision, Result
from app.pipeline import Pipeline
from app.sap import LocalOrders

RESULTS = ROOT / "eval/results/results.json"
GROUPS = {"digital": "digital_pdf", "scan": "scanned_pdf"}  # everything else is an e-invoice
NUMBERS = ("net", "vat_rate", "vat_amount", "gross", "quantity", "unit_price")


def _share(hits: int, total: int) -> dict[str, Any]:
    return {"correct": hits, "total": total, "share": round(hits / total, 4) if total else None}


def _same(name: str, read: Any, true: str | None) -> bool:
    """Exact, with no credit for near misses. Numbers are compared by value."""
    if read is None or true is None:
        return read is None and true is None
    return Decimal(read) == Decimal(true) if name in NUMBERS else str(read) == true


def field_accuracy(results: list[Result], truths: dict[str, Any]) -> dict[str, dict[str, Any]]:
    hits, totals = Counter[tuple[str, str]](), Counter[tuple[str, str]]()
    for result in results:
        truth, read = truths[result.file], result.invoice.model_dump() if result.invoice else {"lines": []}
        group = GROUPS.get(truth["channel"], "e_invoice")
        pairs = [(name, read.get(name), true) for name, true in truth["fields"].items() if name != "lines"]
        blank: dict[str, Any] = {}
        for line, true_line in zip_longest(read["lines"], truth["fields"]["lines"], fillvalue=blank):
            names = ("material", "description", "quantity", "unit_price")
            pairs += [(f"line_{name}", line.get(name), true_line.get(name)) for name in names]
        for name, value, true in pairs:
            totals[name, group] += 1
            hits[name, group] += _same(name.removeprefix("line_"), value, true)
    fields = dict.fromkeys(name for name, _ in totals)
    groups = ("e_invoice", *GROUPS.values())
    return {name: {group: _share(hits[name, group], totals[name, group]) for group in groups} for name in fields}


def score(results: list[Result], truths: dict[str, Any]) -> dict[str, Any]:
    """Decisions against the ground truth: false approvals first."""
    expected = {file: truth["expected"] for file, truth in truths.items()}
    clean = {file for file, e in expected.items() if e["decision"] == "auto_approve"}
    approved = {r.file for r in results if r.decision is Decision.AUTO_APPROVE}
    codes = Counter(code for e in expected.values() for code in e["codes"])
    caught = Counter(code for r in results for code in expected[r.file]["codes"] if code in r.codes)
    straight = {}
    for group in ("e_invoice", *GROUPS.values()):
        files = {f for f in clean if GROUPS.get(truths[f]["channel"], "e_invoice") == group}
        straight[group] = _share(len(files & approved), len(files))
    return {
        "invoices": len(results),
        "false_approvals": _share(len(approved - clean), len(truths) - len(clean)),
        "approval_precision": _share(len(approved & clean), len(approved)),
        "clean_invoices_approved": _share(len(approved & clean), len(clean)),
        "clean_invoices_approved_by_type": straight,
        "straight_through_rate": _share(len(approved), len(results)),
        "exact_decision_and_codes": _share(
            sum(r.decision == expected[r.file]["decision"] and r.codes == sorted(expected[r.file]["codes"])
                for r in results), len(results)),
        "recall_by_exception": {code: _share(caught[code], total) for code, total in sorted(codes.items())},
    }  # fmt: skip


def evaluate() -> dict[str, Any]:
    inbox = ROOT / "data/inbox"
    truths = {t["file"]: t for t in (json.loads(p.read_text("utf-8")) for p in (ROOT / "data/truth").glob("*.json"))}
    results = Pipeline(load_config(), LocalOrders(ROOT / "fixtures/sap/local.json"), AzureExtractor()).run(inbox)
    pdfs = [r for r in results if r.channel == "scan"]
    answers = [json.loads(fixture((inbox / r.file).read_bytes()).read_text("utf-8")) for r in pdfs]
    return {
        **score(results, truths),
        "field_accuracy": field_accuracy(results, truths),
        "azure_pages": sum(a["pages"] for a in answers),
        "median_seconds_per_invoice_without_service_calls": round(median(r.seconds for r in results), 4),
    }  # fmt: skip


def main(path: Path = RESULTS) -> None:
    logging.getLogger("pypdf").setLevel(logging.ERROR)
    logging.getLogger("invoicematch").setLevel(logging.ERROR)
    report = evaluate()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(report, indent=2) + "\n", "utf-8")
    for name, value in report.items():
        if name == "field_accuracy":
            print(f"{'field':20} e-invoice  digital PDF  scanned PDF")
            for field, groups in value.items():
                print(f"  {field:18}", *(f"{g['correct']}/{g['total']}".rjust(10) for g in groups.values()))
        elif isinstance(value, dict) and "correct" not in value:
            print(name, *(f"\n  {k:26}{v['correct']}/{v['total']}" for k, v in value.items()))
        else:
            print(f"{name:50}", f"{value['correct']}/{value['total']}" if isinstance(value, dict) else value)


if __name__ == "__main__":
    main()
