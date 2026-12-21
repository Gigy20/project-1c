"""Ограниченная грамматика списков. Неизвестные фрагменты остаются в запросе."""

import re

NUMBERS = {
    "один": 1,
    "одну": 1,
    "одна": 1,
    "два": 2,
    "две": 2,
    "три": 3,
    "четыре": 4,
    "пять": 5,
    "шесть": 6,
    "семь": 7,
    "восемь": 8,
    "девять": 9,
    "десять": 10,
    "двадцать": 20,
    "сто": 100,
}
COUNT = r"[0-9]{1,6}(?:[.,][0-9]{1,3})?"
PAIR = re.compile(
    rf"(.{{2,96}}?) и (.{{2,96}}?) (?:[—–-] )?(?:по ({COUNT}) ([а-яё²2]+)(?: кажд(?:ого|ой|ых))?|({COUNT}) и ({COUNT}) ([а-яё²2]+) соответственно)[.?!]?",
    re.I,
)
LEADING = re.compile(
    r"^(?:посчитайте|рассчитайте|подскажите|прошу (?:выставить|подготовить|прислать) (?:кп|коммерческое предложение)|можно заказать)\b"
    r"[, ]*(?:пожалуйста\b[, ]*)?(?:(?:стоимость|цену|наличие|заказ)\b *)?(?:на )?[: ]*",
    re.I,
)
TRAILING = re.compile(
    r"(?:сколько (?:это )?будет стоить(?: вс[её] вместе)?|сколько сто(?:ит|ят)|есть ли в наличии|что в наличии|можно сегодня забрать|какая (?:будет )?(?:цена|сумма))\?",
    re.I,
)


def prepare(body, units):
    body = re.sub(r"(?m)^[ \t]*(?:[•*]|[0-9]{1,2}[.)])\s+", "", body)
    body = re.sub(
        rf"\b({'|'.join(NUMBERS)})\s+(?=(?:{units})\b)",
        lambda m: str(NUMBERS[m[1].lower()]) + " ",
        body,
        flags=re.I,
    )
    body = re.sub(r"(?i)(?:,\s*|\s+)(?:а (?:также|ещ[её])|и (?:ещ[её]|также)|плюс)\s+", "\n", body)
    body = re.sub(r",\s*(?=сколько |есть ли в наличии)", "\n", body, flags=re.I)
    body = re.sub(
        rf"(?<=\w)(?:, +| +и +)(?={COUNT} *(?:{units})\b)",
        lambda m: (
            "\n"
            if re.search(rf"\d *(?:{units})\b", m.string[: m.start()].split("\n")[-1], re.I)
            else m[0]
        ),
        body,
        flags=re.I,
    )
    return body


def pair(line):
    m = PAIR.fullmatch(line)
    if not m:
        return None
    a, b, shared, common_unit, left, right, unit = m.groups()
    if shared:
        return (a, b), (shared, shared), common_unit, "each"
    return (a, b), (left, right), unit, "respectively"
