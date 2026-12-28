"""Run the pipeline on a large generated set and measure throughput and false approvals.

    uv run python eval/scale_eval.py --scale 50     # 10,000 e-invoices, about 500 MB in a temporary folder

Above the 200-invoice set every invoice is an e-invoice: Azure answers are recorded for those 200 PDFs only, so
the OCR path is not part of this run. Orders come from the generated SAP file. Writes eval/results/scale.json.
"""

import argparse
import json
import logging
import shutil
import sys
import tempfile
from pathlib import Path
from statistics import median, quantiles
from time import perf_counter
from typing import Any

from app.config import ROOT, load_config
from app.desk import Desk
from app.models import Result
from app.pipeline import Pipeline
from app.sap import LocalOrders

sys.path.insert(0, str(ROOT / "scripts"))
import make_invoices
from run_eval import score

RESULTS = ROOT / "eval/results/scale.json"


def timing(results: list[Result], seconds: float) -> dict[str, Any]:
    times = [r.seconds for r in results]
    tenth = max(1, len(times) // 10)
    return {
        "pipeline_seconds": round(seconds, 1),
        "invoices_per_second": round(len(results) / seconds, 1),
        "median_seconds_per_invoice": round(median(times), 4),
        "p95_seconds_per_invoice": round(quantiles(times, n=20)[-1], 4),
        # the duplicate check compares with every earlier invoice, so late invoices show whether that grows
        "median_seconds_first_tenth": round(median(times[:tenth]), 4),
        "median_seconds_last_tenth": round(median(times[-tenth:]), 4),
    }


def run(root: Path, scale: int, desk: bool) -> dict[str, Any]:
    start = perf_counter()
    make_invoices.main(root, scale, paper=False)
    generated = perf_counter() - start
    truths = {t["file"]: t for t in (json.loads(p.read_text("utf-8")) for p in (root / "data/truth").glob("*.json"))}
    orders = LocalOrders(root / "fixtures/sap/local.json")
    start = perf_counter()
    results = Pipeline(load_config(), orders).run(root / "data/inbox")
    report = {"scale": scale, "generation_seconds": round(generated, 1), **score(results, truths),
              **timing(results, perf_counter() - start)}  # fmt: skip
    if desk:  # the full run: audit log, DATEV files and the Excel report
        start = perf_counter()
        Desk(root / "output", load_config(), orders).run(root / "data/inbox")
        report["desk_seconds_with_audit_datev_excel"] = round(perf_counter() - start, 1)
    return report


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--scale", type=int, default=50, help="times the 200-invoice mix (default 50: 10,000)")
    parser.add_argument("--desk", action="store_true", help="also time the full run with DATEV, Excel and audit")
    parser.add_argument("--keep", type=Path, help="generate into this folder and keep it")
    args = parser.parse_args()
    logging.getLogger("pypdf").setLevel(logging.ERROR)
    logging.getLogger("invoicematch").setLevel(logging.ERROR)
    root = args.keep or Path(tempfile.mkdtemp(prefix="invoicematch-scale-"))
    try:
        report = run(root, args.scale, args.desk)
    finally:
        if not args.keep:
            shutil.rmtree(root, ignore_errors=True)
    RESULTS.write_text(json.dumps(report, indent=2) + "\n", "utf-8")
    for name, value in report.items():
        if isinstance(value, dict) and "correct" not in value:
            print(name, *(f"\n  {k:26}{v['correct']}/{v['total']}" for k, v in value.items()))
        else:
            print(f"{name:42}", f"{value['correct']}/{value['total']}" if isinstance(value, dict) else value)


if __name__ == "__main__":
    main()
