"""Everything around the pipeline that lasts: runs, reviewer decisions and the output files."""

from dataclasses import replace
from datetime import datetime
from pathlib import Path

from app.audit import AuditLog
from app.config import Config
from app.datev import booking_problem, write_datev
from app.excel import write_report
from app.models import APPROVED, Decision, Extractor, Result
from app.pipeline import Pipeline
from app.sap import OrderSource


class ReviewError(Exception):
    """The decision was not accepted; the message tells the reviewer why."""


class Desk:
    def __init__(self, folder: Path, config: Config, orders: OrderSource, extractor: Extractor | None = None) -> None:
        self.folder, self.config, self.orders, self.extractor = folder, config, orders, extractor
        self.log = AuditLog(folder)

    def run(self, inbox: Path) -> list[Result]:
        pipeline = Pipeline(self.config, self.orders, self.extractor)
        pipeline.restore(self.log.results())

        def record(path: Path, result: Result) -> None:
            self.log.store(path, result)
            self.log.append(result)

        results = pipeline.run(inbox, record)
        self.export()
        return results

    def report(self) -> None:
        write_report(self.log.results(), self.folder / "report.xlsx")

    def export(self) -> list[Path]:
        """Book every approved invoice exactly once: a new numbered export holds only what no earlier one had.

        Finished files are never written again, so importing each file once cannot book an invoice twice."""
        results, files = self.log.results(), list[Path]()
        batch = 1 + max((r.batch for r in results), default=0)
        booked = [replace(r, batch=batch) for r in results if r.decision in APPROVED and not r.batch]
        if booked:
            now = datetime.now()
            self.log.append(*booked, event="exported", first=lambda: files.extend(
                write_datev(booked, self.folder, self.config.datev, now, batch)))  # fmt: skip
        self.report()
        return files

    def open(self, key: str) -> Result:
        """One invoice. While it waits for a decision its checks are run again on what is known now."""
        results = self.log.results()
        result = next((r for r in results if r.key == key), None)
        if result is None:
            raise ReviewError("This invoice is not in the log")
        if result.decision is not Decision.REVIEW or result.invoice is None:
            return result
        pipeline = Pipeline(self.config, self.orders)
        pipeline.restore([r for r in results if r is not result])
        fresh = replace(result, findings=[])
        pipeline.evaluate(result.invoice, fresh)
        fresh.decision = Decision.REVIEW  # once in the queue, only a person approves
        return fresh

    def decide(self, shown: Result, approve: bool, comment: str, reviewer: str) -> Result:
        """`shown` is what the reviewer saw. If anything about it is different now, they have to look again."""
        comment, reviewer = comment.strip(), reviewer.strip()
        if not comment or not reviewer:
            raise ReviewError("Name and comment are required")
        now = self.open(shown.key)
        if now.decision is not Decision.REVIEW:
            raise ReviewError(f"This invoice was already decided: {now.decision.value}")
        if now.findings != shown.findings:
            raise ReviewError("The findings have changed, please open the invoice again")
        if approve and (problem := booking_problem(now, self.config.datev)):
            raise ReviewError(f"Cannot be booked: {problem}")
        decision = Decision.APPROVED if approve else Decision.REJECTED
        decided = replace(now, decision=decision, comment=comment, reviewer=reviewer)
        self.log.append(decided)
        self.report()
        return decided
