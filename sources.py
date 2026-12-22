"""Локальные источники демонстрационного склада."""

import json
import sqlite3
import time
from decimal import Decimal
from io import BytesIO
from pathlib import Path
from typing import Literal
from zipfile import ZipFile

from openpyxl import Workbook, load_workbook
from pydantic import BaseModel, ConfigDict, Field, model_validator

from demo_goods import GOODS
from quantities import Unit, add, quantity

MAX_ROWS = 100_000
MAX_BYTES = 48 * 1024 * 1024
MAX_EXPANDED = 128 * 1024 * 1024
ROOT = Path(__file__).parent / "data"
HEAD = ["Кабель", "Цена, ₽/м", "Остаток, м", "Резерв, м", "Макс. свободный отрезок, м"]
PRODUCT_HEAD = ["Товар", "Цена, ₽/ед.", "Остаток", "Резерв", "Макс. свободный отрезок, м"]
UNIT_HEAD = "Единица"
TECH = ["Изоляция", "Дымовыделение", "Гибкость"]
DEMO_SPECS = {
    "Демо А": ("ПВХ", "обычное", "стандартная"),
    "Демо Б": ("ПВХ", "пониженное", "стандартная"),
    "Демо В": ("резина", None, "повышенная"),
}
SEED = [
    ("ВВГнг 3×2,5", 89, 160, 60, 100),
    ("ВВГнг 3×1,5", 63, 350, 50, 250),
    ("ПВС 2×1,5", 48, 0, 0, 0),
    ("КГ 3×4", 156, 150, 0, 50),
    *[
        (f"Медь {cores}×2,5 (Демо {manufacturer})", price, amount, 5, amount - 5)
        for cores, base in ((3, 80), (6, 150))
        for manufacturer, price, amount in (
            ("А", base, 105),
            ("Б", base + 10, 65),
            ("В", base + 15, 17),
        )
    ],
]


DEMO_UNITS = {name: unit for name, _, _, _, unit in GOODS}
SEED.extend((n, p, a, r, None) for n, p, a, r, _ in GOODS)


class Item(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    name: str = Field(pattern=r"^[А-Яа-яЁёA-Za-z0-9×.,() -]{2,64}$")
    sku: str | None = Field(
        default=None, pattern=r"^[A-Za-zА-Яа-яЁё0-9][A-Za-zА-Яа-яЁё0-9.-]{0,39}$"
    )
    aliases: str | None = Field(default=None, pattern=r"^[А-Яа-яЁёA-Za-z0-9×.,() |_-]{2,320}$")
    price: int = Field(gt=0, le=10**9)
    unit: Unit = "м"
    amount: int | float
    reserved: int | float
    longest: int | None = Field(ge=0)

    insulation: Literal["ПВХ", "резина", "полиэтилен"] | None = None
    smoke: Literal["обычное", "пониженное"] | None = None
    flexibility: Literal["стандартная", "повышенная"] | None = None

    @property
    def free(self):
        return add(self.amount, -self.reserved, self.unit)

    @model_validator(mode="after")
    def check(self):
        self.amount = quantity(self.amount, self.unit)
        self.reserved = quantity(self.reserved, self.unit)
        if self.unit != "м" and self.longest is not None:
            raise ValueError("Отрезки применимы только к метрам")
        if self.reserved > self.amount or (
            self.longest is not None
            and (self.longest > self.free or bool(self.longest) != bool(self.free))
        ):
            raise ValueError("Неверные остатки")
        return self


def kopecks(price):
    if not isinstance(price, (int, float, str)) or str(price).startswith("="):
        raise ValueError
    value = Decimal(str(price)) * 100
    if not value.is_finite() or not 0 < value <= 10**9 or value != int(value):
        raise ValueError
    return int(value)


def init(folder=ROOT, *, seed_excel=True):
    folder.mkdir(exist_ok=True, parents=True)
    with sqlite3.connect(folder / "demo.db") as db:
        db.execute(
            "CREATE TABLE IF NOT EXISTS warehouse(name TEXT PRIMARY KEY,price INTEGER,amount INTEGER,reserved INTEGER,longest INTEGER)"
        )
        if "unit" not in {row[1] for row in db.execute("PRAGMA table_info(warehouse)")}:
            db.execute("ALTER TABLE warehouse ADD COLUMN unit TEXT NOT NULL DEFAULT 'м'")
        db.executemany(
            "INSERT OR IGNORE INTO warehouse(name,price,amount,reserved,longest,unit) VALUES(?,?,?,?,?,?)",
            [(n, kopecks(p), a, r, length, DEMO_UNITS.get(n, "м")) for n, p, a, r, length in SEED],
        )
        db.execute(
            "CREATE TABLE IF NOT EXISTS messages(id TEXT PRIMARY KEY, source TEXT, body TEXT, result TEXT, state TEXT, created TEXT DEFAULT CURRENT_TIMESTAMP)"
        )
    if (
        seed_excel
        and not (folder / "stock.xlsx").exists()
        and not (folder / "catalog-excel.db").exists()
        and not (folder / "excel-map.json").exists()
    ):
        book = Workbook()
        sheet = book.worksheets[0]
        sheet.append(PRODUCT_HEAD + TECH + [UNIT_HEAD])
        for row in SEED:
            manufacturer = row[0].partition(" (")[2].removesuffix(")")
            sheet.append(
                row
                + DEMO_SPECS.get(manufacturer, (None, None, None))
                + (DEMO_UNITS.get(row[0], "м"),)
            )
        for col in "ABCDEFGHI":
            sheet.column_dimensions[col].width = 32
        book.save(folder / "stock.xlsx")


def excel_book(content):
    if len(content) > MAX_BYTES:
        raise ValueError
    with ZipFile(BytesIO(content)) as archive:
        files = archive.infolist()
        if (
            len(files) > 80
            or sum(f.file_size for f in files) > MAX_EXPANDED
            or any(f.filename.lower().endswith(".bin") for f in files)
        ):
            raise ValueError
    return load_workbook(BytesIO(content), read_only=True, keep_links=False)


def excel_rows(content):
    deadline = time.perf_counter() + 120
    book = excel_book(content)
    try:
        if len(book.worksheets) != 1:
            raise ValueError
        sheet = book.worksheets[0]
        # Не доверяем объявленным размерам листа. Читаем все фактические строки.
        sheet.reset_dimensions()
        rows = sheet.iter_rows(values_only=True)
        header = list(next(rows, ()))
        width = len(header)
        extra = {}
        for title, field in (("Синонимы", "aliases"), ("Артикул", "sku")):
            if header[-1:] == [title]:
                header.pop()
                extra[field] = len(header)
        if header not in (
            HEAD,
            HEAD + TECH,
            PRODUCT_HEAD + [UNIT_HEAD],
            PRODUCT_HEAD + TECH + [UNIT_HEAD],
        ):
            raise ValueError
        for index, row in enumerate(rows, 1):
            if index > MAX_ROWS or len(row) > width or time.perf_counter() > deadline:
                raise ValueError
            row = tuple(row) + (None,) * (width - len(row))
            yield excel_item(row[: len(header)], **{key: row[idx] for key, idx in extra.items()})
    finally:
        book.close()


def excel(content):
    return list(excel_rows(content))


def excel_item(row, sku=None, aliases=None):
    name, price, amount, reserved, longest, *other = row
    unit = other.pop() if len(other) in (1, 4) else "м"
    insulation, smoke, flexibility = other or (None, None, None)
    return Item(
        sku=sku,
        aliases=aliases,
        name=name,
        price=kopecks(price),
        amount=amount,
        reserved=reserved,
        longest=longest,
        unit=unit,
        insulation=insulation,
        smoke=smoke,
        flexibility=flexibility,
    )


def bitrix(call, products, store=1, group=1, *, units=None):
    """call(method, params) возвращает объект REST. Один склад и один вид цены."""

    def fetch(method, key, fields, filters):
        reply = call(
            method,
            {"select": ["productId", *fields], "filter": {"productId": list(products), **filters}},
        )
        if "next" in reply or "error" in reply:
            raise ValueError
        rows = reply["result"][key]
        indexed = {int(row["productId"]): row for row in rows}
        if len(rows) != len(products) or indexed.keys() != products.keys():
            raise ValueError
        return indexed

    stock = fetch(
        "catalog.storeproduct.list",
        "storeProducts",
        ["storeId", "amount", "quantityReserved"],
        {"storeId": store},
    )
    prices = fetch(
        "catalog.price.list",
        "prices",
        ["catalogGroupId", "price", "currency"],
        {"catalogGroupId": group},
    )
    items = []
    for pid, name in products.items():
        s, p = stock[pid], prices[pid]
        if s["storeId"] != store or p["catalogGroupId"] != group or p["currency"] != "RUB":
            raise ValueError
        items.append(
            Item(
                name=name,
                unit=units[pid] if units is not None else "м",
                price=kopecks(p["price"]),
                amount=s["amount"],
                reserved=s["quantityReserved"],
                longest=None,
            )
        )
    return items


def fixture(method, params):
    if method == "catalog.price.list":
        return {
            "result": {
                "prices": [
                    dict(productId=i, catalogGroupId=1, price=p, currency="RUB")
                    for i, (_, p, *_) in enumerate(SEED, 1)
                ]
            }
        }
    return {
        "result": {
            "storeProducts": [
                dict(productId=i, storeId=1, amount=a, quantityReserved=r)
                for i, (_, _, a, r, _) in enumerate(SEED, 1)
            ]
        }
    }


def json_rows(content):
    if len(content) > MAX_BYTES:
        raise ValueError
    rows = json.loads(content.decode("utf-8-sig"))
    if not isinstance(rows, list) or not 1 <= len(rows) <= MAX_ROWS:
        raise ValueError
    return (Item.model_validate(row) for row in rows)


def from_json(content):
    return list(json_rows(content))


class SnapshotAgeError(ValueError):
    """Файл устарел или часы системы отстают."""


def snapshot(source, folder=ROOT):
    if source in ("excel", "export"):
        # Совместимость с проверками, которым нужен полный редактируемый список.
        from catalog import snapshot as indexed

        return indexed(source, folder).all()
    if source == "bitrix":
        products = {i: r[0] for i, r in enumerate(SEED, 1)}
        return bitrix(
            fixture, products, units={i: DEMO_UNITS.get(n, "м") for i, n in products.items()}
        )
    if source != "onec":
        raise ValueError
    with sqlite3.connect(folder / "demo.db") as db:
        db.row_factory = sqlite3.Row
        return [Item(**dict(row)) for row in db.execute("SELECT * FROM warehouse")]
