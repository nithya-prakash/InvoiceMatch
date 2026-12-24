"""Write the SAP sandbox test answers. Every value is made up; only the OData structure is SAP's.

No key and no network: the client asks a local stand-in, so the files answer exactly the queries it really sends."""

from pathlib import Path
from typing import Any

import httpx

from app.sap_sandbox import FIXTURES, URL, Record, SandboxOrders

SUPPLIERS = {"DEMO_S01": "Muster Zahnrad GmbH", "DEMO_S02": "Beispiel Antriebe GmbH", "DEMO_S03": "Fiktiv Parts Inc."}
# number: supplier, currency, tax code, received or None, lines of (material, text, quantity, price)
ORDERS: dict[str, tuple[str, str, str, str | None, list[tuple[str, str, str, str]]]] = {
    "4599000001": ("DEMO_S01", "EUR", "V1", "72", [("DEMO-ZR-10", "Zahnrad Muster", "80", "24.50")]),
    "4599000002": ("DEMO_S02", "EUR", "V1", "40", [("DEMO-AW-20", "Antriebswelle Muster", "60", "37.20")]),
    "4599000003": ("DEMO_S03", "USD", "I0", None, [("DEMO-PT-31", "Sample bracket", "12", "8.40"),
                                                   ("DEMO-PT-32", "Sample cover", "12", "5.10"),
                                                   ("DEMO-PT-33", "Sample bolt set", "24", "1.95")]),
}  # fmt: skip


def entity(service: str, name: str, key: str, **values: Any) -> dict[str, Any]:
    address = f"{URL}{service}/{name}({key})"
    return {"__metadata": {"id": address, "uri": address, "type": f"{service}.{name}Type"}} | values


def answer(request: httpx.Request) -> httpx.Response:
    """One made-up supplier, order or goods receipt, in the shape SAP sends it."""
    service, name = request.url.path.split("/")[-2:]
    key = request.url.params["$filter"].split("'")[1]
    if name == "A_Supplier":
        rows = [entity(service, name, f"'{key}'", Supplier=key, SupplierName=SUPPLIERS[key], VATRegistration="")]
        return httpx.Response(200, json={"d": {"results": rows}})
    supplier, currency, tax_code, received, lines = ORDERS[key]
    if name == "A_PurchaseOrder":
        items = [
            entity(service, "A_PurchaseOrderItem", f"PurchaseOrder='{key}',PurchaseOrderItem='{number}'",
                   PurchaseOrderItem=str(number), PurchaseOrderItemText=text, OrderQuantity=quantity,
                   NetPriceAmount=price, NetPriceQuantity="1", TaxCode=tax_code, Material=material)
            for number, (material, text, quantity, price) in enumerate(lines, 1)
        ]  # fmt: skip
        rows = [entity(service, name, f"'{key}'", PurchaseOrder=key, Supplier=supplier, DocumentCurrency=currency,
                       to_PurchaseOrderItem={"results": items})]  # fmt: skip
    else:
        document = f"MaterialDocumentYear='2026',MaterialDocument='5{key[1:]}',MaterialDocumentItem='1'"
        rows = [entity(service, name, document, GoodsMovementType="101", PurchaseOrder=key, PurchaseOrderItem="1",
                       QuantityInEntryUnit=received)] if received else []  # fmt: skip
    return httpx.Response(200, json={"d": {"results": rows}})


def record(folder: Path = FIXTURES) -> None:
    source = SandboxOrders(Record(httpx.MockTransport(answer), folder))
    for number, (supplier, *_) in ORDERS.items():
        source.order(number)
        source.supplier(supplier)
        source.received(number)


if __name__ == "__main__":
    record()
