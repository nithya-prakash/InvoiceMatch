"""Read EN 16931 e-invoices (CII and UBL) with a hardened XML parser."""

from typing import Any

from lxml import etree

from app.models import RawInvoice, ReadError

UBL = "urn:oasis:names:specification:ubl:schema:xsd:"
UN = "urn:un:unece:uncefact:data:standard:"
NAMESPACES = {
    "cac": f"{UBL}CommonAggregateComponents-2",
    "cbc": f"{UBL}CommonBasicComponents-2",
    "rsm": f"{UN}CrossIndustryInvoice:100",
    "ram": f"{UN}ReusableAggregateBusinessInformationEntity:100",
}

_CII_HEAD = "/*/rsm:SupplyChainTradeTransaction/ram:ApplicableHeaderTrade"
_CII_SELLER = f"{_CII_HEAD}Agreement/ram:SellerTradeParty"
_CII_BUYER = f"{_CII_HEAD}Agreement/ram:BuyerTradeParty"
_CII_SUM = f"{_CII_HEAD}Settlement/ram:SpecifiedTradeSettlementHeaderMonetarySummation"
_CII_TAX = f"{_CII_HEAD}Settlement/ram:ApplicableTradeTax"
CII = {
    "type": "/*/rsm:ExchangedDocument/ram:TypeCode",
    "invoice_number": "/*/rsm:ExchangedDocument/ram:ID",
    "invoice_date": "/*/rsm:ExchangedDocument/ram:IssueDateTime/*",
    "supplier_name": f"{_CII_SELLER}/ram:Name",
    "supplier_address": f"{_CII_SELLER}/ram:PostalTradeAddress",
    "vat_id": f"{_CII_SELLER}/ram:SpecifiedTaxRegistration/ram:ID[@schemeID='VA']",
    "tax_number": f"{_CII_SELLER}/ram:SpecifiedTaxRegistration/ram:ID[@schemeID='FC']",
    "buyer_name": f"{_CII_BUYER}/ram:Name",
    "buyer_address": f"{_CII_BUYER}/ram:PostalTradeAddress",
    "po_number": f"{_CII_HEAD}Agreement/ram:BuyerOrderReferencedDocument/ram:IssuerAssignedID",
    "delivery_date": f"{_CII_HEAD}Delivery/ram:ActualDeliverySupplyChainEvent/ram:OccurrenceDateTime/*",
    "currency": f"{_CII_HEAD}Settlement/ram:InvoiceCurrencyCode",
    "vat_rate": f"{_CII_TAX}/ram:RateApplicablePercent",
    "exemption_note": f"{_CII_TAX}/ram:ExemptionReason",
    "net": f"{_CII_SUM}/ram:TaxBasisTotalAmount",
    "vat_amount": f"{_CII_SUM}/ram:TaxTotalAmount",
    "gross": f"{_CII_SUM}/ram:GrandTotalAmount",
}
CII_LINE = {
    "material": "ram:SpecifiedTradeProduct/ram:BuyerAssignedID",
    "description": "ram:SpecifiedTradeProduct/ram:Name",
    "quantity": "ram:SpecifiedLineTradeDelivery/ram:BilledQuantity",
    "unit_price": "ram:SpecifiedLineTradeAgreement/ram:NetPriceProductTradePrice/ram:ChargeAmount",
    "price_per": "ram:SpecifiedLineTradeAgreement/ram:NetPriceProductTradePrice/ram:BasisQuantity",
    "total": "ram:SpecifiedLineTradeSettlement/ram:SpecifiedTradeSettlementLineMonetarySummation/ram:LineTotalAmount",
}

_UBL_SELLER = "/*/cac:AccountingSupplierParty/cac:Party"
_UBL_BUYER = "/*/cac:AccountingCustomerParty/cac:Party"
_UBL_TAX = "/*/cac:TaxTotal/cac:TaxSubtotal/cac:TaxCategory"
UBL_FIELDS = {
    "type": "/*/cbc:InvoiceTypeCode",
    "invoice_number": "/*/cbc:ID",
    "invoice_date": "/*/cbc:IssueDate",
    "supplier_name": f"{_UBL_SELLER}/cac:PartyLegalEntity/cbc:RegistrationName",
    "supplier_address": f"{_UBL_SELLER}/cac:PostalAddress",
    "vat_id": f"{_UBL_SELLER}/cac:PartyTaxScheme[cac:TaxScheme/cbc:ID='VAT']/cbc:CompanyID",
    "tax_number": f"{_UBL_SELLER}/cac:PartyTaxScheme[cac:TaxScheme/cbc:ID!='VAT']/cbc:CompanyID",
    "buyer_name": f"{_UBL_BUYER}/cac:PartyLegalEntity/cbc:RegistrationName",
    "buyer_address": f"{_UBL_BUYER}/cac:PostalAddress",
    "po_number": "/*/cac:OrderReference/cbc:ID",
    "delivery_date": "/*/cac:Delivery/cbc:ActualDeliveryDate",
    "currency": "/*/cbc:DocumentCurrencyCode",
    "vat_rate": f"{_UBL_TAX}/cbc:Percent",
    "exemption_note": f"{_UBL_TAX}/cbc:TaxExemptionReason",
    "net": "/*/cac:LegalMonetaryTotal/cbc:TaxExclusiveAmount",
    "vat_amount": "/*/cac:TaxTotal/cbc:TaxAmount",
    "gross": "/*/cac:LegalMonetaryTotal/cbc:TaxInclusiveAmount",
}
UBL_LINE = {
    "material": "cac:Item/cac:BuyersItemIdentification/cbc:ID",
    "description": "cac:Item/cbc:Name",
    "quantity": "cbc:InvoicedQuantity",
    "unit_price": "cac:Price/cbc:PriceAmount",
    "price_per": "cac:Price/cbc:BaseQuantity",
    "total": "cbc:LineExtensionAmount",
}
FORMATS = {
    f"{{{NAMESPACES['rsm']}}}CrossIndustryInvoice": (
        CII, "/*/*/ram:IncludedSupplyChainTradeLineItem", CII_LINE),
    f"{{{UBL}Invoice-2}}Invoice": (UBL_FIELDS, "/*/cac:InvoiceLine", UBL_LINE),
}  # fmt: skip


def parse_xml(data: bytes) -> Any:
    """No entities, no DTD, no network: a document that declares a DOCTYPE is refused outright."""
    parser = etree.XMLParser(resolve_entities=False, no_network=True, load_dtd=False, huge_tree=False)
    try:
        root = etree.fromstring(data, parser)
    except etree.XMLSyntaxError as error:
        raise ReadError("Malformed XML") from error
    if root.getroottree().docinfo.doctype:
        raise ReadError("XML with a DOCTYPE is not accepted")
    return root


def _text(node: Any, path: str) -> str | None:
    """The value at the path; several different values are ambiguous and give None."""
    values = {(e.text or "").strip() for e in node.xpath(path, namespaces=NAMESPACES)}
    return values.pop() if len(values) == 1 else None


def _address(root: Any, path: str) -> str | None:
    """Street, postcode and city in one line; an incomplete address counts as missing."""
    street, postcode, city = (
        _text(root, "|".join(f"{path}/{name}" for name in names))
        for names in (("ram:LineOne", "cbc:StreetName"), ("ram:PostcodeCode", "cbc:PostalZone"),
                      ("ram:CityName", "cbc:CityName"))
    )  # fmt: skip
    return f"{street}, {postcode} {city}" if street and postcode and city else None


def read_einvoice(data: bytes) -> RawInvoice:
    root = parse_xml(data)
    if root.tag not in FORMATS:
        raise ReadError("Not a CII or UBL invoice")
    header, line_path, line_fields = FORMATS[root.tag]
    fields = {n: (_address if n.endswith("_address") else _text)(root, path) for n, path in header.items()}
    if fields.pop("type") != "380":
        raise ReadError("Only commercial invoices (type 380) are supported, not credit notes or corrections")
    lines = [
        {name: _text(line, path) for name, path in line_fields.items()}
        for line in root.xpath(line_path, namespaces=NAMESPACES)
    ]
    return RawInvoice(fields, lines, dict.fromkeys([*fields, "lines"], 1.0), german=False)
