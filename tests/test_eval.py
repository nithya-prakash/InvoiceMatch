"""The published numbers must be the ones the code produces."""

import json

from run_eval import RESULTS, evaluate


def test_saved_results_are_current_and_free_of_false_approvals() -> None:
    saved, now = json.loads(RESULTS.read_text("utf-8")), json.loads(json.dumps(evaluate()))
    assert now["false_approvals"]["correct"] == 0
    for report in (saved, now):
        report.pop("median_seconds_per_invoice_without_service_calls")
    assert saved == now
