"""The generator at larger scale: the same mix, a ground truth that still holds, and the scale run itself."""

import json
from collections import Counter
from pathlib import Path

import make_invoices
import scale_eval
from conftest import TRUTHS
from test_dataset import SAP, index, problems


def test_scale_one_reproduces_the_committed_set() -> None:
    generator = make_invoices.Generator()
    invoices = generator.scenarios()
    assert {inv.file: json.loads(json.dumps(make_invoices.truth(inv))) for inv in invoices} == TRUTHS
    assert (generator.orders, generator.receipts) == (SAP["A_PurchaseOrder"], SAP["A_MaterialDocumentItem"])


def test_scaled_set_keeps_its_ground_truth() -> None:
    generator = make_invoices.Generator()
    truths = [make_invoices.truth(inv) for inv in generator.scenarios(3, paper=False)]
    sap = index({"A_Supplier": SAP["A_Supplier"], "A_PurchaseOrder": generator.orders,
                 "A_MaterialDocumentItem": generator.receipts})  # fmt: skip
    assert len(truths) == 600
    assert {t["channel"] for t in truths} == set(make_invoices.E_CHANNELS)
    assert Counter(c for t in truths for c in t["expected"]["codes"]) == {
        "PRICE_VARIANCE": 36, "QTY_OVER": 36, "NO_PO": 54, "VAT_MISMATCH": 30, "DUPLICATE": 36,
        "TOTAL_MISMATCH": 18, "MISSING_MANDATORY_FIELD": 18, "SUPPLIER_MISMATCH": 12}  # fmt: skip
    for i, truth in enumerate(truths):  # judged from the printed fields alone, not by the generator
        assert problems(truth, truths[:i], sap) == set(truth["expected"]["codes"]), truth["file"]
    copies = [t for t in truths if (t["planted_error"] or {}).get("variant") == "same_number"]
    numbers = Counter((t["fields"]["supplier_name"], t["fields"]["invoice_number"]) for t in truths)
    assert sum(n - 1 for n in numbers.values()) == len(copies) == 18  # only planted copies share a number


def test_scale_run_has_no_false_approvals(tmp_path: Path) -> None:
    report = scale_eval.run(tmp_path, 1, desk=False)
    assert report["invoices"] == 200
    assert report["false_approvals"]["correct"] == 0
    assert report["invoices_per_second"] > 0
