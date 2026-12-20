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


def section_reply(body):
    fresh = re.split(
        r"(?im)^\s*(?:>|On .+ wrote:|.+писал\(а\):|.+пишет:|.+<[^>]+>\s*[:：])", body, maxsplit=1
    )[0].strip()
    match = re.fullmatch(
        r"(?:сечение\s*)?([0-9]{1,3}(?:[.,]\d{1,2})?)\s*(?:мм²|мм2|кв\.? мм)?[.!]?", fresh, re.I
    )
    if match and Decimal(match[1].replace(",", ".")) > 0:
        return match[1].replace(",", ".")
    return None


def alternatives(facts, items):
    options = []
    seen = set()
    for item in items:
        match = re.fullmatch(r"(Медь|Алюминий) (\d+)×(\d+(?:[.,]\d+)?) \(([^()]+)\)", item.name)
        if not match or (facts.material and match[1].lower() != facts.material):
            continue
        if int(match[2]) != facts.cores or Decimal(match[3].replace(",", ".")) != Decimal(
            facts.section
        ):
            continue
        if normal(item.name) in seen:
            raise ValueError
        seen.add(normal(item.name))
        if item.free and item.longest:
            options.append(item)
    if not options:
        return (
            "Не нашёл подтверждённых вариантов с такими параметрами. Наличие уточните у менеджера.\n"
            + manager_contact()
        )
    lines = [f"Варианты на {facts.meters} м. Цены указаны отдельно для каждого производителя."]
    for item in sorted(options, key=lambda row: (row.longest < facts.meters, row.price)):
        length = min(facts.meters, item.longest)
        lines.append(
            f"• {item.name} — {money(item.price)}/м. За {length} м — {money(length * item.price)}."
        )
        if length < facts.meters:
            lines.append(
                f"Одним отрезком доступно только {length} м. Остальные {facts.meters - length} м уточните у менеджера."
            )
    lines.append("Резерв не оформлен. Перед поездкой подтвердите выдачу у менеджера.")
    return "\n".join(lines + [manager_contact()])
