"""Локальная модель решения для одной строки. Метры целые, цена в копейках."""

from dataclasses import dataclass, replace
from datetime import date


@dataclass(frozen=True)
class Request:
    metres: int
    # Для каждого отрезка указаны физическая длина и резерв.
    reels: tuple
    unit_price: int
    sku_verified: bool = False
    authorised: bool = False
    fresh: bool = False
    continuous: bool = True
    pickup_confirmed: bool = False
    delivery: date | None = None
    confirmed_incoming: int = 0


def prepare(r, today):
    if r.authorised is not True or r.fresh is not True:
        return "Менеджеру"
    if r.sku_verified is not True or type(r.metres) is not int or r.metres <= 0:
        return "Уточните марку, сечение и необходимую длину кабеля."
    if (
        type(r.unit_price) is not int
        or r.unit_price <= 0
        or not isinstance(r.reels, tuple)
        or type(r.continuous) is not bool
    ):
        return "Менеджеру"
    free = []
    for pair in r.reels:
        if not isinstance(pair, tuple) or len(pair) != 2:
            return "Менеджеру"
        length, reserved = pair
        if type(length) is not int or type(reserved) is not int or not 0 <= reserved <= length:
            return "Менеджеру"
        free.append(length - reserved)
    available = max(free, default=0) if r.continuous else sum(free)
    qty = min(available, r.metres)
    if qty:
        rub, kop = divmod(qty * r.unit_price, 100)
        text = f"Доступно {qty} из {r.metres} м. Стоимость за {qty} м — {rub},{kop:02} ₽."
        if r.pickup_confirmed is True:
            text += " Можете приехать за этим количеством."
        else:
            text += " Перед поездкой подтвердите выдачу у менеджера."
    else:
        text = "Сейчас свободного кабеля нет."
    if qty < r.metres:
        missing = r.metres - qty
        if (
            type(r.delivery) is date
            and r.delivery > today
            and type(r.confirmed_incoming) is int
            and r.confirmed_incoming >= missing
        ):
            text += f" Ожидаем поступление {r.delivery:%d.%m.%Y}."
        else:
            text += f" По оставшимся {missing} м уточните срок у менеджера."
    return text


def once(seen, key, request, today):
    """Только последовательная обработка в памяти, без сетевой отправки."""
    if key in seen:
        return None
    msg = prepare(request, today)
    seen.add(key)
    return msg


if __name__ == "__main__":
    example = Request(150, ((200, 30),), 8900, True, True, True, pickup_confirmed=True)
    for reels in [((200, 30),), ((160, 60),), (), ((50, 0),) * 3]:
        print(prepare(replace(example, reels=reels), date.today()))
