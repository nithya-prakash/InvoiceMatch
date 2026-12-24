"""Read-only client for the SAP S/4HANA Cloud sandbox (OData V2), live or from recorded responses."""

import hashlib
import json
import re
import time
from decimal import Decimal
from pathlib import Path
from typing import Any

import httpx

from app.config import ROOT, secret
from app.files import write_atomic
from app.sap import Order, Supplier, parse_order, parse_supplier, sum_receipts

URL = "https://sandbox.api.sap.com/s4hanacloud/sap/opu/odata/sap/"
FIXTURES = ROOT / "fixtures/sap/sandbox"
ORDERS = "API_PURCHASEORDER_PROCESS_SRV/A_PurchaseOrder"
SUPPLIERS = "API_BUSINESS_PARTNER/A_Supplier"
RECEIPTS = "API_MATERIAL_DOCUMENT_SRV/A_MaterialDocumentItem"
SUPPLIER_FIELDS = "Supplier,SupplierName,VATRegistration"
RECEIPT_FIELDS = "PurchaseOrder,PurchaseOrderItem,GoodsMovementType,QuantityInEntryUnit"
ORDER_FIELDS = "PurchaseOrder,Supplier,DocumentCurrency," + ",".join(
    f"to_PurchaseOrderItem/{name}"
    for name in ("PurchaseOrderItem", "Material", "PurchaseOrderItemText", "OrderQuantity", "NetPriceAmount",
                 "NetPriceQuantity", "TaxCode")
)  # fmt: skip
PAGE, RETRY = 100, {429, 500, 502, 503, 504}


def _fixture(folder: Path, request: httpx.Request) -> Path:
    """One readable file name per query. The API key travels in a header, so it never reaches a fixture."""
    digest = hashlib.sha256(str(request.url).encode()).hexdigest()[:8]
    name = f"{request.url.path.rsplit('/', 1)[1]} {request.url.params.get('$filter', '')} {digest}"
    return folder / f"{re.sub(r'[^A-Za-z0-9]+', '_', name)}.json"


class Replay(httpx.BaseTransport):
    """Answers from recorded files. A query that was never recorded fails, it is not an empty result."""

    def __init__(self, folder: Path = FIXTURES) -> None:
        self.folder = folder

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        path = _fixture(self.folder, request)
        if not path.exists():
            raise httpx.ConnectError(f"No recorded SAP response {path.name}")
        return httpx.Response(200, content=path.read_bytes())


class Record(httpx.BaseTransport):
    """Passes requests on and saves every successful answer."""

    def __init__(self, inner: httpx.BaseTransport, folder: Path = FIXTURES) -> None:
        self.inner, self.folder = inner, folder

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        response = self.inner.handle_request(request)
        response.read()
        if response.status_code == 200:
            content = json.dumps(response.json(), ensure_ascii=False, indent=1) + "\n"
            write_atomic(_fixture(self.folder, request), content.encode())
        return response


class SandboxOrders:
    def __init__(self, transport: httpx.BaseTransport, key: str = "", wait: float = 1.0) -> None:
        headers = {"APIKey": key, "Accept": "application/json"}
        self.client = httpx.Client(base_url=URL, headers=headers, transport=transport, timeout=30)
        self.wait = wait

    @classmethod
    def live(cls, record: bool = False) -> "SandboxOrders":
        transport: httpx.BaseTransport = httpx.HTTPTransport()
        return cls(Record(transport) if record else transport, secret("SAP_API_KEY"))

    def query(self, entity: str, limit: int | None = None, **options: str) -> list[dict[str, Any]]:
        """All rows, page by page. The server's own next links are ignored so the key only goes to SAP's host."""
        rows: list[dict[str, Any]] = []
        while True:
            size = min(PAGE, limit - len(rows)) if limit else PAGE
            params = {f"${name}": value for name, value in options.items()}
            page = self._get(entity, params | {"$top": str(size), "$skip": str(len(rows))})
            rows += page
            if len(page) < size or len(rows) == limit:
                return rows

    def _get(self, entity: str, params: dict[str, str]) -> list[dict[str, Any]]:
        for attempt in (1, 2, 0):  # the last answer counts whatever it is
            response = self.client.get(entity, params=params)
            if response.status_code not in RETRY:
                break
            time.sleep(self.wait * attempt)
        response.raise_for_status()
        return list(response.json()["d"]["results"])

    def suppliers(self) -> list[Supplier]:
        return [parse_supplier(row) for row in self.query(SUPPLIERS, select=SUPPLIER_FIELDS, orderby="Supplier")]

    def supplier(self, supplier_id: str) -> Supplier | None:
        if not _is_key(supplier_id):
            return None
        rows = self.query(SUPPLIERS, filter=f"Supplier eq '{supplier_id}'", select=SUPPLIER_FIELDS)
        return parse_supplier(rows[0]) if rows else None

    def order(self, number: str) -> Order | None:
        orders = self._orders("PurchaseOrder", number)
        return orders[0] if orders else None

    def orders_of(self, supplier_id: str) -> list[Order]:
        return self._orders("Supplier", supplier_id)

    def _orders(self, name: str, value: str) -> list[Order]:
        if not _is_key(value):
            return []
        rows = self.query(ORDERS, filter=f"{name} eq '{value}'", select=ORDER_FIELDS, expand="to_PurchaseOrderItem",
                          orderby="PurchaseOrder")  # fmt: skip
        return [parse_order(row) for row in rows]

    def received(self, number: str) -> dict[str, Decimal] | None:
        if not _is_key(number):
            return None
        return sum_receipts(self.query(RECEIPTS, filter=f"PurchaseOrder eq '{number}'",
                                       select=RECEIPT_FIELDS,
                                       orderby="MaterialDocument,MaterialDocumentItem"))  # fmt: skip


def _is_key(value: str) -> bool:
    """SAP numbers have up to 10 characters. Invoice text never reaches the filter unchecked."""
    return re.fullmatch(r"[A-Za-z0-9_-]{1,10}", value) is not None
