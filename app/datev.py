"""DATEV EXTF booking batch (header 700, category 21, format version 13), one file per posting month."""

import re
from calendar import monthrange
from collections import defaultdict
from datetime import date, datetime
from pathlib import Path

from app.config import Datev
from app.files import write_atomic
from app.models import Code, Finding, Result


def _pairs(first: str, second: str, count: int) -> list[str]:
    return [name.format(i) for i in range(1, count + 1) for name in (first, second)]


COLUMNS = [
    *("Umsatz (ohne Soll/Haben-Kz);Soll/Haben-Kennzeichen;WKZ Umsatz;Kurs;Basis-Umsatz;WKZ Basis-Umsatz;Konto;"
      "Gegenkonto (ohne BU-Schlüssel);BU-Schlüssel;Belegdatum;Belegfeld 1;Belegfeld 2;Skonto;Buchungstext;"
      "Postensperre;Diverse Adressnummer;Geschäftspartnerbank;Sachverhalt;Zinssperre;Beleglink").split(";"),
    *_pairs("Beleginfo - Art {}", "Beleginfo - Inhalt {}", 8),
    *("KOST1 - Kostenstelle;KOST2 - Kostenstelle;Kost-Menge;EU-Land u. UStID (Bestimmung);"
      "EU-Steuersatz (Bestimmung);Abw. Versteuerungsart;Sachverhalt L+L;Funktionsergänzung L+L;"
      "BU 49 Hauptfunktionstyp;BU 49 Hauptfunktionsnummer;BU 49 Funktionsergänzung").split(";"),
    *_pairs("Zusatzinformation - Art {}", "Zusatzinformation- Inhalt {}", 20),
    *("Stück;Gewicht;Zahlweise;Forderungsart;Veranlagungsjahr;Zugeordnete Fälligkeit;Skontotyp;Auftragsnummer;"
      "Buchungstyp;USt-Schlüssel (Anzahlungen);EU-Land (Anzahlungen);Sachverhalt L+L (Anzahlungen);"
      "EU-Steuersatz (Anzahlungen);Erlöskonto (Anzahlungen);Herkunft-Kz;Buchungs GUID;KOST-Datum;"
      "SEPA-Mandatsreferenz;Skontosperre;Gesellschaftername;Beteiligtennummer;Identifikationsnummer;"
      "Zeichnernummer;Postensperre bis;Bezeichnung SoBil-Sachverhalt;Kennzeichen SoBil-Buchung;Festschreibung;"
      "Leistungsdatum;Datum Zuord. Steuerperiode;Fälligkeit;Generalumkehr (GU);Steuersatz;Land;"
      "Abrechnungsreferenz;BVV-Position;EU-Land u. UStID (Ursprung);EU-Steuersatz (Ursprung);"
      "Abw. Skontokonto").split(";"),
]  # fmt: skip


def check_booking(supplier_id: str | None) -> list[Finding]:
    """The supplier number is the creditor account (70000 to 99999). An unknown supplier is already reported."""
    if supplier_id is None or re.fullmatch(r"[7-9]\d{4}", supplier_id):
        return []
    return [Finding(code=Code.PROCESSING_ERROR, message=f"Supplier {supplier_id} is not a creditor account")]


def booking_problem(result: Result, config: Datev) -> str | None:
    """Why this invoice cannot become a booking line, even if a reviewer wants to approve it."""
    invoice = result.invoice
    if invoice is None:
        return "the file could not be read"
    if not (invoice.invoice_number and invoice.invoice_date):
        return "invoice number or date is missing"
    if invoice.gross is None or invoice.gross <= 0 or invoice.currency != "EUR":
        return "there is no positive amount in EUR"
    if invoice.vat_rate not in config.accounts:
        return "there is no account for its VAT rate"
    if not result.supplier_id or check_booking(result.supplier_id):
        return "the supplier has no creditor account"
    return None


def _quote(text: str) -> str:
    return '"' + text.replace('"', '""') + '"'


def _booking(result: Result, config: Datev) -> str:
    """Goods account (debit) against creditor. 3400 and 3300 post input VAT automatically, so no tax key."""
    if problem := booking_problem(result, config):
        raise ValueError(f"{result.file} cannot be booked: {problem}")
    invoice = result.invoice
    assert invoice and invoice.invoice_date and invoice.invoice_number and invoice.vat_rate is not None  # noqa: S101
    values = {
        "Umsatz (ohne Soll/Haben-Kz)": f"{invoice.gross:.2f}".replace(".", ","),
        "Soll/Haben-Kennzeichen": '"S"',
        "WKZ Umsatz": '"EUR"',
        "Konto": str(config.accounts[invoice.vat_rate]),
        "Gegenkonto (ohne BU-Schlüssel)": result.supplier_id or "",
        "Belegdatum": f"{invoice.invoice_date:%d%m}",
        "Belegfeld 1": _quote(re.sub(r"[^A-Za-z0-9_$&%*+\-/]", "-", invoice.invoice_number)[:36]),
        "Buchungstext": _quote((invoice.supplier_name or "")[:60]),
        "Festschreibung": "0",
    }
    return ";".join(values.get(column, "") for column in COLUMNS)


def write_datev(results: list[Result], folder: Path, config: Datev, now: datetime, batch: int) -> list[Path]:
    """Write the given approved invoices as one numbered export, in Windows-1252 with CR/LF line ends."""
    months: dict[date, list[Result]] = defaultdict(list)
    for result in results:
        if result.invoice and result.invoice.invoice_date:
            months[result.invoice.invoice_date.replace(day=1)].append(result)
    paths = []
    for first, group in sorted(months.items()):
        last = first.replace(day=monthrange(first.year, first.month)[1])
        header = [
            '"EXTF"', "700", "21", '"Buchungsstapel"', "13", f"{now:%Y%m%d%H%M%S}{now.microsecond // 1000:03d}", "",
            '"RE"', '""', '""', str(config.consultant), str(config.client), f"{first.year}0101", "4",
            f"{first:%Y%m%d}", f"{last:%Y%m%d}", f'"Rechnungen {first:%m/%Y} Nr. {batch}"', '""', "1", "0", "0",
            '"EUR"', "", '""', "", "", '"03"', "", "", '""', '""',
        ]  # fmt: skip
        rows = [";".join(header), ";".join(COLUMNS), *(_booking(result, config) for result in group)]
        path = folder / f"EXTF_Buchungsstapel_{first:%Y-%m}_{batch:03}.csv"
        write_atomic(path, ("\r\n".join(rows) + "\r\n").encode("cp1252", errors="replace"))
        paths.append(path)
    return paths
