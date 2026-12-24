"""Runs one invoice at a time through reading, checks, matching and decision. Any failure means review."""

import logging
from collections.abc import Callable
from decimal import Decimal
from pathlib import Path
from time import perf_counter

from app.checks import check_confidence, check_duplicate, check_mandatory, check_totals, check_vat
from app.config import Config
from app.datev import check_booking
from app.decide import decide
from app.einvoice import read_einvoice
from app.ingest import load, route
from app.match import Billed, Match, match_order
from app.models import APPROVED, Code, Decision, Extractor, Finding, Invoice, ReadError, Result
from app.normalize import normalize
from app.sap import OrderSource

log = logging.getLogger("invoicematch")


class Pipeline:
    def __init__(self, config: Config, orders: OrderSource, extractor: Extractor | None = None) -> None:
        self.config, self.orders, self.extractor = config, orders, extractor
        self.hashes: dict[str, str] = {}
        self.seen: list[tuple[str, Invoice]] = []
        self.unread: dict[str, str] = {}  # files whose content is unknown, so later duplicates of them are too
        self.billed: Billed = {}

    def restore(self, history: list[Result]) -> None:
        """Continue where earlier runs and reviewers stopped. Files nobody could read yet may be tried again."""
        for result in history:
            if result.invoice is None and result.decision is Decision.REVIEW:
                self.unread[result.key] = result.file
                continue
            self.hashes[result.key] = result.file
            if result.invoice:
                name = f"{result.file} ({result.decision})" if result.decision is Decision.REJECTED else result.file
                self._remember(result.invoice, result, name)

    def run(self, inbox: Path, record: Callable[[Path, Result], None] = lambda path, result: None) -> list[Result]:
        results = []
        for path in sorted(p for p in inbox.iterdir() if p.suffix.lower() in (".pdf", ".xml")):
            results.append(self.process(path))
            record(path, results[-1])
        return results

    def process(self, path: Path) -> Result:
        start, result = perf_counter(), Result(path.name, Decision.REVIEW)
        try:
            self._process(path, result)
        except Exception as error:
            log.warning("%s: %s", path.name, error, exc_info=not isinstance(error, ReadError))
            message = str(error) if isinstance(error, ReadError) else f"Unexpected {type(error).__name__}"
            result.decision = Decision.REVIEW
            result.findings.append(Finding(code=Code.PROCESSING_ERROR, message=message))
            self.unread[result.key] = path.name
        result.seconds = perf_counter() - start
        log.info("%s: %s %s (%.2f s)", path.name, result.decision, result.codes, result.seconds)
        return result

    def _process(self, path: Path, result: Result) -> None:
        document = load(path, self.config.max_file_mb)
        result.sha256 = document.sha256
        if document.sha256 in self.hashes:
            result.decision = Decision.SKIPPED
            log.info("%s is the same file as %s", path.name, self.hashes[document.sha256])
            return
        self.hashes[document.sha256] = path.name
        self.unread.pop(document.sha256, None)

        result.channel, data = route(document, self.config.max_file_mb)
        if result.channel == "scan":
            if self.extractor is None:
                raise ReadError("No reader for PDF scans is configured")
            raw = self.extractor.extract(data)
        else:
            raw = read_einvoice(data)
        result.invoice = normalize(raw)
        self.evaluate(result.invoice, result)

    def evaluate(self, invoice: Invoice, result: Result) -> None:
        config, found = self.config, dict[str, list[Finding] | None]()

        def attempt[T](name: str, check: Callable[[], T]) -> T | None:
            try:
                return check()
            except Exception:
                log.exception("%s: check '%s' failed", result.file, name)
                return None

        found["mandatory"] = attempt("mandatory", lambda: check_mandatory(invoice, config))
        found["confidence"] = attempt("confidence", lambda: check_confidence(invoice, config))
        found["vat"] = attempt("vat", lambda: check_vat(invoice, config))
        found["totals"] = attempt("totals", lambda: check_totals(invoice, config))
        found["duplicate"] = attempt(
            "duplicate", lambda: check_duplicate(invoice, self.seen, list(self.unread.values()), config)
        )
        # a duplicate always bills its order twice; reporting that as well would only repeat the reason
        billed = {} if any(f.code is Code.DUPLICATE for f in found["duplicate"] or []) else self.billed
        match: Match | None = attempt("order", lambda: match_order(invoice, self.orders, billed, config))
        found["order"] = match.findings if match else None
        result.supplier_id = match.supplier_id if match else None
        found["booking"] = attempt("booking", lambda: check_booking(result.supplier_id))

        result.quantities = match.quantities if match else {}
        result.decision, result.findings = decide(found)
        self._remember(invoice, result, result.file)

    def _remember(self, invoice: Invoice, result: Result, name: str) -> None:
        self.seen.append((name, invoice))
        if not invoice.invoice_number and invoice.gross is None and result.decision is Decision.REVIEW:
            self.unread[result.key] = name
        if result.decision in APPROVED:
            for key, quantity in result.quantities.items():
                self.billed[key] = self.billed.get(key, Decimal(0)) + quantity
