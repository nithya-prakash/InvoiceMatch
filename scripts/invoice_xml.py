"""Write an invoice as EN 16931 XML: CII (ZUGFeRD and XRechnung) or UBL (XRechnung)."""

from datetime import UTC, datetime
from decimal import Decimal
from typing import Any, cast
from unittest.mock import patch

import facturx
from catalog import BUYER, Invoice, Party
from drafthorse.models.accounting import ApplicableTradeTax
from drafthorse.models.document import Document
from drafthorse.models.party import TaxRegistration
from drafthorse.models.payment import PaymentMeans, PaymentTerms
from drafthorse.models.tradelines import LineItem
from lxml import etree

EN16931 = "urn:cen.eu:en16931:2017"
XRECHNUNG = f"{EN16931}#compliant#urn:xeinkauf.de:kosit:xrechnung_3.0"
PEPPOL = "urn:fdc:peppol.eu:2017:poacc:billing:01:1.0"
TERMS = "Zahlbar innerhalb von 30 Tagen ohne Abzug."
CONTACT, PHONE, EMAIL = "Buchhaltung", "+49 000 000000", "rechnung@lieferant.example"


def render_cii(inv: Invoice, xrechnung: bool) -> bytes:
    doc, rate = Document(), Decimal(inv.vat_rate)
    doc.context.guideline_parameter.id = XRECHNUNG if xrechnung else EN16931
    if xrechnung:
        doc.context.business_parameter.id = PEPPOL
    doc.header.id, doc.header.type_code, doc.header.issue_date_time = inv.number, "380", inv.issued

    agreement = doc.trade.agreement
    agreement.buyer_reference = "EINKAUF"
    for party, source in ((agreement.seller, inv.supplier), (agreement.buyer, BUYER)):
        party.name = source.name
        party.address.line_one = source.street
        party.address.postcode, party.address.city_name = source.city.split(" ", 1)
        party.address.country_id = "DE"
        party.electronic_address.uri_ID = ("EM", EMAIL if source is inv.supplier else "ap@musterwerk.example")
        if source.vat_id:
            party.tax_registrations.add(TaxRegistration(id=("VA", source.vat_id)))
        elif source.tax_number:  # a small business (§ 19 UStG) gives its tax number instead
            party.tax_registrations.add(TaxRegistration(id=("FC", source.tax_number)))
    category = "S" if inv.vat_rate else "E"  # standard rate, or exempt with a reason
    contact = agreement.seller.contact
    contact.person_name, contact.telephone.number, contact.email.address = CONTACT, PHONE, EMAIL
    if inv.po_number:
        agreement.buyer_order.issuer_assigned_id = inv.po_number
    if inv.delivered:
        doc.trade.delivery.event.occurrence = inv.delivered

    for i, line in enumerate(inv.lines, 1):
        item = LineItem()
        item.document.line_id = str(i)
        item.product.name, item.product.buyer_assigned_id = line.description, line.material
        item.agreement.net.amount = line.unit_price
        item.delivery.billed_quantity = (Decimal(line.quantity), "H87")
        tax = item.settlement.trade_tax
        tax.type_code, tax.category_code, tax.rate_applicable_percent = "VAT", category, rate
        item.settlement.monetary_summation.total_amount = line.total
        doc.trade.items.add(item)

    settlement = doc.trade.settlement
    settlement.currency_code = "EUR"
    means = PaymentMeans(type_code="58")
    means.payee_account.iban = inv.supplier.iban
    settlement.payment_means.add(means)
    tax = ApplicableTradeTax(type_code="VAT", category_code=category, rate_applicable_percent=rate)
    tax.basis_amount, tax.calculated_amount = inv.net, inv.vat
    if inv.note:
        tax.exemption_reason = inv.note
    settlement.trade_tax.add(tax)
    settlement.terms.add(PaymentTerms(description=TERMS))
    totals = settlement.monetary_summation
    totals.line_total = inv.net
    totals.charge_total = totals.allowance_total = Decimal("0.00")
    totals.tax_basis_total, totals.tax_total = (inv.net, ""), (inv.vat, "EUR")
    totals.grand_total, totals.due_amount = (inv.gross, ""), inv.gross
    # the library writes an empty currency on two totals, which the KoSIT rules forbid
    return cast(bytes, doc.serialize(schema="FACTUR-X_EN16931")).replace(b' currencyID=""', b"")


def embed(pdf: bytes, xml: bytes) -> bytes:
    """Attach the CII XML to the PDF (ZUGFeRD). The clock is pinned so reruns give identical files."""
    with patch.object(facturx.facturx, "datetime", wraps=datetime) as clock:
        clock.now.return_value = datetime(2026, 1, 1, tzinfo=UTC)
        return cast(bytes, facturx.generate_from_binary(pdf, xml, flavor="factur-x", level="en16931"))


UBL = "urn:oasis:names:specification:ubl:schema:xsd:"
CAC, CBC = f"{UBL}CommonAggregateComponents-2", f"{UBL}CommonBasicComponents-2"


def render_ubl(inv: Invoice) -> bytes:
    root = etree.Element(f"{{{UBL}Invoice-2}}Invoice", nsmap={None: f"{UBL}Invoice-2", "cac": CAC, "cbc": CBC})

    def add(parent: Any, path: str, value: object = None, **attributes: str) -> Any:
        """Append nested elements, '.Name' meaning an aggregate (cac); the last one gets the value."""
        for name in path.split("/"):
            space = CAC if name.startswith(".") else CBC
            parent = etree.SubElement(parent, f"{{{space}}}{name.lstrip('.')}")
        if value is not None:
            parent.text = str(value)
        parent.attrib.update(attributes)
        return parent

    def add_party(role: str, source: Party) -> None:
        party = add(root, f".{role}/.Party")
        seller = source is inv.supplier
        add(party, "EndpointID", EMAIL if seller else "ap@musterwerk.example", schemeID="EM")
        address = add(party, ".PostalAddress")
        postcode, city = source.city.split(" ", 1)
        for name, value in (("StreetName", source.street), ("CityName", city), ("PostalZone", postcode)):
            add(address, name, value)
        add(address, ".Country/IdentificationCode", "DE")
        if source.vat_id or source.tax_number:  # a small business gives its tax number instead
            scheme = add(party, ".PartyTaxScheme")
            add(scheme, "CompanyID", source.vat_id or source.tax_number)
            add(scheme, ".TaxScheme/ID", "VAT" if source.vat_id else "FC")
        add(party, ".PartyLegalEntity/RegistrationName", source.name)
        if seller:
            contact = add(party, ".Contact")
            for name, value in (("Name", CONTACT), ("Telephone", PHONE), ("ElectronicMail", EMAIL)):
                add(contact, name, value)

    def add_tax(parent: Any, tag: str, reason: bool = False) -> None:
        category = add(parent, tag)
        add(category, "ID", "S" if inv.vat_rate else "E")
        add(category, "Percent", inv.vat_rate)
        if reason and inv.note:
            add(category, "TaxExemptionReason", inv.note)
        add(category, ".TaxScheme/ID", "VAT")

    for name, value in (
        ("CustomizationID", XRECHNUNG), ("ProfileID", PEPPOL), ("ID", inv.number), ("IssueDate", inv.issued),
        ("InvoiceTypeCode", "380"), ("DocumentCurrencyCode", "EUR"), ("BuyerReference", "EINKAUF"),
    ):  # fmt: skip
        add(root, name, value)
    if inv.po_number:
        add(root, ".OrderReference/ID", inv.po_number)
    add_party("AccountingSupplierParty", inv.supplier)
    add_party("AccountingCustomerParty", BUYER)
    if inv.delivered:
        add(root, ".Delivery/ActualDeliveryDate", inv.delivered)
    means = add(root, ".PaymentMeans")
    add(means, "PaymentMeansCode", "58")
    add(means, ".PayeeFinancialAccount/ID", inv.supplier.iban)
    add(root, ".PaymentTerms/Note", TERMS)
    total = add(root, ".TaxTotal")
    add(total, "TaxAmount", inv.vat, currencyID="EUR")
    subtotal = add(total, ".TaxSubtotal")
    add(subtotal, "TaxableAmount", inv.net, currencyID="EUR")
    add(subtotal, "TaxAmount", inv.vat, currencyID="EUR")
    add_tax(subtotal, ".TaxCategory", reason=True)
    totals = add(root, ".LegalMonetaryTotal")
    for name, amount in (("LineExtensionAmount", inv.net), ("TaxExclusiveAmount", inv.net),
                         ("TaxInclusiveAmount", inv.gross), ("PayableAmount", inv.gross)):  # fmt: skip
        add(totals, name, amount, currencyID="EUR")
    for i, line in enumerate(inv.lines, 1):
        row = add(root, ".InvoiceLine")
        add(row, "ID", i)
        add(row, "InvoicedQuantity", line.quantity, unitCode="H87")
        add(row, "LineExtensionAmount", line.total, currencyID="EUR")
        item = add(row, ".Item")
        add(item, "Name", line.description)
        add(item, ".BuyersItemIdentification/ID", line.material)
        add_tax(item, ".ClassifiedTaxCategory")
        add(row, ".Price/PriceAmount", line.unit_price, currencyID="EUR")
    return cast(bytes, etree.tostring(root, xml_declaration=True, encoding="UTF-8", pretty_print=True))
