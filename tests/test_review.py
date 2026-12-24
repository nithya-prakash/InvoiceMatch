"""Audit log, memory between runs and reviewer decisions."""

import shutil
import sqlite3
from pathlib import Path

import pytest
from conftest import INBOX, TRUTHS, TruthExtractor

from app.audit import AuditError, AuditLog
from app.config import ROOT, load_config
from app.desk import Desk, ReviewError
from app.models import Decision, RawInvoice, ReadError, Result
from app.review import build, comparison, fields, preview, queue, reasons
from app.sap import LocalOrders


class Down:
    def extract(self, pdf: bytes) -> RawInvoice:
        raise ReadError("service is down")


def planted(code: str, channel: str = "digital") -> str:
    return next(f for f, t in TRUTHS.items() if t["expected"]["codes"] == [code] and t["channel"] == channel)


def desk(folder: Path) -> Desk:
    return Desk(folder / "out", load_config(), LocalOrders(ROOT / "fixtures/sap/local.json"), TruthExtractor())


def inbox(folder: Path, *names: str) -> Path:
    target = folder / "in"
    target.mkdir(exist_ok=True)
    for name in names:
        shutil.copy(INBOX / name, target)
    return target


def bookings(d: Desk) -> int:
    return sum(len(p.read_bytes().splitlines()) - 2 for p in d.folder.glob("EXTF*.csv"))


def only(d: Desk, decision: Decision = Decision.REVIEW) -> Result:
    [result] = [r for r in d.log.results() if r.decision is decision]
    return d.open(result.key)


def test_a_second_run_skips_known_files_and_keeps_the_outputs(tmp_path: Path) -> None:
    d = desk(tmp_path)
    first = d.run(INBOX)
    booked = bookings(d)
    again = desk(tmp_path).run(INBOX)
    assert booked == 120 and bookings(d) == 120 and len(d.log.results()) == 200
    assert {r.decision for r in again} == {Decision.SKIPPED}
    assert [r.findings for r in d.log.results()] == [r.findings for r in first]
    for r in first:
        assert d.log.original(r).read_bytes() == (INBOX / r.file).read_bytes()


def test_duplicates_and_part_deliveries_are_remembered_between_runs(tmp_path: Path) -> None:
    whole = {r.file: (r.decision, r.codes) for r in desk(tmp_path / "whole").run(INBOX)}
    names = sorted(TRUTHS)
    split: dict[str, tuple[Decision, list[str]]] = {}
    for part in (names[:70], names[70:140], names[140:]):  # a new process every time
        folder = tmp_path / part[0]
        folder.mkdir()
        split |= {r.file: (r.decision, r.codes) for r in desk(tmp_path).run(inbox(folder, *part))}
    assert split == whole


@pytest.mark.parametrize(
    "tamper",
    ["UPDATE log SET data = replace(data, 'review', 'approved') WHERE id = 2", "DELETE FROM log WHERE id = 2",
     "UPDATE log SET time = '2020-01-01' WHERE id = 1"],
)  # fmt: skip
def test_the_log_is_append_only_and_shows_tampering(tamper: str, tmp_path: Path) -> None:
    d = desk(tmp_path)
    d.run(inbox(tmp_path, *sorted(TRUTHS)[:4]))
    with sqlite3.connect(d.log.path) as db, pytest.raises(sqlite3.DatabaseError, match="append-only"):
        db.execute(tamper)
    with sqlite3.connect(d.log.path) as db:  # someone with full access to the file removes the triggers first
        db.executescript("DROP TRIGGER no_update; DROP TRIGGER no_delete;")
        db.execute(tamper)
    with pytest.raises(AuditError, match="changed at entry"):
        d.log.results()
    with pytest.raises(AuditError):
        desk(tmp_path).run(tmp_path / "in")


def test_every_invoice_is_exported_once_and_finished_files_never_change(tmp_path: Path) -> None:
    d = desk(tmp_path)
    d.run(INBOX)
    before = {p: p.read_bytes() for p in d.folder.glob("EXTF*.csv")}
    waiting = d.open(next(r.key for r in d.log.results() if r.codes == ["PRICE_VARIANCE"]))
    d.decide(waiting, True, "New price agreed", "Erika Muster")
    [new] = d.export()
    assert d.export() == [] and desk(tmp_path).export() == []  # nothing is left to book
    assert new not in before and all(p.read_bytes() == data for p, data in before.items())
    rows = [row for p in d.folder.glob("EXTF*.csv") for row in p.read_bytes().splitlines()[2:]]
    assert len(rows) == len(set(rows)) == 121


def test_a_failed_export_is_not_logged_and_can_be_repeated(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    d = desk(tmp_path)
    d.run(inbox(tmp_path, planted("PRICE_VARIANCE")))
    d.decide(only(d), True, "ok", "Erika Muster")

    def full(*_: object) -> None:
        raise OSError("disk full")

    with monkeypatch.context() as patch, pytest.raises(OSError, match="disk full"):
        patch.setattr("app.datev.write_atomic", full)
        d.export()
    assert only(d, Decision.APPROVED).batch == 0
    assert len(d.export()) == 1 and bookings(d) == 1


def test_a_shortened_log_does_not_match_its_checkpoint(tmp_path: Path) -> None:
    d = desk(tmp_path)
    d.run(inbox(tmp_path, *sorted(TRUTHS)[:4]))
    with sqlite3.connect(d.log.path) as db:
        db.executescript("DROP TRIGGER no_update; DROP TRIGGER no_delete;")
        db.execute("DELETE FROM log WHERE id = (SELECT max(id) FROM log)")
    with pytest.raises(AuditError, match="checkpoint"):
        d.log.results()
    d.log.checkpoint.unlink()
    with pytest.raises(AuditError, match="checkpoint"):
        d.log.results()


def test_approval_books_the_invoice_and_is_logged(tmp_path: Path) -> None:
    d = desk(tmp_path)
    d.run(inbox(tmp_path, planted("PRICE_VARIANCE")))
    shown = only(d)
    assert bookings(d) == 0
    for comment, name in (("", "Erika"), ("  ", "Erika"), ("fine", " ")):
        with pytest.raises(ReviewError, match="required"):
            d.decide(shown, True, comment, name)
    d.decide(shown, True, "New price agreed", "Erika Muster")
    assert len(d.export()) == 1 and bookings(d) == 1
    result = only(desk(tmp_path), Decision.APPROVED)
    assert (result.comment, result.reviewer) == ("New price agreed", "Erika Muster")
    with pytest.raises(ReviewError, match="already decided"):
        d.decide(shown, False, "again", "Erika Muster")


def test_rejected_and_unbookable_invoices_never_reach_datev(tmp_path: Path) -> None:
    d = desk(tmp_path)
    d.run(inbox(tmp_path, planted("QTY_OVER")))
    d.decide(only(d), False, "Too many", "Erika Muster")
    broken = tmp_path / "in" / "broken.xml"
    broken.write_text("<Invoice>")
    d.run(tmp_path / "in")
    with pytest.raises(ReviewError, match="could not be read"):
        d.decide(only(d), True, "ok", "Erika Muster")
    assert d.export() == []
    assert bookings(d) == 0


def test_a_decision_on_outdated_findings_is_refused(tmp_path: Path) -> None:
    """The reviewer saw no finding, but the invoice is a duplicate of one that is in the log now."""
    d = desk(tmp_path)
    copy = next(f for f, t in TRUTHS.items() if t["expected"]["codes"] == ["DUPLICATE"])
    d.run(inbox(tmp_path, copy))  # its original is not known yet
    [first] = d.log.results()
    assert first.invoice
    waiting = Result("x", Decision.REVIEW, sha256="x", invoice=first.invoice.model_copy(update={"delivery_date": None}))
    d.log.append(waiting)
    shown = d.open("x")
    assert "DUPLICATE" in shown.codes
    outdated = Result(**{**vars(shown), "findings": []})
    with pytest.raises(ReviewError, match="findings have changed"):
        d.decide(outdated, True, "ok", "Erika Muster")


def test_two_writers_cannot_decide_on_the_same_state(tmp_path: Path) -> None:
    one, two = AuditLog(tmp_path), AuditLog(tmp_path)
    one.append(Result("a", Decision.REVIEW, sha256="a"))
    with pytest.raises(AuditError, match="someone else"):
        two.append(Result("a", Decision.APPROVED, sha256="a"))


def test_unread_files_block_approvals_until_read_or_rejected(tmp_path: Path) -> None:
    scan = next(f for f, t in TRUTHS.items() if t["channel"] == "scan" and not t["planted_error"])
    other = next(f for f, t in TRUTHS.items() if t["channel"] == "digital" and not t["planted_error"] and f > scan)
    d = desk(tmp_path)
    d.extractor = Down()
    assert d.run(inbox(tmp_path, scan))[0].codes == ["PROCESSING_ERROR"]
    second = tmp_path / "second"
    second.mkdir()
    assert desk(tmp_path).run(inbox(second, other))[0].codes == ["PROCESSING_ERROR"]  # may be a duplicate of the scan
    assert desk(tmp_path).run(tmp_path / "in")[0].decision is Decision.AUTO_APPROVE  # tried again, readable now
    assert only(desk(tmp_path)).findings == []  # but it stays in the queue for a person


def test_the_screen_marks_differences_and_escapes_invoice_text(tmp_path: Path) -> None:
    d = desk(tmp_path)
    d.run(inbox(tmp_path, planted("PRICE_VARIANCE"), planted("NO_PO"), planted("MISSING_MANDATORY_FIELD", "scan")))
    assert len(queue(d, "review", "All", "")) == 3 and queue(d, "approved", "All", "") == []
    [[key, *_]] = queue(d, "All", "PRICE_VARIANCE", "")
    result = d.open(next(r.key for r in d.log.results() if r.key.startswith(key)))
    assert comparison(d, result).count('class="bad"') == 1 and preview(d, result).startswith("<img")
    assert result.invoice
    result.invoice.supplier_name = result.invoice.lines[0].description = result.findings[0].message = "<script>x"
    assert "<script" not in fields(result) + comparison(d, result) + reasons(result)
    build(d)
