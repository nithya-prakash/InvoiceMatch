"""Made-up master data and the invoice model shared by the PDF and XML renderers."""

from dataclasses import dataclass, field
from datetime import date
from decimal import ROUND_HALF_UP, Decimal

CENT = Decimal("0.01")


def cents(value: Decimal) -> Decimal:
    return value.quantize(CENT, ROUND_HALF_UP)


@dataclass(frozen=True)
class Party:
    name: str
    street: str
    city: str  # postcodes start with 00, which Germany does not assign
    id: str = ""
    vat_id: str | None = None
    tax_number: str | None = None
    vat_rate: int = 19
    layout: str = "classic"
    prefix: str = ""
    products: tuple[tuple[str, str], ...] = ()

    @property
    def address(self) -> str:
        return f"{self.street}, {self.city}"

    @property
    def iban(self) -> str:
        """Valid check digits, but bank code 00000000 does not exist."""
        account = f"00000000{self.id:0>10}"
        return f"DE{98 - int(account + '131400') % 97:02d}{account}"


@dataclass(frozen=True)
class Line:
    material: str
    description: str
    quantity: int
    unit_price: Decimal

    @property
    def total(self) -> Decimal:
        return cents(self.quantity * self.unit_price)


@dataclass
class Invoice:
    """Exactly what is printed on the document, planted error included."""

    supplier: Party
    number: str | None
    issued: date
    delivered: date | None
    po_number: str | None
    lines: list[Line]
    vat_rate: int
    net: Decimal
    vat: Decimal
    gross: Decimal
    channel: str = ""
    error: str | None = None
    variant: str | None = None
    codes: list[str] = field(default_factory=list)
    original: "Invoice | None" = None
    file: str = ""

    @property
    def note(self) -> str | None:
        return None if self.vat_rate else "Gemäß § 19 UStG wird keine Umsatzsteuer berechnet."


def fake_vat_id(seed: int) -> str:
    """Nine digits that fail the official check (ISO 7064 MOD 11,10), so no company can own the ID."""
    digits = f"9990{seed:04d}"
    product = 10
    for digit in digits:
        product = ((int(digit) + product) % 10 or 10) * 2 % 11
    return f"DE{digits}{((11 - product) % 10 + 1) % 10}"


BUYER = Party("Musterwerk Maschinenbau GmbH", "Musterallee 1", "00100 Musterstadt", "1000", fake_vat_id(1))

# name, street, city, VAT rate, layout, material prefix, products with base prices
_SUPPLIERS: list[tuple[str, str, str, int, str, str, str]] = [
    ("Muster Metallbau GmbH", "Musterstraße 12", "00211 Musterhausen", 19, "classic", "MB",
     "Stahlwinkel 48.30|Lochblech 27.90|Vierkantrohr 33.15|Unterlegscheibe 0.12|Gewindestange 6.45"),
    ("Beispiel Elektrotechnik GmbH", "Beispielweg 4", "00322 Beispielstadt", 19, "twopage", "EL",
     "Schütz 38.75|Sicherungsautomat 11.20|Steuerleitung 64.90|Kabelbinder 0.08|Netzteil 89.50"),
    ("Fiktiv Verpackungen KG", "Fiktivgasse 7", "00433 Fiktivdorf", 19, "modern", "VP",
     "Faltkarton 0.85|Stretchfolie 23.40|Palettenhaube 31.60|Klebeband 2.15|Holzkiste 57.00"),
    ("Probe Bürobedarf GmbH", "Probeplatz 3", "00544 Probstadt", 19, "dense", "BB",
     "Kopierpapier 24.95|Tonerkartusche 78.40|Ordner 2.35|Kugelschreiber 0.49|Whiteboard 112.00"),
    ("Phantasie Werkzeuge GmbH & Co. KG", "Phantasieweg 21", "00655 Phantasiehafen", 19, "twopage", "WZ",
     "Hartmetallbohrer 42.80|Wendeschneidplatte 9.75|Drehmomentschlüssel 134.00|Sägeblatt 21.60|Feile 7.30"),
    ("Exempel Fachbuch GmbH", "Exempelstraße 9", "00766 Exempelburg", 7, "classic", "FB",
     "Tabellenbuch Metall 29.80|Fachkunde Mechatronik 46.50|Normensammlung 98.00|Lernheft CNC 12.40"),
    ("Platzhalter Lebensmittel GmbH", "Platzhalterweg 5", "00877 Platzhalten", 7, "dense", "LM",
     "Kaffeebohnen 23.90|Teebeutel Karton 21.45|Haferkekse 3.10|Vollmilch Karton 13.20|Nussmischung 26.75"),
    ("Fantasia Reinigungsbedarf GmbH", "Fantasiaring 16", "00988 Fantasiental", 19, "modern", "RB",
     "Industriereiniger 34.20|Putztuchrolle 22.10|Handschuhe 8.90|Müllsack 0.35|Bodenwischer 41.00"),
    ("Musterplast Kunststofftechnik AG", "Kunstweg 30", "00199 Mustertal", 19, "twopage", "KT",
     "Spritzgussgehäuse 25.60|Dichtring 0.27|Abdeckhaube 36.40|Führungsschiene 52.10|Griffschale 4.85"),
    ("Erika Beispiel Schilderwerkstatt", "Hinterhof 2", "00288 Beispielheim", 0, "classic", "SW",
     "Warnschild 22.50|Typenschild 5.40|Türschild 28.00|Aufkleber 0.95"),
]  # fmt: skip

SUPPLIERS = [
    Party(
        name, street, city, str(70000 + i),
        fake_vat_id(100 + i) if rate else None,
        None if rate else "000/000/00010",
        rate, layout, prefix,
        tuple((a, b) for a, b in (item.rsplit(" ", 1) for item in products.split("|"))),
    )
    for i, (name, street, city, rate, layout, prefix, products) in enumerate(_SUPPLIERS, 1)
]  # fmt: skip


def materials(supplier: Party) -> list[tuple[str, str, Decimal]]:
    """Every product in four sizes: material number, description, unit price."""
    sizes = (("S", "1"), ("M", "1.4"), ("L", "1.9"), ("XL", "2.6"))
    return [
        (f"{supplier.prefix}-{i}{j}0", f"{name}, Größe {size}", cents(Decimal(price) * Decimal(factor)))
        for i, (name, price) in enumerate(supplier.products, 1)
        for j, (size, factor) in enumerate(sizes, 1)
    ]
