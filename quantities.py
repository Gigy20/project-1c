"""Единицы каталога. Арифметика через Decimal, наружу — числа для JSON."""

from decimal import ROUND_HALF_UP, Decimal
from typing import Literal

Unit = Literal["м", "м²", "кг", "л", "шт", "уп", "меш", "пар", "пач", "кор"]
FRACTIONAL = {"кг", "л", "м²"}


def quantity(value, unit):
    if type(value) not in (int, float, Decimal):
        raise ValueError("Ожидается числовое количество")
    d = Decimal(str(value))
    if not d.is_finite() or not 0 <= d <= 10**7:
        raise ValueError("Количество вне диапазона")
    if d == int(d):
        return int(d)
    if unit not in FRACTIONAL or d * 1000 != int(d * 1000):
        raise ValueError("Недопустимая дробная часть")
    return float(d)


def add(a, b, unit):
    return quantity(Decimal(str(a)) + Decimal(str(b)), unit)


def cost(price, qty):
    return int((price * Decimal(str(qty))).to_integral_value(rounding=ROUND_HALF_UP))


def amount_text(qty, unit):
    return f"{str(qty).replace('.', ',')} {unit}"
