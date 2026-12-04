from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import tempfile
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path
from zipfile import BadZipFile, ZipFile

# 환경 문제(pypdf 미설치)는 문서 오류로 위장되지 않고 import 시점에 그대로 터져야 한다.
from pypdf import PdfReader

from tables import (
    _comparison_columns, _dehyphenate_cell_text, _render_table_grid, _table_is_criterion,
    _table_lines, criterion_body_column, structure_table, table_grid,
)
from text_normalization import normalize_punctuation

PARSER_VERSION = "documents-28-table-placement-rhwp-0.8.4"
RHWP_VERSION = "0.8.4"
_MAX_RHWP_OUTPUT = 128 * 1024 * 1024
_MAX_STDERR = 8 * 1024
_HEADER = re.compile(r"^\[(?:\d{3}|일반원칙)\](?:\s+\S.*)?$")
_ACTION = re.compile(r"\[\s*(신\s*설|변\s*경|삭\s*제)\s*\]")
def _is_class_header(line: str) -> bool:
    return _HEADER.fullmatch(normalize_punctuation(line.strip())) is not None


class ExtractionError(RuntimeError):
    pass


class RhwpVersionError(ExtractionError):
    pass


@lru_cache(maxsize=None)
def _check_rhwp_version(executable: str | None) -> str:
    detected = "확인 불가"
    if executable is not None:
        try:
            result = subprocess.run([executable, "--version"], check=True, stdin=subprocess.DEVNULL,
                                    capture_output=True, timeout=10)
            version = re.fullmatch(r"rhwp v?(\S+)", result.stdout.decode("utf-8").strip())
            if version:
                detected = version[1]
                if detected == RHWP_VERSION:
                    return executable
        except (OSError, subprocess.SubprocessError, UnicodeError):
            pass
    raise RhwpVersionError(f"rhwp 버전이 일치하지 않거나 확인할 수 없습니다 (기대 버전 {RHWP_VERSION}, 감지된 버전 {detected})")


def _rhwp_executable() -> str:
    path = shutil.which(os.environ.get("RHWP_BIN", "rhwp"))
    return _check_rhwp_version(os.path.abspath(path) if path else None)


def _bounded_stderr(stderr: bytes | str | None) -> str:
    if isinstance(stderr, bytes):
        message = stderr.decode("utf-8", errors="replace")
    else:
        message = stderr or ""
    return message[-_MAX_STDERR:].strip()


def _rhwp_json(path: Path, command: str) -> dict[str, object]:
    executable = _rhwp_executable()
    arguments = [executable, command, str(path), "--json"]
    if command == "export-text":
        arguments.extend(["--max-chars", "32000000"])
    try:
        result = subprocess.run(
            arguments,
            check=False,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=120,
        )
    except FileNotFoundError as exc:
        raise ExtractionError(f"HWP/HWPX를 처리하려면 rhwp {RHWP_VERSION} 명령이 설치되어 있어야 합니다") from exc
    except subprocess.TimeoutExpired as exc:
        raise ExtractionError(f"rhwp {command} 시간이 초과되었습니다: {path.name}: {_bounded_stderr(exc.stderr)}") from exc

    if result.returncode:
        detail = _bounded_stderr(result.stderr)
        suffix = f": {detail}" if detail else ""
        raise ExtractionError(f"rhwp {command} 실패: {path.name} (exit {result.returncode}){suffix}")
    if len(result.stdout) > _MAX_RHWP_OUTPUT:
        raise ExtractionError("rhwp JSON 출력이 용량 제한을 초과했습니다")
    try:
        payload = json.loads(result.stdout)
    except (TypeError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ExtractionError(f"rhwp JSON 출력이 잘못되었습니다: {path.name}") from exc
    if not isinstance(payload, dict) or payload.get("schemaVersion") != "1.0":
        raise ExtractionError("rhwp JSON 스키마 버전이 지원되지 않습니다")
    return payload


def _extract_text_payload(path: Path) -> str:
    payload = _rhwp_json(path, "export-text")
    if payload.get("truncated") is not False:
        raise ExtractionError("rhwp 텍스트 출력이 잘렸습니다")
    page_count = payload.get("pageCount")
    pages = payload.get("pages")
    if isinstance(page_count, bool) or not isinstance(page_count, int) or page_count < 0:
        raise ExtractionError("rhwp JSON 페이지 수가 잘못되었습니다")
    if not isinstance(pages, list) or page_count != len(pages):
        raise ExtractionError("rhwp JSON 페이지 수와 페이지 목록이 일치하지 않습니다")
    previous_page: int | None = None
    texts: list[str] = []
    for entry in pages:
        if not isinstance(entry, dict):
            raise ExtractionError("rhwp JSON 페이지 항목이 잘못되었습니다")
        page = entry.get("page")
        text = entry.get("text")
        if isinstance(page, bool) or not isinstance(page, int) or (previous_page is not None and page <= previous_page):
            raise ExtractionError("rhwp JSON 페이지 순서가 잘못되었습니다")
        if not isinstance(text, str):
            raise ExtractionError("rhwp JSON 페이지 텍스트가 잘못되었습니다")
        previous_page = page
        texts.append(text)
    output = "\n".join(texts).strip()
    if not output:
        raise ExtractionError("rhwp가 빈 텍스트를 반환했습니다")
    return output


@dataclass
class PositionedTable:
    end: int
    table: dict
    start: int = -1
    cell_lines: dict[tuple[int, int], tuple[int, int]] = field(default_factory=dict)
    caption: str = ""


class ExtractedText(str):
    def __new__(
        cls, text: str, tables: list[PositionedTable], page_text: str = "",
        *, criterion_rows: tuple[tuple[int, int, int], ...] = (), source_paragraphs: str = "",
    ) -> ExtractedText:
        output = super().__new__(cls, normalize_punctuation(text))
        output.tables = tables
        output.page_text = page_text
        output.criterion_rows = criterion_rows
        output.source_paragraphs = normalize_punctuation(source_paragraphs)
        return output


def _paragraph_events(path: Path) -> list[tuple[tuple[int, int, int] | None, str]]:
    events = []
    with ZipFile(path) as archive:
        sections = sorted(
            (int(match[1]), name) for name in archive.namelist()
            if (match := re.fullmatch(r"Contents/section(\d+)\.xml", name))
        )
        if not sections:
            raise ExtractionError("HWPX 본문 구역을 찾지 못했습니다")
        for section, name in sections:
            root = ET.fromstring(archive.read(name))
            for paragraph, element in enumerate(root.findall("./{*}p")):
                parts = []
                tables = []
                for run in element.findall("./{*}run"):
                    for child in run:
                        tag = child.tag.rsplit("}", 1)[-1]
                        if tag == "t":
                            parts.append(child.text or "")
                            for inline in child:
                                parts.append({"lineBreak": "\n", "tab": "\t", "nbSpace": " "}.get(
                                    inline.tag.rsplit("}", 1)[-1], ""
                                ))
                                parts.append(inline.tail or "")
                        elif tag == "tbl":
                            caption = " ".join("".join(node.itertext()) for node in child.findall("./{*}caption//{*}t"))
                            tables.append(((section, paragraph, len(tables)), caption))
                events.append((None, "".join(parts)))
                events.extend(tables)
    return events


def _document_events(path: Path) -> list[tuple[tuple[int, int, int] | None, str]]:
    if path.suffix.lower() == ".hwpx":
        return _paragraph_events(path)
    with tempfile.TemporaryDirectory() as directory:
        converted = Path(directory) / "source.hwpx"
        executable = _rhwp_executable()
        try:
            subprocess.run([executable, "export-hwpx", str(path), str(converted)],
                           check=True, stdin=subprocess.DEVNULL, capture_output=True, timeout=120)
        except (OSError, subprocess.SubprocessError) as exc:
            raise ExtractionError(f"HWP 본문 문단 변환 실패: {path.name}") from exc
        return _paragraph_events(converted)


def _table_position(table: dict) -> tuple[int, int, int]:
    return table["section"], table["paragraph"], table["control"]


def _tables_at_positions(tables: list[dict]) -> dict[tuple[int, int, int], dict]:
    result = {}
    ordinals: dict[tuple[int, int], int] = {}
    for table in sorted(tables, key=_table_position):
        section, paragraph, _ = _table_position(table)
        key = (section, paragraph)
        ordinal = ordinals.get(key, 0)
        result[section, paragraph, ordinal] = table
        ordinals[key] = ordinal + 1
    return result


def _reconstruct_tables(
    tables: list[dict], events: list[tuple[tuple[int, int, int] | None, str]], *, preserve_prose: bool = False
) -> ExtractedText:
    by_position = _tables_at_positions(tables)
    lines = []
    placements = []
    deferred = []
    criterion_rows = []
    comparison = False
    for position, text in events:
        if position is None:
            stripped = normalize_punctuation(text.strip())
            if stripped and (preserve_prose or _is_class_header(stripped) or _ACTION.search(stripped)):
                lines.extend(stripped.split("\n"))
            continue
        source = by_position.pop(position, None)
        if source is None:
            section, paragraph, ordinal = position
            deferred.append({"section": section, "paragraph": paragraph, "control": ordinal,
                             "index": -len(deferred) - 1, "fallback": "원본 위치에 대응하는 격자를 찾지 못했습니다"})
            continue
        try:
            table = structure_table(source)
            if table.get("fallback"):
                deferred.append(table)
                continue
            is_comparison = _comparison_columns(table) is not None
            if is_comparison and not comparison:
                lines.append("[변경]")
                comparison = True
            table_rows = []
            cell_lines = {}
            is_criterion = _table_is_criterion(table)
            has_body_column = criterion_body_column(table)
            if is_criterion or is_comparison:
                rendered = _table_lines(table, legacy_labels=not preserve_prose,
                                        criterion_rows=table_rows if has_body_column and not is_comparison else None,
                                        cell_lines=cell_lines)
                if is_comparison:
                    heading = next((cell["text"] for cell in table["cells"]
                                    if cell["isHeader"] and _is_class_header(cell["text"])), "")
                    if heading and heading != "[일반원칙]":
                        lines.append(heading)
            else:
                rendered = [_render_table_grid(table)]
        except (ExtractionError, KeyError, TypeError, ValueError) as exc:
            deferred.append({**source, "fallback": f"표의 셀 구조를 읽지 못했습니다 ({exc})"})
            continue
        table_start = len(lines)
        criterion_rows.extend((table_start + start, table_start + body, table_start + end)
                              for start, body, end in table_rows)
        for segment in rendered:
            lines.extend(segment.split("\n"))
        placements.append(PositionedTable(len(lines), table, table_start, cell_lines, text))
    deferred.extend({**table, "fallback": "표의 본문 위치를 찾지 못했습니다"} for table in by_position.values())
    placements.extend(PositionedTable(-1, table) for table in deferred)
    return ExtractedText("\n".join(lines), placements, criterion_rows=tuple(criterion_rows))


def _has_positioned_criterion_layout(
    tables: list[dict], events: list[tuple[tuple[int, int, int] | None, str]]
) -> bool:
    try:
        if all(_comparison_columns(table) is not None for table in tables):
            return True
    except (TypeError, KeyError, ValueError):
        return False
    if any(not isinstance(table.get("cells"), list) for table in tables):
        return False
    by_position = _tables_at_positions(tables)
    unconsumed_header = False
    for position, text in events:
        if position is None:
            if _is_class_header(text):
                if unconsumed_header:
                    return False
                unconsumed_header = True
            continue
        table = by_position.pop(position, None)
        if not unconsumed_header or table is None:
            return False
        try:
            if not (_table_is_criterion(table) or _comparison_columns(table) is not None):
                return False
        except (TypeError, KeyError, ValueError):
            return False
        unconsumed_header = False
    return not unconsumed_header and not by_position


def extract_rhwp(path: Path, *, annex: bool = True) -> str:
    if not annex:
        return _extract_text_payload(path)
    payload = _rhwp_json(path, "export-tables")
    tables = payload.get("tables")
    if not isinstance(tables, list) or payload.get("tableCount") != len(tables):
        raise ExtractionError("rhwp JSON 표 목록이 잘못되었습니다")
    if not tables:
        page_text = _extract_text_payload(path)
        if re.search(r"\(품명\s*:", normalize_punctuation(page_text)):
            try:
                paragraphs = "\n".join(text for position, text in _document_events(path) if position is None)
                return ExtractedText(page_text, [], source_paragraphs=paragraphs)
            except (ExtractionError, BadZipFile, ET.ParseError, OSError):
                pass
        return page_text
    try:
        events = _document_events(path)
    except (BadZipFile, ET.ParseError, OSError) as exc:
        raise ExtractionError(f"본문 문단 추출 실패: {path.name}") from exc
    if _has_positioned_criterion_layout(tables, events):
        return _reconstruct_tables(tables, events)
    reconstructed = _reconstruct_tables(tables, events, preserve_prose=True)
    return ExtractedText(reconstructed, reconstructed.tables, _extract_text_payload(path),
                         criterion_rows=reconstructed.criterion_rows)


def extract_pdf(path: Path) -> str:
    try:
        reader = PdfReader(str(path))
        return ExtractedText("\n".join(page.extract_text() or "" for page in reader.pages).strip(), [])
    except Exception as exc:
        raise ExtractionError(f"PDF 텍스트 추출 실패: {path.name}: {exc}") from exc


def extract_document(path: Path, document_format: str, *, annex: bool = True) -> str:
    document_format = document_format.lower()
    if document_format in {"hwpx", "hwp"}:
        text = extract_rhwp(path, annex=annex)
    elif document_format == "pdf":
        text = extract_pdf(path)
    else:
        raise ExtractionError(f"지원하지 않는 문서 형식입니다: {document_format}")
    return text if isinstance(text, ExtractedText) else normalize_punctuation(text)
