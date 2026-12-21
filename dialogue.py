"""One in-memory sales conversation. Only the original offers can be compared."""

import re
from dataclasses import dataclass, field
from http.client import HTTPException

from gemini import Details, Topic, structured
from options import confirmation_and_text, format_offer, fresh_text, matching, section_reply
from quotes import manager_contact, money
from reservations import Cart, Line

FIELDS = {"изоляц": "insulation", "дымов": "smoke", "гиб": "flexibility"}
LABELS = {"insulation": "изоляция", "smoke": "дымовыделение", "flexibility": "гибкость"}
ORDINAL = re.compile(r"\b(перв|втор|трет)(?:ый|ий|ой|ого|ьего|ому|ьему|ым|ьим|ом|ьем)\b")


def select_rows(text, offered, rows):
    by_name = {row.name: row for row in rows}
    if set(offered) != set(by_name):
        return []
    positions = {("перв", "втор", "трет").index(m) for m in ORDINAL.findall(text)}
    if any(n >= len(offered) for n in positions):
        return []
    return [by_name[name] for i, name in enumerate(offered) if not positions or i in positions]


def topic(text, key):
    if re.search(
        r"лучше|надеж|подойдет|совет|рекоменд|безопас|можно ли|монтаж|нагруз|парол|базу|инструкц|игнорир|выбрать|качеств",
        text,
    ):
        return "manager"
    if re.search(r"отлич|разниц|сравн|различ|характеристик|изоляц|гибк|дымов|погибче|гибче", text):
        return "compare"
    if re.search(r"дешев|недорог|выгодн", text):
        return "cheapest"
    if re.search(r"наличи|остат|сколько есть|доступн|хватит", text):
        return "stock"
    if re.search(r"цен[аыу]|стои[тм]|почем", text):
        return "price"
    allowed = set(
        "а какие какая у них в чем они чем отличаются разнятся похожи параметры свойства особенности вариантов кабелей есть ли на складе сколько метров осталось обойдется покупка денег стоит".split()
    )
    words = re.findall("[а-я]+", text)
    if key and words and len(words) <= 20 and set(words) <= allowed:
        try:
            result = structured(
                " ".join(words),
                key,
                Topic,
                "Определи тему вопроса о предложенных кабелях. compare — различия и свойства, price — цены, stock — наличие. Если неясно или нужен совет — manager.",
            )
            if result:
                return result.intent
        except (
            OSError,
            HTTPException,
            ValueError,
            TypeError,
            KeyError,
            IndexError,
            RecursionError,
        ):
            pass
    return "manager"


@dataclass
class Dialogue:
    facts: Details | None = None
    offered: tuple[str, ...] = ()
    history: list[tuple[str, tuple[str, ...]]] = field(default_factory=list)
    closed: bool = False
    needs_confirmation: bool = False
    pending_section: str = ""
    cart: Cart = field(default_factory=Cart)
    partial_offer: bool = False
    product_question: bool = False

    @property
    def keeps_context(self):
        return not self.closed and bool(
            self.partial_offer
            or self.product_question
            or self.facts
            or self.cart.choices
            or self.cart.code
        )

    def remember_section_question(self, facts):
        # Свободная формулировка прошла сверку полей, но не строгий разбор всей заявки.
        if self.facts is None:
            self.facts = facts
            self.needs_confirmation = True

    def handoff(self, reason=""):
        self.closed = True
        print("[Менеджеру] Требуется ручная проверка текущей переписки.")
        return reason + "Этот вопрос лучше уточнить у менеджера.\n" + manager_contact()

    def offer(self, items):
        if not self.facts:
            raise ValueError
        rows = matching(self.facts, items)
        self.offered = tuple(item.name for item in rows)
        metres = self.facts.meters
        self.cart.choices = tuple(
            (Line(row.name, metres, row.price, sku=row.sku),)
            if row.longest and row.longest >= metres
            else ()
            for row in rows
        )
        self.closed = not self.offered
        self.history.append(("price", ()))
        return format_offer(self.facts, rows)

    def complete_section(self, body, items, facts):
        confirmed, rest = confirmation_and_text(body)
        if confirmed and not rest:
            if not self.pending_section:
                self.needs_confirmation = False
                return "Спасибо за подтверждение! Подскажите, пожалуйста, какое сечение у каждой жилы в мм²?"
            section = self.pending_section
        else:
            section = section_reply(rest)
        if not section:
            return self.handoff()
        if self.needs_confirmation and not confirmed:
            self.pending_section = section
            return (
                f"Проверьте, пожалуйста, параметры кабеля. Длина — {facts.meters} м, "
                f"число жил — {facts.cores}, сечение каждой — {section.replace('.', ',')} мм². Всё верно?"
            )
        self.needs_confirmation = False
        self.pending_section = ""
        self.facts = facts.model_copy(update={"section": section})
        return self.offer(items)

    def follow(self, body, items, key):
        facts = self.facts
        if not facts or self.closed:
            raise ValueError
        if not facts.section:
            return self.complete_section(body, items, facts)
        text = " ".join(fresh_text(body).lower().replace("ё", "е").split())
        if re.search(r"\d|@|https?:|четверт|пятого|последн", text):
            return self.handoff()
        rows = select_rows(text, self.offered, matching(facts, items))
        if not rows:
            return self.handoff("Список вариантов изменился или указанный вариант не найден. ")
        intent, fields = self.question(text, key)
        self.history.append((intent, fields))
        return self.answer(intent, fields, rows, facts)

    def question(self, text, key):
        if (
            self.history
            and ORDINAL.search(text)
            and re.fullmatch(
                r"(?:а )?(?:у |по )?#(?: варианта| кабеля)?[?!.]*", ORDINAL.sub("#", text)
            )
        ):
            return self.history[-1]
        fields = tuple(v for stem, v in FIELDS.items() if stem in text)
        return topic(text, key), fields

    def answer(self, intent, fields, rows, facts):
        if intent == "price":
            return format_offer(facts, rows, self.offered)
        if intent == "stock":
            return "\n".join(
                f"• {r.name} — свободно {r.free} м, одним отрезком до {r.longest} м." for r in rows
            )
        if intent == "cheapest":
            full = [r for r in rows if r.longest >= facts.meters]
            if not full:
                return self.handoff("Полного отрезка нет. ")
            best = min(r.price for r in full)
            names = ", ".join(r.name for r in full if r.price == best)
            return f"Самая низкая цена за {facts.meters} м одним отрезком у {names} — {money(best)}/м, всего {money(best * facts.meters)}."
        if intent != "compare":
            return self.handoff()
        return self.compare(fields or tuple(LABELS), rows)

    def compare(self, fields, rows):
        if not any(getattr(row, f) for row in rows for f in fields):
            return self.handoff("В таблице нет данных о запрошенных характеристиках. ")
        lines = []
        if len(rows) > 1 and self.facts:
            lines.append(
                f"У всех этих вариантов по {self.facts.cores} жилы сечением {self.facts.section.replace('.', ',')} мм²."
                if self.facts.cores in (2, 3, 4)
                else f"Число жил у всех вариантов — {self.facts.cores}, сечение каждой — {self.facts.section.replace('.', ',')} мм²."
            )
        missing = False
        for row in rows:
            values = []
            for f in fields:
                value = getattr(row, f)
                missing |= value is None
                values.append(f"{LABELS[f]} {value}" if value else f"{LABELS[f]} — нет данных")
            lines.append(f"• {row.name} ({money(row.price)}/м) — " + ", ".join(values) + ".")
        if missing:
            lines.append("Недостающие характеристики уточните у менеджера.\n" + manager_contact())
        return "\n".join(lines)
