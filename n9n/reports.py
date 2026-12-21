"""Accounting snapshot by UTC month. All rows omit personal and payment references."""

import csv
from datetime import UTC, datetime
from io import StringIO

from .schema import Company, Pulse

TABLE = """
CREATE TABLE IF NOT EXISTS months(
 month TEXT, code TEXT, active INTEGER, fee INTEGER, vps INTEGER, rate INTEGER,
 calls INTEGER, cost_micro INTEGER, unpriced INTEGER, observed INTEGER,
 PRIMARY KEY(month,code));
"""


def record(db, company: Company, now: int, p: Pulse | None = None):
    month = datetime.fromtimestamp(now, UTC).strftime("%Y-%m")
    db.execute(
        """INSERT INTO months(month,code,active,fee,vps,rate) VALUES(?,?,?,?,?,?)
        ON CONFLICT(month,code) DO UPDATE SET active=excluded.active,
        fee=excluded.fee,vps=excluded.vps,rate=excluded.rate""",
        (month, company.code, company.active, company.fee, company.vps, company.usd_rub),
    )
    if p:
        db.execute(
            """UPDATE months SET calls=?,cost_micro=?,unpriced=?,observed=?
           WHERE month=? AND code=?""",
            (p.calls, p.cost_micro, p.unpriced, p.at, p.month, company.code),
        )


def export(db) -> bytes:
    data = StringIO()
    out = csv.writer(data, delimiter=";")
    out.writerow(
        [
            "Месяц UTC",
            "Код компании",
            "Активна",
            "Тариф, ₽",
            "Получено, ₽",
            "VPS, ₽",
            "Курс ₽/$",
            "Запросы ИИ",
            "Запросы без цены",
            "ИИ, ₽",
            "Получено минус VPS и известные расходы ИИ, ₽",
            "Последний отчёт UTC",
        ]
    )
    rows = db.execute("""SELECT m.*,coalesce(p.paid,0) AS paid FROM months m LEFT JOIN
         (SELECT code,strftime('%Y-%m',received,'unixepoch') as month,SUM(rub) as paid
          FROM payments GROUP BY code,month) p USING(code,month)
          ORDER BY m.month DESC,m.code""")
    for row in rows:
        at = row["observed"]
        cost = round(row["cost_micro"] * row["rate"] / 1000000, 2) if at else None
        net = round(row["paid"] - row["vps"] - cost, 2) if cost is not None else None
        out.writerow(
            [
                row["month"],
                row["code"],
                "да" if row["active"] else "нет",
                row["fee"],
                row["paid"],
                row["vps"],
                row["rate"],
                row["calls"],
                row["unpriced"],
                str(cost).replace(".", ",") if at else "",
                str(net).replace(".", ",") if at else "",
                datetime.fromtimestamp(at, UTC).isoformat() if at else "Нет данных",
            ]
        )
    return data.getvalue().encode("utf-8-sig")
