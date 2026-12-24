"""The sandbox client against a fake server that speaks the same OData as SAP."""

import json
from decimal import Decimal as D
from pathlib import Path
from typing import Any

import httpx
import pytest
import record_sap
from conftest import INBOX, TRUTHS, TruthExtractor

from app.config import ROOT, load_config
from app.match import match_order
from app.models import Invoice, Line
from app.pipeline import Pipeline
from app.sap_sandbox import FIXTURES, Record, Replay, SandboxOrders

DATA = json.loads((ROOT / "fixtures/sap/local.json").read_text("utf-8"))


def serve(request: httpx.Request) -> httpx.Response:
    """Filter and page the local orders the way OData does."""
    assert request.headers["APIKey"] == "test-key" and request.url.host == "sandbox.api.sap.com"
    params, rows = request.url.params, DATA[request.url.path.rsplit("/", 1)[1]]
    if "$filter" in params:
        name, _, value = params["$filter"].split(" ")
        rows = [row for row in rows if row[name] == value.strip("'")]
    skip = int(params["$skip"])
    return httpx.Response(200, json={"d": {"results": rows[skip : skip + int(params["$top"])]}})


def sandbox(handler: Any = serve) -> SandboxOrders:
    return SandboxOrders(httpx.MockTransport(handler), "test-key", wait=0)


def test_pipeline_gives_the_same_decisions_through_the_sandbox_client() -> None:
    for result in Pipeline(load_config(), sandbox(), TruthExtractor()).run(INBOX):
        expected = TRUTHS[result.file]["expected"]
        assert (result.decision, result.codes) == (expected["decision"], expected["codes"]), result.file


def test_paging_reads_every_row() -> None:
    assert len(sandbox().query("X/A_PurchaseOrder")) == len(DATA["A_PurchaseOrder"]) > 100
    assert len(sandbox().query("X/A_PurchaseOrder", limit=3)) == 3


def test_recorded_answers_replay_without_key_or_network(tmp_path: Path) -> None:
    number = DATA["A_PurchaseOrder"][0]["PurchaseOrder"]
    live = SandboxOrders(Record(httpx.MockTransport(serve), tmp_path), "test-key")
    replay = SandboxOrders(Replay(tmp_path))
    assert live.order(number) == replay.order(number) is not None
    assert not any("test-key" in p.read_text("utf-8") for p in tmp_path.iterdir())
    with pytest.raises(httpx.ConnectError):  # never recorded is an error, not "order does not exist"
        replay.order("4599999999")


def test_saved_answers_are_exactly_the_made_up_ones(tmp_path: Path) -> None:
    record_sap.record(tmp_path)
    saved = {p.name: p.read_bytes() for p in FIXTURES.iterdir()}
    assert saved == {p.name: p.read_bytes() for p in tmp_path.iterdir()} and len(saved) == 9


def test_three_way_match_on_saved_answers() -> None:
    """Made-up order 4599000001: 80 pieces ordered at 24.50 EUR, 72 received."""

    def codes(quantity: str, price: str, supplier: str = "Muster Zahnrad GmbH", po: str = "4599000001") -> set[str]:
        line = Line(material="DEMO-ZR-10", quantity=D(quantity), unit_price=D(price))
        invoice = Invoice(supplier_name=supplier, po_number=po, lines=[line], vat_rate=D(19), currency="EUR")
        return {f.code.value for f in match_order(invoice, SandboxOrders(Replay()), {}, load_config()).findings}

    assert codes("72", "24.50") == set()
    assert codes("73", "24.50") == {"QTY_OVER"}
    assert codes("72", "25.73") == {"PRICE_VARIANCE"}
    assert codes("72", "24.50", supplier="Beispiel Antriebe GmbH") == {"SUPPLIER_MISMATCH"}
    assert codes("1", "24.50", po="4599000003") >= {"PROCESSING_ERROR"}  # an order in US dollars


def test_retries_then_gives_up() -> None:
    answers = [503, 429, 200]
    flaky = sandbox(lambda r: httpx.Response(code) if (code := answers.pop(0)) != 200 else serve(r))
    assert flaky.order("4500001000")
    for code in (401, 503):
        with pytest.raises(httpx.HTTPStatusError):
            sandbox(lambda _, code=code: httpx.Response(code)).order("4500001000")


def test_invoice_text_cannot_change_the_query() -> None:
    def fail(_: httpx.Request) -> httpx.Response:
        raise AssertionError("no request expected")

    assert sandbox(fail).order("' or 1 eq 1 or '") is None
    assert sandbox(fail).received("4500001000' or 'a' eq 'a") is None
