"""Локальные источники демонстрационного склада. Количество в метрах."""

import json
import sqlite3
from datetime import UTC, datetime
from decimal import Decimal
from io import BytesIO
from pathlib import Path
from typing import Literal
from zipfile import ZipFile

from openpyxl import Workbook, load_workbook
from pydantic import BaseModel, ConfigDict, Field, model_validator

ROOT = Path(__file__).parent / "data"
HEAD = ["Кабель", "Цена, ₽/м", "Остаток, м", "Резерв, м", "Макс. свободный отрезок, м"]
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


class Item(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    name: str = Field(pattern=r"^[А-Яа-яA-Za-z0-9×.,() -]{2,64}$")
    price: int = Field(gt=0, le=10**9)
    amount: int = Field(ge=0, le=10**7)
    reserved: int = Field(ge=0)
    longest: int | None = Field(ge=0)

    insulation: Literal["ПВХ", "резина", "полиэтилен"] | None = None
    smoke: Literal["обычное", "пониженное"] | None = None
    flexibility: Literal["стандартная", "повышенная"] | None = None

    @property
    def free(self):
        return self.amount - self.reserved

    @model_validator(mode="after")
    def check(self):
        if self.free < 0 or (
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


def init(folder=ROOT):
    folder.mkdir(exist_ok=True, parents=True)
    with sqlite3.connect(folder / "demo.db") as db:
        db.execute(
            "CREATE TABLE IF NOT EXISTS warehouse(name TEXT PRIMARY KEY,price INTEGER,amount INTEGER,reserved INTEGER,longest INTEGER)"
        )
        db.executemany(
            "INSERT OR IGNORE INTO warehouse VALUES(?,?,?,?,?)",
            [(n, kopecks(p), a, r, length) for n, p, a, r, length in SEED],
        )
        db.execute(
            "CREATE TABLE IF NOT EXISTS messages(id TEXT PRIMARY KEY, source TEXT, body TEXT, result TEXT, state TEXT, created TEXT DEFAULT CURRENT_TIMESTAMP)"
        )
    if not (folder / "stock.xlsx").exists():
        book = Workbook()
        sheet = book.worksheets[0]
        sheet.append(HEAD + TECH)
        for row in SEED:
            manufacturer = row[0].partition(" (")[2].removesuffix(")")
            sheet.append(row + DEMO_SPECS.get(manufacturer, (None, None, None)))
        for col in "ABCDEFGH":
            sheet.column_dimensions[col].width = 32
        book.save(folder / "stock.xlsx")


def excel(content):
    if len(content) > 512000:
        raise ValueError
    with ZipFile(BytesIO(content)) as archive:
        files = archive.infolist()
        if (
            len(files) > 80
            or sum(f.file_size for f in files) > 2000000
            or any(f.filename.lower().endswith(".bin") for f in files)
        ):
            raise ValueError
    book = load_workbook(BytesIO(content), read_only=True, keep_links=False)
    try:
        if len(book.worksheets) != 1:
            raise ValueError
        sheet = book.worksheets[0]
        if sheet.max_column not in (5, 8) or not 2 <= sheet.max_row <= 101:
            raise ValueError
        rows = sheet.iter_rows(max_row=sheet.max_row, max_col=8, values_only=True)
        if list(next(rows)) != HEAD + (TECH if sheet.max_column == 8 else [None] * 3):
            raise ValueError
        return [
            Item(
                name=n,
                price=kopecks(p),
                amount=a,
                reserved=r,
                longest=length,
                insulation=i,
                smoke=s,
                flexibility=f,
            )
            for n, p, a, r, length, i, s, f in rows
        ]
    finally:
        book.close()


def bitrix(call, products, store=1, group=1):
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


def from_json(content):
    if len(content) > 512000:
        raise ValueError
    rows = json.loads(content.decode("utf-8-sig"))
    if not isinstance(rows, list) or not 1 <= len(rows) <= 100:
        raise ValueError
    return [Item.model_validate(row) for row in rows]


class SnapshotAgeError(ValueError):
    """Файл устарел или часы системы отстают."""


def snapshot(source, folder=ROOT):
    if source in ("excel", "export"):
        path = folder / ("stock.xlsx" if source == "excel" else "onec.json")
        age = datetime.now(UTC).timestamp() - path.stat().st_mtime
        if age < 0:
            raise SnapshotAgeError(f"Дата data/{path.name} в будущем. Проверьте часы компьютера.")
        if age > 86400:
            raise SnapshotAgeError(f"Файл data/{path.name} старше 24 часов. Обновите выгрузку.")
        with path.open("rb") as stream:
            return (excel if source == "excel" else from_json)(stream.read(512001))
    if source == "bitrix":
        return bitrix(fixture, {i: r[0] for i, r in enumerate(SEED, 1)})
    if source != "onec":
        raise ValueError
    with sqlite3.connect(folder / "demo.db") as db:
        db.row_factory = sqlite3.Row
        return [Item(**dict(row)) for row in db.execute("SELECT * FROM warehouse")]
