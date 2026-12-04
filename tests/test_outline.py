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
    entry = document["entries"][0]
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
