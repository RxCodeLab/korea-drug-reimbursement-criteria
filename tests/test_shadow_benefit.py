from dataclasses import replace
from graphlib import CycleError

import pytest

from drug_criteria.cli.shadow_benefit import item_lineage, url_ledger
from drug_criteria.l1.benefit_succession import CriterionFact, SourceLocator, compare_succession
from drug_criteria.parsing.benefit import parse_comparison


def cell(row, col, text, width=1, height=1):
    return {"row": row, "col": col, "colSpan": width, "rowSpan": height, "text": text}


def test_shift_requires_a_same_span_title_and_separate_body():
    cells = [
        cell(0, 0, "현행", 4), cell(0, 4, "개정", 6),
        cell(1, 0, "항목"), cell(1, 1, "제목"), cell(1, 2, "세부인정사항", 2),
        cell(1, 4, "항목", 2), cell(1, 6, "제목", 2), cell(1, 8, "세부인정사항", 2),
        cell(2, 0, "I. 행위", 10),
        cell(3, 0, "누662", height=2), cell(3, 1, "항원검사의 급여기준", height=2),
        cell(3, 2, "1. 현행 본문", 3), cell(3, 5, "누662", 2, 2),
        cell(3, 7, "항원검사의 급여기준", height=2), cell(3, 8, "1. 개정 본문", 2),
        cell(4, 2, "2. <생략>", 3), cell(4, 8, "2. <현행과 같음>", 2),
    ]
    table = {"index": 7, "rows": 5, "cols": 10, "cells": cells}
    assert not parse_comparison(table)[0]
    entries, issues, _, _ = parse_comparison(table, shadow=True)
    assert not issues
    assert len(entries) == 1
    assert entries[0]["new_text"] == "1. 개정 본문\n2. <현행과 같음>"
    assert entries[0]["locator"]["new"]["cells"] == [(3, 5), (3, 7), (3, 8), (4, 8)]
    cells[-4]["text"] = "서로 다른 검사"
    assert not parse_comparison(table, shadow=True)[0]


def test_numbered_continuation_stops_at_form_and_new_item():
    cells = [cell(0, 0, "현행", 3), cell(0, 3, "개정", 3), cell(2, 0, "I. 행위", 6)]
    for side in (0, 3):
        cells.extend([
            cell(1, side, "항목"), cell(1, side + 1, "제목"), cell(1, side + 2, "세부인정사항"),
            cell(3, side, "누662"), cell(3, side + 1, "항원검사의 급여기준"),
            cell(3, side + 2, "1. 첫 기준"), cell(4, side + 2, "2. 둘째 기준"),
            cell(5, side + 2, "[별지 제22호 서식]"),
            cell(6, side, "누680"), cell(6, side + 2, "3. 다른 항목"),
        ])
    table = {"index": 1, "rows": 7, "cols": 6, "cells": cells}
    entries, issues, _, _ = parse_comparison(table, shadow=True)
    assert len(entries) == 1
    assert entries[0]["locator"]["old"]["rows"] == [3, 4]
    assert entries[0]["old_text"] == "1. 첫 기준\n2. 둘째 기준"
    assert {(x["side"], x["locator"]["rows"][0]) for x in issues} == {
        (side, row) for side in ("현행", "개정") for row in (5, 6)
    }


def test_succession_requires_old_and_new_source_alignment():
    prior = CriterionFact("coil", "coil scope", "행위", "prior", "20190801",
                          SourceLocator("1", 2, "a" * 64, 4, (23, 23), ((23, 3),), "new"))
    observed = CriterionFact("coil", "coil scope", "치료재료", "prior", "20191101",
                             SourceLocator("2", 2, "b" * 64, 8, (9, 9), ((9, 1),), "old"))
    revised = replace(observed, body_digest="revised",
                      locator=replace(observed.locator, side="new", cells=((9, 4),)))
    assert compare_succession(prior, observed, revised, reviewed_scope="same",
                              instruction_checked=True) == "succession"
    assert compare_succession(prior, observed, revised, reviewed_scope="distinct",
                              instruction_checked=True) == "distinct"
    assert compare_succession(prior, replace(observed, body_digest="other"), revised,
                              reviewed_scope="same", instruction_checked=True) == "dated_conflict"


def test_split_landing_and_merge_aliases_keep_original_histories():
    history = {"/parent": ["/parent#r1"], "/a": ["/a#r2"], "/b": ["/b#r3"]}
    before = {"/parent": "parent", "/a": "a", "/b": "b"}
    after = {"/left": "left", "/right": "right", "/merged": "merged"}
    decisions = [
        {"path": "/parent", "action": "landing", "targets": ["/left", "/right"], "history": history["/parent"]},
        {"path": "/a", "action": "alias", "targets": ["/merged"], "history": history["/a"]},
        {"path": "/b", "action": "alias", "targets": ["/merged"], "history": history["/b"]},
    ]
    assert url_ledger(before, after, history, decisions) == [decisions[1], decisions[2], decisions[0]]
    with pytest.raises(ValueError):
        url_ledger(before, after, history, decisions[:-1])
    with pytest.raises(ValueError):
        url_ledger(before, {**after, "/b": "b"}, history,
                   [decisions[0], {**decisions[1], "targets": ["/b"]}, decisions[2]])


def test_item_lineage_accepts_splits_and_merges_and_rejects_cycles():
    links = [
        {"from": ["parent", "first"], "to": ["left", "first"]},
        {"from": ["parent", "second"], "to": ["right", "second"]},
        {"from": ["a", "third"], "to": ["merged", "third"]},
        {"from": ["b", "fourth"], "to": ["merged", "fourth"]},
    ]
    assert {row["from"]: row["to"] for row in item_lineage(links)} == {
        "a": ["merged"], "b": ["merged"], "parent": ["left", "right"]
    }
    with pytest.raises(CycleError):
        item_lineage([*links, {"from": ["left", "first"], "to": ["parent", "first"]}])
