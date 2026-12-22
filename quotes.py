"""Строгий разбор поддерживаемых строк. Сомнительную заявку не оцениваем."""

import re
from decimal import Decimal
from pathlib import Path

from demo_goods import GOODS
from order_text import LEADING, TRAILING, pair, prepare
from quantities import add, amount_text, cost, quantity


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


UNIT_NAMES = {
    "м": "м метр метра метров",
    "м²": "м² м2 кв.м",
    "кг": "кг килограмм килограмма килограммов",
    "л": "л литр литра литров",
    "шт": "шт штука штуки штук",
    "уп": "уп упаковка упаковки упаковок",
    "меш": "меш мешок мешка мешков",
    "пар": "пар пара пары",
    "пач": "пач пачка пачки пачек",
    "кор": "кор коробка коробки коробок",
}
ALIASES = {alias: key for key, words in UNIT_NAMES.items() for alias in words.split()}
UNITS = "|".join(map(re.escape, sorted(ALIASES, key=len, reverse=True)))
MEASURE = rf"(?P<count>[0-9]{{1,6}}(?:[.,][0-9]{{1,3}})?)\s*(?P<unit>{UNITS})"
SUFFIX = re.compile(
    rf"(?P<name>.+?)(?:\s*[—–:]\s*|\s+-\s+|\s+){MEASURE}"
    r"(?P<single>\s+(?:одним (?:куском|отрезком)|целиком))?[.!? ]*",
    re.I,
)
PREFIX = re.compile(rf"{MEASURE}\.?\s+(?P<name>.+?)[.!? ]*", re.I)
INTRO = re.compile(
    r"^(?:(?:здравствуйте|добрый день|мне|нужен|нужн[аыо]|хочу купить|у вас есть|прошу рассчитать|интересу(?:ет|ют)|спасибо|сколько сто(?:ит|ят)(?=\s)|есть ли)\b[!,. :]*\s*)+",
    re.I,
)


# Одинаковая нормализация при загрузке каталога и при разборе заказа.
FORMS = {
    "бананов": "бананы",
    "черепицы": "черепица",
    "черепицу": "черепица",
    "яблок": "яблоки",
    "картофеля": "картофель",
    "помидоров": "помидоры",
    "риса": "рис",
    "сахара": "сахар",
    "муки": "мука",
    "чая": "чай",
    "молока": "молоко",
    "сока": "сок",
    "масла": "масло",
    "воды": "вода",
    "кирпича": "кирпич",
    "кирпичей": "кирпич",
    "цемента": "цемент",
    "штукатурки": "штукатурка",
    "ламината": "ламинат",
    "плитки": "плитка",
    "краски": "краска",
    "утеплителя": "утеплитель",
    "трубы": "труба",
    "саморезов": "саморезы",
    "перчаток": "перчатки",
    "бумаги": "бумага",
    "ручек": "ручка",
    "ламп": "лампа",
    "батареек": "батарейки",
    "мыла": "мыло",
    "салфеток": "салфетки",
}


def product_key(name):
    # Скобки вокруг марки необязательны. Для кабеля сохраняем старую запись сечения.
    name = " ".join(name.lower().translate(str.maketrans('()«»"', "     ")).split())
    word, space, rest = name.partition(" ")
    name = FORMS.get(word, word) + space + rest
    if re.search(r"\d\s*[×хx]\s*\d", name):
        return normal(name)
    return name


def parse_line(line):
    match = SUFFIX.fullmatch(line) or PREFIX.fullmatch(line)
    if not match:
        return None
    single = bool(match.groupdict().get("single"))
    unit = ALIASES[match["unit"].lower()]
    name = match["name"].strip().removesuffix(",").strip()
    if unit == "м":
        name = re.sub(r"^кабель\s+", "", name, flags=re.I)
    if not name or name.endswith(("-", "+")) or (single and unit != "м"):
        return None
    qty = quantity(Decimal(match["count"].replace(",", ".")), unit)
    return (product_key(name), qty, unit, single) if qty else None


def order_lines(body):
    body = prepare(body, UNITS)
    body = re.sub(r"\bкв\.?\s*м\b|\bквадратн(?:ый метр|ых метр(?:а|ов))\b", "м²", body, flags=re.I)
    body = re.sub(
        r"\b(шт|уп|кор|пач|меш)\.(?= +(?!(?:сколько|что|можно)\b)[а-яё])", r"\1", body, flags=re.I
    )
    body = re.sub(r"(?<=[.!?])\s+(?=[А-Яа-яЁё])", "\n", body)
    body = re.sub(rf"(?<=\d)\s*({UNITS})(?:,\s*|\s+и\s+)", r" \1\n", body, flags=re.I)
    for line in re.split(r"[;\n]", body):
        line = INTRO.sub("", " ".join(line.split()))
        line = INTRO.sub("", LEADING.sub("", line))
        if line and not TRAILING.fullmatch(line):
            yield line


def parse(body, groups=None):
    """Каждый фрагмент должен иметь однозначный товар, количество и единицу."""
    try:
        lines = []
        for line in order_lines(body):
            group = pair(line)
            if group:
                names, counts, unit, kind = group
                if unit.lower() not in ALIASES:
                    return None
                if groups is not None:
                    groups.append((kind, counts, ALIASES[unit.lower()]))
                for name, count in zip(names, counts, strict=True):
                    lines.append(parse_line(f"{name} — {count} {unit}"))
            else:
                lines.append(parse_line(line))
        return combine(lines)
    except ValueError:
        return None


def combine(lines):
    counts = {}
    for parsed in lines:
        if not parsed:
            return None
        code, qty, unit, single = parsed
        old, previous_unit, previous_single = counts.get(code, (0, unit, False))
        if previous_unit != unit or previous_single or (old and single):
            return None
        counts[code] = (add(old, qty, unit), unit, single)
    if not counts or len(counts) > 30:
        return None
    return [(code, *fields) for code, fields in counts.items()]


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


CATEGORIES = {product_key(row[0].split("(")[0]) for row in GOODS}


def inquiry(body):
    name = product_key(INTRO.sub("", body.strip()).rstrip("?.!"))
    return name if name in CATEGORIES or name == "черепица для крыши" else None


def clarify_product(code, unit, catalog, body):
    item = catalog.get(code)
    if item:
        answer = (
            f"{item.name} продаётся в единицах «{item.unit}». Уточните количество в этих единицах."
        )
    else:
        category = "черепица" if code == "черепица для крыши" else code
        matches = [
            i
            for i in catalog.values()
            if "(" in i.name and product_key(i.name.split("(")[0]) == category
        ]
        if not matches or len(matches) > 8:
            return no_quote(body)
        variants = [i for i in matches if i.unit == unit] or matches
        choices = "\n".join(f"{i.name} — {money(i.price)}/{i.unit}." for i in variants)
        answer = f"Варианты из каталога с ценой за единицу\n{choices}"
    answer += "\nПришлите полное название, количество и единицу измерения."
    return dict(lines=[], total=0, answer=answer, status="Нужно уточнение", product_question=True)


def no_quote(body):
    answer = clarification(body)
    return dict(
        lines=[],
        total=0,
        answer=answer,
        status="К менеджеру" if answer == MANAGER else "Нужно уточнение",
    )


def lookup_keys(item):
    keys = {product_key(item.name)}
    if item.sku:
        keys.add(product_key(item.sku))
    if item.aliases:
        keys.update(product_key(x) for x in item.aliases.split("|"))
    if "" in keys or len(keys) > 7:
        raise ValueError
    return keys


def index_items(items):
    catalog = {}
    aliases = {}
    for item in items:
        key = product_key(item.name)
        for alias in lookup_keys(item):
            if alias in aliases:
                raise ValueError
            aliases[alias] = key
        catalog[key] = item
    return catalog, aliases


def typo_question(item):
    return dict(
        lines=[],
        total=0,
        status="Нужно уточнение",
        product_question=True,
        answer=f"Возможно, вы имели в виду «{item.name}»? Для расчёта пришлите точное название, количество и единицу измерения.",
    )


def quote(body, items, *, router_key=""):
    groups = []
    order = parse(body, groups)
    category = None if order else inquiry(body)
    if not order and not category:
        return no_quote(body)
    catalog_items = items() if callable(items) else items
    if hasattr(catalog_items, "for_order"):
        view = catalog_items
        catalog_items = view.for_order(order, category)
        if not catalog_items and order and len(order) == 1:
            suggestion = view.suggest(order[0][0], order[0][2])
            if suggestion:
                return typo_question(suggestion)
    catalog, aliases = index_items(catalog_items)
    if order:
        order = combine(
            (aliases.get(code, code), qty, unit, single) for code, qty, unit, single in order
        )
        if not order:
            return no_quote(body)
    if category:
        return clarify_product(category, None, catalog, body)
    for code, _, unit, _ in order:
        if code not in catalog or catalog[code].unit != unit:
            if len(order) == 1:
                return clarify_product(code, unit, catalog, body)
            return no_quote(body)
    return checked_calculation(order, catalog, groups, router_key)


def checked_calculation(order, catalog, groups, router_key):
    if groups and router_key:
        from gemini import confirm_groups

        if not confirm_groups(groups, router_key):
            return no_quote("")
    return calculate(order, catalog)


def calculate(order, catalog):
    lines = []
    text = ["Здравствуйте! Предварительный расчёт по вашей заявке.", ""]
    for code, want, unit, single in order:
        item = catalog[code]
        qty = min(want, item.free)
        if single and (item.longest is None or item.longest < want):
            qty = 0
            detail = "Цельный отрезок не подтверждён. Уточните у менеджера."
        elif not qty:
            detail = "Нет в наличии. Срок уточните у менеджера."
        else:
            detail = f"Доступно {str(qty).replace('.', ',')} из {amount_text(want, unit)} по {money(item.price)}/{unit} — {money(cost(item.price, qty))}."
            if qty < want:
                detail += f" Срок поставки остальных {amount_text(add(want, -qty, unit), unit)} уточните у менеджера."
        lines.append(
            dict(
                name=item.name,
                sku=item.sku,
                want=want,
                qty=qty,
                price=item.price,
                cost=cost(item.price, qty),
                unit=unit,
                single=single,
            )
        )
        text.append(f"{item.name} ({amount_text(want, unit)}) — {detail}")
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
    short = any(row["qty"] < row["want"] for row in lines)
    partial = short and any(row["qty"] > 0 for row in lines)
    status = "Расчёт готов" if total else "Нет подтверждённого объёма"
    return dict(
        partial=partial,
        lines=lines,
        total=total,
        answer="\n".join(text),
        status="Частично в наличии" if partial else status,
    )
