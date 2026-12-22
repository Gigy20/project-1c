"""Индексы локальных прайсов. Старая версия недоступна с момента изменения источника."""

import json
import re
import sqlite3
import threading
import time
from contextlib import closing, contextmanager
from dataclasses import dataclass
from decimal import Decimal
from difflib import SequenceMatcher
from pathlib import Path

import sources
from excel_map import mapped_rows, profile_token
from options import cable_fields
from quotes import lookup_keys, normal, product_key
from sources import MAX_BYTES, ROOT, Item, SnapshotAgeError

INTERVAL = {"excel": 30, "export": 60, "bitrix": 60}
FILES = {"excel": "stock.xlsx", "export": "onec.json"}
VERSION = 2


def signature(source, folder):
    if source == "export" and (folder / "sync.failed").exists():
        raise SnapshotAgeError("Ошибочная выгрузка. Дождитесь успешной синхронизации.")
    if source == "bitrix":
        return f"{VERSION}:fixture:{int(time.time() // 60)}"
    try:
        info = (folder / FILES[source]).stat()
    except OSError as exc:
        raise SnapshotAgeError("Нет доступа к источнику склада.") from exc
    if not 0 <= time.time() - info.st_mtime <= 86400:
        raise SnapshotAgeError(f"Файл {FILES[source]} старше 24 часов или датирован будущим.")
    return json.dumps(
        [
            VERSION,
            info.st_ino,
            info.st_size,
            info.st_mtime_ns,
            info.st_ctime_ns,
            profile_token(folder) if source == "excel" else None,
        ]
    )


def rows(source, folder):
    if source == "bitrix":
        return sources.snapshot("bitrix", folder)
    with (folder / FILES[source]).open("rb") as stream:
        content = stream.read(MAX_BYTES + 1)
    return mapped_rows(content, folder) if source == "excel" else sources.json_rows(content)


def connect(path):
    db = sqlite3.connect(path, timeout=125)
    db.execute("PRAGMA trusted_schema=OFF")
    return db


def current(db):
    if not db.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='version'"
    ).fetchone():
        return None
    return db.execute("SELECT stamp,size FROM version").fetchone()


def build(db, items):
    db.execute("CREATE TABLE IF NOT EXISTS version(stamp TEXT,size INTEGER)")
    db.execute("""CREATE TABLE IF NOT EXISTS products(
        id INTEGER PRIMARY KEY, code TEXT UNIQUE, stock_key TEXT UNIQUE,
        category TEXT, cable TEXT, payload TEXT NOT NULL)""")
    db.execute("CREATE TABLE IF NOT EXISTS names(key TEXT PRIMARY KEY,id INTEGER NOT NULL)")
    db.execute("CREATE INDEX IF NOT EXISTS categories ON products(category)")
    db.execute("CREATE INDEX IF NOT EXISTS cables ON products(cable)")
    db.execute("DELETE FROM names")
    db.execute("DELETE FROM products")
    count = 0
    for count, item in enumerate(items, 1):
        code = product_key(item.name)
        if not code or count > sources.MAX_ROWS:
            raise ValueError
        group = product_key(item.name.split("(")[0]) if "(" in item.name else None
        fields = cable_fields(item.name)
        cable = f"{fields[1]}:{fields[2].normalize()}" if fields else None
        db.execute(
            "INSERT INTO products VALUES(?,?,?,?,?,?)",
            (count, code, normal(item.name), group, cable, item.model_dump_json()),
        )
        db.executemany(
            "INSERT INTO names VALUES(?,?)", ((alias, count) for alias in lookup_keys(item))
        )
    if not count:
        raise ValueError
    return count


def sync(db, source, folder, stamp):
    cached = current(db)
    if cached and cached[0] == stamp:
        return cached
    db.execute("BEGIN IMMEDIATE")
    stamp = signature(source, folder)
    cached = current(db)
    if cached and cached[0] == stamp:
        return cached
    count = build(db, rows(source, folder))
    if stamp != signature(source, folder):
        raise SnapshotAgeError("Склад изменился во время импорта. Повторите проверку.")
    db.execute("DELETE FROM version")
    db.execute("INSERT INTO version VALUES(?,?)", (stamp, count))
    return stamp, count


@dataclass(frozen=True)
class Catalog:
    source: str
    folder: Path
    stamp: str
    size: int
    adjust: object = None

    @property
    def path(self):
        return self.folder / f"catalog-{self.source}.db"

    def check(self):
        if self.stamp != signature(self.source, self.folder):
            raise SnapshotAgeError("Данные изменились. Обновите расчёт.")

    def query(self, sql, params=()):
        self.check()
        with closing(connect(self.path)) as db:
            db.execute("BEGIN")
            if current(db) != (self.stamp, self.size):
                raise SnapshotAgeError("Версия склада изменилась.")
            result = [Item.model_validate_json(row[0]) for row in db.execute(sql, params)]
        self.check()
        return self.adjust(result) if callable(self.adjust) else result

    def all(self):
        return self.query("SELECT payload FROM products ORDER BY id")

    def page(self, offset, limit):
        return self.query(
            "SELECT payload FROM products WHERE id>? ORDER BY id LIMIT ?", (offset, limit)
        )

    def select(self, keys):
        if not keys:
            return []
        marks = ",".join("?" for _ in keys)
        return self.query(
            f"SELECT payload FROM products WHERE id IN (SELECT id FROM names WHERE key IN ({marks}))",
            tuple(keys),
        )

    def for_order(self, order, category):
        keys = [row[0] for row in order] if order else [category]
        selected = self.select(keys)
        if selected or len(keys) != 1:
            return selected
        group = "черепица" if keys[0] == "черепица для крыши" else keys[0]
        return self.query("SELECT payload FROM products WHERE category=? LIMIT 9", (group,))

    def suggest(self, code, unit):
        # Подсказка только по тексту. Цифры в марке и артикуле не исправляем.
        if not re.fullmatch(r"[а-яёa-z][а-яёa-z -]{6,63}", code):
            return None
        rows = self.query(
            "SELECT payload FROM products WHERE code>=? AND code<? LIMIT 51",
            (code[:3], code[:3] + chr(0x10FFFF)),
        )
        if len(rows) > 50:
            return None
        matches = [
            row
            for row in rows
            if row.unit == unit
            and not re.search(r"\d", row.name)
            and SequenceMatcher(None, code, product_key(row.name)).ratio() >= 0.9
        ]
        return matches[0] if len(matches) == 1 else None

    def for_specs(self, facts):
        spec = f"{facts.cores}:{Decimal(facts.section).normalize()}"
        result = self.query("SELECT payload FROM products WHERE cable=? LIMIT 101", (spec,))
        if len(result) > 100:
            raise ValueError("Слишком много вариантов. Уточните марку.")
        return result


def snapshot(source, folder=ROOT):
    if source == "onec":
        return sources.snapshot(source, folder)
    if source not in INTERVAL:
        raise ValueError
    stamp = signature(source, folder)
    path = folder / f"catalog-{source}.db"
    try:
        with closing(connect(path)) as db, db:
            stamp, size = sync(db, source, folder, stamp)
        return Catalog(source, folder, stamp, size)
    except SnapshotAgeError:
        raise
    except Exception as exc:
        raise ValueError("Не удалось обновить склад. Проверьте источник и формат.") from exc


@contextmanager
def watching(folder, selected, *, optional_export=False):
    """Проверка по таймеру во время работы приложения, дополнительно к проверке при запросе."""
    stop = threading.Event()

    def monitor():
        due = dict.fromkeys(selected, 0.0)
        failed = set()
        while not stop.is_set():
            for source in due:
                if stop.is_set() or time.monotonic() < due[source]:
                    continue
                if (
                    source == "export"
                    and optional_export
                    and not (folder / "onec.json").exists()
                    and not (folder / "catalog-export.db").exists()
                ):
                    due[source] = time.monotonic() + INTERVAL[source]
                    continue
                try:
                    snapshot(source, folder)
                    if source in failed:
                        print(f"[Склад] {source} снова доступен.")
                        failed.discard(source)
                except (ValueError, OSError, sqlite3.Error):
                    if source not in failed:
                        print(f"[Склад] {source} недоступен. Проверьте данные.")
                        failed.add(source)
                due[source] = time.monotonic() + INTERVAL[source]
            stop.wait(1)

    thread = threading.Thread(target=monitor, daemon=True)
    thread.start()
    try:
        yield
    finally:
        stop.set()
        thread.join(timeout=3)
