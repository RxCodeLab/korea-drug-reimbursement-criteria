import json
from pathlib import Path

import pytest

import verify
from outline import entry_trees, parse, render_markdown, render_text, walk_nodes
from outline_export import export

NORMALIZED = Path(__file__).resolve().parents[1] / "data" / "normalized"


def _document(sequence):
    return json.loads((NORMALIZED / f"{sequence}.json").read_text(encoding="utf-8"))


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
    document = _document("2100000279912")
    entry = next(entry for entry in document["entries"] if entry["class_no"])
    entry["body"] = "가. 처음\n다. 건너뜀\n다. 중복\n"
    document["entries"] = [entry]

    _, tree = next(entry_trees(document))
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


def test_export_keeps_provenance_and_unique_ids_across_attachments(tmp_path):
    sequence = "2100000279912"
    document = _document(sequence)
    entry = next(entry for entry in document["entries"] if entry["title"] == "당뇨병용제")
    document["entries"] = [entry, {**entry, "attachment_ordinal": entry["attachment_ordinal"] + 1}]
    source = tmp_path / "normalized"
    source.mkdir()
    (source / f"{sequence}.json").write_text(json.dumps(document), encoding="utf-8")
    destination = tmp_path / "outline"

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
    entry = {**document["entries"][0], "body": "1. 첫째\n2. 둘째"}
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
    tree = parse(body)
    nodes = {node["id"]: node for node in walk_nodes(tree)}
    assert "나./3)/다)/(2)/(가)/2)" in nodes
    assert "나./3)/다)/(2)/(나)" in nodes
    assert "나./4)" in nodes
    assert tree["warnings"] == []
    assert render_text(tree) == body


def test_circled_form_headings_and_fields_have_independent_sequences():
    body = "\n".join([
        "① 대상자 정보", " ① 처방내역", "② 치료 정보", " ② 시작일",
        *(f"{number} 항목" for number in "③④⑤⑥⑦⑧⑨⑩⑪"),
        "③ 부작용 정보", " ⑫ 발생 여부", " ⑬ 경과", " ⑭ 검사",
        "④ 검사결과", " ⑮ 배양 현황", " ⑯ 배양 음전일",
    ])
    tree = parse(body)
    assert [node["marker"] for node in tree["children"]] == list("①②③④")
    assert [node["id"] for node in tree["children"][2]["children"]] == ["③/⑫", "③/⑬", "③/⑭"]
    assert [node["id"] for node in tree["children"][3]["children"]] == ["④/⑮", "④/⑯"]
    assert tree["warnings"] == []
    assert render_text(tree) == body


@pytest.mark.parametrize(("line", "next_marker", "end_marker"), [
    ("가)~나) 현행", "다)", "나)"),
    ("가.~나. (현행과 같음)", "다.", "나."),
    ("가. - 나. (현행과 같음)", "다.", "나."),
    ("(1)~(2) (생 략)", "(3)", "(2)"),
])
def test_amendment_range_counts_its_final_marker(line, next_marker, end_marker):
    assert parse(f"{line}\n{next_marker} 변경")["warnings"] == []
    later_marker = {"다)": "라)", "다.": "라.", "(3)": "(4)"}[next_marker]
    warning, = parse(f"{line}\n{later_marker} 변경")["warnings"]
    assert warning["previous_marker"] == end_marker
    assert warning["previous_line"] == 1


@pytest.mark.parametrize(("role", "informational"), [
    ("notice", True), ("comparison", True), ("annex", False), ("other", False), ("qa", False),
])
def test_numbering_gap_severity_uses_attachment_role(role, informational):
    document = {
        "version": {"발령번호": "1", "시행일자": "20260101"},
        "attachments": [{"ordinal": 1, "role": role}],
        "entries": [{
            "title": "급여기준 예시", "body": "아) 기존 항목\n차) 다음 항목", "class_no": "",
            "attachment_ordinal": 1, "attachment_sha256": "a" * 64, "block_identity": "example",
        }],
    }
    infos = []
    errors, warnings = verify.outline_checks(document, infos=infos)
    diagnostic, = infos if informational else warnings
    assert "아) → 차)" in diagnostic
    assert errors == []
    assert (warnings if informational else infos) == []
    _, tree = next(entry_trees(document))
    assert bool(tree.get("infos")) == informational
    assert bool(tree["warnings"]) != informational
