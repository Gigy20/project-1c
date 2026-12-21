"""Строгий разбор поддерживаемых строк. Сомнительную заявку не оцениваем."""

import re
from collections import Counter
from pathlib import Path


def normal(s):
    return re.sub(r"\s+", "", s.lower().replace("×", "х").replace("x", "х").replace(".", ","))


def money(value):
    rub, kop = divmod(value, 100)
    return f"{rub:,}".replace(",", " ") + (f",{kop:02}" if kop else "") + " ₽"


def manager_contact(path=None):
    if path is None:
        path = Path(__file__).with_name(".env.manager")
    email = (
        path.read_text(encoding="utf-8-sig").strip() if path.exists() else "manager@example.test"
    )
    if not re.fullmatch(
        r"[a-zA-Z0-9_+%-]+(?:\.[a-zA-Z0-9_+%-]+)*@(?:[a-zA-Z0-9-]+\.)+[a-zA-Z]{2,63}", email
    ):
        raise ValueError("Проверьте адрес в .env.manager")
    return f"Почта менеджера — {email}"


MANAGER = (
    "Здравствуйте! Не совсем понял, что вы имели в виду. "
    "По вашему запросу лучше обратиться к менеджеру.\n" + manager_contact()
)


def parse(body):
    """Проверяем все строки до обращения к каталогу. Текст письма не задаёт операции."""
    counts = Counter()
    single = set()
    body = re.sub(r"(?<=\d)\s*метр(?:а|ов)?\b", " м", body, flags=re.I)
    body = re.sub(r"(?<=[.!?])\s+(?=[А-Яа-я])", "\n", body)
    for line in re.split(r"[;\n]|(?<=м),\s*|(?<=м)\s+и\s+", body, flags=re.I):
        line = re.sub(
            r"^(?:(?:здравствуйте|добрый день|нужен|нужно|кабель|прошу рассчитать|интересует|спасибо)[!,. :]*\s*)+",
            "",
            line.strip(),
            flags=re.I,
        )
        if not line or re.fullmatch(
            r"(?:сколько стоит|сколько будет стоить|можно сегодня забрать|что в наличии)\?",
            line,
            re.I,
        ):
            continue
        match = re.fullmatch(
            r"(.+?)\s*(?:[—–:-]\s*|\s+)([1-9]\d{0,5})\s*(?:м|метр(?:а|ов)?)(?:\s+(одним (?:куском|отрезком)|целиком))?[.! ]*",
            line,
            re.I,
        )
        if not match:
            return None
        code = normal(match[1])
        if code in single or (match[3] and counts[code]):
            return None
        counts[code] += int(match[2])
        if match[3]:
            single.add(code)
    if not counts or len(counts) > 30:
        return None
    return [(k, v, k in single) for k, v in counts.items()]


def clarification(body):
    text = " ".join(body.lower().replace("ё", "е").split())
    cores = r"(?:шести|6(?:-ти)?)[ -]?жильный"
    cable = r"(?:кабель|провод)"
    match = re.fullmatch(
        r"(?:(?:здравствуйте|добрый день)[!, .]+)?(?:мне )?(?:нужен )?"
        rf"(?:{cores} (?:медный )?{cable}|(?:медный )?(?:{cable} {cores}|{cores} {cable}))"
        r" (?:длиной )?(?P<length>[1-9][0-9]{0,5}) *(?:м|метр(?:а|ов)?)"
        r"(?:[,.!? ]+сколько (?:стоит|будет стоить))?[.?!]*",
        text,
    )
    if match:
        material = "медный " if "медный" in text else ""
        return (
            f"Здравствуйте! Правильно понимаю, вам нужен {material}шестижильный кабель "
            f"длиной {match['length']} м? Уточните, пожалуйста, сечение каждой жилы "
            "в мм². Это поможет рассчитать стоимость."
        )
    match = re.fullmatch(
        r"(?:(?:здравствуйте|добрый день)[!, .]+)?(?:мне )?(?:нужен )?"
        r"(?P<copper>медный )?(?:провод|кабель) "
        r"(?:шестимиллиметровый|6 *мм[²2]?)[, ]+трех(?:канальный|жильный)[, ]+"
        r"(?P<length>[1-9][0-9]{0,5}) *(?:м|метр(?:а|ов)?)[.?! ]*"
        r"(?:что есть в наличии\?)?",
        text,
    )
    if match:
        material = match["copper"] or ""
        return (
            f"Здравствуйте! Правильно понимаю, вам нужен трёхжильный {material}кабель "
            f"сечением 6 мм² и длиной {match['length']} м?"
        )
    if not re.fullmatch(
        r"(?:(?:здравствуйте|добрый день)[!, .]+)?"
        r"(?:(?:мне )?(?:нужен|нужно|интересует|сколько стоит|есть ли|какая цена на) )?"
        r"(?:(?:медный|алюминиевый) )?(?:кабель|провод)"
        r"(?: [1-9][0-9]{0,5} *(?:м|метр(?:а|ов)?))?[.?!]*",
        text,
    ):
        return MANAGER
    return "Уточните число жил, сечение и метраж каждой позиции. Например, ВВГнг 3×2,5 — 150 м. Укажите каждый товар с новой строки."


def quote(body, items):
    order = parse(body)
    if order:
        catalog_items = items() if callable(items) else items
        catalog = {normal(item.name): item for item in catalog_items}
        if len(catalog) != len(catalog_items):
            raise ValueError
        if any(code not in catalog for code, _, _ in order):
            order = None
    if not order:
        answer = clarification(body)
        return dict(
            lines=[],
            total=0,
            answer=answer,
            status="К менеджеру" if answer == MANAGER else "Нужно уточнение",
        )
    lines = []
    text = ["Здравствуйте! Предварительный расчёт по вашей заявке.", ""]
    for code, want, single in order:
        item = catalog[code]
        qty = min(want, item.free)
        if single and (item.longest is None or item.longest < want):
            qty = 0
            detail = "Цельный отрезок не подтверждён. Уточните у менеджера."
        elif not qty:
            detail = "Нет в наличии. Срок уточните у менеджера."
        else:
            detail = (
                f"Доступно {qty} из {want} м по {money(item.price)}/м — {money(qty * item.price)}."
            )
            if qty < want:
                detail += f" Срок поставки остальных {want - qty} м уточните у менеджера."
        lines.append(
            dict(
                name=item.name,
                want=want,
                qty=qty,
                price=item.price,
                cost=qty * item.price,
                single=single,
            )
        )
        text.append(f"{item.name} ({want} м) — {detail}")
    total = sum(row["cost"] for row in lines)
    if total:
        text.extend(
            [
                "",
                f"Итого за доступный объём — {money(total)}.",
                "Товар не зарезервирован. Перед поездкой подтвердите выдачу у менеджера.",
            ]
        )
    text.append(manager_contact())
    return dict(
        lines=lines,
        total=total,
        answer="\n".join(text),
        status="Расчёт готов" if total else "Нет подтверждённого объёма",
    )
