import argparse
import json
from pathlib import Path

from drug_criteria.contracts.onc_titles import NAMES_PATH, mfds_title_names, name_key
from drug_criteria.contracts.paths import DATA
from drug_criteria.storage.mfds import read_mfds_item


def main():
    parser = argparse.ArgumentParser(prog="python -m drug_criteria.cli.onc_title_names",
                                     description="식약처 품목 주성분 영문명으로 항암요법 제목 약제명 목록을 만들거나 대조합니다.")
    parser.add_argument("--items", type=Path, default=DATA / "mfds" / "items")
    parser.add_argument("--write", action="store_true", help="고정 목록의 mfds 항목을 새로 만든 목록으로 바꿉니다")
    args = parser.parse_args()
    names = mfds_title_names(read_mfds_item(path).get("main_item_ingr_eng", "")
                             for path in sorted(args.items.glob("*.json")))
    if not names:
        parser.exit(1, "식약처 품목 자료가 없습니다\n")
    pinned = json.loads(NAMES_PATH.read_text(encoding="utf-8"))
    if args.write:
        pinned["mfds"] = names
        NAMES_PATH.write_text(json.dumps(pinned, ensure_ascii=False, indent=0) + "\n", encoding="utf-8")
        print(json.dumps({"mfds": len(names)}))
        return
    missing = sorted({name_key(name) for name in pinned["mfds"]} - {name_key(name) for name in names})
    print(json.dumps({"pinned": len(pinned["mfds"]), "regenerated": len(names), "missing": missing[:20]},
                     ensure_ascii=False))
    if missing:
        parser.exit(1, "고정 약제명 중 식약처 자료에서 다시 만들 수 없는 이름이 있습니다\n")


if __name__ == "__main__":
    main()
