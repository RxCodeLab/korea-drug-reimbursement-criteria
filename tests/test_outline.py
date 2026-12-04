import json
from pathlib import Path

import pytest

from drug_criteria.verify import runner as verify
from drug_criteria.parsing.outline import entry_trees, parse, render_markdown, render_text, walk_nodes
from drug_criteria.storage.outline_export import export

NORMALIZED = Path(__file__).resolve().parents[1] / "data" / "normalized"


def _document(sequence):
    return json.loads((NORMALIZED / f"{sequence}.json").read_text(encoding="utf-8"))


def _synthetic_document(body, role="annex"):
    return {
        "version": {"발령번호": "1", "시행일자": "20260101"},
        "attachments": [{"ordinal": 1, "role": role}],
        "entries": [{
            "title": "급여기준 예시", "body": body, "class_no": "",
            "attachment_ordinal": 1, "attachment_sha256": "a" * 64, "block_identity": "example",
        }],
    }


@pytest.mark.parametrize(("sequence", "notice"), [
    ("2100000279912", "2026-117"),
    ("2100000288752", "2026-242"),
])
def test_diabetes_criterion_depth_and_marker_path(sequence, notice):
    entry, tree = next(
        (entry, tree)
        for entry, tree in entry_trees(_document(sequence))
        if entry["title"] == "당뇨병용제"
    )
    nodes = list(walk_nodes(tree))
    assert tree["front_matter"]["notice_number"] == notice
    assert max(node["level"] for node in nodes if node["kind"] == "item") == 5
    target = next(node for node in nodes if node["text"].strip() == "(가) HbA1C ≥7.0%")
    assert target["id"] == f"{entry['block_identity']}/가./2)/가)/(1)/(가)"
    assert target["level"] == 5
    assert render_text(tree) == entry["body"]
    assert "        - (가) HbA1C ≥7.0%" in render_markdown(tree)


def test_circled_item_and_open_circle_in_an_annex():
    entry, tree = next(
        (entry, tree)
        for entry, tree in entry_trees(_document("2100000238406"))
        if entry["title"].startswith("[별지 3] 다제내성결핵 치료 신약")
    )
    criterion = next(
        node for node in walk_nodes(tree)
        if node["marker"] == "①" and any(child["marker"] == "○" for child in node["children"])
    )
    circle = next(child for child in criterion["children"] if child["marker"] == "○")
    assert circle["id"] == f"{criterion['id']}/○"
    assert circle["level"] == criterion["level"] + 1
    assert render_text(tree) == entry["body"]


def test_skip_is_a_warning_and_repeated_markers_keep_unique_ids():
    document = _synthetic_document("가. 처음\n다. 건너뜀\n다. 중복\n")
    entry, tree = next(entry_trees(document))
    first, skipped, repeated = tree["children"]
    assert first["marker"] == "가."
    assert repeated["id"] == f"{skipped['id']}~2"
    assert render_text(tree) == entry["body"]
    assert tree["warnings"] == [{
        "type": "marker_skip",
        "previous_marker": "가.",
        "previous_line": 1,
        "marker": "다.",
        "line": 2,
        "id": skipped["id"],
    }]
    errors, warnings = verify.outline_checks(document)
    assert errors == []
    assert len(warnings) == 1 and "가. → 다." in warnings[0]


def test_table_stops_at_structural_boundaries_and_separators_stay_text():
    lines = [
        " 1. 상위  ", "  - 다 음 - ", "  [표]", "  행 1 | 값 ", "가. 하위",
        "[표]", "행 2", "○ 조건", "[표]", "행 3", "   ", "끝", "",
    ]
    body = "\n".join(lines)
    tree = parse(body)
    nodes = list(walk_nodes(tree))
    assert nodes[1]["kind"] == "text"
    tables = [node for node in nodes if node["kind"] == "table"]
    assert [table["source_lines"] for table in tables] == [[3, 4], [6, 7], [9, 10]]
    assert tables[0]["text"] == "  [표]\n  행 1 | 값 "
    assert "  - 행 1 | 값" in render_markdown(tree)
    assert render_text(tree) == body


def test_export_keeps_provenance_and_unique_ids_across_attachments(tmp_path, ingest_normalized):
    sequence = "2100000279912"
    document = _document(sequence)
    entry = next(entry for entry in document["entries"] if entry["title"] == "당뇨병용제")
    attachment = next(item for item in document["attachments"] if item["ordinal"] == entry["attachment_ordinal"])
    duplicate_ordinal = max(item["ordinal"] for item in document["attachments"]) + 1
    document["attachments"].append({**attachment, "ordinal": duplicate_ordinal})
    document["entries"] = [entry, {**entry, "attachment_ordinal": duplicate_ordinal}]
    source = tmp_path / "normalized"
    source.mkdir()
    (source / f"{sequence}.json").write_text(json.dumps(document), encoding="utf-8")
    destination = tmp_path / "outline"

    ingest_normalized(source, [document])
    assert export(source, destination) == (1, 2)
    exported = json.loads((destination / f"{sequence}.json").read_text(encoding="utf-8"))
    assert exported["sequence"] == sequence
    trees = exported["entries"]
    ids = [node["id"] for tree in trees for node in (tree, *walk_nodes(tree))]
    assert len(ids) == len(set(ids))
    assert all(render_text(tree) == entry["body"] for tree in trees)
    markdown = (destination / f"{sequence}.md").read_text(encoding="utf-8")
    assert markdown.count("## [일반원칙] 당뇨병용제") == 2
    assert f'attachment_sha256: "{entry["attachment_sha256"]}"' in markdown
    assert 'effective_date: "20260601"' in markdown


def test_verify_rejects_lost_text_and_duplicate_node_ids(monkeypatch):
    document = _document("2100000279912")
    entry = {**document["entries"][0], "body": "1. 첫째\n2. 둘째", "line_cells": [None, None]}
    document["entries"] = [entry]
    _, tree = next(entry_trees(document))
    first, second = tree["children"]
    second["id"] = first["id"]
    second["text"] = "2. 다른 문구"
    monkeypatch.setattr(verify, "entry_trees", lambda _: iter([(entry, tree)]))

    errors, warnings = verify.outline_checks(document)
    assert any("복원할 수 없습니다" in error for error in errors)
    assert any("ID가 중복됩니다" in error for error in errors)
    assert warnings == []


@pytest.mark.parametrize(("outer", "inner"), [("  ", "         "), ("   ", "       ")],
                         ids=["eculizumab", "ravulizumab"])
def test_nested_numbering_restores_outer_siblings(outer, inner):
    body = "\n".join([
        "나. 투여 기준", f"{outer}3) 평가", "    다) 유지", "     (2) 기간",
        "      (가) 지속 투여", "- 다 음 -", f"{inner}1) 첫 조건", "줄바꿈",
        f"{inner}2) 둘째 조건", "      (나) 다른 경우", "    라) 중단",
        f"{outer}4) 실시기관",
    ])
    tree = parse(body, attachment_role="annex")
    nodes = {node["id"]: node for node in walk_nodes(tree)}
    assert "나./3)/다)/(2)/(가)/2)" in nodes
    assert "나./3)/다)/(2)/(나)" in nodes
    assert "나./4)" in nodes
    assert tree["warnings"] == []
    assert render_text(tree) == body


@pytest.mark.parametrize(("body", "expected_paths"), [
    (
        "1. 투여 기준\n 1) 급여 기준\n  가) 의견 등을 참조\n현 행\n개 정(안)\n사유\n"
        "- 다 음 -\n  1) 환아의 호흡곤란 증상\n  2) 흉부방사선 소견\n줄바꿈\n  3) 기계적 환기 요구도",
        ["example/1./1)", "example/1./1)~2", "example/1./2)", "example/1./3)"],
    ),
    (
        "나. 투여 기준\n  3) 평가\n   다) 유지\n    (2) 투여기간\n     (가) 지속 투여\n"
        "- 다 음 -\n      1) 유전자 변이가 있는 경우\n줄바꿈\n      2) 재발 가능성\n"
        "\n- 다 음 -\n      1) (현행과 같음)\n\n      2) (현행과 같음)",
        ["example/나./3)", "example/나./1)", "example/나./2)", "example/나./1)~2", "example/나./2)~2"],
    ),
], ids=["2024-186", "2025-224"])
@pytest.mark.parametrize("role", ["notice", "comparison"])
def test_flattened_comparison_cells_keep_original_numbering_lanes(body, expected_paths, role):
    _, tree = next(entry_trees(_synthetic_document(body, role)))
    nodes = [node["id"] for node in walk_nodes(tree) if node["marker"] in {"1)", "2)", "3)"}]
    assert nodes == expected_paths
    assert render_text(tree) == body


def test_annex_numbering_does_not_nest_across_a_table_block():
    body = "3) 평가\n (가) 지속 투여\n[표]\n표 내용\n\n- 다 음 -\n  1) 첫 조건\n  2) 둘째 조건"
    tree = parse(body, attachment_role="annex")
    assert [node["id"] for node in tree["children"]] == ["3)", "1)", "2)"]
    assert render_text(tree) == body


def test_circled_form_headings_and_fields_have_independent_sequences():
    body = "\n".join([
        "① 대상자 정보", " ① 처방내역", "② 치료 정보", " ② 시작일",
        *(f" {number} 항목" for number in "③④⑤⑥⑦⑧⑨⑩⑪"),
        "③ 부작용 정보", " ⑫ 발생 여부", " ⑬ 경과", " ⑭ 검사",
        "④ 검사결과", " ⑮ 배양 현황", " ⑯ 배양 음전일",
    ])
    tree = parse(body, attachment_role="annex")
    assert [node["marker"] for node in tree["children"]] == list("①②③④")
    assert [node["id"] for node in tree["children"][2]["children"]] == ["③/⑫", "③/⑬", "③/⑭"]
    assert [node["id"] for node in tree["children"][3]["children"]] == ["④/⑮", "④/⑯"]
    assert tree["warnings"] == []
    assert render_text(tree) == body


def test_circled_form_fields_stop_at_the_heading_indent():
    body = "① 큰 항목\n  ① 첫 필드\n  ② 둘째 필드\n  ③ 셋째 필드\n④ 독립 항목\n⑤ 독립 항목"
    tree = parse(body, attachment_role="annex")
    assert [node["id"] for node in walk_nodes(tree)] == ["①", "①/①", "①/②", "①/③", "④", "⑤"]
    assert render_text(tree) == body


@pytest.mark.parametrize(("line", "next_marker", "end_marker"), [
    ("가)~나) 현행", "다)", "나)"),
    ("가.~나. (현행과 같음)", "다.", "나."),
    ("가. - 나. (현행과 같음)", "다.", "나."),
    ("(1)~(2) (생 략)", "(3)", "(2)"),
    ("가. ～ 나. （ 현 행 과 같 음 ）．", "다.", "나."),
    ("가.∼나. 생략.", "다.", "나."),
    ("가. 〜 나. ( 생 략 )", "다.", "나."),
    ("가. – 나. ( 현행과 같음 )", "다.", "나."),
])
def test_amendment_range_counts_its_final_marker(line, next_marker, end_marker):
    assert parse(f"{line}\n{next_marker} 변경")["warnings"] == []
    later_marker = {"다)": "라)", "다.": "라.", "(3)": "(4)"}[next_marker]
    warning, = parse(f"{line}\n{later_marker} 변경")["warnings"]
    assert warning["previous_marker"] == end_marker
    assert warning["previous_line"] == 1


@pytest.mark.parametrize(("body", "next_marker"), [
    ("가.~나. 현행 기준을 폐지\n다. 다음", "다."),
    ("가.~다. 생략할 수 없음\n라. 다음", "라."),
])
def test_amendment_range_requires_a_complete_unchanged_or_omission_statement(body, next_marker):
    tree = parse(body)
    warning, = tree["warnings"]
    assert (warning["previous_marker"], warning["marker"]) == ("가.", next_marker)
    assert not tree.get("infos")


@pytest.mark.parametrize("role", ["notice", "comparison", "annex", "other", "qa"])
def test_numbering_gap_severity_requires_an_explicit_omission_in_every_role(role):
    document = _synthetic_document("아) 기존 항목\n차) 다음 항목\n1).～2). ( 생 략 )\n3). 다음 항목", role)
    infos = []
    errors, warnings = verify.outline_checks(document, infos=infos)
    warning, = warnings
    info, = infos
    assert "아) → 차)" in warning
    assert "항목 번호 명시 생략 (marker_omission): 1) → 3)" in info
    assert errors == []


def test_omission_range_does_not_explain_a_gap_beyond_its_end():
    tree = parse("1).～2). ( 생 략 )\n4). 다음 항목")
    warning, = tree["warnings"]
    assert (warning["previous_marker"], warning["marker"]) == ("2)", "4)")
    assert not tree.get("infos")


@pytest.mark.parametrize("separator", ["\n", "\n\n"])
def test_omission_range_does_not_explain_a_gap_across_a_table(separator):
    body = f"1).～2). ( 생 략 ){separator}[표]\n독립된 다른 표\n\n3). 다음"
    tree = parse(body, attachment_role="comparison")
    warning, = tree["warnings"]
    assert (warning["previous_marker"], warning["marker"]) == ("1)", "3)")
    assert (warning["previous_line"], warning["line"]) == (1, len(body.splitlines()))
    assert not tree.get("infos")


@pytest.mark.parametrize("role", ["notice", "comparison", "annex", "other", "qa"])
def test_2025_169_nested_numbering_uses_a_single_cell_in_every_role(role):
    body = "\n".join([
        "나. 투여", " 3) 평가", "  다) 유지", "   (2) 기간", "    (가) 지속 투여",
        "   - 다 음 -", "     1) 유전자 변이", "줄바꿈", "     2) 재발 가능성",
        "", "    (나) 다른 경우", " 4) 다음 기준",
    ])
    tree = parse(body, attachment_role=role, line_cells=[0] * 12)
    paths = {node["source_lines"][0]: node["id"] for node in walk_nodes(tree)}
    assert paths[7] == "나./3)/다)/(2)/(가)/1)"
    assert paths[9] == "나./3)/다)/(2)/(가)/2)"
    assert paths[11] == "나./3)/다)/(2)/(나)"
    assert paths[12] == "나./4)"
    assert not tree["warnings"]
    assert render_text(tree) == body


def test_2022_312_circled_fields_belong_to_headings_in_one_text_box():
    lines = [
        "① 대상자", " ① 처방", "② 치료", " ② 시작",
        *(f" {number} 항목" for number in "③④⑤⑥⑦⑧⑨⑩⑪"),
        "", "③ 부작용", " ⑫ 발생", " ⑬ 경과", " ⑭ 검사",
        "", "④ 검사결과", " ⑮ 배양", " ⑯ 음전일", " ⑰ 최대치", " ⑱ 수술",
    ]
    body = "\n".join(lines)
    tree = parse(body, attachment_role="notice", line_cells=[-2] * len(lines))
    fields = {node["id"] for node in walk_nodes(tree)}
    assert {"③/⑫", "③/⑭", "④/⑮", "④/⑱"} <= fields
    assert not tree["warnings"]
    assert render_text(tree) == body


def test_2024_186_reason_cell_cannot_be_the_parent_of_current_criteria():
    body = "1. 투여\n 1) 이전 기준\n  가) 의견 등을 참조\n- 다 음 -\n  1) 증상\n  2) 소견\n줄바꿈\n  3) 환기"
    tree = parse(body, attachment_role="notice", line_cells=[0, 0, 1, 2, 2, 2, 2, 2])
    nodes = {node["source_lines"][0]: node["id"] for node in walk_nodes(tree)}
    assert [nodes[line] for line in (3, 5, 6, 8)] == ["가)", "1)", "2)", "3)"]
    assert render_text(tree) == body


def test_2025_224_nested_pair_cannot_take_next_cell_as_lookahead_or_parent():
    lines = [
        "나. 투여", " 3) 평가", "  (가) 지속", "- 다 음 -", "   1) 변이",
        "- 다 음 -", "   1) (현행과 같음)", "", "   2) (현행과 같음)",
    ]
    body = "\n".join(lines)
    tree = parse(body, attachment_role="notice", line_cells=[0] * 5 + [1] * 4)
    nodes = {node["source_lines"][0]: node["id"] for node in walk_nodes(tree)}
    assert nodes[5] == "나./1)"
    assert (nodes[7], nodes[9]) == ("1)", "2)")
    assert render_text(tree) == body
    other = parse(body, attachment_role="notice", line_cells=[0] * 5 + [1, 1, 1, 0])
    assert next(node for node in walk_nodes(other) if node["source_lines"] == [9, 9])["id"] == "나./3)/(가)/2)"
    assert render_text(other) == body


@pytest.mark.parametrize("label", ["생략", "현행과 같음"])
def test_2019_21_nested_grid_range_cannot_explain_a_marker_in_the_next_row(label):
    body = f"①∼⑥ ({label})\n({label})\n⑦ 다음"
    tree = parse(body, attachment_role="comparison", line_cells=[0, 1, 2])
    assert not tree["warnings"]
    assert not tree.get("infos")
    assert render_text(tree) == body
    if label == "생략":
        same_cell = parse(body, attachment_role="comparison", line_cells=[0, 0, 0])
        info, = same_cell["infos"]
        assert (info["previous_marker"], info["marker"]) == ("①", "⑦")


def test_2024_211_editorial_paragraph_does_not_interrupt_a_same_cell_range():
    body = "(가)～(나) (현행과 같음)\n<삭 제>\n(다) 다음"
    tree = parse(body, attachment_role="comparison", line_cells=[0, 0, 0])
    assert not tree["warnings"]
    assert not tree.get("infos")
    assert render_text(tree) == body


def test_nested_lookahead_stops_before_second_marker_in_next_cell():
    body = "3) 평가\n (가) 지속\n- 다 음 -\n  1) 첫 조건\n  2) 둘째 조건"
    tree = parse(body, attachment_role="notice", line_cells=[0, 0, 0, 0, 1])
    nodes = {node["source_lines"][0]: node["id"] for node in walk_nodes(tree)}
    assert (nodes[4], nodes[5]) == ("1)", "2)")
    assert render_text(tree) == body


def test_markers_resume_in_outer_cell_after_a_structured_table(monkeypatch):
    from drug_criteria.parsing import outline

    first = "1. 기준"
    inline = "[표] 중첩 표\n열 1"
    body = f"{first}\n{inline}\n 가. 연속된 본문\n2 교체투여\n3. 다음"
    start = len(first) + 1
    monkeypatch.setattr(outline, "view_ranges", lambda _: [{"view": {"start": start, "end": start + len(inline)}}])
    monkeypatch.setattr(outline, "table_block", lambda lines, *_: {"kind": "table", "text": "\n".join(lines)})
    tree = parse(body, attachment_role="annex", line_cells=[0, -1, -1, 0, 0, 0])
    warning, = tree["warnings"]
    assert (warning["previous_marker"], warning["marker"]) == ("1.", "3.")
    assert any(node["id"] == "1./가." for node in walk_nodes(tree))
    assert render_text(tree) == body


@pytest.mark.parametrize("interruption", [1, -1])
def test_number_gap_is_detected_after_returning_to_cell(interruption):
    body = "1. 첫 항목\n다른 줄\n3. 셋째 항목"
    tree = parse(body, attachment_role="notice", line_cells=[0, interruption, 0])
    warning, = tree["warnings"]
    assert (warning["previous_line"], warning["line"]) == (1, 3)
    assert render_text(tree) == body



def test_listed_editorial_markers_cover_the_next_number_in_the_same_cell():
    body = "나., 다. (현행과 같음)\n다른 셀\n라. 다음"
    tree = parse(body, attachment_role="notice", line_cells=[0, 1, 0])
    assert not tree["warnings"]
    assert not tree.get("infos")


@pytest.mark.parametrize(("body", "cells", "last"), [
    ("1. 첫 항목\n3. <삭 제>\n4. 다음", [0, 0, 0], 3),
    ("1) 첫 항목\n용량은 >\n3)셋째 항목", [0, 0, 0], 3),
    ("1. 첫 항목\n  가. 하위 항목\n(중략)\n5. 다음 항목", [0, 0, 0, 0], 4),
    ("1. 첫 항목\n(중략)\n5. 다음 항목", [0, 1, 0], 3),
    ("1. 첫 항목\n  (중략)\n5. 다음 항목", [0, 0, 0], 3),
    ("1. 첫 항목\n(중략)\n다른 줄\n5. 다음 항목", [0, 0, 1, 0], 4),
])
def test_number_gap_requires_evidence(body, cells, last):
    tree = parse(body, line_cells=cells)
    warning, = tree["warnings"]
    assert (warning["previous_line"], warning["line"]) == (1, last)
    assert not tree.get("infos")


def test_adjacent_omission_accounts_for_the_gap_in_the_same_cell():
    tree = parse("1. 첫 항목\n\n(중략)\n5. 다음 항목", line_cells=[0, 0, 0, 0])
    assert not tree["warnings"]
    info, = tree["infos"]
    assert (info["previous_line"], info["line"]) == (1, 4)


@pytest.mark.parametrize("label", ["(중략)", "(현행과 같음)"])
def test_2023_197_editorial_paragraph_follows_same_cell_text_resumed_after_page_break(label):
    body = f"2. 허가사항\n 가. 대상\n- 29 -\n표 제목\n대상 문장의 끝\n\n{label}\n\n6. 다음 항목"
    tree = parse(body, line_cells=[0, 0, -1, 1, 0, 0, 0, 0, 0])
    assert not tree["warnings"]
    if label == "(중략)":
        info, = tree["infos"]
        assert (info["previous_line"], info["line"]) == (1, 9)
    else:
        assert not tree.get("infos")


def test_2025_177_threshold_and_closing_parenthesis_continue_the_previous_line():
    body = "1) 투여 대상\n   가) 기준\nDisability Status Scale, EDSS) 점수 ≥\n6)이 있어야 함.\n2) 평가 방법"
    tree = parse(body, line_cells=[0] * 5)
    assert not tree["warnings"]
    continuation = next(node for node in walk_nodes(tree) if node["source_lines"][0] == 4)
    assert continuation["id"] == "1)/가)/@text-4"
