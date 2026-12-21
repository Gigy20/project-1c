"""Generate a fresh synthetic import beside an unpacked operator archive, never on a live VPS."""

import json
from datetime import UTC, datetime
from pathlib import Path

from openpyxl import Workbook

from sources import PRODUCT_HEAD, UNIT_HEAD

from .schema import Profile


def generate(folder: Path, profile: Profile):
    template = json.loads(Path(__file__).with_suffix(".json").read_bytes())
    if profile.source == "excel":
        book = Workbook()
        sheet = book.active
        if sheet is None:
            raise RuntimeError
        sheet.append([*PRODUCT_HEAD, UNIT_HEAD, "Артикул"])
        for row in template["rows"]:
            sheet.append(
                [
                    row["name"],
                    row["price"] / 100,
                    row["amount"],
                    row["reserved"],
                    row["longest"],
                    row["unit"],
                    row["sku"],
                ]
            )
        with (folder / "example.xlsx").open("xb") as f:
            book.save(f)
    else:
        template.update(
            company=profile.code, warehouse=profile.warehouse, as_of=datetime.now(UTC).isoformat()
        )
        with (folder / "example-stock.json").open("x", encoding="utf-8") as f:
            json.dump(template, f, ensure_ascii=False, indent=2)


if __name__ == "__main__":
    generate(Path.cwd(), Profile.model_validate_json(Path("company.json").read_bytes()))
