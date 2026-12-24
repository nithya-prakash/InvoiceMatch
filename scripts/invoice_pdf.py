"""Draw an invoice as a German PDF in one of four layouts, optionally degraded to look scanned."""

import io
import random
import time
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from pathlib import Path

import pypdfium2 as pdfium
import reportlab
from catalog import BUYER, Invoice
from PIL import Image, ImageFilter
from reportlab.lib.colors import HexColor
from reportlab.lib.pagesizes import A4
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.pdfgen.canvas import Canvas

for _name in ("Vera", "VeraBd"):  # open font shipped with reportlab, embedded in every PDF
    pdfmetrics.registerFont(TTFont(_name, Path(reportlab.__file__).parent / "fonts" / f"{_name}.ttf"))

LEFT, RIGHT, TOP = 56, A4[0] - 45, A4[1] - 50


@dataclass(frozen=True)
class Style:
    size: float
    row: float
    labels: tuple[str, str, str, str]  # number, issue date, delivery date, order
    columns: tuple[str, ...]
    color: str | None = None
    meta_x: float = 340
    lines_per_page: int = 99


STYLES = {
    "classic": Style(9, 18, ("Rechnungsnummer", "Rechnungsdatum", "Lieferdatum", "Bestellnummer"),
                     ("Pos.", "Material-Nr.", "Bezeichnung", "Menge", "Einzelpreis", "Gesamt")),
    "modern": Style(9, 22, ("Rechnung Nr.", "Datum", "Leistungsdatum", "Ihre Bestellung"),
                    ("Pos.", "Bezeichnung", "Material-Nr.", "Menge", "Einzelpreis", "Betrag"), "#1F5F7A"),
    "dense": Style(7, 11, ("Beleg-Nr.", "Belegdatum", "Lieferdatum", "Bestell-Nr."),
                   ("Pos.", "Material-Nr.", "Menge", "Bezeichnung", "E-Preis", "G-Preis"), None, 60),
    "twopage": Style(9, 34, ("Rechnungs-Nr.", "Rechnungsdatum", "Tag der Lieferung", "Bestellnummer"),
                     ("Pos.", "Material-Nr.", "Bezeichnung", "Menge", "Einzelpreis", "Gesamt"), None, 340, 9),
}  # fmt: skip
WIDTHS = {"Pos.": 32, "Material-Nr.": 82, "Bezeichnung": 182, "Menge": 60}  # price columns get 69 each
NUMERIC = {"Menge", "Einzelpreis", "Gesamt", "Betrag", "E-Preis", "G-Preis"}


def euro(value: Decimal) -> str:
    return f"{value:,.2f}".translate(str.maketrans(",.", ".,"))


def german(day: date) -> str:
    return day.strftime("%d.%m.%Y")


def render_pdf(inv: Invoice) -> bytes:
    style, seller, buffer = STYLES[inv.supplier.layout], inv.supplier, io.BytesIO()
    pdf = Canvas(buffer, pagesize=A4, invariant=1)
    pdf.setTitle(f"Rechnung {Path(inv.file).stem}")

    def text(x: float, y: float, content: str, bold: bool = False, size: float = style.size,
             right: bool = False) -> None:  # fmt: skip
        pdf.setFont("VeraBd" if bold else "Vera", size)
        (pdf.drawRightString if right else pdf.drawString)(x, y, content)

    def row(y: float, cells: list[str], bold: bool = False) -> None:
        x: float = LEFT
        for name, cell in zip(style.columns, cells, strict=True):
            width = WIDTHS.get(name, 69)
            right = name in NUMERIC
            text(x + width - 4 if right else x, y, cell, bold, right=right)
            x += width

    def header(y: float) -> float:
        row(y, list(style.columns), bold=True)
        pdf.line(LEFT, y - 4, RIGHT, y - 4)
        return y - style.row

    def footer(page: int) -> None:
        tax = f"USt-IdNr. {seller.vat_id}" if seller.vat_id else ""
        tax = f"Steuernummer {seller.tax_number}" if seller.tax_number else tax
        text(LEFT, 46, " · ".join(filter(None, [seller.name, seller.address, tax])), size=7)
        text(LEFT, 36, f"IBAN {seller.iban} · Seite {page}", size=7)

    y: float = TOP
    if style.color:
        pdf.setFillColor(HexColor(style.color))
        pdf.rect(0, y - 14, A4[0], 64, stroke=0, fill=1)
        pdf.setFillColor(HexColor("#FFFFFF"))
    text(LEFT, y, seller.name, bold=True, size=15)
    pdf.setFillColor(HexColor("#000000"))
    text(LEFT, y - 28, f"{seller.name} · {seller.address}", size=6.5)
    for i, part in enumerate((BUYER.name, BUYER.street, BUYER.city)):
        text(LEFT, y - 48 - 13 * i, part, size=10)
    text(LEFT, y - 125, "Rechnung", bold=True, size=14)

    values = (inv.number, german(inv.issued), german(inv.delivered) if inv.delivered else None, inv.po_number)
    y -= 48 if style.meta_x > LEFT + 10 else 143
    for label, value in zip(style.labels, values, strict=True):
        if value:
            text(style.meta_x, y, f"{label}:")
            text(style.meta_x + 105, y, value)
            y -= style.size + 4

    y, page, carried = header(min(y, TOP - 143) - 14), 1, Decimal(0)
    for i, line in enumerate(inv.lines, 1):
        if (i - 1) == style.lines_per_page:
            text(RIGHT - 4, y, f"Übertrag {euro(carried)} €", bold=True, right=True)
            footer(page)
            pdf.showPage()
            page += 1
            text(LEFT, TOP, f"{seller.name} · Rechnung {inv.number or ''} · Seite {page}", bold=True)
            text(RIGHT - 4, TOP - 24, f"Übertrag {euro(carried)} €", bold=True, right=True)
            y = header(TOP - 48)
        price, total = euro(line.unit_price), euro(line.total)
        cells = {"Pos.": str(i), "Material-Nr.": line.material, "Bezeichnung": line.description,
                 "Menge": f"{line.quantity} Stk", "Einzelpreis": price, "E-Preis": price}  # fmt: skip
        row(y, [cells.get(name, total) for name in style.columns])
        carried += line.total
        y -= style.row

    pdf.line(LEFT, y + style.row / 2, RIGHT, y + style.row / 2)
    vat = [(f"Umsatzsteuer {inv.vat_rate} %", inv.vat)] if inv.vat_rate else []
    for label, amount in [("Nettobetrag", inv.net), *vat, ("Rechnungsbetrag", inv.gross)]:
        y -= style.size + 6
        text(RIGHT - 190, y, label, bold=label == "Rechnungsbetrag")
        text(RIGHT - 4, y, f"{euro(amount)} €", bold=label == "Rechnungsbetrag", right=True)
    text(LEFT, y - 34, inv.note or "Zahlbar innerhalb von 30 Tagen ohne Abzug.")
    footer(page)
    pdf.save()
    return buffer.getvalue()


def scan(pdf: bytes, seed: str) -> bytes:
    """Image-only copy with slight rotation, blur, noise and JPEG artefacts."""
    rng = random.Random(seed)
    pages = []
    for source in pdfium.PdfDocument(pdf):
        page = source.render(scale=150 / 72).to_pil().convert("L")
        page = page.rotate(rng.uniform(-1.2, 1.2), Image.Resampling.BICUBIC, fillcolor=255)
        noise = Image.frombytes("L", page.size, rng.randbytes(page.width * page.height))
        pages.append(Image.blend(page.filter(ImageFilter.GaussianBlur(0.5)), noise, 0.06))
    buffer, fixed = io.BytesIO(), time.gmtime(0)
    pages[0].save(buffer, "PDF", save_all=True, append_images=pages[1:], resolution=150,
                  quality=rng.randint(35, 55), creationDate=fixed, modDate=fixed)  # fmt: skip
    return buffer.getvalue()
