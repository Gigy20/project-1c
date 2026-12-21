"""Локальные резервы демо. Один склад на ящик поставщика и источник."""

import hashlib
import json
import re
import secrets
import sqlite3
import time
from contextlib import closing
from dataclasses import dataclass, replace
from datetime import datetime
from pathlib import Path

from catalog import Catalog
from quantities import Unit, add, amount_text, cost, quantity
from quotes import manager_contact, money, normal, product_key
from sources import SnapshotAgeError


@dataclass(frozen=True)
class Line:
    name: str
    metres: int | float  # Имя поля сохранено для прежних переписок. Количество в unit.
    price: int
    single: bool = True
    unit: Unit = "м"
    sku: str | None = None


def digest(*parts):
    return hashlib.sha256(json.dumps(parts).encode()).hexdigest()


class StockConflict(ValueError):
    pass


DATE = "%d.%m.%Y %H:%M"


def local_time(deadline):
    return datetime.fromtimestamp(deadline).astimezone().strftime(DATE + " (UTC%z)")


def parse_date(value):
    point = datetime.strptime(value, DATE)
    stamp = int(point.timestamp())
    if datetime.fromtimestamp(stamp) != point:
        raise ValueError
    return stamp


def describe(lines):
    summary = "\n".join(f"{line.name} — {amount_text(line.metres, line.unit)}." for line in lines)
    total = money(sum(cost(line.price, line.metres) for line in lines))
    return f"{summary}\nИтого {total}."


def staff_approval(buyer, lines, requested, notify=None):
    if notify:
        notify("Запрошен тестовый резерв. Подтвердите срок на компьютере.")
    print(f"[Учебный резерв] Покупатель — {buyer}\n{describe(lines)}")
    print("Сейчас на компьютере", local_time(time.time()))
    if requested:
        print("Покупатель просит держать товар до", local_time(requested))
        return (
            requested
            if input("«да» — одобрить этот срок, Enter — отказ. ").strip().lower() == "да"
            else None
        )
    value = input(
        "Для одобрения введите срок по времени компьютера (ДД.ММ.ГГГГ ЧЧ:ММ), Enter — отказ. "
    ).strip()
    if not value:
        return None
    try:
        deadline = parse_date(value)
    except (ValueError, OverflowError, OSError):
        print("Неверная дата.")
        return None
    print("Срок резерва до", local_time(deadline))
    return deadline if input("«да» — одобрить, Enter — отказ. ").strip().lower() == "да" else None


def status(row, now):
    if not row:
        return None, "Резерв не найден. Обратитесь к менеджеру."
    code, state, deadline = row
    if state == "issued":
        return None, "Товар по этому резерву уже выдан."
    if state == "cancelled":
        return None, "Резерв уже отменён."
    if deadline <= now:
        return None, "Срок резерва истёк. Для нового расчёта пришлите новую заявку."
    return code, f"Резерв {code} действует до {local_time(deadline)}."


def stored_lines(data):
    for row in json.loads(data):
        # В старой базе каждая строка была парой [товар, метры].
        sku, qty, unit = (*row, "м") if len(row) == 2 else row
        if not quantity(qty, unit):
            raise StockConflict
        yield sku, qty, unit


class Book:
    def __init__(self, folder, account, source, load, *, approve=None, clock=time.time):
        self.path = Path(folder) / "reservations.db"
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.scope = digest(account, source)
        self.load = load
        self.approve = approve
        self.clock = clock
        self.observed = None

    def _open(self):
        db = sqlite3.connect(self.path, timeout=10)
        db.execute("PRAGMA trusted_schema=OFF")
        db.execute("""CREATE TABLE IF NOT EXISTS orders(
            scope TEXT NOT NULL, owner TEXT NOT NULL, request TEXT PRIMARY KEY,
            code TEXT UNIQUE NOT NULL, lines TEXT NOT NULL, state TEXT NOT NULL CHECK(state IN ('held','cancelled','issued')),
            deadline INTEGER NOT NULL,
            created TEXT DEFAULT CURRENT_TIMESTAMP)""")
        return db

    def _held(self, db):
        held = {}
        for (data,) in db.execute(
            """SELECT lines FROM orders WHERE scope=? AND
               (state='issued' OR (state='held' AND deadline>?))""",
            (self.scope, self.clock()),
        ):
            for sku, qty, unit in stored_lines(data):
                key = (normal(sku), unit)
                held[key] = add(held.get(key, 0), qty, unit)
        return held

    def _available(self, db):
        held = self._held(db)
        stock = self.load()
        if isinstance(stock, Catalog):
            self.observed = (stock, held)
            return replace(stock, adjust=lambda rows: self._subtract(rows, held, True))
        return self._subtract(stock, held, False)

    def verify_quote(self):
        if self.observed:
            stock, held = self.observed
            stock.check()
            with closing(self._open()) as db:
                if held != self._held(db):
                    raise SnapshotAgeError("Резервы изменились. Повторите расчёт.")

    @staticmethod
    def _subtract(stock, held, subset):
        items = []
        seen = set()
        for item in stock:
            sku = normal(item.name)
            if sku in seen:
                raise StockConflict
            seen.add(sku)
            qty = held.get((sku, item.unit), 0)
            if not qty and any(k == sku for k, _ in held):
                raise StockConflict
            if qty > item.free:
                raise StockConflict
            if qty:
                # После резерва гарантируем только остаток известного отрезка.
                length = item.longest
                if length is not None:
                    length = max(0, length - qty)
                    if not length and item.free > qty:
                        length = None
                item = item.model_copy(
                    update={"reserved": add(item.reserved, qty, item.unit), "longest": length}
                )
            items.append(item)
        if not subset and len(seen & {k for k, _ in held}) != len(held):
            raise StockConflict
        return items

    def available(self):
        with closing(self._open()) as db:
            return self._available(db)

    def reserve(self, buyer, root, lines, requested=None):
        if not self.approve or not root or not lines:
            return None, "Для резерва нужно одобрение менеджера.\n" + manager_contact()
        if requested is not None and requested <= self.clock():
            return None, "Укажите будущую дату и время. Резерв не оформлен."
        # Сотрудник принимает решение до блокировки склада.
        deadline = self.approve(buyer, lines, requested)
        if type(deadline) is not int or (requested is not None and deadline != requested):
            return (
                None,
                "Менеджер не подтвердил резерв. Уточните условия у менеджера.\n"
                + manager_contact(),
            )
        owner = digest(self.scope, buyer)
        request = digest(owner, root)
        with closing(self._open()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            previous = db.execute(
                "SELECT code,state,deadline FROM orders WHERE request=?", (request,)
            ).fetchone()
            if previous:
                return status(previous, self.clock())
            stock = self._available(db)
            self.observed = None
            view = stock if isinstance(stock, Catalog) else None
            if view:
                stock = view.select([product_key(line.name) for line in lines])
            items = {normal(item.name): item for item in stock}
            error = check(lines, items)
            if error:
                return None, error + " Резерв не оформлен.\n" + manager_contact()
            if deadline <= self.clock():
                return None, "Срок уже истёк. Резерв не оформлен."
            code = secrets.token_hex(8)
            data = json.dumps([(line.name, line.metres, line.unit) for line in lines])
            db.execute(
                """INSERT INTO orders(scope,owner,request,code,lines,state,deadline)
                   VALUES(?,?,?,?,?,'held',?)""",
                (self.scope, owner, request, code, data, deadline),
            )
            if view:
                view.check()
            return code, (
                f"Тестовый резерв {code} оформлен до {local_time(deadline)}. Затем он снимется автоматически.\n"
                f"{describe(lines)} Перед поездкой подтвердите выдачу у менеджера.\n{manager_contact()}\n"
                f"Для отмены напишите «Отменить резерв {code}»."
            )

    def lookup(self, buyer, code):
        with closing(self._open()) as db:
            row = db.execute(
                "SELECT code,state,deadline FROM orders WHERE scope=? AND owner=? AND code=?",
                (self.scope, digest(self.scope, buyer), code),
            ).fetchone()
            return status(row, self.clock())

    def active(self):
        with closing(self._open()) as db:
            return db.execute(
                """SELECT code,lines,deadline FROM orders WHERE scope=?
                   AND state='held' AND deadline>? ORDER BY deadline""",
                (self.scope, self.clock()),
            ).fetchall()

    def cancel(self, buyer, code):
        return self.finish(code, "cancelled", owner=digest(self.scope, buyer))

    def finish(self, code, action, *, owner=None):
        if action not in ("issued", "cancelled") or (owner and action != "cancelled"):
            raise ValueError
        with closing(self._open()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute(
                """SELECT code,state,deadline FROM orders WHERE scope=? AND code=?
                   AND (? IS NULL OR owner=?)""",
                (self.scope, code, owner, owner),
            ).fetchone()
            active, message = status(row, self.clock())
            if not active:
                return False, message
            db.execute("UPDATE orders SET state=? WHERE code=?", (action, code))
            return True, f"Резерв {code} отменён." if action == "cancelled" else "Выдача отмечена."


def manage(book):
    actions = {"отменить": "cancelled", "выдать": "issued"}
    while rows := book.active():
        for code, lines, deadline in rows:
            summary = ", ".join(
                f"{name} — {amount_text(qty, unit)}" for name, qty, unit in stored_lines(lines)
            )
            print(f"{code} · до {local_time(deadline)} · {summary}")
        value = (
            input("«отменить КОД» или «выдать КОД» после получения товара. Enter — выход. ")
            .strip()
            .lower()
        )
        if not value:
            return
        command, _, code = value.partition(" ")
        if command not in actions or code not in {r[0] for r in rows}:
            print("Проверьте действие и номер резерва.")
            continue
        if input(f"Подтвердите «{value}» словом «да». ").strip().lower() == "да":
            print(book.finish(code, actions[command])[1])
    print("Активных резервов нет.")


def check(lines, items):
    if not lines or len({normal(line.name) for line in lines}) != len(lines):
        raise StockConflict
    for line in lines:
        if not quantity(line.metres, line.unit):
            raise StockConflict
        item = items.get(normal(line.name))
        if (
            not item
            or item.name != line.name
            or item.price != line.price
            or item.unit != line.unit
            or item.sku != line.sku
        ):
            return "Товар или цена изменились. Нужно обновить расчёт."
        if item.free < line.metres:
            return f"{line.name} — сейчас свободно {amount_text(item.free, item.unit)} из запрошенных {amount_text(line.metres, line.unit)}."
        if line.single and (item.longest is None or item.longest < line.metres):
            return f"{line.name} — цельный отрезок {line.metres} м не подтверждён."
    return None


CONFIRM = re.compile(
    r"(?:подтверждаю заказ|заказ подтверждаю|забронируйте|зарезервируйте)(?:[,.: ]+вариант №? *([1-9][0-9]?))?"
    r"(?: (?:до|на) ([0-9]{2}\.[0-9]{2}\.[0-9]{4} [0-9]{2}:[0-9]{2}))?[.!]?"
)
CANCEL = re.compile(
    r"(?:отменить|отмените|отменяю) (?:резерв|заказ|бронь)(?: ([a-f0-9]{16}))?[.!]?"
)


@dataclass
class Cart:
    choices: tuple[tuple[Line, ...], ...] = ()
    code: str | None = None

    def instruction(self):
        if not self.choices:
            return ""
        if not any(self.choices):
            return "\nПолного объёма нет. Для заказа меньшего количества пришлите новую заявку."
        note = " Можно добавить «до ДД.ММ.ГГГГ ЧЧ:ММ» по времени поставщика. Резерв действует только после одобрения менеджером."
        if len(self.choices) == 1:
            return "\nДля тестового резерва ответьте «Подтверждаю заказ»." + note
        numbers = ", ".join(str(i) for i, choice in enumerate(self.choices, 1) if choice)
        example = numbers.split(",")[0]
        return (
            f"\nДля резерва ответьте, например, «Подтверждаю заказ, вариант {example}». Номера вариантов с полным метражом — {numbers}."
            + note
        )

    def process(self, book, buyer, root, text):
        cancellation = CANCEL.fullmatch(text)
        if cancellation:
            code = cancellation[1] or self.code
            if not code or (self.code and self.code != code):
                return "Уточните номер резерва у менеджера.\n" + manager_contact()
            released, message = book.cancel(buyer, code)
            if released or code == self.code:
                self.code = None
                self.choices = ()
            return message
        if self.code:
            self.code, message = book.lookup(buyer, self.code)
            if not self.code:
                self.choices = ()
                return message
            return (
                message
                + " Для отмены ответьте «Отменить заказ». По остальным вопросам обратитесь к менеджеру.\n"
                + manager_contact()
            )
        if self.choices and text.rstrip(".!") in ("да", "подтверждаю", "да, верно", "да, это так"):
            return "Для резерва нужно явно подтвердить заказ." + self.instruction()
        confirmation = CONFIRM.fullmatch(text)
        if not confirmation:
            return None
        if not self.choices or not root:
            return (
                "Для резерва сначала запросите расчёт, затем подтвердите заказ в той же переписке."
            )
        if not confirmation[1] and len(self.choices) > 1:
            return "Какой вариант вы выбрали?" + self.instruction()
        index = int(confirmation[1] or 1) - 1
        if index >= len(self.choices) or not self.choices[index]:
            return (
                "Этот вариант не предлагался на весь объём. Резерв не оформлен. Уточните количество у менеджера.\n"
                + manager_contact()
            )
        try:
            requested = parse_date(confirmation[2]) if confirmation[2] else None
        except (ValueError, OverflowError, OSError):
            return "Проверьте дату и время. Резерв не оформлен." + self.instruction()
        self.code, message = book.reserve(buyer, root, self.choices[index], requested)
        return message
