from __future__ import annotations

import hashlib
import json
import shutil
import sqlite3
import subprocess
from pathlib import Path

import pytest

from drug_criteria.parsing import documents
from drug_criteria.ingest import drug as ingest


def _rhwp_payload(pages: list[dict[str, object]], **overrides: object) -> bytes:
    payload: dict[str, object] = {
        "schemaVersion": "1.0",
        "pageCount": len(pages),
        "pages": pages,
        "truncated": False,
        "omittedCount": 0,
        "untrustedContent": False,
        "untrustedFields": [],
    }
    payload.update(overrides)
    return json.dumps(payload, ensure_ascii=False).encode("utf-8")


def _tables_payload(tables: list[dict[str, object]]) -> bytes:
    return json.dumps({"schemaVersion": "1.0", "tableCount": len(tables), "tables": tables}, ensure_ascii=False).encode("utf-8")


def _table(*rows: list[tuple[bool, str]]) -> dict[str, object]:
    cells = [
        {"row": row, "col": column, "rowSpan": 1, "colSpan": 1, "isHeader": header, "text": text}
        for row, values in enumerate(rows)
        for column, (header, text) in enumerate(values)
    ]
    return {"rows": len(rows), "cols": max(map(len, rows)), "cellCount": len(cells), "cells": cells}


def test_select_renditions_prefers_hwpx_per_role_and_stem() -> None:
    attachments = [
        {"ordinal": 3, "original_name": "별지 1.PDF", "format": "pdf", "role": "annex", "sha256": "a" * 64},
        {"ordinal": 2, "original_name": "별지 1.hwpx", "format": "hwpx", "role": "annex", "sha256": "b" * 64},
        {"ordinal": 1, "original_name": "별지 1.pdf", "format": "pdf", "role": "notice", "sha256": "c" * 64},
    ]
    assert [item["ordinal"] for item in ingest.select_renditions(attachments)] == [2, 1]


@pytest.fixture
def fake_rhwp_binary(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> str:
    binary = tmp_path / "rhwp"
    binary.touch(mode=0o755)
    monkeypatch.setenv("RHWP_BIN", str(binary))
    return str(binary)


def test_rhwp_extracts_ordered_pages_for_hwp_and_hwpx(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fake_rhwp_binary: str,
) -> None:
    source = tmp_path / "source.hwp"
    source.write_bytes(b"fixture")
    binary = fake_rhwp_binary
    calls: list[list[str]] = []

    def fake_run(command: list[str], **kwargs: object) -> subprocess.CompletedProcess[bytes]:
        calls.append(command)
        if command[1] == "--version":
            output = b"rhwp v0.8.4\n"
        elif command[1] == "export-tables":
            output = _tables_payload([])
        else:
            output = _rhwp_payload([{"page": 1, "text": "first"}, {"page": 2, "text": "second"}])
        return subprocess.CompletedProcess(
            command, 0, output, b""
        )

    monkeypatch.setattr(documents.subprocess, "run", fake_run)
    assert documents.extract_document(source, "hwp") == "first\nsecond"
    assert documents.extract_document(source, "hwpx") == "first\nsecond"
    assert calls == [[binary, "--version"]] + [
        [binary, "export-tables", str(source), "--json"],
        [binary, "export-text", str(source), "--json", "--max-chars", "32000000"],
    ] * 2


@pytest.mark.parametrize(("version_output", "detected"), [
    (b"rhwp v0.8.5\n", "0.8.5"),
    (b"unknown\n", "확인 불가"),
    (b"\xff\n", "확인 불가"),
])
def test_rhwp_checks_the_selected_binary_before_parsing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, version_output: bytes, detected: str,
) -> None:
    binary = tmp_path / "rhwp"
    binary.touch(mode=0o755)
    monkeypatch.delenv("RHWP_BIN", raising=False)
    monkeypatch.setenv("PATH", str(tmp_path), prepend=":")
    calls = []

    def fake_run(command, **kwargs):
        calls.append(command)
        payload = version_output if command[1] == "--version" else _rhwp_payload([{"page": 1, "text": "정상"}])
        return subprocess.CompletedProcess(command, 0, payload, b"")

    monkeypatch.setattr(documents.subprocess, "run", fake_run)
    with pytest.raises(documents.ExtractionError, match=f"기대 버전 0.8.4.*감지된 버전 {detected}"):
        documents.extract_document(tmp_path / "source.hwp", "hwp", annex=False)
    assert calls == [[str(binary), "--version"]]


@pytest.mark.parametrize(
    "stdout",
    [
        b"{not json",
        _rhwp_payload([{"page": 1, "text": "partial"}], truncated=True),
        _rhwp_payload([{"page": 2, "text": "second"}, {"page": 1, "text": "first"}]),
    ],
)
def test_rhwp_rejects_malformed_truncated_or_unordered_json(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, stdout: bytes, fake_rhwp_binary: str,
) -> None:
    source = tmp_path / "source.hwpx"
    source.write_bytes(b"fixture")

    def fake_run(command: list[str], **kwargs: object) -> subprocess.CompletedProcess[bytes]:
        output = b"rhwp v0.8.4\n" if command[1] == "--version" else stdout
        return subprocess.CompletedProcess(command, 0, output, b"")

    monkeypatch.setattr(documents.subprocess, "run", fake_run)
    with pytest.raises(documents.ExtractionError):
        documents.extract_document(source, "hwpx")


def test_rhwp_reconstructs_structured_tables_in_order(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fake_rhwp_binary: str,
) -> None:
    source = tmp_path / "source.hwpx"
    source.write_bytes(b"fixture")
    tables = [
        _table([(True, "구 분"), (True, "품명")], [(False, "Lanadelumab"), (False, "주사제")],
               [(False, "(품명 :"), (False, "탁자이로프리필드시린지주)")], [(False, "1. 첫 조건"), (False, "")]),
        _table([(True, "구 분")], [(False, "성분명(품명: 제품 2)")], [(False, "1. 둘째 조건")]),
        _table([(True, "구 분")], [(False, "성분명(품명: 제품 3)")], [(False, "1. 셋째 조건")]),
    ]

    for index, table in enumerate(tables):
        table.update(index=index, section=0, paragraph=index * 3 + 2, control=0)
    events = [
        (None, "[신설]"), (None, "[219]"), ((0, 2, 0), ""),
        (None, "[변경]"), (None, "[220]"), ((0, 5, 0), ""),
        (None, "[221]"), ((0, 8, 0), ""),
    ]
    monkeypatch.setattr(documents, "_document_events", lambda _: events)
    monkeypatch.setattr(documents, "_table_is_criterion", lambda _: True)

    def fake_run(command: list[str], **kwargs: object) -> subprocess.CompletedProcess[bytes]:
        output = b"rhwp v0.8.4\n" if command[1] == "--version" else _tables_payload(tables)
        return subprocess.CompletedProcess(command, 0, output, b"")

    monkeypatch.setattr(documents.subprocess, "run", fake_run)
    blocks = ingest.split_blocks(documents.extract_document(source, "hwpx"))
    assert [(block["action"], block["class_no"]) for block in blocks] == [("신설", "219"), ("변경", "220"), ("변경", "221")]
    assert blocks[0]["title"] == "Lanadelumab 주사제 (품명 : 탁자이로프리필드시린지주)"
    assert blocks[0]["body"] == "1. 첫 조건"


def test_annex_table_text_preserves_the_source_marker_punctuation(tmp_path, monkeypatch):
    from zipfile import ZipFile

    marker_lines = ("2 교체투여", "2. 교체투여")
    source = tmp_path / "source.hwpx"
    with ZipFile(source, "w") as archive:
        archive.writestr("Contents/section0.xml", """
            <section>
              <p><run><t>[142] 면역억제제</t></run></p>
              <p><run><tbl><tr><tc><subList>
                <p><run><t>2 교체투여</t></run></p>
                <p><run><t>2. </t></run><run><t>교체투여</t></run></p>
              </subList></tc></tr></tbl></run></p>
            </section>
        """)
    table = _table(
        [(True, "구분"), (True, "세부인정기준 및 방법")],
        [(False, "A 주사제"), (False, "\n".join(marker_lines))],
    )
    table.update(index=0, section=0, paragraph=1, control=0)
    monkeypatch.setattr(documents, "_rhwp_json", lambda path, command: {
        "tableCount": 1, "tables": [table],
    })

    extracted = documents.extract_document(source, "hwpx")
    assert extracted.splitlines()[-2:] == list(marker_lines)


@pytest.mark.parametrize(
    ("cols", "cells", "expected"),
    [
        (
            4,
            [
                {"row": 0, "col": 0, "rowSpan": 1, "colSpan": 4, "isHeader": True, "text": "[일반원칙]"},
                {"row": 1, "col": 0, "rowSpan": 2, "colSpan": 1, "isHeader": True, "text": "구 분"},
                {"row": 1, "col": 1, "rowSpan": 1, "colSpan": 2, "isHeader": True, "text": "세부인정기준"},
                {"row": 1, "col": 3, "rowSpan": 2, "colSpan": 1, "isHeader": True, "text": "사유"},
                {"row": 2, "col": 1, "rowSpan": 1, "colSpan": 1, "isHeader": True, "text": "현 행"},
                {"row": 2, "col": 2, "rowSpan": 1, "colSpan": 1, "isHeader": True, "text": "개 정(안)"},
                {"row": 3, "col": 0, "rowSpan": 1, "colSpan": 1, "isHeader": False, "text": "[일반원칙]\n새 제목"},
                {"row": 3, "col": 1, "rowSpan": 1, "colSpan": 1, "isHeader": False, "text": "현행 본문"},
                {"row": 3, "col": 2, "rowSpan": 1, "colSpan": 1, "isHeader": False, "text": "개정 본문"},
                {"row": 3, "col": 3, "rowSpan": 1, "colSpan": 1, "isHeader": False, "text": "변경 사유"},
                {"row": 4, "col": 0, "rowSpan": 1, "colSpan": 4, "isHeader": False, "text": "관련 근거"},
            ],
            ["[일반원칙]\n새 제목", "개정 본문"],
        ),
        (
            5,
            [
                {"row": 0, "col": 0, "rowSpan": 1, "colSpan": 5, "isHeader": True, "text": "[232] 소화성궤양용제"},
                {"row": 1, "col": 0, "rowSpan": 1, "colSpan": 2, "isHeader": True, "text": "현 행"},
                {"row": 1, "col": 2, "rowSpan": 1, "colSpan": 2, "isHeader": True, "text": "개 정(안)"},
                {"row": 1, "col": 4, "rowSpan": 2, "colSpan": 1, "isHeader": True, "text": "사유"},
                {"row": 2, "col": 0, "rowSpan": 1, "colSpan": 1, "isHeader": True, "text": "구 분"},
                {"row": 2, "col": 1, "rowSpan": 1, "colSpan": 1, "isHeader": True, "text": "세부인정기준"},
                {"row": 2, "col": 2, "rowSpan": 1, "colSpan": 1, "isHeader": True, "text": "구 분"},
                {"row": 2, "col": 3, "rowSpan": 1, "colSpan": 1, "isHeader": True, "text": "세부인정기준"},
                {"row": 3, "col": 0, "rowSpan": 1, "colSpan": 1, "isHeader": False, "text": "기존 제목"},
                {"row": 3, "col": 1, "rowSpan": 1, "colSpan": 1, "isHeader": False, "text": "기존 본문"},
                {"row": 3, "col": 2, "rowSpan": 1, "colSpan": 1, "isHeader": False, "text": "개정 제목"},
                {"row": 3, "col": 3, "rowSpan": 1, "colSpan": 1, "isHeader": False, "text": "개정 본문"},
                {"row": 3, "col": 4, "rowSpan": 1, "colSpan": 1, "isHeader": False, "text": "변경 사유"},
            ],
            ["개정 제목", "개정 본문"],
        ),
    ],
)
def test_rhwp_comparison_tables_keep_only_revised_criteria(
    cols: int, cells: list[dict[str, object]], expected: list[str]
) -> None:
    table = {"rows": max(cell["row"] for cell in cells) + 1, "cols": cols, "cellCount": len(cells), "cells": cells}
    assert documents._table_lines(table) == expected


def test_rhwp_reconstructs_nested_table_inside_criterion_body() -> None:
    nested = {
        "rows": 2,
        "cols": 3,
        "cellCount": 6,
        # containerPath의 문단 번호가 표가 있던 자리(빈 줄)를 가리킨다
        "containerPath": [{"kind": "tableCell", "cell": 3, "control": 0, "paragraph": 1}],
        "cells": [
            {"row": 0, "col": 0, "rowSpan": 1, "colSpan": 1, "isHeader": True, "text": "구 분"},
            {"row": 0, "col": 1, "rowSpan": 1, "colSpan": 1, "isHeader": True, "text": "Metformin"},
            {"row": 0, "col": 2, "rowSpan": 1, "colSpan": 1, "isHeader": True, "text": "SGLT-2 inhibitor"},
            {"row": 1, "col": 0, "rowSpan": 1, "colSpan": 1, "isHeader": False, "text": "Metformin"},
            {"row": 1, "col": 1, "rowSpan": 1, "colSpan": 1, "isHeader": False, "text": ""},
            {"row": 1, "col": 2, "rowSpan": 1, "colSpan": 1, "isHeader": False, "text": "인정"},
        ],
    }
    table = {
        "rows": 2,
        "cols": 2,
        "cellCount": 4,
        "cells": [
            {"row": 0, "col": 0, "rowSpan": 1, "colSpan": 1, "isHeader": True, "text": "구 분"},
            {"row": 0, "col": 1, "rowSpan": 1, "colSpan": 1, "isHeader": True, "text": "세부인정기준 및 방법"},
            {"row": 1, "col": 0, "rowSpan": 1, "colSpan": 1, "isHeader": False, "text": "[일반원칙]\n당뇨병용제"},
            {
                "row": 1,
                "col": 1,
                "rowSpan": 1,
                "colSpan": 1,
                "isHeader": False,
                "text": "(3) 인정 가능 2제 요법\n\n(4) 다음 조건",
                "nested": [nested],
            },
        ],
    }

    lines = documents._table_lines(table)

    assert lines[0] == "[일반원칙]\n당뇨병용제"
    # 앵커 문단(빈 줄) 자리에 표가 들어가 원문 위치를 유지한다
    assert "(3) 인정 가능 2제 요법\n[표]" in lines[1]
    assert lines[1].index("[표]") < lines[1].index("(4) 다음 조건")
    # 표시형 매트릭스는 조합별로 전개해 원문 의도를 보존한다
    assert "Metformin + SGLT-2 inhibitor: 인정" in lines[1]
    assert "Metformin + Metformin" not in lines[1]  # 빈 셀(자기 조합)은 전개하지 않는다


def test_rhwp_expands_span_matrix_with_compound_headers() -> None:
    """2단 헤더·병합 라벨 매트릭스가 원문 조합 그대로 전개되어야 한다."""
    cells = [
        {"row": 0, "col": 0, "rowSpan": 2, "colSpan": 2, "isHeader": True, "text": "구 분"},
        {"row": 0, "col": 2, "rowSpan": 2, "colSpan": 1, "isHeader": True, "text": "Metformin"},
        {"row": 0, "col": 3, "rowSpan": 1, "colSpan": 2, "isHeader": True, "text": "SGLT-2 inhibitor"},
        {"row": 1, "col": 3, "rowSpan": 1, "colSpan": 1, "isHeader": True, "text": "dapagliflozin"},
        {"row": 1, "col": 4, "rowSpan": 1, "colSpan": 1, "isHeader": True, "text": "ipragliflozin"},
        {"row": 2, "col": 0, "rowSpan": 1, "colSpan": 2, "isHeader": False, "text": "Metformin"},
        {"row": 2, "col": 2, "rowSpan": 1, "colSpan": 1, "isHeader": False, "text": ""},
        {"row": 2, "col": 3, "rowSpan": 1, "colSpan": 1, "isHeader": False, "text": "인정"},
        {"row": 2, "col": 4, "rowSpan": 1, "colSpan": 1, "isHeader": False, "text": ""},
        {"row": 3, "col": 0, "rowSpan": 2, "colSpan": 1, "isHeader": False, "text": "SGLT-2 inhibitor"},
        {"row": 3, "col": 1, "rowSpan": 1, "colSpan": 1, "isHeader": False, "text": "dapagliflozin"},
        {"row": 3, "col": 2, "rowSpan": 1, "colSpan": 1, "isHeader": False, "text": "인정"},
        {"row": 4, "col": 1, "rowSpan": 1, "colSpan": 1, "isHeader": False, "text": "ipragliflozin"},
        {"row": 4, "col": 2, "rowSpan": 1, "colSpan": 1, "isHeader": False, "text": "인정"},
    ]
    table = {"rows": 5, "cols": 5, "cellCount": len(cells), "cells": cells}

    rendered = documents._render_table_grid(table)

    assert rendered.splitlines() == [
        "[표]",
        "Metformin + SGLT-2 inhibitor dapagliflozin: 인정",
        "SGLT-2 inhibitor dapagliflozin + Metformin: 인정",
        "SGLT-2 inhibitor ipragliflozin + Metformin: 인정",
    ]


def test_rhwp_keeps_list_table_with_short_sublabels_as_grid() -> None:
    """짧은 부분류 라벨(DHP, loop 등)이 있는 목록 표는 전개하지 않고 격자를 유지한다."""
    cells = [
        {"row": 0, "col": 0, "rowSpan": 1, "colSpan": 2, "isHeader": True, "text": "성분군"},
        {"row": 0, "col": 2, "rowSpan": 1, "colSpan": 1, "isHeader": True, "text": "성분명"},
        {"row": 1, "col": 0, "rowSpan": 2, "colSpan": 1, "isHeader": False, "text": "칼슘 채널 차단제"},
        {"row": 1, "col": 1, "rowSpan": 1, "colSpan": 1, "isHeader": False, "text": "DHP"},
        {"row": 1, "col": 2, "rowSpan": 1, "colSpan": 1, "isHeader": False, "text": "Amlodipine 등"},
        {"row": 2, "col": 1, "rowSpan": 1, "colSpan": 1, "isHeader": False, "text": "non-DHP"},
        {"row": 2, "col": 2, "rowSpan": 1, "colSpan": 1, "isHeader": False, "text": "Diltiazem 등"},
        {"row": 3, "col": 0, "rowSpan": 1, "colSpan": 2, "isHeader": False, "text": "혈관확장제"},
        {"row": 3, "col": 2, "rowSpan": 1, "colSpan": 1, "isHeader": False, "text": "Cadralazine 등"},
    ]
    table = {"rows": 4, "cols": 3, "cellCount": len(cells), "cells": cells}

    rendered = documents._render_table_grid(table).splitlines()

    assert rendered == [
        "[표]",
        "성분군 | 성분명",
        "칼슘 채널 차단제 | DHP | Amlodipine 등",  # rowSpan 라벨은 행마다 복원
        "칼슘 채널 차단제 | non-DHP | Diltiazem 등",
        "혈관확장제 | Cadralazine 등",  # colSpan 중복은 한 번만
    ]


def test_rhwp_renders_plain_list_table_as_grid() -> None:
    """표시형이 아닌 목록 표는 격자 그대로 유지한다."""
    cells = [
        {"row": 0, "col": 0, "rowSpan": 1, "colSpan": 1, "isHeader": True, "text": "성분군"},
        {"row": 0, "col": 1, "rowSpan": 1, "colSpan": 1, "isHeader": True, "text": "성분명"},
        {"row": 1, "col": 0, "rowSpan": 1, "colSpan": 1, "isHeader": False, "text": "Biguanide계"},
        {"row": 1, "col": 1, "rowSpan": 1, "colSpan": 1, "isHeader": False, "text": "Metformin HCl"},
    ]
    table = {"rows": 2, "cols": 2, "cellCount": len(cells), "cells": cells}

    rendered = documents._render_table_grid(table)

    assert rendered == "[표]" + chr(10) + "성분군 | 성분명" + chr(10) + "Biguanide계 | Metformin HCl"


def test_dehyphenate_cell_text_joins_hyphenated_line_break() -> None:
    """표준 하이픈 분철(`Thiazoli-` + `dinedione`)은 하이픈 없이 붙인다."""
    assert documents._dehyphenate_cell_text("Thiazoli-\ndinedione") == "Thiazolidinedione"


def test_dehyphenate_cell_text_keeps_space_for_normal_line_break() -> None:
    """정상 줄바꿈(공백 구분)은 기존대로 공백으로 잇는다."""
    assert documents._dehyphenate_cell_text("인정\n기준") == "인정 기준"


def test_dehyphenate_cell_text_keeps_hyphen_and_space_when_ambiguous() -> None:
    """하이픈 뒤 대문자/숫자로 이어지면 분철이 아니므로 하이픈과 공백을 유지한다."""
    assert documents._dehyphenate_cell_text("α-glucosidase\ninhibitor") == "α-glucosidase inhibitor"
    assert documents._dehyphenate_cell_text("SGLT-2\ninhibitor") == "SGLT-2 inhibitor"


def test_dehyphenate_cell_text_leaves_hyphenless_lowercase_break_untouched() -> None:
    """하이픈 없는 소문자→소문자 줄바꿈(ipragli/flozin류)은 판별 근거가 없어 공백으로 남긴다."""
    assert documents._dehyphenate_cell_text("ipragli\nflozin") == "ipragli flozin"
    assert documents._dehyphenate_cell_text("dapagli\nflozin") == "dapagli flozin"


def test_rhwp_render_table_grid_dehyphenates_cell_text() -> None:
    """표 렌더링 경로에서도 셀 줄바꿈 하이픈 분철이 적용된다."""
    cells = [
        {"row": 0, "col": 0, "rowSpan": 1, "colSpan": 1, "isHeader": False, "text": "Thiazoli-\ndinedione"},
        {"row": 0, "col": 1, "rowSpan": 1, "colSpan": 1, "isHeader": False, "text": "α-glucosidase\ninhibitor"},
    ]
    table = {"rows": 1, "cols": 2, "cellCount": len(cells), "cells": cells}

    rendered = documents._render_table_grid(table)

    assert rendered == "[표]\nThiazolidinedione | α-glucosidase inhibitor"


def test_rhwp_keeps_nested_tables_with_their_owning_cells() -> None:
    """서로 다른 셀의 중첩 표는 각자 자기 셀 뒤에 남아야 한다."""
    def small(text):
        return {
            "rows": 1, "cols": 1, "cellCount": 1,
            "cells": [{"row": 0, "col": 0, "rowSpan": 1, "colSpan": 1,
                       "isHeader": False, "text": text}],
        }
    table = {
        "rows": 2, "cols": 1, "cellCount": 2,
        "cells": [
            {"row": 0, "col": 0, "rowSpan": 1, "colSpan": 1, "isHeader": False,
             "text": "첫 셀", "nested": [small("첫 표")]},
            {"row": 1, "col": 0, "rowSpan": 1, "colSpan": 1, "isHeader": False,
             "text": "둘째 셀", "nested": [small("둘째 표")]},
        ],
    }

    lines = documents._table_lines(table)

    assert lines == ["첫 셀", "[표]\n첫 표", "둘째 셀", "[표]\n둘째 표"]


def test_rhwp_reconstructs_comparison_table_without_preamble_headers() -> None:
    cells = [
        {"row": 0, "col": 0, "rowSpan": 1, "colSpan": 5, "isHeader": True, "text": "[232] 소화성궤양용제"},
        {"row": 1, "col": 0, "rowSpan": 1, "colSpan": 2, "isHeader": True, "text": "현 행"},
        {"row": 1, "col": 2, "rowSpan": 1, "colSpan": 2, "isHeader": True, "text": "개 정(안)"},
        {"row": 1, "col": 4, "rowSpan": 1, "colSpan": 1, "isHeader": True, "text": "사유"},
        {"row": 2, "col": 2, "rowSpan": 1, "colSpan": 1, "isHeader": False, "text": "[232]\nTegoprazan(품명: 개정 제품 등)"},
        {"row": 2, "col": 3, "rowSpan": 1, "colSpan": 1, "isHeader": False, "text": "개정 본문"},
    ]
    table = {"rows": 3, "cols": 5, "cellCount": len(cells), "cells": cells}
    table.update(index=0, section=0, paragraph=2, control=0)
    text = documents._reconstruct_tables([table], [(None, "변경대비표"), ((0, 2, 0), "")])
    assert text == "[변경]\n[232] 소화성궤양용제\n[232]\nTegoprazan(품명: 개정 제품 등)\n개정 본문"


def test_split_blocks_joins_multiline_pummyeong_title_before_numbered_body() -> None:
    text = "\n".join([
        "[219]",
        "Lanadelumab",
        "주사제",
        "(품명 :",
        "탁자이로프리필드시린지주)",
        "1. 유전성 혈관부종 환자에게 투여한다.",
        "2. 추가 조건",
    ])
    blocks = ingest.split_blocks(text)
    assert blocks == [{
        "action": "",
        "class_no": "219",
        "class_header": "",
        "title": "Lanadelumab 주사제 (품명 : 탁자이로프리필드시린지주)",
        "body": "1. 유전성 혈관부종 환자에게 투여한다.\n2. 추가 조건",
    }]


def test_split_blocks_moves_general_principle_subtitle_into_title_and_removes_page_headers() -> None:
    text = "\n".join([
        "[일반원칙]",
        "경구용 항혈전제",
        "(항혈소판제 및",
        "Heparinoid 제제)",
        "각 약제의 기준",
        "- 7 -",
        "구  분",
        "세부인정기준 및 방법",
        "[일반원칙]",
        "경구용 항혈전제",
        "계속되는 기준",
    ])

    (block,) = ingest.split_blocks(text)

    assert block["title"] == "경구용 항혈전제 (항혈소판제 및 Heparinoid 제제)"
    assert block["class_header"] == "[일반원칙] 경구용 항혈전제 (항혈소판제 및 Heparinoid 제제)"
    assert block["body"] == "각 약제의 기준\n계속되는 기준"


def test_split_blocks_rejects_gu_bun_pseudo_item() -> None:
    text = "[142]\n구 분\n설명\n[143]\n성분명(품명: 제품)\n급여 기준"
    blocks = ingest.split_blocks(text)
    assert len(blocks) == 1
    assert blocks[0]["class_no"] == "143"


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


def test_real_2026_176_annex_separates_sirolimus_from_copd_inhaler() -> None:
    """2026-176 고시 원문은 `(품명∶라파뮨` 과 `[222］` 처럼 전각 구분 기호를 쓴다.

    이 문자를 놓치면 Sirolimus 제목에 본문이 들어가고 Budesonide 복합제 기준이
    Sirolimus 본문에 합쳐진다(실제 배포됐던 오염). 원문 파일이 없으면 실패한다.
    """
    assert REAL_ANNEX_PDF.is_file(), f"회귀 원문이 없습니다: {REAL_ANNEX_PDF}"
    blocks = ingest.split_blocks(documents.extract_document(REAL_ANNEX_PDF, "pdf"))
    (sirolimus,) = [block for block in blocks if block["title"].startswith("Sirolimus")]
    (inhaler,) = [block for block in blocks if block["title"].startswith("Budesonide +Formoterol")]
    assert (sirolimus["class_no"], inhaler["class_no"]) == ("142", "222")
    assert sirolimus["title"] == "Sirolimus시럽제 (품명:라파뮨 시럽)"
    assert sirolimus["class_header"] == "[142] 자격료법제(비특이성 면역원제포함)"
    assert sirolimus["body"].startswith("식품의약품안전처장이 인정한 범위 내에서 투여 시 약값 전액을")
    assert "Budesonide" not in sirolimus["body"]
    assert "[222]" not in sirolimus["body"]
    assert inhaler["title"] == "Budesonide +Formoterol fumarate + Glycopyrronium bromide 흡입제"
    assert inhaler["class_header"] == "[222] 진해거담제"
    assert inhaler["body"].startswith("허가사항범위 내에서아래와같은 기준으로투여 시 요양급여를")
    assert all(len(block["title"]) <= 200 for block in blocks)


def test_split_blocks_normalizes_fullwidth_punctuation_before_matching() -> None:
    text = "\n".join([
        "［142］ 자격료법제",
        "［142］",
        "Sirolimus시럽제",
        "（품명∶라파뮨",
        " 시럽）",
        "약값 전액을 환자가 부담토록 함.",
        "［222］",
        "Budesonide 흡입제",
        "허가사항 범위 내에서 인정함.",
    ])
    blocks = ingest.split_blocks(text)
    assert [(b["class_no"], b["title"]) for b in blocks] == [
        ("142", "Sirolimus시럽제 (품명:라파뮨 시럽)"),
        ("222", "Budesonide 흡입제"),
    ]
    assert blocks[0]["body"] == "약값 전액을 환자가 부담토록 함."
    assert blocks[0]["class_header"] == "[142] 자격료법제"
    assert ingest.norm_title("142", blocks[0]["title"]) == ingest.norm_title("142", "Sirolimus시럽제 (품명:라파뮨 시럽)")


def test_split_blocks_stops_title_at_body_opening_line() -> None:
    """품명 없이 제목이 여러 줄이면 본문 첫 줄('허가사항…')은 제목에 붙지 않는다."""
    text = "\n".join([
        "[259] 기타의 비뇨생식기관 및 항문용약",
        "[259]",
        "만성폐쇄성폐질환",
        "흡입용 치료제",
        "허가사항 범위 내에서 아래와 같은 기준으로 투여 시 요양급여를 인정함.",
        "- 아 래 -",
        "○ 조건",
    ])
    (block,) = ingest.split_blocks(text)
    assert block["title"] == "만성폐쇄성폐질환 흡입용 치료제"
    assert block["body"].startswith("허가사항 범위 내에서")


def test_split_blocks_assigns_class_header_by_class_number() -> None:
    """분류 헤더가 한 쪽에 여럿 나열되면 각 항목은 자기 분류번호의 헤더를 가진다."""
    text = "\n".join([
        "[142] 자격료법제",
        "[222] 진해거담제",
        "[142]",
        "A(품명: 가)",
        "본문 A",
        "[222]",
        "B(품명: 나)",
        "본문 B",
    ])
    first, second = ingest.split_blocks(text)
    assert first["class_header"] == "[142] 자격료법제"
    assert second["class_header"] == "[222] 진해거담제"


def test_norm_title_folds_compatibility_characters_into_one_identity() -> None:
    """Ⅷ와 VIII로 표기만 다른 같은 약제가 두 이력으로 갈라지지 않는다(실데이터에서 1쌍 발견)."""
    assert ingest.norm_title("339", "Recombinant blood coagulation factor Ⅷ 주사제 (품명: 애드베이트주 등)") == \
        ingest.norm_title("339", "Recombinant blood coagulation factor VIII 주사제 (품명: 애드베이트주)")
    assert ingest.norm_title("131", "Dexamethasone 700㎍ 이식제") == "[131]dexamethasone700μg이식제"


def test_next_class_header_does_not_leak_into_previous_body() -> None:
    """다음 분류의 헤더 줄('[222] 진해거담제')이 직전 항목 본문 끝에 붙지 않는다(배포 페이지 367개 중 295개에 있던 결함)."""
    text = "\n".join([
        "[142] 자격료법제(비특이성 면역원제포함)",
        "[142]",
        "Sirolimus 시럽제 (품명:라파뮨 시럽)",
        "약값 전액을 환자가 부담토록 함.",
        " - 장기이식거부 반응",
        "[222] 진해거담제",
        "구  분",
        "세부인정기준 및 방법",
        "[222]",
        "Budesonide 흡입제",
        "허가사항 범위 내에서 인정함.",
    ])
    first, second = ingest.split_blocks(text)
    assert first["body"] == "약값 전액을 환자가 부담토록 함.\n - 장기이식거부 반응"
    assert second["class_header"] == "[222] 진해거담제"
    assert second["body"] == "허가사항 범위 내에서 인정함."


def test_split_blocks_accepts_class_number_and_title_on_one_line() -> None:
    """'[113] Cannabidiol (품명: …)'처럼 번호와 제목이 한 줄이면 분류 헤더가 아니라 항목이다(예전엔 조용히 사라짐)."""
    text = "\n".join([
        "[113] 항전간제",
        "[113] Cannabidiol (품명: 에피디올렉스 내복액)",
        "식품의약품안전처장이 인정한 범위 내에서 인정함.",
        "[114] 해열진통소염제",
        "[114] Fremanezumab 주사제 (품명: 아조비오토인젝터주,",
        "아조비프리필드시린지주)",
        "허가사항 범위 내에서 인정함.",
    ])
    first, second = ingest.split_blocks(text)
    assert (first["class_no"], first["title"], first["class_header"]) == ("113", "Cannabidiol (품명: 에피디올렉스 내복액)", "[113] 항전간제")
    assert first["body"] == "식품의약품안전처장이 인정한 범위 내에서 인정함."
    assert second["title"] == "Fremanezumab 주사제 (품명: 아조비오토인젝터주, 아조비프리필드시린지주)"
    assert second["body"] == "허가사항 범위 내에서 인정함."


@pytest.mark.parametrize("table_headings", [[], ["구  분", "세부인정기준 및 방법"]])
def test_split_annex_starts_item_after_class_header_without_standalone_number(table_headings: list[str]) -> None:
    text = "\n".join([
        "[변경]",
        "[111]",
        "Example 주사제 (품명: 예시주)",
        "허가사항 범위 내에서 인정함.",
        "[243] 갑상선, 부갑상선호르몬제",
        *table_headings,
        "Other 주사제",
        "(품명: 다른주 등)",
        "1. 투여대상",
    ])

    (first, second), sections = ingest.split_annex(text)

    assert first["body"] == "허가사항 범위 내에서 인정함."
    assert second == {
        "action": "변경", "class_no": "243", "class_header": "[243] 갑상선, 부갑상선호르몬제",
        "title": "Other 주사제 (품명: 다른주 등)", "body": "1. 투여대상",
    }
    assert sections == []


@pytest.mark.parametrize("products", [
    ["Example (품명: 예시주)", "", "Other 주사제", "(품명: 다른주 등)"],
    ["A (품명: 가),", "B (품명: 나),", "C (품명: 다),", "D (품명: 라),",
     "E (품명: 마),", "F (품명: 바),", "G (품명: 사),", "Other 주사제", "(품명: 다른주 등)"],
])
def test_split_annex_keeps_grouped_products_in_one_item(products: list[str]) -> None:
    text = "\n".join(["[249]", *products, "1. 각 약제의 허가사항에 따라 인정함."])

    (block,), _ = ingest.split_annex(text)

    assert block["title"].startswith(products[0])
    assert "Other 주사제" in f"{block['title']}\n{block['body']}"
    assert block["body"].endswith("1. 각 약제의 허가사항에 따라 인정함.")


@pytest.mark.parametrize("title_suffix", [[], ["주사제"]])
def test_split_annex_restores_title_continued_after_page_header(title_suffix: list[str]) -> None:
    text = "\n".join([
        "[249]",
        "Example",
        "허가사항 범위 내에서 인정함.",
        "- 2 -",
        "구  분",
        "세부인정기준 및 방법",
        *title_suffix,
        "(품명: 예시주",
        "75IU)",
        "1. 투여대상",
    ])

    (block,), _ = ingest.split_annex(text)

    assert block["title"] == " ".join(["Example", *title_suffix, "(품명: 예시주 75IU)"])
    assert block["body"] == "허가사항 범위 내에서 인정함.\n1. 투여대상"


def test_split_annex_leaves_product_list_in_criterion_body() -> None:
    text = "\n".join([
        "[249]",
        "Example 주사제 (품명: 예시주)",
        "허가사항 범위 내에서 인정함.",
        "- 2 -",
        "구  분",
        "세부인정기준 및 방법",
        "병용 가능한 약제",
        "(품명: 다른주)",
        "1. 투여대상",
    ])

    (block,), _ = ingest.split_annex(text)

    assert block["title"] == "Example 주사제 (품명: 예시주)"
    assert block["body"] == "허가사항 범위 내에서 인정함.\n병용 가능한 약제\n(품명: 다른주)\n1. 투여대상"


def test_split_annex_keeps_general_principle_product_scope_with_its_rule() -> None:
    text = "\n".join([
        "[일반원칙] 일회용 인공누액제",
        "[일반원칙]",
        "일회용 인공누액제",
        "",
        "Example 점안액 (품명: 예시점안액),",
        "Other 점안액",
        "(품명: 다른점안액)",
        "1. 각 약제의 허가사항에 따라 인정함.",
    ])

    (block,), _ = ingest.split_annex(text)

    assert block["title"] == "일회용 인공누액제"
    assert block["class_no"] == "일반원칙"
    assert "Other 점안액\n(품명: 다른점안액)" in block["body"]


def test_split_annex_ends_last_criterion_at_next_annex() -> None:
    procedure = "□ 심사 대상\n ○ 다제내성결핵을 진료한 주치의가 신약 사용 전 심사를 요청하는 경우\n" * 5
    text = "\n".join([
        "[639]",
        "Ravulizumab 주사제 (품명: 울토미리스주)",
        "1. 사전 승인을 받은 경우에 한하여 인정함.",
        "[별지 3]",
        "Ⅱ. 약제 2. 약제별 세부인정 기준 및 방법 [기타]",
        "[붙임]",
        "다제내성결핵 치료 신약 사전심사 절차 및 방법",
        procedure,
        "[별지 2]",
        "Ⅱ. 약제 2. 약제별 세부인정 기준 및 방법",
        "[640]",
        "Next 주사제 (품명: 다음주)",
        "허가사항 범위 내에서 인정함.",
    ])

    blocks, sections = ingest.split_annex(text)

    assert [block["title"] for block in blocks] == ["Ravulizumab 주사제 (품명: 울토미리스주)", "Next 주사제 (품명: 다음주)"]
    assert blocks[0]["body"] == "1. 사전 승인을 받은 경우에 한하여 인정함."
    # The procedure becomes its own section; the header-only '[별지 2]' leftover is dropped.
    (section,) = sections
    assert section["title"] == "[별지 3] 다제내성결핵 치료 신약 사전심사 절차 및 방법"
    assert section["body"].startswith("[붙임]\n다제내성결핵 치료 신약 사전심사 절차 및 방법\n□ 심사 대상")
    assert "Ⅱ. 약제" not in section["body"]
    assert ingest.split_blocks(text) == blocks


def test_split_annex_keeps_action_and_class_header_after_next_annex_marker() -> None:
    # Real layout: a new annex repeats the running header with its action tag and the class header.
    text = "\n".join([
        "[별지 1]",
        "Ⅱ. 약제 2. 약제별 세부인정 기준 및 방법 [신설]",
        "[232] 소화성궤양용제",
        "[232]",
        "Fexuprazan 경구제 (품명: 펙수클루정)",
        "허가사항 범위 내에서 투여 시 요양급여를 인정함.",
        "[별지 2]",
        "Ⅱ. 약제 2. 약제별 세부인정 기준 및 방법 [변경]",
        "[119] 기타의 중추신경용약",
        "[119]",
        "Modafinil 경구제 (품명: 프로비질정)",
        "허가사항 범위 내에서 인정함.",
    ])

    blocks, sections = ingest.split_annex(text)

    assert [(block["action"], block["class_header"]) for block in blocks] == [
        ("신설", "[232] 소화성궤양용제"), ("변경", "[119] 기타의 중추신경용약")]
    assert blocks[0]["body"] == "허가사항 범위 내에서 투여 시 요양급여를 인정함."
    assert sections == []


def test_split_blocks_keeps_wrapped_general_principle_title() -> None:
    text = "\n".join([
        "[일반원칙] 보조생식술에 사용되는 호르몬 약제",
        "구 분 세부인정기준및방법",
        "[일반원칙]",
        "보조생식술에",
        "사용되는",
        "호르몬약제",
        "1. 각 약제의 허가사항 및 급여기준 범위 내에서 투여 시 요양급",
        "여를 인정함.",
        "[일반원칙]",
        "코로나바이러스",
        "감염증-19(COV",
        "ID-19) 치료제",
        "관련본인부담",
        "경감등",
        "허가사항 범위를 초과하여 투여 시 요양급여를 인정함.",
    ])
    first, second = ingest.split_blocks(text)
    assert first["title"] == "보조생식술에 사용되는 호르몬 약제"
    assert first["body"].startswith("1. 각 약제의")
    assert second["title"] == "코로나바이러스 감염증-19(COVID-19) 치료제 관련본인부담 경감등"
    assert second["body"] == "허가사항 범위를 초과하여 투여 시 요양급여를 인정함."


def test_steroid_row_with_extra_bracket_ends_evolocumab_block() -> None:
    text = (
        "[변경]\n[218] 동맥경화용제\n"
        "[218] Evolocumab 주사제 (품명: 레파타주 프리필드펜)\n"
        "1. Evolocumab 투여 대상\n    • 울혈성 심부전 과거력\n"
        "[245] 부신호르몬제\n[245]]\n\n"
        "스테로이드 주사제 (품명: 제일덱사메타손주사액 등)\n1. 스테로이드 투여 대상\n"
        "[245] Epinephrine bitartrate 주사제 (품명: 에피네프린주)\n1. Epinephrine 투여 대상"
    )
    evolocumab, steroid, epinephrine = ingest.split_blocks(text)
    assert evolocumab["body"] == "1. Evolocumab 투여 대상\n    • 울혈성 심부전 과거력"
    assert steroid == {
        "action": "변경", "class_no": "245", "class_header": "[245] 부신호르몬제",
        "title": "스테로이드 주사제 (품명: 제일덱사메타손주사액 등)", "body": "1. 스테로이드 투여 대상",
    }
    assert epinephrine["class_header"] == "[245]]"
    assert len(ingest.split_blocks(text.replace("스테로이드 주사제", "다른 주사제"))) == 2


@pytest.mark.parametrize(
    ("source_title", "title"),
    [
        ("[142]\nOzanimod 경구제\n(품명:\n제포시아캡슐\n0.92밀리그램 등)",
         "Ozanimod 경구제 (품명: 제포시아캡슐 0.92밀리그램 등)"),
        ("[214]\nRiociguat 경구제\n(품명:아뎀파스정\n0.5mg 등)",
         "Riociguat 경구제 (품명:아뎀파스정 0.5mg 등)"),
        ("[219]\nMavacamten\n경구제\n(품명: 캄지오스캡슐\n2.5밀리그램 등)",
         "Mavacamten 경구제 (품명: 캄지오스캡슐 2.5밀리그램 등)"),
        ("[245]\nBudesonide\n(micronized)\n2.3mg 제제(품명:\n엔토코트)",
         "Budesonide (micronized) 2.3mg 제제(품명: 엔토코트)"),
        ("[629]\nValganciclovir 경구제\n(품명: 발싸이트정450밀리그람 등, 발싸이트액제용분말))",
         "Valganciclovir 경구제 (품명: 발싸이트정450밀리그람 등, 발싸이트액제용분말))"),
    ],
)
def test_split_blocks_restores_title_before_body(source_title: str, title: str) -> None:
    body = "1. 허가사항 범위 내에서 투여 시 인정함.\n\n  가. 세부 조건"
    (entry,) = ingest.split_blocks(f"{source_title}\n\n{body}")
    assert entry["title"] == title
    assert entry["body"] == body


def test_split_blocks_keeps_body_indentation_after_budesonide_title() -> None:
    text = (
        "[245]\nBudesonide\n(micronized)\n2.3mg 제제(품명:\n엔토코트)\n\n"
        " 허가사항 범위 내에서 궤양성 대장염, 직장항문염 상병에 투\n여 시 요양급여를 인정함."
    )
    (entry,) = ingest.split_blocks(text)
    assert entry["body"] == " 허가사항 범위 내에서 궤양성 대장염, 직장항문염 상병에 투\n여 시 요양급여를 인정함."


@pytest.mark.parametrize(
    ("source_title", "body_opening", "tail", "body_continuation", "title"),
    [
        ("[399]\nTiopronin\n경구제(품명:", "식품의약품안전처장이 인정한 범위 내에서 투여 시 인정함.\n\n"
         " ○ 식품의약품안전처장이 인정한 범위:",
         "비아트리스티올라정\n)", "  시스틴뇨증 환자의 시스틴 결석형성 예방 (※타 요법 병행)",
         "Tiopronin 경구제(품명: 비아트리스티올라정)"),
        ("[639]\nEculizumab\n주사제\n(품명: 솔리리스주", "1. 각 약제별 허가사항 범위 내에서 인정함.\n- 아    래 -",
         "등)", " 가. 발작성 야간 혈색소뇨증(PNH: Paroxysmal Nocturnal Hemoglobinuria)",
         "Eculizumab 주사제 (품명: 솔리리스주 등)"),
        ("[131]\nTriamcinolone", "허가사항 범위 내에서 인정함.\n\n- 아    래 -\n",
         "acetonide\n주사제(품명:\n마카이드주)", "\n○ 당뇨병성 황반부종",
         "Triamcinolone acetonide 주사제(품명: 마카이드주)"),
    ],
)
def test_split_blocks_restores_title_across_table_page_break(
    source_title: str, body_opening: str, tail: str, body_continuation: str, title: str,
) -> None:
    text = f"{source_title}\n\n{body_opening}\n- 97 -\n구  분\n세부인정기준 및 방법\n{tail}\n{body_continuation}"
    (entry,) = ingest.split_blocks(text)
    assert entry["title"] == title
    expected_body = f"{body_opening}\n{body_continuation}"
    assert entry["body"] == expected_body

    (without_table_header,) = ingest.split_blocks(text.replace("세부인정기준 및 방법\n", ""))
    assert tail in without_table_header["body"]


@pytest.mark.parametrize("header", ["[131]", "[일반원칙] 일회용 인공누액제\n[일반원칙]"])
def test_split_blocks_keeps_all_artificial_tear_products_in_title(header: str) -> None:
    text = (
        f"{header}\n일회용 인공누액제\n\nSodium hyaluronate\n(품명: 알론점안액 등),\n\n"
        "Carboxymethylcellulose\n(품명: 리프레쉬플러스 \n점안액0.5% 등),\n\n"
        "Polysorbate 80\n(품명: 아이듀점안액 등),\n\n"
        "Polyethyleneglycol 400+Propyleneglycol (품명: 시스폴점안액),\n\n"
        "Diquafosol\n(품명: 디쿠아스-에스 \n점안액 3% 등),\n\n"
        "Rebamipide\n(품명: 레바아이점안액 등),\n\n"
        "Cyclosporine0.05%\n(품명: 레스타시스점안액 등),\n\n"
        "Cyclosporine0.1%\n(품명: 아이커비스점안액)\n"
        "1. 각 약제의 “세부사항” 범위 내에서 요양급여 함을 원칙으로 함."
    )
    (entry,) = ingest.split_blocks(text)
    _, _, title = text.partition("\n일회용 인공누액제\n")
    products, _, _ = title.partition("\n1. ")
    assert entry["title"] == "일회용 인공누액제 " + " ".join(products.split())
    assert entry["body"] == "1. 각 약제의 “세부사항” 범위 내에서 요양급여 함을 원칙으로 함."


def test_split_annex_keeps_distinct_inline_titles_in_the_same_class() -> None:
    text = "[142] 면역억제제\n[142] A 주사제 (품명: 예시주)\n1. 첫째 기준\n[142] B 주사제\n1. 둘째 기준"

    assert [(entry["title"], entry["body"], entry["class_header"]) for entry in ingest.split_blocks(text)] == [
        ("A 주사제 (품명: 예시주)", "1. 첫째 기준", "[142] 면역억제제"),
        ("B 주사제", "1. 둘째 기준", "[142] 면역억제제"),
    ]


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


def test_split_annex_keeps_action_mention_in_body() -> None:
    note = "※ 종전 [삭제] 표시는 참고 사항이다."
    text = f"[변경]\n[142] A (품명: 예시주)\n1. 첫째 기준\n{note}\n[143] B (품명: 다른주)\n1. 둘째 기준"

    first, second = ingest.split_blocks(text)
    assert first["body"] == f"1. 첫째 기준\n{note}"
    assert second["action"] == "변경"


def test_split_annex_stops_title_at_next_action_heading() -> None:
    text = "[삭제]\n[142]\nA 주사제\n[변경]\n[143] B (품명: 다른주)\n1. 둘째 기준"

    assert [(entry["title"], entry["action"], entry["body"]) for entry in ingest.split_blocks(text)] == [
        ("A 주사제", "삭제", ""),
        ("B (품명: 다른주)", "변경", "1. 둘째 기준"),
    ]


@pytest.mark.parametrize(("wrapped", "expected"), [
    ("심퍼니프리필드시\n린지주", "심퍼니프리필드시 린지주"),
    ("트렘피어프리 \n필드시린지주", "트렘피어프리 필드시린지주"),
    ("라파뮨\n 시럽", "라파뮨 시럽"),
    ("에피디올렉스 내복액", "에피디올렉스 내복액"),
])
def test_split_annex_preserves_source_spacing_in_wrapped_product_name(wrapped: str, expected: str) -> None:
    (entry,) = ingest.split_blocks(f"[142]\nA 주사제\n(품명: {wrapped})\n1. 기준")
    assert entry["title"] == f"A 주사제 (품명: {expected})"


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


def test_round_two_splits_korean_inline_title() -> None:
    text = "[142] 면역억제제\n[142] A 주사제 (품명: 예시주)\n1. 첫째 기준\n[142] 한글성분 주사제\n1. 둘째 기준"
    assert [(item["title"], item["body"], item["class_header"]) for item in ingest.split_blocks(text)] == [
        ("A 주사제 (품명: 예시주)", "1. 첫째 기준", "[142] 면역억제제"),
        ("한글성분 주사제", "1. 둘째 기준", "[142] 면역억제제"),
    ]


@pytest.mark.parametrize(("second_action", "positioned"), [("삭제", True), ("변경", True), ("변경", False)])
def test_round_two_matches_independent_rows_and_indexes_them(
    notice_with_supplement, monkeypatch: pytest.MonkeyPatch, second_action: str, positioned: bool,
) -> None:
    from drug_criteria.verify import runner as verify
    from drug_criteria.parsing.outline import render_text, walk_nodes
    from drug_criteria.storage.outline_export import export

    raw, meta = notice_with_supplement
    meta["attachments"][0]["role"] = "annex"
    meta["version"].update(시행일자="20260101", 발령일자="20251231", 발령번호="1", 행정규칙명="약제")
    text = f"[변경]\n[142]\nA 주사제\n(품명: 예시주)\n1. 첫째 보기\n[{second_action}]\n[142]\nA 주사제\n(품명: 다른주)\n1. 둘째 보기"
    extracted = documents.ExtractedText(text, [], text) if positioned else text
    monkeypatch.setattr(ingest, "extract_document",
                        lambda path, *_args, **_kwargs: extracted if path.stem == "notice" else "질의응답")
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
    assert ingest._rebuild_database([document]) == (1, 3)
    assert verify.validate_database({"1": document}) == []
    assert verify.outline_checks(document) == ([], [])

    destination = raw / "outline"
    assert export(ingest.NORMALIZED, destination) == (1, 3)
    trees = json.loads((destination / "1.json").read_bytes())["entries"]
    ids = [node["id"] for tree in trees for node in (tree, *walk_nodes(tree))]
    assert len(ids) == len(set(ids))
    assert [render_text(tree) for tree in trees] == [entry["body"] for entry in document["entries"]]
    assert trees[2]["id"] == document["entries"][2]["block_identity"]


def test_round_two_removes_inline_title_repeated_after_table_header() -> None:
    title = "[142] A 주사제 (품명: 예시주)"
    text = f"[변경]\n{title}\n1. 앞 기준\n- 2 -\n구분\n세부인정기준 및 방법\n{title}\n2. 뒤 기준"
    (item,) = ingest.split_blocks(text)
    assert item["body"] == "1. 앞 기준\n2. 뒤 기준"


@pytest.mark.parametrize("heading", ["2. 약제별 세부인정 기준 및 방법 [삭제]", "2. 약제별\n세부인정 기준 및 방법\n[삭제]",
                                     "Ⅱ.\n약제\n2.\n약제별 세부인정 기준 및 방법\n[삭제]"])
def test_round_two_reads_numbered_action_heading(heading: str) -> None:
    text = f"[변경]\n[142] A 주사제 (품명: 예시주)\n1. 첫째 기준\n{heading}\n[142] B 주사제\n1. 둘째 기준"
    first, second = ingest.split_blocks(text)
    assert first["body"] == "1. 첫째 기준"
    assert second["action"] == "삭제"


def test_round_two_keeps_bare_action_inside_prose() -> None:
    text = "[변경]\n[142] A 주사제 (품명: 예시주)\n1. 첫째 기준\n설명 앞줄\n[삭제]\n설명 뒷줄\n[142] B 주사제\n1. 둘째 기준"
    first, second = ingest.split_blocks(text)
    assert first["body"] == "1. 첫째 기준\n설명 앞줄\n[삭제]\n설명 뒷줄"
    assert second["action"] == "변경"


@pytest.mark.parametrize("title", ["A 주사제 (품명: 예시주)  ", "B 주사제"])
def test_round_two_keeps_first_prose_line_out_of_title(title: str) -> None:
    (item,) = ingest.split_blocks(f"[142] {title}\n급여대상에 한함.\n1. 다음 조건")
    assert item["title"] == title.rstrip()
    assert item["body"] == "급여대상에 한함.\n1. 다음 조건"


@pytest.mark.parametrize(("page", "positioned", "expected"), [
    ("트렘피어프리\n필드시린지주", None, "트렘피어프리 필드시린지주"),
    ("트렘피어프리필드시린지주", "트렘피어프리 필드시린지주", "트렘피어프리 필드시린지주"),
    ("심퍼니프리필드시 린지주(예시)", "심퍼니프리필드시린지주(예시)", "심퍼니프리필드시린지주(예시)"),
])
def test_round_two_uses_source_product_boundaries(page: str, positioned: str | None, expected: str) -> None:
    def annex(product: str) -> str:
        return f"[142] A 주사제 (품명: {product})\n1. 보기"

    if positioned is None:
        entries = ingest.split_blocks(annex(page))
    else:
        entries, _ = ingest._existing_annex_text(ingest.split_blocks(annex(positioned)), annex(page))
    assert [item["title"] for item in entries] == [f"A 주사제 (품명: {expected})"]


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


@pytest.mark.parametrize("title_prefix", ["[142] ", ""])
def test_positioned_title_and_body_keep_their_column_boundaries(title_prefix: str) -> None:
    table = _table(
        [(True, "구분"), (True, "세부인정기준 및 방법")],
        [(False, "[142] A 주사제 (품명: 예시주)"), (False, "1. 첫째 기준\n[삭제]\n본문 설명")],
        [(False, f"{title_prefix}한글성분 주사제"), (False, "급여대상에 한함\n1. 둘째 기준")],
    )
    table.update(index=0, section=0, paragraph=2, control=0)
    extracted = documents._reconstruct_tables(
        [table], [(None, "[변경]"), (None, "[142] 면역억제제"), ((0, 2, 0), "")],
    )
    first, second = ingest.split_blocks(extracted)
    assert first["action"] == second["action"] == "변경"
    assert first["body"] == "1. 첫째 기준\n[삭제]\n본문 설명"
    assert (second["class_header"], second["title"], second["body"]) == (
        "[142] 면역억제제", "한글성분 주사제", "급여대상에 한함\n1. 둘째 기준",
    )


def test_hwp_page_fallback_recovers_product_space_from_source_paragraph(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    page = "[142] A 주사제 (품명: 트렘피어프리필드시린지주)\n1. 보기"
    monkeypatch.setattr(documents, "_rhwp_json", lambda *_: {"tables": [], "tableCount": 0})
    monkeypatch.setattr(documents, "_extract_text_payload", lambda _: page)
    monkeypatch.setattr(documents, "_document_events", lambda _: [
        (None, "[142] A 주사제 (품명: 트렘피어프리 필드시린지주)"),
    ])
    (item,) = ingest.split_blocks(documents.extract_document(tmp_path / "source.hwp", "hwp"))
    assert item["title"] == "A 주사제 (품명: 트렘피어프리 필드시린지주)"


def test_pdf_page_fallback_keeps_uncertain_product_boundary() -> None:
    pdf_text = documents.ExtractedText("[142] A 주사제 (품명: 심퍼니프리필드시\n린지주)\n1. 보기", [])
    (item,) = ingest.split_blocks(pdf_text)
    assert item["title"] == "A 주사제 (품명: 심퍼니프리필드시 린지주)"


def test_hwpx_cell_catalog_and_alignment_follow_nested_grid(tmp_path, monkeypatch):
    from zipfile import ZipFile

    path = tmp_path / "source.hwpx"
    inner = _table([(False, "①∼⑥ (생략)"), (False, "(생략)")], [(False, "⑦ 다음"), (False, "2.0")])
    inner.update(index=0)
    table = _table([(False, "제목"), (False, "개정안")])
    table.update(index=4, section=0, paragraph=1, control=0)
    table["cells"][1]["nested"] = [inner]

    def cell(row, col, value):
        return f'<tc><cellAddr rowAddr="{row}" colAddr="{col}"/><subList><p><run>{value}</run></p></subList></tc>'

    nested = "<tbl>" + "".join(
        "<tr>" + "".join(cell(row, item["col"], f'<t>{item["text"]}</t>')
                        for item in inner["cells"] if item["row"] == row) + "</tr>"
        for row in range(2)
    ) + "</tbl>"
    xml = "<section><p><run><t>첨부 본문</t></run></p><p><run><tbl><tr>"
    xml += cell(0, 0, "<t>제목</t>") + cell(0, 1, "<t>개정안</t>" + nested)
    xml += "</tr></tbl></run></p></section>"
    with ZipFile(path, "w") as output:
        output.writestr("Contents/section0.xml", xml)
    body = "첨부 본문\n제목\n개정안\n①∼⑥ (생략)\n(생략)\n⑦ 다음\n2.0"
    monkeypatch.setattr(documents, "_extract_text_payload", lambda _: body)
    monkeypatch.setattr(documents, "_rhwp_json", lambda *_: {"tableCount": 1, "tables": [table]})
    monkeypatch.setattr(documents, "_render_tree_pages", lambda _: [])
    result = documents.extract_document(path, "hwpx", annex=False)
    assert result == body
    assert result.cell_tables == [[[4], [[0, 0], [0, 1]]], [[4, 0, 1, 0], [[0, 0], [0, 1], [1, 0], [1, 1]]]]
    assert result.line_cells == [None, 0, 1, 2, -1, 4, 5]



def test_line_alignment_leaves_unsupported_and_ambiguous_cells_unassigned():
    source = [("고유 머리말", 0), ("같은 문구", 1), ("같은 문구", 2)]
    assert documents.align_line_cells(source, "고유 머리말\n같은 문구\n없는 문구") == [0, -1, -1]
    assert documents.align_line_cells(source, "고유 머리말 같은 문구") == [-1]


def test_rendered_list_prefix_requires_a_numbered_source_paragraph(tmp_path, monkeypatch):
    from zipfile import ZipFile

    path = tmp_path / "source.hwpx"
    table = _table([(False, "투여대상\n원문 글머리표\n- 직접 입력한 글머리표")])
    table.update(index=0, section=0, paragraph=0, control=0)
    with ZipFile(path, "w") as output:
        output.writestr("Contents/header.xml", '<head><paraPr id="1"><heading type="NUMBER"/></paraPr></head>')
        output.writestr("Contents/section0.xml", """
            <section><p><run><tbl><tr><tc><cellAddr rowAddr="0" colAddr="0"/><subList>
            <p paraPrIDRef="1"><run><t>투여대상</t></run></p>
            <p><run><t>원문 글머리표</t></run></p>
            <p><run><t>- 직접 입력한 글머리표</t></run></p>
            </subList></tc></tr></tbl></run></p></section>
        """)
    rendered = [("1) ", "투여대상"), ("- ", "원문 글머리표"), ("- ", "직접 입력한 글머리표")]
    body = "\n".join("".join(runs) for runs in rendered)
    lines = [{"type": "TextLine", "pi": index,
              "children": [{"type": "TextRun", "text": text} for text in runs]}
             for index, runs in enumerate(rendered)]
    cell = {"type": "Cell", "row": 0, "col": 0, "children": lines}
    page = {"type": "Table", "pi": 0, "ci": 0, "rows": 1, "cols": 1, "children": [cell]}
    monkeypatch.setattr(documents, "_extract_text_payload", lambda _: body)
    monkeypatch.setattr(documents, "_rhwp_json", lambda *_: {"tableCount": 1, "tables": [table]})
    monkeypatch.setattr(documents, "_render_tree_pages", lambda _: [page])
    result = documents.extract_document(path, "hwpx", annex=False)
    assert result == body
    assert result.line_cells == [0, -1, 0]


def test_duplicate_notice_sequence_keeps_serial_writes(tmp_path, monkeypatch):
    raw = tmp_path / "raw"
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
