"""Command line: invoicematch run data/inbox | invoicematch review | invoicematch eval"""

import argparse
import logging
import os
import runpy
from collections import Counter
from pathlib import Path

from app.audit import AuditError
from app.config import ROOT, load_config
from app.desk import Desk
from app.extract_azure import AzureExtractor, live
from app.sap import LocalOrders
from app.sap_sandbox import SandboxOrders


def _desk(output: Path, sap: str) -> Desk:
    orders = SandboxOrders.live() if sap == "sandbox" else LocalOrders(ROOT / "fixtures/sap/local.json")
    try:
        analyze = live()
    except RuntimeError:  # no key: recorded answers only
        analyze = None
    return Desk(output, load_config(), orders, AzureExtractor(analyze))


def run(args: argparse.Namespace) -> None:
    desk = _desk(args.output, args.sap)
    results = desk.run(args.inbox)
    for decision, count in Counter(r.decision for r in results).items():
        print(f"{decision:13} {count}")
    for code, count in Counter(code for r in results for code in r.codes).most_common():
        print(f"  {code:24} {count}")
    print(f"Written to {args.output}: new DATEV files, report.xlsx and audit.db (last hash {desk.log.head[:16]})")


def review(args: argparse.Namespace) -> None:
    os.environ.setdefault("GRADIO_ANALYTICS_ENABLED", "False")
    from app.review import launch  # Gradio is slow to import and only needed here

    print("Local demonstration: there is no login, and the reviewer name is not verified.")
    launch(_desk(args.output, args.sap), args.port)


def main() -> None:
    parser = argparse.ArgumentParser(prog="invoicematch")
    parser.add_argument("-v", "--verbose", action="store_true", help="log every invoice")
    shared = argparse.ArgumentParser(add_help=False)
    shared.add_argument("--output", type=Path, default=Path("output"))
    shared.add_argument("--sap", choices=["local", "sandbox"], default="local", help="where purchase orders come from")
    commands = parser.add_subparsers(required=True)
    command = commands.add_parser("run", parents=[shared], help="process a folder of invoices")
    command.add_argument("inbox", type=Path)
    command.set_defaults(call=run)
    command = commands.add_parser("review", parents=[shared], help="open the review screen")
    command.add_argument("--port", type=int, default=7860)
    command.set_defaults(call=review)
    command = commands.add_parser("eval", help="compare the pipeline with the ground truth")
    command.set_defaults(call=lambda args: runpy.run_path(str(ROOT / "eval/run_eval.py"), run_name="__main__"))
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO if args.verbose else logging.ERROR, format="%(message)s")
    logging.getLogger("pypdf").setLevel(logging.ERROR)
    try:
        args.call(args)
    except AuditError as error:
        parser.exit(1, f"{error}\n")


if __name__ == "__main__":
    main()
