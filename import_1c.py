"""Импорт демонстрационного снимка учебной 1С в отдельный источник."""

import argparse
import json
from pathlib import Path

from sources import ROOT, from_json, init


def install(path, folder=ROOT):
    init(folder)
    with path.open("rb") as f:
        items = from_json(f.read(512001))
    target = folder / "onec.json"
    temp = target.with_suffix(".tmp")
    temp.write_text(json.dumps([item.model_dump() for item in items]), encoding="utf-8")
    temp.replace(target)
    return len(items)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("file", type=Path)
    print("Загружено позиций:", install(parser.parse_args().file))
