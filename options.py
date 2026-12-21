"""Подбор альтернатив по параметрам из одной тестовой заявки."""

import re
from decimal import Decimal

from gemini import CORE, UNITS, WORDS, product
from quotes import manager_contact, money, normal


def request_specs(body):
    parsed = product(body)
    if not parsed:
        return None
    _, facts = parsed
    text = " ".join(body.lower().replace("ё", "е").split())
    rest = CORE.sub(" ", UNITS.sub(" ", text))
    allowed = WORDS | {"здравствуйте", "добрый", "день", "привет", "спасибо", "заранее"}
    if (
        not facts.cores
        or not facts.meters
        or len(re.findall(r"\bкабел[ья]\b", text)) != 1
        or "провод" in text
        or re.search(r"[^а-я ,.!?]", rest)
        or set(re.findall("[а-я]+", rest)) - allowed
    ):
        return None
    return facts


def fresh_text(body):
    fresh = re.split(
        r"(?im)^\s*(?:>|On .+ wrote:|.+писал\(а\):|.+пишет:|.+<[^>]+>\s*[:：])", body, maxsplit=1
    )[0].strip()
    return fresh


CONFIRMATION = re.compile(
    r"^(?:да(?:[,! .]+(?:это так|так и есть|(?:все )?(?:верно|правильно)))?"
    r"|это так|так и есть|(?:все )?(?:верно|правильно)|подтверждаю)(?:[\s,.!:]+|$)"
)


def confirmation_and_text(body):
    text = " ".join(fresh_text(body).lower().replace("ё", "е").split())
    remainder, count = CONFIRMATION.subn("", text, count=1)
    return bool(count), remainder


def section_reply(body):
    fresh = fresh_text(body)
    match = re.fullmatch(
        r"(?:сечение(?: каждой жилы)?[ :—]*)?([0-9]{1,3}(?:[.,]\d{1,2})?)\s*(?:мм²|мм2|кв\.? мм)?[.!]?",
        fresh,
        re.I,
    )
    if match and Decimal(match[1].replace(",", ".")) > 0:
        return match[1].replace(",", ".")
    return None


def cable_fields(name):
    match = re.fullmatch(r"(Медь|Алюминий) (\d+)×(\d+(?:[.,]\d+)?) \(([^()]+)\)", name)
    if match:
        return match[1].lower(), int(match[2]), Decimal(match[3].replace(",", "."))
    return None


def matching(facts, items):
    options = []
    seen = set()
    if hasattr(items, "for_specs"):
        items = items.for_specs(facts)
    for item in items:
        fields = cable_fields(item.name)
        if not fields or (facts.material and fields[0] != facts.material):
            continue
        if fields[1] != facts.cores or fields[2] != Decimal(facts.section):
            continue
        if normal(item.name) in seen:
            raise ValueError
        seen.add(normal(item.name))
        if item.free and item.longest:
            options.append(item)
    return sorted(options, key=lambda row: (row.longest < facts.meters, row.price))


def alternatives(facts, items):
    return format_offer(facts, matching(facts, items))


def format_offer(facts, options, original=()):
    if not options:
        return (
            "Не нашёл подтверждённых вариантов с такими параметрами. Наличие уточните у менеджера.\n"
            + manager_contact()
        )
    lines = [f"Варианты на {facts.meters} м. Цены указаны отдельно для каждого производителя."]
    for number, item in enumerate(options, 1):
        if original:
            number = original.index(item.name) + 1
        length = min(facts.meters, item.longest)
        lines.append(
            f"{number}. {item.name} — {money(item.price)}/м. За {length} м — {money(length * item.price)}."
        )
        if length < facts.meters:
            lines.append(
                f"Одним отрезком доступно только {length} м. Остальные {facts.meters - length} м уточните у менеджера."
            )
    lines.append("Резерв не оформлен. Перед поездкой подтвердите выдачу у менеджера.")
    return "\n".join(lines + [manager_contact()])
