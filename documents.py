from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import tempfile
import xml.etree.ElementTree as ET
from bisect import bisect_left
from collections import defaultdict
from dataclasses import dataclass
from difflib import SequenceMatcher
from itertools import count, groupby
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

PARSER_VERSION = "documents-28-cell-positions-rhwp-0.8.4"
RHWP_VERSION = "0.8.4"
_MAX_RHWP_OUTPUT = 128 * 1024 * 1024
_MAX_STDERR = 8 * 1024
_HEADER = re.compile(r"^\[(?:\d{3}|일반원칙)\](?:\s+\S.*)?$")
_PAGE_NUMBER = re.compile(r"^\s*-\s*\d+\s*-\s*$")
_CIRCLED_NUMBERS = {0xF02B1 + index: 0x2460 + index for index in range(20)}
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


class ExtractedText(str):
    def __new__(
        cls, text: str, tables: list[PositionedTable], page_text: str = "",
        *, criterion_rows: tuple[tuple[int, int, int], ...] = (), source_paragraphs: str = "",
        keep_wrap_spacing: bool = False,
    ) -> ExtractedText:
        output = super().__new__(cls, normalize_punctuation(text))
        output.tables = tables
        output.page_text = page_text
        output.criterion_rows = criterion_rows
        output.source_paragraphs = normalize_punctuation(source_paragraphs)
        output.keep_wrap_spacing = keep_wrap_spacing
        output.cell_tables = []
        output.line_cells = None
        output.page_line_cells = None
        return output


def _compact_lines(text: str) -> list[str]:
    return ["".join(line.split()) for line in normalize_punctuation(text).translate(_CIRCLED_NUMBERS).split("\n")]


def _matching_spans(source: str, target: str):
    if source == target:
        yield 0, 0, len(source)
        return
    width = 16
    source_keys = {}
    for index in range(0, len(source) - width + 1, width):
        key = source[index:index + width]
        source_keys[key] = index if key not in source_keys else None
    target_keys = {}
    for index in range(len(target) - width + 1):
        key = target[index:index + width]
        if source_keys.get(key) is not None:
            target_keys[key] = index if key not in target_keys else None

    anchors = sorted((source_keys[key], index) for key, index in target_keys.items() if index is not None)
    tails = []
    chain = []
    for left, right in anchors:
        slot = bisect_left(tails, right - width + 1)
        previous = chain[slot - 1] if slot else None
        if slot == len(tails):
            tails.append(right)
            chain.append((left, right, previous))
        elif right < tails[slot]:
            tails[slot] = right
            chain[slot] = left, right, previous

    ordered = []
    link = chain[-1] if chain else None
    while link is not None:
        left, right, link = link
        ordered.append((left, right))
    a = b = 0
    for left, right in [*reversed(ordered), (len(source), len(target))]:
        if left - a <= 1024 and right - b <= 1024:
            for match in SequenceMatcher(None, source[a:left], target[b:right], autojunk=False).get_matching_blocks():
                if match.size:
                    yield a + match.a, b + match.b, match.size
        elif source[a:left] == target[b:right]:
            yield a, b, left - a
        if left < len(source):
            yield left, right, width
        a, b = left + width, right + width


def _line_candidates(source, origins, target, start, end, anchors):
    width = min(12, end - start)
    if not width:
        return set()
    seed = target[start:start + width]
    if seed not in anchors:
        anchors[seed] = []
        if width < 12:
            location = source.find(seed)
            while location != -1:
                anchors[seed].append(location)
                location = source.find(seed, location + 1)
    locations = anchors[seed]
    length = end - start
    scores = {}
    for left in locations:
        right = left + length
        if source[left:right] != target[start:end]:
            continue
        cell = origins[left]
        if any(origin != cell for origin in origins[left:right]):
            continue
        before = after = 0
        while (before < min(left, start, 384)
               and source[left - before - 1] == target[start - before - 1]):
            before += 1
        while (after < min(len(source) - right, len(target) - end, 384)
               and source[right + after] == target[end + after]):
            after += 1
        scores[cell] = max(scores.get(cell, 0), length + before + after)
    best = max(scores.values(), default=0)
    return {cell for cell, score in scores.items() if score == best and (best >= 12 or len(scores) == 1)}


def align_line_cells(source, target: str) -> list[int | None]:
    source_parts = []
    origins = []
    for text, cell in source:
        compact = "".join(_compact_lines(text))
        source_parts.append(compact)
        origins.extend([cell] * len(compact))
    original = "".join(source_parts)
    target_lines = _compact_lines(target) if target else []
    target_lines = ["" if _PAGE_NUMBER.fullmatch(line) else line for line in target_lines]
    body = "".join(target_lines)
    mapped = [-1] * len(body)
    for left, right, length in _matching_spans(original, body):
        mapped[right:right + length] = origins[left:left + length]

    anchors = defaultdict(list)
    for index in range(len(original) - 11):
        anchors[original[index:index + 12]].append(index)
    position = 0
    options = []
    for line in target_lines:
        end = position + len(line)
        matches = set(mapped[position:end])
        if line:
            candidates = _line_candidates(original, origins, body, position, end, anchors)
            if len(candidates) == 1 or (candidates and not matches <= candidates):
                matches = candidates
        options.append(matches)
        position = end

    result = [next(iter(cells)) if len(cells) == 1 else -1 for cells in options]
    known = defaultdict(list)
    for index, cell in enumerate(result):
        if cell != -1:
            known[cell].append(index)
    for index, choices in enumerate(options):
        if result[index] != -1 or len(choices) < 2:
            continue
        distances = {}
        for cell in choices - {-1}:
            indices = known[cell]
            following = bisect_left(indices, index)
            distances[cell] = min((abs(index - at) for at in indices[max(0, following - 1):following + 1]),
                                  default=129)
        nearby = [cell for cell, distance in distances.items() if distance <= 128]
        if len(nearby) == 1:
            result[index] = nearby[0]
    for unresolved, run in groupby(range(len(result)), key=lambda index: result[index] == -1):
        if not unresolved:
            continue
        first, *rest = run
        last = rest[-1] if rest else first
        previous = result[first - 1] if first else -1
        following = result[last + 1] if last + 1 < len(result) else -1
        for index in range(first, last + 1):
            neighbors = ({previous, following} & options[index]) - {-1}
            if len(neighbors) == 1:
                result[index] = next(iter(neighbors))
            elif not target_lines[index] and previous == following:
                result[index] = previous
    return result


def _cell_catalog(tables):
    catalog = []
    cells = {}

    def visit(table, path):
        coordinates = [[cell["row"], cell["col"]] for cell in table["cells"]]
        catalog.append([path, coordinates])
        for row, col in coordinates:
            cells[(*path, row, col)] = len(cells)
        for cell, (row, col) in zip(table["cells"], coordinates):
            for child in cell.get("nested", []):
                visit(child, [*path, row, col, child["index"]])

    for table in tables:
        visit(table, [table["index"]])
    return catalog, cells


def _section_roots(path):
    with ZipFile(path) as archive:
        sections = sorted(
            (int(match[1]), name) for name in archive.namelist()
            if (match := re.fullmatch(r"Contents/section(\d+)\.xml", name))
        )
        if not sections:
            raise ExtractionError("HWPX 본문 구역을 찾지 못했습니다")
        for section, name in sections:
            yield section, ET.fromstring(archive.read(name))


def _inline_text(element):
    return (element.text or "") + "".join(
        {"lineBreak": "\n", "tab": "\t", "nbSpace": " "}.get(inline.tag.rsplit("}", 1)[-1], "")
        + (inline.tail or "") for inline in element
    )


def _source_cell_text(path, tables, cells):
    by_position = _tables_at_positions(tables)
    blocks = count(-2, -1)

    def shape_text(element, origin):
        for paragraph in element.findall(".//{*}drawText/{*}subList/{*}p"):
            for child in paragraph.findall("./{*}run/{*}t"):
                yield _inline_text(child), origin

    def read_table(element, table, path):
        grid = {(cell["row"], cell["col"]): cell for cell in table["cells"]}
        for row in element.findall("./{*}tr"):
            for cell in row.findall("./{*}tc"):
                address = cell.find("./{*}cellAddr")
                if address is None:
                    continue
                coordinates = int(address.attrib["rowAddr"]), int(address.attrib["colAddr"])
                source_cell = grid.get(coordinates, {})
                nested = iter(source_cell.get("nested", []))
                origin = cells.get((*path, *coordinates), -1)
                for paragraph in cell.findall("./{*}subList/{*}p"):
                    for child in paragraph.findall("./{*}run/*"):
                        name = child.tag.rsplit("}", 1)[-1]
                        if name == "t":
                            yield _inline_text(child), origin
                        elif name == "tbl":
                            inner = next(nested, None)
                            if inner is not None:
                                yield from read_table(child, inner, [*path, *coordinates, inner["index"]])
                        else:
                            yield from shape_text(child, origin)

    for section, root in _section_roots(path):
        for paragraph, element in enumerate(root.findall("./{*}p")):
            ordinal = 0
            for child in element.findall("./{*}run/*"):
                name = child.tag.rsplit("}", 1)[-1]
                if name == "t":
                    yield _inline_text(child), None
                elif name == "tbl":
                    table = by_position.get((section, paragraph, ordinal))
                    ordinal += 1
                    if table is not None:
                        yield from read_table(child, table, [table["index"]])
                elif child.find(".//{*}drawText") is not None:
                    yield from shape_text(child, next(blocks))


def _paragraph_events(path: Path) -> list[tuple[tuple[int, int, int] | None, str]]:
    events = []
    for section, root in _section_roots(path):
        for paragraph, element in enumerate(root.findall("./{*}p")):
            parts = []
            tables = []
            for child in element.findall("./{*}run/*"):
                tag = child.tag.rsplit("}", 1)[-1]
                if tag == "t":
                    parts.append(_inline_text(child))
                elif tag == "tbl":
                    tables.append(((section, paragraph, len(tables)), ""))
            events.append((None, "".join(parts)))
            events.extend(tables)
    return events


def _document_events(path: Path, read=_paragraph_events):
    if path.suffix.lower() == ".hwpx":
        return read(path)
    with tempfile.TemporaryDirectory() as directory:
        converted = Path(directory) / "source.hwpx"
        executable = _rhwp_executable()
        try:
            subprocess.run([executable, "export-hwpx", str(path), str(converted)],
                           check=True, stdin=subprocess.DEVNULL, capture_output=True, timeout=120)
        except (OSError, subprocess.SubprocessError) as exc:
            raise ExtractionError(f"HWP 본문 문단 변환 실패: {path.name}") from exc
        return read(converted)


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
    tables: list[dict], events: list[tuple[tuple[int, int, int] | None, str]], *, preserve_prose: bool = False,
    cells=None,
) -> ExtractedText:
    by_position = _tables_at_positions(tables)
    lines = []
    positions = []
    placements = []
    deferred = []
    criterion_rows = []
    comparison = False
    for position, text in events:
        if position is None:
            stripped = normalize_punctuation(text.strip())
            if stripped and (preserve_prose or _is_class_header(stripped) or _ACTION.search(stripped)):
                lines.extend(stripped.split("\n"))
                positions.extend([None] * (stripped.count("\n") + 1))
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
                positions.append(None)
                comparison = True
            table_rows = []
            is_criterion = _table_is_criterion(table)
            has_body_column = criterion_body_column(table)
            line_cells = [] if cells is not None else None
            if is_criterion or is_comparison:
                rendered = _table_lines(table, legacy_labels=not preserve_prose, line_cells=line_cells,
                                        criterion_rows=table_rows if has_body_column and not is_comparison else None)
                if is_comparison:
                    heading = next((cell["text"] for cell in table["cells"]
                                    if cell["isHeader"] and _is_class_header(cell["text"])), "")
                    if heading and heading != "[일반원칙]":
                        lines.append(heading)
                        positions.extend([-1] * (heading.count("\n") + 1))
            else:
                rendered = [_render_table_grid(table)]
        except (ExtractionError, KeyError, TypeError, ValueError) as exc:
            deferred.append({**source, "fallback": f"표의 셀 구조를 읽지 못했습니다 ({exc})"})
            continue
        criterion_rows.extend((len(lines) + start, len(lines) + body, len(lines) + end)
                              for start, body, end in table_rows)
        for segment in rendered:
            lines.extend(segment.split("\n"))
        if line_cells is not None:
            if not line_cells:
                line_cells = [None] * sum(segment.count("\n") + 1 for segment in rendered)
            positions.extend(cells.get((table["index"], *cell), -1) if cell is not None else -1 for cell in line_cells)
        placements.append(PositionedTable(len(lines), table))
    deferred.extend({**table, "fallback": "표의 본문 위치를 찾지 못했습니다"} for table in by_position.values())
    placements.extend(PositionedTable(-1, table) for table in deferred)
    result = ExtractedText("\n".join(lines), placements, criterion_rows=tuple(criterion_rows))
    if cells is not None:
        result.line_cells = positions
    return result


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
    payload = _rhwp_json(path, "export-tables")
    tables = payload.get("tables")
    if not isinstance(tables, list) or payload.get("tableCount") != len(tables):
        raise ExtractionError("rhwp JSON 표 목록이 잘못되었습니다")
    if not annex:
        result = ExtractedText(_extract_text_payload(path), [])
        return _position_rhwp_text(path, tables, result)
    if not tables:
        page_text = _extract_text_payload(path)
        if re.search(r"\(품명\s*:", normalize_punctuation(page_text)):
            try:
                paragraphs = "\n".join(text for position, text in _document_events(path) if position is None)
                return _position_rhwp_text(path, tables, ExtractedText(page_text, [], source_paragraphs=paragraphs))
            except (ExtractionError, BadZipFile, ET.ParseError, OSError):
                pass
        return _position_rhwp_text(path, tables, ExtractedText(page_text, [], keep_wrap_spacing=True))
    try:
        events = _document_events(path)
    except (BadZipFile, ET.ParseError, OSError) as exc:
        raise ExtractionError(f"본문 문단 추출 실패: {path.name}") from exc
    catalog, cells = _cell_catalog(tables)
    use_pages = not _has_positioned_criterion_layout(tables, events)
    result = _reconstruct_tables(tables, events, preserve_prose=use_pages, cells=cells)
    result.cell_tables = catalog
    if use_pages:
        result.page_text = _extract_text_payload(path)
        _position_rhwp_text(path, tables, result)
    return result


def _position_rhwp_text(path, tables, result):
    if not tables:
        result.line_cells = [None] * (result.count("\n") + 1)
        return result
    try:
        catalog, cells = _cell_catalog(tables)
        source = _document_events(path, lambda xml: list(_source_cell_text(xml, tables, cells)))
    except (BadZipFile, ET.ParseError, KeyError, OSError, TypeError, ValueError) as exc:
        raise ExtractionError(f"원본 표의 셀 위치를 읽지 못했습니다: {path.name} ({exc})") from exc
    result.cell_tables = catalog
    if result.page_text:
        result.page_line_cells = align_line_cells(source, result.page_text)
    else:
        result.line_cells = align_line_cells(source, result)
    return result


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
