"""DATEV and Excel files, checked against the published field rules."""

import csv
import re
from datetime import datetime
from decimal import Decimal
from pathlib import Path

import pytest
from conftest import INBOX, TRUTHS
from openpyxl import load_workbook

from app import files
from app.config import load_config
from app.datev import COLUMNS, write_datev
from app.excel import write_report
from app.models import Decision, Invoice, Result
from app.pipeline import Pipeline

NOW = datetime(2026, 12, 24, 10, 30, 5, 123000)
CLEAN = [t["fields"] for t in TRUTHS.values() if not t["planted_error"]]


def test_datev_files(pipeline: Pipeline, tmp_path: Path) -> None:
    approved = [r for r in pipeline.run(INBOX) if r.decision is Decision.AUTO_APPROVE]
    paths = write_datev(approved, tmp_path, load_config().datev, NOW, 1)
    assert len(COLUMNS) == len(set(COLUMNS)) == 125
    total, count, accounts = Decimal(0), 0, set()
    for path in paths:
        raw = path.read_bytes()
        assert raw.endswith(b"\r\n") and raw.count(b"\n") == raw.count(b"\r\n")
        text = raw.decode("cp1252")
        header, columns, *rows = text.removesuffix("\r\n").split("\r\n")
        month = path.stem[-11:-4].replace("-", "")
        assert re.fullmatch(
            r'"EXTF";700;21;"Buchungsstapel";13;20261224103005123;;"RE";"";"";\d{4,7};\d{1,5};20260101;4;'
            rf'{month}01;{month}\d\d;"[\w./ -]{{0,30}}";"";1;0;0;"EUR";;"";;;"03";;;"";""', header)  # fmt: skip
        assert columns.split(";") == COLUMNS
        for row in rows:
            assert re.match(r'\d{1,10},\d\d;"S";"EUR";;;;(3400|3300|3200);7\d{4};;\d{4};"[\w$&%*+/-]{1,36}";', row)
            cells = dict(zip(COLUMNS, next(csv.reader([row], delimiter=";")), strict=True))
            assert cells["Belegdatum"][2:] == month[4:]
            total += Decimal(cells["Umsatz (ohne Soll/Haben-Kz)"].replace(",", "."))
            accounts.add((cells["Konto"], cells["Buchungstext"]))
            count += 1
    assert (count, total) == (120, sum(Decimal(f["gross"]) for f in CLEAN))
    assert {("3300", "Exempel Fachbuch GmbH"), ("3400", "Probe Bürobedarf GmbH"),
            ("3200", "Erika Beispiel Schilderwerkstatt")} <= accounts  # fmt: skip


def test_datev_escapes_untrusted_text_and_refuses_incomplete_invoices(clean: Invoice, tmp_path: Path) -> None:
    changes = {"invoice_number": 'RE 1;"x"\n', "supplier_name": 'A";"B' + "x" * 80}
    result = Result("a", Decision.AUTO_APPROVE, invoice=clean.model_copy(update=changes), supplier_id="70001")
    [path] = write_datev([result], tmp_path, load_config().datev, NOW, 1)
    row = path.read_bytes().decode("cp1252").split("\r\n")[2]
    cells = dict(zip(COLUMNS, next(csv.reader([row], delimiter=";")), strict=True))
    assert cells["Belegfeld 1"] == "RE-1--x--" and cells["Buchungstext"].startswith('A";"Bx')
    result.supplier_id = None
    with pytest.raises(ValueError, match="no creditor account"):
        write_datev([result], tmp_path, load_config().datev, NOW, 1)


def test_excel_report(pipeline: Pipeline, tmp_path: Path) -> None:
    results = pipeline.run(INBOX)
    assert results[0].invoice
    results[0].invoice.supplier_name = "=1+1"
    write_report(results, tmp_path / "report.xlsx")
    book = load_workbook(tmp_path / "report.xlsx")
    assert book.sheetnames == ["Summary", "Exceptions", "Invoices"]
    summary = {row[0]: row[1:] for row in book["Summary"].values}
    assert summary["Auto-approved"][0] == 120 and summary["Review"][0] == 80
    assert Decimal(str(summary["Auto-approved"][1])) == sum(Decimal(f["gross"]) for f in CLEAN)
    assert dict(book["Exceptions"].values)["NO_PO"] == 18
    assert book["Invoices"].max_row == 201
    assert book["Invoices"]["C2"].data_type == "s"  # text, not a formula


def test_failed_write_keeps_the_old_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = tmp_path / "out.csv"
    files.write_atomic(path, b"old")

    def fail(*_: object) -> None:
        raise OSError("disk full")

    monkeypatch.setattr("app.files.os.replace", fail)
    with pytest.raises(OSError, match="disk full"):
        files.write_atomic(path, b"new")
    assert path.read_bytes() == b"old" and list(tmp_path.iterdir()) == [path]
