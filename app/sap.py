"""Purchase orders in SAP S/4HANA OData shape, behind one interface for local files and the sandbox."""

import json
from collections import defaultdict
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path
from typing import Any, Protocol


@dataclass(frozen=True)
class Supplier:
    id: str
    name: str
    vat_id: str | None


@dataclass(frozen=True)
class OrderItem:
    number: str
    material: str
    description: str
    quantity: Decimal
    unit_price: Decimal
    tax_code: str


@dataclass(frozen=True)
class Order:
    number: str
    supplier_id: str
    currency: str
    items: tuple[OrderItem, ...]

    @property
    def net(self) -> Decimal:
        return sum((i.quantity * i.unit_price for i in self.items), Decimal(0))


class OrderSource(Protocol):
    """Every method may raise; the pipeline then sends the invoice to review."""

    def supplier(self, supplier_id: str) -> Supplier | None: ...

    def suppliers(self) -> list[Supplier]:
        """Everyone; only needed to suggest orders for an invoice without a valid order number."""

    def order(self, number: str) -> Order | None: ...

    def orders_of(self, supplier_id: str) -> list[Order]: ...

    def received(self, number: str) -> dict[str, Decimal] | None:
        """Quantity received per order item, or None when the order has no goods receipt at all."""


def parse_supplier(row: dict[str, Any]) -> Supplier:
    return Supplier(row["Supplier"], row["SupplierName"], row["VATRegistration"] or None)


def parse_order(row: dict[str, Any]) -> Order:
    items = tuple(
        OrderItem(i["PurchaseOrderItem"], i["Material"], i["PurchaseOrderItemText"], Decimal(i["OrderQuantity"]),
                  Decimal(i["NetPriceAmount"]) / Decimal(i["NetPriceQuantity"]), i["TaxCode"])
        for i in row["to_PurchaseOrderItem"]["results"]
    )  # fmt: skip
    return Order(row["PurchaseOrder"], row["Supplier"], row["DocumentCurrency"], items)


def sum_receipts(rows: list[dict[str, Any]]) -> dict[str, Decimal] | None:
    """Movement 101 is a goods receipt, 102 its reversal."""
    sign, total = {"101": 1, "102": -1}, dict[str, Decimal]()
    for row in rows:
        item = row["PurchaseOrderItem"]
        quantity = Decimal(row["QuantityInEntryUnit"]) * sign.get(row["GoodsMovementType"], 0)
        total[item] = total.get(item, Decimal(0)) + quantity
    return total or None


class LocalOrders:
    def __init__(self, path: Path) -> None:
        data = json.loads(path.read_text(encoding="utf-8"))
        self._suppliers = [parse_supplier(row) for row in data["A_Supplier"]]
        self._orders = {row["PurchaseOrder"]: parse_order(row) for row in data["A_PurchaseOrder"]}
        self._receipts: dict[str, list[dict[str, Any]]] = defaultdict(list)  # by order, not scanned per call
        for row in data["A_MaterialDocumentItem"]:
            self._receipts[row["PurchaseOrder"]].append(row)

    def supplier(self, supplier_id: str) -> Supplier | None:
        return next((s for s in self._suppliers if s.id == supplier_id), None)

    def suppliers(self) -> list[Supplier]:
        return self._suppliers

    def order(self, number: str) -> Order | None:
        return self._orders.get(number)

    def orders_of(self, supplier_id: str) -> list[Order]:
        return [order for order in self._orders.values() if order.supplier_id == supplier_id]

    def received(self, number: str) -> dict[str, Decimal] | None:
        return sum_receipts(self._receipts.get(number, []))
