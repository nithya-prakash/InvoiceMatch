"""Gradio screen for the review queue. All invoice text is untrusted, so it is escaped before it is shown."""

import base64
import html
import io
from collections.abc import Callable
from decimal import Decimal
from functools import partial, wraps
from typing import Any

import gradio as gr
import pypdfium2 as pdfium

from app.audit import AuditError
from app.desk import Desk, ReviewError
from app.match import find_item
from app.models import Code, Decision, Invoice, Result

ALL = "All"
HEADERS = ["ID", "File", "Supplier", "Invoice", "Gross EUR", "Status", "Reasons"]
FIELDS = {"supplier_name": "Supplier", "supplier_address": "Address", "vat_id": "VAT ID", "tax_number": "Tax number",
          "invoice_number": "Invoice number", "invoice_date": "Invoice date", "delivery_date": "Delivery date",
          "po_number": "Order number", "net": "Net", "vat_rate": "VAT %", "vat_amount": "VAT", "gross": "Gross",
          "currency": "Currency"}  # fmt: skip
CSS = """
.im table { width: 100%; border-collapse: collapse; font-size: 13px }
.im th, .im td { border: 1px solid #8884; padding: 4px 8px; text-align: left }
.im .bad { background: #fde2e1; color: #8a1c14; font-weight: 600 }
.im ul { margin: 4px 0 12px 18px; list-style: disc }
.im img { width: 100%; border: 1px solid #8884; margin-bottom: 8px }
"""


def _cell(value: object, bad: bool = False) -> str:
    text = "–" if value is None or value == "" else html.escape(str(value))
    return f'<td class="bad">{text}</td>' if bad else f"<td>{text}</td>"


def _table(head: list[str], rows: list[str]) -> str:
    return f"<table><tr>{''.join(f'<th>{h}</th>' for h in head)}</tr>{''.join(f'<tr>{r}</tr>' for r in rows)}</table>"


def queue(desk: Desk, status: str, code: str, search: str) -> list[list[str]]:
    rows = []
    for r in desk.log.results():
        i = r.invoice or Invoice()
        text = f"{r.file} {i.supplier_name} {i.invoice_number} {i.po_number}".casefold()
        if status in (ALL, r.decision) and code in (ALL, *r.codes) and search.strip().casefold() in text:
            rows.append([r.key[:12] if r.sha256 else r.file, r.file, i.supplier_name or "", i.invoice_number or "",
                         "" if i.gross is None else str(i.gross), r.decision.value, ", ".join(r.codes)])  # fmt: skip
    return rows


def preview(desk: Desk, result: Result) -> str:
    """Pages as pictures: nothing inside the PDF is ever run by the browser."""
    path = desk.log.original(result)
    if path.suffix != ".pdf" or not result.sha256 or not path.exists():
        return ""
    try:
        pages, document = [], pdfium.PdfDocument(path.read_bytes())
        for page in list(document)[:2]:
            buffer = io.BytesIO()
            page.render(scale=min(1.6, 1600 / max(page.get_size()))).to_pil().convert("RGB").save(buffer, "JPEG")
            pages.append(f'<img src="data:image/jpeg;base64,{base64.b64encode(buffer.getvalue()).decode()}">')
        return "".join(pages)
    except Exception:
        return "<p>This PDF cannot be displayed.</p>"


def fields(result: Result) -> str:
    if result.invoice is None:
        return "<p>No fields could be read from this file.</p>"
    bad = {f.field for f in result.findings if f.line is None}
    rows = [f"<th>{label}</th>{_cell(getattr(result.invoice, name), name in bad)}" for name, label in FIELDS.items()]
    return _table(["Field", "Invoice"], rows)


def comparison(desk: Desk, result: Result) -> str:
    """Invoice lines beside the order lines, with every value a check complained about marked."""
    if result.invoice is None:
        return ""
    try:
        order = desk.orders.order(result.invoice.po_number) if result.invoice.po_number else None
        received = desk.orders.received(order.number) if order else None
    except Exception:
        return "<p>The order cannot be loaded right now.</p>"
    if order is None:
        return "<p>No matching purchase order.</p>"
    rows, bad = [], {(f.line, f.field) for f in result.findings}
    for n, line in enumerate(result.invoice.lines, 1):
        item = find_item(line, order, desk.config)
        got = received.get(item.number, Decimal(0)) if item and received is not None else None
        vat = item and f"{desk.config.tax_codes.get(item.tax_code)} %"
        article = f"{line.material or ''} {line.description or ''}".strip()
        rows.append(_cell(n) + _cell(article, (n, "material") in bad)
                    + _cell(line.quantity, (n, "quantity") in bad) + _cell(item and item.quantity) + _cell(got)
                    + _cell(line.unit_price, (n, "unit_price") in bad) + _cell(item and item.unit_price)
                    + _cell(vat, (n, "vat_rate") in bad))  # fmt: skip
    head = ["Line", "Article", "Qty invoice", "Qty order", "Qty received", "Price invoice", "Price order", "VAT order"]
    return f"<p><b>Order {html.escape(order.number)}</b></p>" + _table(head, rows)


def reasons(result: Result) -> str:
    if result.decision is not Decision.REVIEW:
        by = f" by {html.escape(result.reviewer)}: {html.escape(result.comment)}" if result.reviewer else ""
        return f"<p><b>{result.decision.value}</b>{by}</p>"
    items = [f"<li><b>{f.code.value}</b> {f'line {f.line}: ' if f.line else ''}{html.escape(f.message)}</li>"
             for f in result.findings]  # fmt: skip
    return f"<ul>{''.join(items)}</ul>" if items else "<p>All checks pass now. It still needs your decision.</p>"


def build(desk: Desk) -> gr.Blocks:
    def box(content: str) -> str:
        return f'<div class="im">{content}</div>'

    def guarded(action: Callable[..., Any]) -> Callable[..., Any]:
        """A refusal is shown as a warning and leaves the screen as it is."""

        @wraps(action)
        def run(*args: Any) -> Any:
            try:
                return action(*args)
            except (ReviewError, AuditError) as error:
                gr.Warning(str(error))
                return gr.skip()

        return run

    def show(result: Result) -> tuple[Any, ...]:
        """The PDF beside the order, or the fields for an invoice that is only XML."""
        picture, table = preview(desk, result), fields(result)
        title = f"<h3>{html.escape(result.file)}</h3>"
        return (result, box(title + reasons(result) + comparison(desk, result)), box(picture or table),
                box(table if picture else ""), gr.update(visible=result.decision is Decision.REVIEW), "")  # fmt: skip

    @guarded
    def select(event: gr.SelectData) -> tuple[Any, ...]:
        chosen = event.row_value[0]
        return show(desk.open(next(r.key for r in desk.log.results() if chosen in (r.key[:12], r.file))))

    @guarded
    def decide(approve: bool, shown: Result, comment: str, reviewer: str, *filters: str) -> tuple[Any, ...]:
        decided = desk.decide(shown, approve, comment, reviewer)
        gr.Info(f"{decided.file}: {decided.decision.value}")
        return queue(desk, *filters), *show(decided)

    @guarded
    def write() -> None:
        files = desk.export()
        gr.Info("Written: " + ", ".join(f.name for f in files) if files else "Nothing new to export")

    app: gr.Blocks
    with gr.Blocks(title="InvoiceMatch review", analytics_enabled=False, fill_width=True) as app:
        gr.Markdown(
            "# InvoiceMatch review\nAll invoices are synthetic. Every decision is written to the audit log.\n\n"
            "**Local demonstration without login:** the reviewer name is not verified."
        )
        shown = gr.State(None)
        with gr.Row():
            status = gr.Dropdown([ALL, *(d.value for d in Decision if d is not Decision.SKIPPED)],
                                 value=Decision.REVIEW.value, label="Status")  # fmt: skip
            code = gr.Dropdown([ALL, *(c.value for c in Code)], value=ALL, label="Reason")
            search = gr.Textbox(label="Search", placeholder="supplier, invoice or order number")
        export = gr.Button("Write approved invoices to a new DATEV file", size="sm")
        table = gr.Dataframe(headers=HEADERS, interactive=False, max_height=280, label="Queue", buttons=[],
                             column_widths=["12%", "8%", "24%", "14%", "10%", "8%", "24%"])  # fmt: skip
        with gr.Row():
            with gr.Column():
                invoice = gr.HTML()
            with gr.Column():
                summary = gr.HTML(box("<p>Choose an invoice in the queue.</p>"))
                with gr.Group(visible=False) as form:
                    reviewer = gr.Textbox(label="Your name (required)")
                    comment = gr.Textbox(label="Comment (required)", lines=2)
                    with gr.Row():
                        reject, approve = gr.Button("Reject", variant="stop"), gr.Button("Approve", variant="primary")
                more = gr.HTML()
        filters = [status, code, search]
        detail = [shown, summary, invoice, more, form, comment]
        gr.on(
            [app.load, status.change, code.change, search.change],
            guarded(partial(queue, desk)),
            filters,
            table,
        )
        export.click(write, concurrency_limit=1, concurrency_id="decide")
        table.select(select, None, detail)
        for button, value in ((approve, True), (reject, False)):
            button.click(partial(decide, value), [shown, comment, reviewer, *filters],
                         [table, *detail], concurrency_limit=1, concurrency_id="decide")  # fmt: skip
    return app


def launch(desk: Desk, port: int) -> None:
    """There is no login, so the screen is only reachable from this computer and the address cannot be changed."""
    build(desk).launch(server_name="127.0.0.1", server_port=port, share=False, css=CSS, footer_links=[])
