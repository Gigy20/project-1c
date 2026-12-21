"""Настройка локального stock.xlsx без загрузки прайса снаружи."""

import hashlib
import json
import re
import tempfile
import time
from contextlib import closing
from decimal import Decimal
from pathlib import Path
from typing import Literal

from fastapi import HTTPException, Query
from fastapi.responses import FileResponse
from pydantic import BaseModel, ConfigDict, Field, model_validator

from quantities import Unit
from quotes import ALIASES
from sources import MAX_BYTES, MAX_ROWS, Item, excel_book, excel_rows, kopecks

KEYS = Literal[
    "name",
    "sku",
    "aliases",
    "price",
    "amount",
    "reserved",
    "unit",
    "longest",
    "insulation",
    "smoke",
    "flexibility",
]
PROFILE = "excel-map.json"


class Profile(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    sheet: str = Field(min_length=1, max_length=64)
    row: int = Field(ge=1, le=100)
    fields: dict[KEYS, str]
    balance: Literal["total", "free", "none"]
    currency: Literal["rub", "kop"]
    default_unit: Unit | None = None

    @model_validator(mode="after")
    def check(self):
        names = list(self.fields.values())
        if not {"name", "price", "amount"} <= self.fields.keys() or len(names) != len(set(names)):
            raise ValueError("Нужны разные столбцы названия, цены и количества")
        if ("reserved" in self.fields) != (self.balance == "total"):
            raise ValueError("Резерв выбирается только для общего остатка")
        if ("unit" in self.fields) == bool(self.default_unit):
            raise ValueError("Укажите либо столбец единицы, либо единую меру")
        return self


class Setup(BaseModel):
    model_config = ConfigDict(extra="forbid")
    profile: Profile | None
    revision: str = Field(pattern="^[0-9a-f]{64}$")


def raw_profile(folder):
    try:
        with (folder / PROFILE).open("rb") as stream:
            data = stream.read(16385)
    except FileNotFoundError:
        return None
    if len(data) > 16384 or not data:
        raise ValueError
    return data


def token(data):
    return hashlib.sha256(data).hexdigest()


def profile_token(folder):
    data = raw_profile(folder)
    return token(data) if data else None


def read_price(folder):
    with (folder / "stock.xlsx").open("rb") as f:
        return f.read(MAX_BYTES + 1)


def headers(sheet, row):
    sheet.reset_dimensions()
    raw = next(sheet.iter_rows(min_row=row, max_row=row, values_only=True), ())
    if len(raw) > 128:
        return []
    return [str(x).strip() if x is not None else "" for x in raw]


def revision(folder):
    from catalog import signature

    return token(signature("excel", folder).encode())


def inspect_sheet(folder, sheet=None, row=None):
    before = revision(folder)
    saved = raw_profile(folder)
    active = Profile.model_validate_json(saved) if saved else None
    with closing(excel_book(read_price(folder))) as book:
        sheets = [s.title for s in book.worksheets]
        if not sheets or len(sheets) > 20:
            raise ValueError
        selected = sheet or (active.sheet if active and active.sheet in sheets else sheets[0])
        number = row or (active.row if active and selected == active.sheet else 1)
        cols = headers(book[selected], number)
    if revision(folder) != before:
        raise ValueError
    return dict(
        sheets=sheets,
        sheet=selected,
        row=number,
        headers=cols,
        revision=before,
        profile=active.model_dump() if active else None,
    )


def numeric(value):
    if type(value) not in (str, int, float):
        raise ValueError
    raw = str(value).strip().replace("\u00a0", " ").replace("\u202f", " ")
    if not re.fullmatch(r"(?:[0-9]{1,12}|[0-9]{1,3}(?: [0-9]{3}){1,3})(?:[,.][0-9]{1,3})?", raw):
        raise ValueError
    d = Decimal(raw.replace(" ", "").replace(",", "."))
    return int(d) if d == int(d) else float(d)


def converted(values, profile):
    data = dict(values)
    price = numeric(data["price"])
    if profile.currency == "rub":
        price = kopecks(price)
    data["price"] = price
    if profile.default_unit:
        data["unit"] = profile.default_unit
    else:
        unit = str(data["unit"]).strip().casefold().rstrip(".")
        data["unit"] = ALIASES.get(unit, unit)
    data["amount"] = numeric(data["amount"])
    data["reserved"] = numeric(data.get("reserved", 0))
    data["longest"] = numeric(data["longest"]) if data.get("longest") is not None else None
    if type(data.get("sku")) is int:
        data["sku"] = str(data["sku"])
    return Item.model_validate(data)


def custom_rows(content, profile):
    deadline = time.perf_counter() + 120
    with closing(excel_book(content)) as book:
        if len(book.worksheets) > 20 or profile.sheet not in book.sheetnames:
            raise ValueError
        sheet = book[profile.sheet]
        cols = headers(sheet, profile.row)
        if any(
            not field or len(field) > 160 or cols.count(field) != 1
            for field in profile.fields.values()
        ):
            raise ValueError
        indices = {key: cols.index(col) for key, col in profile.fields.items()}
        for number, row in enumerate(sheet.iter_rows(min_row=profile.row + 1, values_only=True), 1):
            if number > MAX_ROWS or len(row) > 128 or time.perf_counter() > deadline:
                raise ValueError
            if all(x is None for x in row):
                continue
            values = {k: row[idx] if idx < len(row) else None for k, idx in indices.items()}
            try:
                yield converted(values, profile)
            except ValueError as exc:
                raise RowError(f"Проверьте значения в строке {number + profile.row}.") from exc


class RowError(ValueError):
    pass


def mapped_rows(content, folder):
    raw = raw_profile(folder)
    return custom_rows(content, Profile.model_validate_json(raw)) if raw else excel_rows(content)


def preview(folder, profile, expected):
    if revision(folder) != expected:
        raise ValueError
    content = read_price(folder)
    with closing(custom_rows(content, profile) if profile else excel_rows(content)) as rows:
        result = [item for _, item in zip(range(3), rows, strict=False)]
    if not result or revision(folder) != expected:
        raise ValueError
    return result


def save(folder, profile, expected):
    from catalog import build, connect, signature

    with closing(connect(folder / "catalog-excel.db")) as db, db:
        db.execute("BEGIN IMMEDIATE")
        original = signature("excel", folder)
        if token(original.encode()) != expected:
            raise ValueError
        content = read_price(folder)
        size = build(db, custom_rows(content, profile) if profile else excel_rows(content))
        if revision(folder) != expected:
            raise ValueError
        target = folder / PROFILE
        if profile:
            with tempfile.NamedTemporaryFile(dir=folder, delete=False) as f:
                temp = Path(f.name)
                f.write(profile.model_dump_json().encode())
            try:
                temp.replace(target)
            finally:
                temp.unlink(missing_ok=True)
        else:
            target.unlink(missing_ok=True)
        # Никогда не помечаем старые строки версией файла, заменённого при записи профиля.
        stamp = signature("excel", folder)
        if json.loads(stamp)[:-1] != json.loads(original)[:-1]:
            raise ValueError
        db.execute("DELETE FROM version")
        db.execute("INSERT INTO version VALUES(?,?)", (stamp, size))
    return size


def guarded(action, *args):
    try:
        return action(*args)
    except RowError as exc:
        raise HTTPException(422, str(exc)) from exc
    except Exception as exc:
        raise HTTPException(
            422,
            "Проверьте свежесть stock.xlsx, заголовки и уникальность артикулов. Если файл менялся, перечитайте его.",
        ) from exc


def install_excel(app, folder):
    @app.get("/excel")
    def page():
        return FileResponse(Path(__file__).with_name("excel.html"))

    @app.get("/api/excel")
    def inspect(sheet: str | None = None, row: int | None = Query(None, ge=1, le=100)):
        return guarded(inspect_sheet, folder, sheet, row)

    @app.post("/api/excel/preview")
    def sample(body: Setup):
        return guarded(preview, folder, body.profile, body.revision)

    @app.post("/api/excel")
    def apply(body: Setup):
        return {"count": guarded(save, folder, body.profile, body.revision)}
