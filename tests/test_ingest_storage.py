from __future__ import annotations
from drug_criteria.cli.ingest import main as run_ingest

import hashlib
import json
import shutil
import sqlite3
from pathlib import Path

import pytest

from drug_criteria.parsing import documents
from drug_criteria.ingest import drug as ingest


def test_select_renditions_prefers_hwpx_per_role_and_stem() -> None:
    attachments = [
        {"ordinal": 3, "original_name": "별지 1.PDF", "format": "pdf", "role": "annex", "sha256": "a" * 64},
        {"ordinal": 2, "original_name": "별지 1.hwpx", "format": "hwpx", "role": "annex", "sha256": "b" * 64},
        {"ordinal": 1, "original_name": "별지 1.pdf", "format": "pdf", "role": "notice", "sha256": "c" * 64},
    ]
    assert [item["ordinal"] for item in ingest.select_renditions(attachments)] == [2, 1]


def test_normalized_output_is_deterministic(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    raw = tmp_path / "raw" / "20260101_1"
    raw.mkdir(parents=True)
    source = raw / "annex.hwpx"
    source.write_bytes(b"fixture")
    digest = hashlib.sha256(source.read_bytes()).hexdigest()
    meta = {
        "schema_version": 1,
        "complete": True,
        "version": {"행정규칙일련번호": "1", "시행일자": "20260101", "발령일자": "20251231", "발령번호": "1", "행정규칙명": "약제"},
        "attachments": [{"ordinal": 1, "source_url": "https://example.test/annex", "original_name": "annex.hwpx", "stored_name": "annex.hwpx", "format": "hwpx", "role": "annex", "size": source.stat().st_size, "sha256": digest, "status": "complete"}],
    }
    (raw / "meta.json").write_text(json.dumps(meta, ensure_ascii=False), encoding="utf-8")
    monkeypatch.setattr(ingest, "NORMALIZED", tmp_path / "normalized")
    monkeypatch.setattr(ingest, "extract_document", lambda _path, _format, **_: "[142]\n성분명(품명: 제품)\n급여 기준")
    first = ingest._parse_version(raw, ingest._validate_meta(raw / "meta.json"))
    contents = (tmp_path / "normalized" / "1.json").read_bytes()
    second = ingest._parse_version(raw, ingest._validate_meta(raw / "meta.json"))
    assert first == second
    assert contents == (tmp_path / "normalized" / "1.json").read_bytes()


def test_database_keeps_distinct_attachments_with_same_content(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    digest = "a" * 64
    attachments = [
        {
            "ordinal": ordinal,
            "source_url": f"https://www.law.go.kr/file/{ordinal}",
            "original_name": name,
            "stored_name": name,
            "format": "hwpx",
            "role": role,
            "size": 10,
            "sha256": digest,
            "status": "complete",
            "parser_version": documents.PARSER_VERSION,
            "parser_status": status,
        }
        for ordinal, name, role, status in [
            (1, "별지.hwpx", "annex", "complete"),
            (2, "고시.hwpx", "notice", "not_selected"),
        ]
    ]
    document = {
        "version": {
            "시행일자": "20260101",
            "발령번호": "1",
            "발령일자": "20251231",
            "행정규칙일련번호": "1",
            "행정규칙명": "약제",
        },
        "attachments": attachments,
        "entries": [{
            "action": "신설",
            "class_no": "219",
            "class_header": "[219] 기타",
            "title": "성분명(품명: 제품)",
            "body": "급여 기준",
            "attachment_ordinal": 1,
            "attachment_sha256": digest,
            "block_identity": "[219]성분명",
        }],
    }
    database = tmp_path / "criteria.db"
    monkeypatch.setattr(ingest, "DB_PATH", database)
    assert ingest._rebuild_database([document]) == (1, 1)
    connection = sqlite3.connect(database)
    assert connection.execute("SELECT count(*) FROM attachments").fetchone()[0] == 2
    connection.close()


REAL_ANNEX_PDF = Path(__file__).resolve().parent.parent / "data" / "raw" / "20260901_2026-176" / "002_별지. 신설 및 변경 급여기준.pdf"


def test_parse_version_keeps_same_base_title_under_different_actions(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    text = "[변경]\n[142]\nA 주사제\n(품명: 예시주 1밀리그램)\n1. 변경 기준\n[삭제]\n[142]\nA 주사제\n(품명: 예시주 2밀리그램)\n1. 삭제 기준"
    source = tmp_path / "annex.hwpx"
    source.write_bytes(b"fixture")
    meta = {
        "version": {"행정규칙일련번호": "1"},
        "attachments": [{
            "ordinal": 1, "role": "annex", "format": "hwpx", "stored_name": source.name,
            "original_name": source.name, "size": source.stat().st_size,
            "sha256": hashlib.sha256(source.read_bytes()).hexdigest(),
        }],
    }
    monkeypatch.setattr(ingest, "NORMALIZED", tmp_path / "normalized")
    monkeypatch.setattr(ingest, "extract_document", lambda *_args, **_kwargs: text)

    entries = ingest._parse_version(tmp_path, meta)["entries"]
    assert [(entry["title"], entry["action"], entry["body"]) for entry in entries] == [
        ("A 주사제 (품명: 예시주 1밀리그램)", "변경", "1. 변경 기준"),
        ("A 주사제 (품명: 예시주 2밀리그램)", "삭제", "1. 삭제 기준"),
    ]
    assert {entry["block_identity"] for entry in entries} == {"[142]a주사제"}


def test_select_renditions_keeps_different_hashes_with_similar_names() -> None:
    attachments = [
        {"ordinal": ordinal, "original_name": name, "format": "hwpx", "role": "annex", "sha256": digest}
        for ordinal, name, digest in [
            (1, "별지-1.hwpx", "a" * 64),
            (2, "별지 1.hwpx", "b" * 64),
            (3, "별지_1.hwpx", "a" * 64),
        ]
    ]

    assert [item["ordinal"] for item in ingest.select_renditions(attachments)] == [1, 2]


@pytest.fixture
def notice_with_supplement(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Path, dict]:
    attachments = []
    for ordinal, role in [(1, "notice"), (2, "qa")]:
        path = tmp_path / f"{role}.hwpx"
        content = role.encode()
        path.write_bytes(content)
        attachments.append({
            "ordinal": ordinal, "role": role, "format": "hwpx", "original_name": path.name,
            "stored_name": path.name, "source_url": f"https://law.go.kr/file/{ordinal}",
            "size": len(content), "sha256": hashlib.sha256(content).hexdigest(), "status": "complete",
        })
    meta = {"version": {"행정규칙일련번호": "1"}, "attachments": attachments}
    monkeypatch.setattr(ingest, "NORMALIZED", tmp_path / "normalized")
    return tmp_path, meta


def test_parse_version_retries_failed_supplement(notice_with_supplement, monkeypatch: pytest.MonkeyPatch) -> None:
    raw, meta = notice_with_supplement
    calls = []

    def extract(path, _format, **_kwargs):
        calls.append(path.name)
        if path.name == "qa.hwpx" and calls.count(path.name) == 1:
            raise documents.ExtractionError("일시적 추출 실패")
        return path.stem

    monkeypatch.setattr(ingest, "extract_document", extract)
    first = ingest._parse_version(raw, meta)
    assert first["attachments"][1]["parser_status"] == "failed"
    assert [entry["action"] for entry in first["entries"]] == ["notice"]

    second = ingest._parse_version(raw, meta)
    assert second["attachments"][1]["parser_status"] == "complete"
    assert [entry["action"] for entry in second["entries"]] == ["notice", "qa"]
    assert ingest._parse_version(raw, meta) == second
    assert calls.count("qa.hwpx") == 2


def test_parse_version_requires_parser_version_bump_for_changed_output(
    notice_with_supplement, monkeypatch: pytest.MonkeyPatch
) -> None:
    raw, meta = notice_with_supplement
    monkeypatch.setattr(ingest, "extract_document", lambda *_args, **_kwargs: "이전")
    first = ingest._parse_version(raw, meta)
    monkeypatch.setattr(ingest, "extract_document", lambda *_args, **_kwargs: "갱신")

    assert ingest._parse_version(raw, meta) == first
    assert first["parser_version"] != "documents-22-positioned-tables-rhwp-0.8.4"
    monkeypatch.setattr(ingest, "PARSER_VERSION", f"{first['parser_version']}-test")
    updated = ingest._parse_version(raw, meta)
    assert updated["input_fingerprint"] == first["input_fingerprint"]
    assert {entry["body"] for entry in updated["entries"]} == {"갱신"}


def test_real_rhwp_normalizes_tracked_hwpx_annex(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("RHWP_BIN", raising=False)
    if shutil.which("rhwp") is None:
        pytest.skip("rhwp 명령이 설치되어 있지 않습니다")
    raw = REAL_ANNEX_PDF.parent
    meta = ingest._validate_meta(raw / "meta.json")
    monkeypatch.setattr(ingest, "NORMALIZED", tmp_path)

    normalized = ingest._parse_version(raw, meta)
    entries = [entry for entry in normalized["entries"] if entry["class_no"]]
    attachment = normalized["attachments"][0]

    assert (attachment["ordinal"], attachment["format"], attachment["parser_status"]) == (1, "hwpx", "complete")
    assert len(entries) == 11
    assert {(entry["attachment_ordinal"], entry["attachment_sha256"]) for entry in entries} == {
        (1, "b7e886d9af7e387212a83d2539f1e72c2c1931b3c3fdaa655f31640b9190a945"),
    }
    sirolimus, inhaler = entries[1:3]
    assert (sirolimus["class_no"], sirolimus["action"], sirolimus["title"]) == (
        "142", "신설", "Sirolimus 시럽제 (품명:라파뮨 시럽)",
    )
    assert (inhaler["class_no"], inhaler["action"], inhaler["title"]) == (
        "222", "신설",
        "Budesonide + Formoterol fumarate + Glycopyrronium bromide 흡입제 (품명:브레즈트리에어로스피어흡입제 160/7.2/5.0마이크로그램)",
    )
    assert hashlib.sha256(sirolimus.get("source_body", sirolimus["body"]).encode()).hexdigest() == "618cdadb184dbb3d8006251729874b1842f76dd8469d9faf2bf74b780f19d117"
    assert hashlib.sha256(inhaler.get("source_body", inhaler["body"]).encode()).hexdigest() == "0c57798e4ec5ebdc0cd300fbe8381369bd9ec7f26282a45d5b98e7ba9523f695"


def test_real_rhwp_restores_only_product_spaces_absent_from_source(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("RHWP_BIN", raising=False)
    if shutil.which("rhwp") is None:
        pytest.skip("rhwp 명령이 설치되어 있지 않습니다")
    raw = REAL_ANNEX_PDF.parent.parent / "20261201_2026-242"
    monkeypatch.setattr(ingest, "NORMALIZED", tmp_path)

    entries = ingest._parse_version(raw, ingest._validate_meta(raw / "meta.json"))["entries"]

    names = {
        "Satralizumab": "엔스프링프리필드시린지주",
        "Golimumab": "심퍼니프리필드시린지주",
        "Guselkumab": "트렘피어프리 필드시린지주",
        "Risankizumab": "스카이리치프리필드시린지주",
        "Bimekizumab": "빔젤릭스오토인젝터주",
    }
    for drug, product in names.items():
        (entry,) = [entry for entry in entries if entry["class_no"] and entry["title"].startswith(drug)]
        assert product in entry["title"]


@pytest.mark.parametrize(("second_action", "positioned"), [("삭제", True), ("변경", True), ("변경", False)])
def test_round_two_matches_independent_rows_and_indexes_them(
    notice_with_supplement, monkeypatch: pytest.MonkeyPatch, second_action: str, positioned: bool,
) -> None:
    from drug_criteria.verify import runner as verify
    from drug_criteria.parsing.outline import render_text, walk_nodes
    from drug_criteria.ingest.outline_export import export

    raw, meta = notice_with_supplement
    meta["attachments"][0]["role"] = "annex"
    meta["version"].update(시행일자="20260101", 발령일자="20251231", 발령번호="1", 행정규칙명="약제")
    text = f"[변경]\n[142]\nA 주사제\n(품명: 예시주)\n1. 첫째 보기\n[{second_action}]\n[142]\nA 주사제\n(품명: 다른주)\n1. 둘째 보기"
    extracted = documents.ExtractedText(text, [], text) if positioned else text
    monkeypatch.setattr(ingest, "extract_document",
                        lambda path, *_args, **_kwargs: extracted if path.stem == "notice" else "질의응답")
    monkeypatch.setattr(ingest, "DATA", raw)
    monkeypatch.setattr(ingest, "DB_PATH", raw / "criteria.db")
    monkeypatch.setattr(verify, "DB_PATH", ingest.DB_PATH)

    document = ingest._parse_version(raw, meta)
    rows = document["entries"][:2]
    assert [(item["action"], item["title"]) for item in document["entries"] if item["class_no"]] == [
        ("변경", "A 주사제 (품명: 예시주)"),
        (second_action, "A 주사제 (품명: 다른주)"),
    ]
    assert {item["block_identity"] for item in rows} == {"[142]a주사제"}
    assert [item.get("row_ordinal", 1) for item in rows] == [1, 2 if second_action == "변경" else 1]
    monkeypatch.setattr(ingest, "parse_notices", lambda: [document])
    run_ingest()
    assert verify.validate_database({"1": document}) == []
    assert verify.outline_checks(document) == ([], [])

    destination = raw / "outline"
    assert export(ingest.NORMALIZED, destination) == (1, 3)
    trees = json.loads((destination / "1.json").read_bytes())["entries"]
    ids = [node["id"] for tree in trees for node in (tree, *walk_nodes(tree))]
    assert len(ids) == len(set(ids))
    assert [render_text(tree) for tree in trees] == [entry["body"] for entry in document["entries"]]
    assert trees[2]["id"] == document["entries"][2]["block_identity"]


def test_round_two_selects_distinct_cross_format_names() -> None:
    attachments = [
        {"ordinal": ordinal, "original_name": name, "format": fmt, "role": "annex", "sha256": str(ordinal) * 64}
        for ordinal, name, fmt in [
            (1, "별지-1.hwpx", "hwpx"), (2, "별지 1.hwp", "hwp"), (3, "별지_1.pdf", "pdf"),
        ]
    ]
    assert [item["ordinal"] for item in ingest.select_renditions(attachments)] == [1, 2, 3]


def test_round_two_deduplicates_repacked_real_hwpx(tmp_path: Path) -> None:
    from zipfile import ZipFile

    original = next(REAL_ANNEX_PDF.parent.glob("001_*.hwpx"))
    attachments = []
    for ordinal, name in [(1, "별지-1.hwpx"), (2, "별지 1.hwpx"), (3, "다른 이름.hwpx")]:
        copied = tmp_path / name
        shutil.copyfile(original, copied)
        if ordinal != 1:
            with ZipFile(copied, "a") as archive:
                archive.comment = f"alternate packaging {ordinal}".encode()
        attachments.append({
            "ordinal": ordinal, "original_name": name, "format": "hwpx", "role": "annex",
            "sha256": hashlib.sha256(copied.read_bytes()).hexdigest(), "size": copied.stat().st_size,
            "stored_name": name,
        })
    assert len({item["sha256"] for item in attachments}) == 3
    assert [item["ordinal"] for item in ingest.select_renditions(attachments, tmp_path)] == [1]


def test_round_two_retries_only_permanently_failed_supplement(
    notice_with_supplement, monkeypatch: pytest.MonkeyPatch,
) -> None:
    raw, meta = notice_with_supplement
    meta["attachments"][0]["role"] = "annex"
    calls = []

    def extract(path, _format, **_kwargs):
        calls.append(path.stem)
        if path.stem == "qa":
            raise documents.ExtractionError("추출 실패")
        return "[142] A 주사제 (품명: 예시주)\n1. 보기"

    monkeypatch.setattr(ingest, "extract_document", extract)
    results = [ingest._parse_version(raw, meta) for _ in range(3)]
    assert results[0] == results[1] == results[2]
    assert calls == ["notice", "qa", "qa", "qa"]


def test_duplicate_notice_sequence_keeps_serial_writes(tmp_path, monkeypatch):
    raw = tmp_path / "raw"
    monkeypatch.setattr(ingest, "DATA", tmp_path)
    monkeypatch.setattr(ingest, "RAW", raw)
    monkeypatch.setattr(ingest, "NORMALIZED", tmp_path / "normalized")
    meta = {
        "schema_version": ingest._SCHEMA_VERSION,
        "complete": True,
        "version": {"행정규칙일련번호": "1", "시행일자": "20260101", "발령일자": "20251201",
                    "발령번호": "2025-1", "행정규칙명": "약제"},
        "attachments": [],
    }
    for name in ("first", "second"):
        folder = raw / name
        folder.mkdir(parents=True)
        (folder / "meta.json").write_text(json.dumps(meta), encoding="utf-8")

    second_meta = raw / "second" / "meta.json"
    meta["version"]["행정규칙명"] = "두 번째 약제"
    second_meta.write_text(json.dumps(meta), encoding="utf-8")

    first, second = ingest.parse_notices()
    assert first["version"]["행정규칙명"] == "약제"
    assert second["version"]["행정규칙명"] == "두 번째 약제"
    assert json.loads((ingest.NORMALIZED / "1.json").read_text(encoding="utf-8")) == second


@pytest.mark.parametrize(("invalid_sequence", "earlier_failure"), [
    (["2"], None), (2, None), (None, None), (["2"], "metadata"), (["2"], "attachment"),
])
def test_invalid_notice_sequence_preserves_serial_failure_order(tmp_path, monkeypatch, invalid_sequence, earlier_failure):
    raw = tmp_path / "raw"
    monkeypatch.setattr(ingest, "DATA", tmp_path)
    monkeypatch.setattr(ingest, "RAW", raw)
    for number in range(1, 7):
        notice_dir = raw / f"202512{number:02d}_2025-{number}"
        notice_dir.mkdir(parents=True)
        meta = {
            "schema_version": ingest._SCHEMA_VERSION,
            "complete": True,
            "version": {"행정규칙일련번호": invalid_sequence if number == 6 else str(number),
                        "시행일자": "20260101", "발령일자": f"202512{number:02d}",
                        "발령번호": f"2025-{number}", "행정규칙명": "약제"},
            "attachments": [],
        }
        if number == 1 and earlier_failure == "attachment":
            meta["attachments"].append({
                "ordinal": 1, "source_url": "https://www.law.go.kr/file/1",
                "original_name": "notice.hwpx", "stored_name": "notice.hwpx", "format": "hwpx",
                "role": "notice", "size": 10, "sha256": "a" * 64, "status": "complete",
            })
        contents = "{" if number == 2 and earlier_failure == "metadata" else json.dumps(meta)
        (notice_dir / "meta.json").write_text(contents, encoding="utf-8")

    expected_message, written = {
        None: ("고시 일련번호는 문자열이어야 합니다", 5),
        "metadata": ("메타데이터가 잘못되었습니다", 1),
        "attachment": ("필수 notice 파일을 파싱하지 못했습니다", 0),
    }[earlier_failure]
    artifacts = []
    for workers in (1, 4):
        normalized = tmp_path / f"normalized-{workers}"
        monkeypatch.setattr(ingest, "NORMALIZED", normalized)
        with pytest.raises(RuntimeError, match=expected_message) as error:
            ingest.parse_notices(workers=workers)
        paths = sorted(normalized.glob("*.json"))
        assert [path.name for path in paths] == [f"{number}.json" for number in range(1, written + 1)]
        artifacts.append((str(error.value), [path.read_bytes() for path in paths]))
    assert artifacts[0] == artifacts[1]
