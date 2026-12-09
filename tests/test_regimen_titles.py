import json
from collections import Counter
from functools import cache
from hashlib import sha256
from pathlib import Path

import pytest

from drug_criteria.cli.build_site import regimen_titles
from drug_criteria.contracts.onc_titles import disambiguate
from drug_criteria.site.targets import regimen_row
from drug_criteria.verify.series import unbooked_names

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "data"
LIVE = json.loads((ROOT / "tests" / "fixtures" / "live_regimen_titles.json").read_text(encoding="utf-8"))


def regimen_record(subject):
    return {"id": "r1", "kind": "parent_of", "subject": subject, "target": {"id": "pembrolizumab", "type": "ingredient"},
            "interval": {"start": "20260101", "end": None},
            "evidence": [{"mode": "번호·날짜·링크만", "url": "https://www.hira.or.kr/x", "notice_no": "2025-272"}]}


def subject(identifier, label):
    return {"id": identifier, "label": label, "notice_no": "2025-272", "series": "hira_onc", "type": "regimen",
            "indication": "두경부암 · 고식적요법"}


def test_regimen_rows_without_a_page_use_the_series_title():
    records = [regimen_record(subject("Ⅰ/40/15", "pembrolizumab주1 + 5-FU + cisplatin"))]
    titles = regimen_titles(records, {})
    assert titles == {"pembrolizumab + 5-FU + cisplatin"}
    markup, _ = regimen_row(records, {}, "20261208")
    assert markup.startswith('<li data-target-row>pembrolizumab + 5-FU + cisplatin<p class="meta">')


def test_named_titles_take_the_disambiguated_name_first():
    records = [regimen_record(subject("Ⅰ/40/15", "pembrolizumab주1 + 5-FU + cisplatin"))]
    regimen_titles(records, {"hira_onc:Ⅰ/40/15": "pembrolizumab + 5-FU + cisplatin (40/15)"})
    assert records[0]["subject"]["title"] == "pembrolizumab + 5-FU + cisplatin (40/15)"


def test_unbooked_regimens_join_the_book_rows_when_titles_repeat():
    path = ["Ⅰ. 항암요법", "주요 암종별 항암요법", "40. 두경부암"]
    book = [{"item_id": "Ⅰ/40/15", "path": path, "title": "pembrolizumab + 5-FU + cisplatin"}]
    latest = {"Ⅰ/40/19": {"path": path, "title": "pembrolizumab주1 + 5-FU + cisplatin", "action": "변경"},
              "Ⅰ/40/20": {"path": path, "title": "cetuximab + cisplatin", "action": "삭제"}}
    named = unbooked_names(latest, {"Ⅰ/40/15"})
    disambiguate(book + named)
    assert [row["title"] for row in book + named] == ["pembrolizumab + 5-FU + cisplatin (40/15)",
                                                     "pembrolizumab + 5-FU + cisplatin (40/19)"]


@cache
def shown_titles():
    if not all((DATA / name).is_file() for name in LIVE["inputs"]):
        pytest.skip("항암요법 L1 원장 또는 관계 계층 없음")
    from drug_criteria.verify.series import load_series

    documents, notes = load_series(DATA, "hira_onc")
    pages = {document["entries"][0]["block_identity"]: document["entries"][0]["title"] for document in documents}
    relations = [json.loads(line) for line in (DATA / "relations" / "relations.jsonl").read_text(encoding="utf-8").splitlines()
                 if line]
    regimen_titles(relations, notes.get("regimen_titles", {}))
    shown = {}
    for record in relations:
        node = record["subject"]
        if record["kind"] == "parent_of" and node.get("type") == "regimen":
            key = f'{node["series"]}:{node["id"]}'
            shown.setdefault(record["target"].get("id"), {})[key] = pages.get(key) or node.get("title") or "항암요법"
    return shown


def test_no_regimen_row_is_left_with_the_bare_series_name():
    bare = [(target, key) for target, rows in shown_titles().items() for key, title in rows.items() if title == "항암요법"]
    assert bare == []


def test_regimen_rows_match_the_live_titles():
    if any(sha256((DATA / name).read_bytes()).hexdigest() != digest for name, digest in LIVE["inputs"].items()
           if (DATA / name).is_file()):
        pytest.skip("항암요법 원장 또는 관계 계층이 실사이트 대조 때와 다름")
    shown = shown_titles()
    for target, live in LIVE["titles"].items():
        assert Counter(shown[target].values()) == Counter(live), target
