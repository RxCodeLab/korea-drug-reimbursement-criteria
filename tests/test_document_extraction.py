from __future__ import annotations

import json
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
    commands = [command[:4] if command[1] == "export-render-tree" else command for command in calls]
    assert commands == [[binary, "--version"]] + [
        [binary, "export-tables", str(source), "--json"],
        [binary, "export-render-tree", str(source), "-o"],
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


def test_hwp_page_fallback_recovers_product_space_from_source_paragraph(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    page = "[142] A 주사제 (품명: 트렘피어프리필드시린지주)\n1. 보기"
    monkeypatch.setattr(documents, "_rhwp_json", lambda *_: {"tables": [], "tableCount": 0})
    monkeypatch.setattr(documents, "_extract_text_payload", lambda *_: (page, set()))
    monkeypatch.setattr(documents, "_render_tree_pages", lambda _: [])
    monkeypatch.setattr(documents, "_document_events", lambda _: [
        (None, "[142] A 주사제 (품명: 트렘피어프리 필드시린지주)"),
    ])
    (item,) = ingest.split_blocks(documents.extract_document(tmp_path / "source.hwp", "hwp"))
    assert item["title"] == "A 주사제 (품명: 트렘피어프리 필드시린지주)"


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
    monkeypatch.setattr(documents, "_extract_text_payload", lambda *_: (body, set()))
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
    monkeypatch.setattr(documents, "_extract_text_payload", lambda *_: (body, set()))
    monkeypatch.setattr(documents, "_rhwp_json", lambda *_: {"tableCount": 1, "tables": [table]})
    monkeypatch.setattr(documents, "_render_tree_pages", lambda _: [page])
    result = documents.extract_document(path, "hwpx", annex=False)
    assert result == body
    assert result.line_cells == [0, -1, 0]


def test_removes_only_lines_rendered_in_the_header_or_footer():
    def line(text):
        return {"type": "TextLine", "children": [{"type": "TextRun", "text": text}]}

    page = {"type": "Page", "children": [
        {"type": "Header", "children": [line("머리말")]},
        line("- 10 -"),
        line("본문"),
        {"type": "Footer", "children": [line("- 10 -")]},
    ]}
    text = "머리말\n- 10 -\n본문\n- 10 -"
    assert documents._page_margin_lines(text, page) == {0, 3}
