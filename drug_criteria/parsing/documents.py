from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import tempfile
import xml.etree.ElementTree as ET
from collections import defaultdict
from dataclasses import dataclass, field
from difflib import SequenceMatcher
from io import BytesIO
from itertools import count, groupby
from functools import lru_cache
from hashlib import sha256
from pathlib import Path
from zipfile import BadZipFile, ZipFile

# 환경 문제(pypdf 미설치)는 문서 오류로 위장되지 않고 import 시점에 그대로 터져야 한다.
from pypdf import PdfReader

from drug_criteria.parsing.table_grid import _comparison_columns, _render_table_grid, _table_is_criterion, criterion_body_column, structure_table
from drug_criteria.contracts.table_records import _dehyphenate_cell_text, table_grid
from drug_criteria.parsing.table_placement import _nested_cell_lines, _table_lines, entry_views
from drug_criteria.contracts.text_normalization import normalize_punctuation

PARSER_VERSION = "documents-40-page-body-and-shape-paragraphs-rhwp-0.8.4"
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


def _rhwp_json(path: Path, command: str, *options: str) -> dict[str, object]:
    executable = _rhwp_executable()
    arguments = [executable, command, str(path), *options, "--json"]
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


def rhwp_source_digest() -> str:
    return sha256(Path(_rhwp_executable()).read_bytes()).hexdigest()


@lru_cache(maxsize=32)
def checked_hwp_tables(path: Path, expected_hash: str) -> list[dict]:
    if sha256(path.read_bytes()).hexdigest() != expected_hash:
        raise ValueError("검토 후 원문 첨부가 바뀌었습니다.")
    tables = _rhwp_json(path, "export-tables")["tables"]
    if sha256(path.read_bytes()).hexdigest() != expected_hash:
        raise ValueError("셀 추출 중 원문 첨부가 바뀌었습니다.")
    return tables


def _extract_text_payload(path: Path, render_pages: list[dict] = ()) -> tuple[str, set[int]]:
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
    margins = set()
    offset = 0
    if len(render_pages) == len(texts):
        for text, page in zip(texts, render_pages):
            margins.update(offset + index for index in _page_margin_lines(text, page))
            offset += text.count("\n") + 1
    raw_text = "\n".join(texts)
    output = raw_text.strip()
    if not output:
        raise ExtractionError("rhwp가 빈 텍스트를 반환했습니다")
    leading = raw_text[:len(raw_text) - len(raw_text.lstrip())].count("\n")
    last = output.count("\n")
    return output, {index - leading for index in margins if 0 <= index - leading <= last}


@dataclass
class PositionedTable:
    end: int
    table: dict
    start: int = -1
    cell_lines: dict[tuple[int, int], tuple[int, int]] = field(default_factory=dict)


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
        output.margin_lines = set()
        output.page_margin_lines = set()
        return output


def _compact_lines(text: str) -> list[str]:
    text = normalize_punctuation(text).translate(_CIRCLED_NUMBERS).replace("\u200b", "").replace("\ufeff", "")
    return ["".join(line.split()) for line in text.split("\n")]


def _paired_lines(source, target):
    if source == target:
        return {index: index for index in range(len(source))}
    forward = {right + offset: left + offset
               for left, right, length in SequenceMatcher(None, source, target, autojunk=False).get_matching_blocks()
               for offset in range(length)}
    return {target_index: source_index
            for left, right, length in SequenceMatcher(None, source[::-1], target[::-1],
                                                       autojunk=False).get_matching_blocks()
            for offset in range(length)
            if forward.get(target_index := len(target) - right - offset - 1)
            == (source_index := len(source) - left - offset - 1)}


def align_line_cells(source, target: str, *, ordered=False) -> list[int | None]:
    parts = []
    runs = []
    anchors = defaultdict(list)
    offset = 0
    if ordered:
        source = list(source)
    for cell, spans in groupby(source, key=lambda span: span[1]):
        compact = "".join(part for text, _ in spans for part in _compact_lines(text))
        if not compact or cell == -1:
            continue
        runs.append((cell, offset, offset + len(compact)))
        for index in range(len(compact) - 11):
            anchors[compact[index:index + 12]].append((len(runs) - 1, offset + index))
        parts.append(compact)
        offset += len(compact)
    original = "".join(parts)
    lines = _compact_lines(target) if target else []
    lines = ["" if _PAGE_NUMBER.fullmatch(line) else line for line in lines]
    body = "".join(lines)
    options = []
    start = 0
    for line in lines:
        end = start + len(line)
        scores = {}
        if line and len(line) < 12 and line not in anchors:
            locations = anchors[line]
            for run, (_, left, right) in enumerate(runs):
                index = original.find(line, left, right)
                while index >= 0:
                    locations.append((run, index))
                    index = original.find(line, index + 1, right)
        for run, left in anchors.get(line[:12], ()):
            cell, low, high = runs[run]
            right = left + len(line)
            if right > high or not original.startswith(line, left):
                continue
            before = after = 0
            while (before < min(left - low, start, 384)
                   and original[left - before - 1] == body[start - before - 1]):
                before += 1
            while (after < min(high - right, len(body) - end, 384)
                   and original[right + after] == body[end + after]):
                after += 1
            scores[cell] = max(scores.get(cell, 0), before + after)
        best = max(scores.values(), default=0)
        options.append({cell for cell, score in scores.items() if score == best or best < 6})
        start = end

    result = [next(iter(choices)) if len(choices) == 1 else -1 for choices in options]
    if ordered:
        source_rows = [(line, cell) for text, cell in source for line in _compact_lines(text)
                       if line and not _PAGE_NUMBER.fullmatch(line)]
        target_indices = [index for index, line in enumerate(lines) if line]
        pairs = _paired_lines([line for line, _ in source_rows], [lines[index] for index in target_indices])
        for ordinal, at in pairs.items():
            if pairs.get(ordinal - 1) == at - 1 or pairs.get(ordinal + 1) == at + 1:
                result[target_indices[ordinal]] = source_rows[at][1]
    for unresolved, run in groupby(range(len(result)), key=lambda index: result[index] == -1):
        if not unresolved:
            continue
        first, *rest = run
        last = rest[-1] if rest else first
        previous = result[first - 1] if first else -1
        following = result[last + 1] if last + 1 < len(result) else -1
        for index in range(first, last + 1):
            if previous == following and (previous in options[index] or not lines[index]):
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


def _render_tree_pages(path):
    with tempfile.TemporaryDirectory() as directory:
        try:
            subprocess.run([_rhwp_executable(), "export-render-tree", str(path), "-o", directory],
                           check=True, stdin=subprocess.DEVNULL, capture_output=True, timeout=120)
            return [json.loads(page.read_bytes()) for page in sorted(Path(directory).glob("render_tree_*.json"),
                                                                   key=lambda page: int(page.stem.split("_")[-1]))]
        except RhwpVersionError:
            raise
        except (OSError, subprocess.SubprocessError, ValueError) as exc:
            raise ExtractionError(f"원본 페이지의 표·셀 위치를 읽지 못했습니다: {path.name}") from exc


def _render_line(node):
    return "".join(_compact_lines("".join(child.get("text", "") for child in node.get("children", ())
                                          if child["type"] == "TextRun")))


def _page_margin_lines(text, page):
    def walk(node, in_margin=False):
        in_margin = in_margin or node["type"] in {"Header", "Footer"}
        if node["type"] == "TextLine" and (line := _render_line(node)):
            yield line.replace("\uf0fc", "✔"), in_margin
        for child in node.get("children", ()):
            yield from walk(child, in_margin)

    children = page.get("children", ())
    if not any(child["type"] in {"Header", "Footer"} for child in children):
        return set()
    rendered = list(walk(page))
    target = [(index, line.replace("\uf0fc", "✔"))
              for index, line in enumerate(_compact_lines(text)) if line]
    pairs = _paired_lines([line for line, _ in rendered], [line for _, line in target])
    return {target[index][0] for index, source in pairs.items() if rendered[source][1]}


def _render_table_cells(table, path, cells, originals):
    grid = {}
    nested = defaultdict(list)
    for cell in table["cells"]:
        address = cell["row"], cell["col"]
        cell_path = (*path, *address)
        origin = cells[cell_path]
        originals[origin].add("".join(_compact_lines(cell["text"])))
        grid[address] = origin
        for child in cell.get("nested", ()):
            anchor = child.get("containerPath", ())
            paragraph = anchor[-1].get("paragraph") if anchor else child.get("paragraph")
            key = paragraph, child["rows"], child["cols"]
            nested[address, key].append(_render_table_cells(child, (*cell_path, child["index"]), cells, originals))
    return grid, nested


def _rendered_line_cells(pages, tables, cells, source, target, positions, numbered_paragraphs):
    if not pages:
        return positions
    originals = defaultdict(set)
    xml = defaultdict(list)
    for text, origin in source:
        if origin is not None and origin >= 0:
            xml[origin].extend(_compact_lines(text))
    for origin, parts in xml.items():
        originals[origin].add("".join(parts))
    roots = defaultdict(list)
    for table in tables:
        key = table["paragraph"], table["control"], table["rows"], table["cols"]
        roots[key].append(_render_table_cells(table, (table["index"],), cells, originals))

    def walk(node, enclosing=None, address=None, cell=None):
        kind = node["type"]
        children = node.get("children", ())
        if kind == "Table":
            dimensions = node.get("pi"), node["rows"], node["cols"]
            candidates = (roots.get((dimensions[0], node.get("ci"), *dimensions[1:]), ())
                          if enclosing is None else enclosing[1].get((address, dimensions), ()))
            if len(candidates) > 1:
                evidence = [(cell["row"], cell["col"], line)
                            for cell in children if cell["type"] == "Cell"
                            for child in cell.get("children", ()) if child["type"] == "TextLine"
                            if (line := _render_line(child))]
                scores = [sum(len(line) for row, col, line in evidence
                              if any(line in text for text in originals[grid.get((row, col))]))
                          for grid, _ in candidates]
                best = max(scores)
                candidates = [candidate for candidate, score in zip(candidates, scores) if score == best]
            for child in children:
                child_address = (child["row"], child["col"]) if child["type"] == "Cell" else None
                if len(candidates) == 1:
                    selected = candidates[0]
                    cell = selected[0].get(child_address, -1)
                    yield from walk(child, selected, child_address, cell)
                else:
                    yield from walk(child, ({}, {}), child_address, -1)
            return
        if kind == "TextLine" and (line := _render_line(node)):
            paragraph = numbered_paragraphs.get((cell, node.get("pi")))
            source_line = line
            if paragraph:
                runs = [child.get("text", "") for child in children if child["type"] == "TextRun"]
                remainder = "".join(_compact_lines("".join(runs[1:])))
                if remainder and paragraph.startswith(remainder) and not paragraph.startswith(line):
                    source_line = remainder
            yield line, cell, source_line
        for child in children:
            yield from walk(child, enclosing, address, cell)

    rendered = [row for page in pages for row in walk(page)]
    target_rows = [(index, line) for index, line in enumerate(_compact_lines(target)) if line]
    observed = [line.replace("\uf0fc", "✔") for line, _, _ in rendered]
    expected = [line for _, line in target_rows]
    for right, left in _paired_lines(observed, expected).items():
        index, line = target_rows[right]
        rendered_line, origin, source_line = rendered[left]
        if origin is None and positions[index] is not None and positions[index] >= 0:
            positions[index] = None
        elif origin is not None and origin >= 0 and not _PAGE_NUMBER.fullmatch(line):
            positions[index] = (origin if line == rendered_line and any(source_line in text for text in originals[origin])
                                else -1)
    return positions


def _section_roots(source):
    with ZipFile(source) as archive:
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


def _is_shape_control(element):
    return element.tag.rsplit("}", 1)[-1] not in {"t", "tbl"} and element.find(".//{*}drawText") is not None


def _shape_paragraphs(element):
    return element.findall(".//{*}drawText/{*}subList/{*}p")


def _paragraph_text(paragraph):
    return "".join(_inline_text(child) for child in paragraph.findall("./{*}run/{*}t"))


def _source_cell_text(path, tables, cells, numbered_paragraphs):
    by_position = _tables_at_positions(tables)
    blocks = count(-2, -1)
    with ZipFile(path) as archive:
        header = ET.fromstring(archive.read("Contents/header.xml")) if "Contents/header.xml" in archive.namelist() else None
    numbered_styles = {
        style.get("id") for style in header.findall(".//{*}paraPr")
        if (heading := style.find("./{*}heading")) is not None and heading.get("type") in {"BULLET", "NUMBER", "OUTLINE"}
    } if header is not None else set()

    def shape_text(element, origin):
        for paragraph in _shape_paragraphs(element):
            for child in paragraph.findall("./{*}run/{*}t"):
                text = _inline_text(child)
                yield text.replace("\uf0fc", "✔") if origin is not None and origin < -1 else text, origin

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
                for index, paragraph in enumerate(cell.findall("./{*}subList/{*}p")):
                    if origin >= 0 and paragraph.get("paraPrIDRef") in numbered_styles:
                        text = "".join(_inline_text(child) for child in paragraph.findall("./{*}run/{*}t"))
                        numbered_paragraphs[origin, index] = "".join(_compact_lines(text))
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
                elif _is_shape_control(child):
                    yield from shape_text(child, next(blocks))


def _paragraph_events(source: Path | BytesIO) -> list[tuple[tuple[int, int, int] | None, str]]:
    events = []
    for section, root in _section_roots(source):
        for paragraph, element in enumerate(root.findall("./{*}p")):
            parts = []
            tables = []
            for child in element.findall("./{*}run/*"):
                tag = child.tag.rsplit("}", 1)[-1]
                if tag == "t":
                    parts.append(_inline_text(child))
                elif tag == "tbl":
                    caption = " ".join("".join(node.itertext())
                                       for node in child.findall("./{*}caption//{*}t"))
                    tables.append(((section, paragraph, len(tables)), caption))
            events.append((None, "".join(parts)))
            events.extend(tables)
    return events


def _document_events(path: Path, read=_paragraph_events, *, content: bytes | None = None):
    if path.suffix.lower() == ".hwpx":
        return read(path if content is None else BytesIO(content))
    with tempfile.TemporaryDirectory() as directory:
        converted = Path(directory) / "source.hwpx"
        source = path
        if content is not None:
            source = Path(directory) / "source.hwp"
            source.write_bytes(content)
        executable = _rhwp_executable()
        try:
            subprocess.run([executable, "export-hwpx", str(source), str(converted)],
                           check=True, stdin=subprocess.DEVNULL, capture_output=True, timeout=120)
        except (OSError, subprocess.SubprocessError) as exc:
            raise ExtractionError(f"HWP 본문 문단 변환 실패: {path.name}") from exc
        return read(converted)


def source_paragraph_text(path: Path, content: bytes, *, include_manual_breaks: bool = False):
    def read(source):
        body = []
        cells = []
        shapes = {}
        blocks = count(-2, -1)
        for _, root in _section_roots(source):
            body.extend(_paragraph_text(paragraph) for paragraph in root.findall("./{*}p"))
            for control in root.findall("./{*}p/{*}run/*"):
                if _is_shape_control(control):
                    shapes[next(blocks)] = "\n".join(_paragraph_text(p) for p in _shape_paragraphs(control))
            if include_manual_breaks:
                cells.extend(_paragraph_text(paragraph) for paragraph in root.findall(".//{*}tc/{*}subList/{*}p"))
        return "\n".join(body), cells, shapes

    try:
        return _document_events(path, read, content=content)
    except (BadZipFile, ET.ParseError, OSError) as exc:
        raise ExtractionError(f"본문 문단 추출 실패: {path.name}") from exc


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
            cell_lines = {}
            is_criterion = _table_is_criterion(table)
            has_body_column = criterion_body_column(table)
            line_cells = [] if cells is not None else None
            if is_criterion or is_comparison:
                rendered = _table_lines(table, legacy_labels=not preserve_prose, line_cells=line_cells,
                                        criterion_rows=table_rows if has_body_column and not is_comparison else None,
                                        cell_lines=cell_lines)
                if is_comparison:
                    header = next((cell for cell in table["cells"]
                                   if cell["isHeader"] and _is_class_header(cell["text"])), None)
                    if header and header["text"] != "[일반원칙]":
                        heading = header["text"]
                        lines.append(heading)
                        origin = cells.get((table["index"], header["row"], header["col"]), -1) if cells else -1
                        positions.extend([origin] * (heading.count("\n") + 1))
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
        if line_cells is not None:
            if not line_cells:
                line_cells = [None] * sum(segment.count("\n") + 1 for segment in rendered)
            positions.extend(cells.get((table["index"], *cell), -1) if cell is not None else -1 for cell in line_cells)
        placements.append(PositionedTable(len(lines), table, table_start, cell_lines))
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
        body, _ = _extract_text_payload(path)
        return _position_rhwp_text(path, tables, ExtractedText(body, []), _render_tree_pages(path) if tables else ())
    if not tables:
        pages = _render_tree_pages(path)
        page_text, margins = _extract_text_payload(path, pages)
        paragraphs = ""
        keep_wrap_spacing = True
        if re.search(r"\(품명\s*:", normalize_punctuation(page_text)):
            try:
                paragraphs = "\n".join(text for position, text in _document_events(path) if position is None)
                keep_wrap_spacing = False
            except (ExtractionError, BadZipFile, ET.ParseError, OSError):
                pass
        result = ExtractedText(page_text, [], source_paragraphs=paragraphs, keep_wrap_spacing=keep_wrap_spacing)
        result.margin_lines = margins
        return _position_rhwp_text(path, tables, result, pages)
    try:
        events = _document_events(path)
    except (BadZipFile, ET.ParseError, OSError) as exc:
        raise ExtractionError(f"본문 문단 추출 실패: {path.name}") from exc
    catalog, cells = _cell_catalog(tables)
    use_pages = not _has_positioned_criterion_layout(tables, events)
    result = _reconstruct_tables(tables, events, preserve_prose=use_pages, cells=cells)
    result.cell_tables = catalog
    if use_pages:
        pages = _render_tree_pages(path)
        result.page_text, result.page_margin_lines = _extract_text_payload(path, pages)
        _position_rhwp_text(path, tables, result, pages)
    return result


def _position_rhwp_text(path, tables, result, pages):
    if not tables:
        result.line_cells = [None] * (result.count("\n") + 1)
        return result
    try:
        catalog, cells = _cell_catalog(tables)
        numbered_paragraphs = {}
        source = _document_events(path, lambda xml: list(_source_cell_text(xml, tables, cells, numbered_paragraphs)))
    except (BadZipFile, ET.ParseError, KeyError, OSError, TypeError, ValueError) as exc:
        raise ExtractionError(f"원본 표의 셀 위치를 읽지 못했습니다: {path.name} ({exc})") from exc
    result.cell_tables = catalog
    target = result.page_text or result
    positions = align_line_cells(source, target)
    positions = _rendered_line_cells(pages, tables, cells, source, target, positions,
                                     numbered_paragraphs)
    if result.page_text:
        result.page_line_cells = positions
    else:
        result.line_cells = positions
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


def _qa_text(text):
    lines = [line.rstrip() for line in normalize_punctuation(text).translate(_CIRCLED_NUMBERS).splitlines()]
    return re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip()


def _qa_header(table):
    if table["cols"] not in (3, 4) or table["rows"] < 2:
        return False
    labels = ["".join(cell["text"].split()) for cell in sorted(table["cells"], key=lambda cell: cell["col"])
              if cell["row"] == 0]
    return labels == ["연번", "질의", "답변", "비고"][:table["cols"]]


def reviewed_qa_body(path, attachment, *, extract=extract_document):
    fmt = attachment["format"]
    if fmt not in {"hwpx", "hwp"}:
        return {"body": _qa_text(extract(path, fmt, annex=False))}
    tables = _rhwp_json(path, "export-tables")["tables"]
    if not any(_qa_header(table) for table in tables):
        return {"body": _qa_text(extract(path, fmt, annex=False))}

    try:
        events = _document_events(path)
    except (BadZipFile, ET.ParseError, OSError) as exc:
        raise ExtractionError(f"질의응답의 문단을 읽지 못했습니다: {path.name}") from exc

    pending = _tables_at_positions(tables)
    blocks = []
    placed = []
    heading = ""
    offset = 0
    for position, text in events:
        if position is not None:
            table = pending.pop(position, None)
            if table is None:
                raise ExtractionError("질의응답의 표 위치가 원문과 일치하지 않습니다")
            cells = []
            for cell in sorted(table["cells"], key=lambda cell: (cell["row"], cell["col"])):
                paragraphs = _nested_cell_lines(cell["text"], cell.get("nested", []))
                cells.append({**cell, "text": _qa_text("\n".join(paragraphs)), "nested": []})
            table = {**table, "cells": cells}
            table_text = "\n".join(cell["text"] for cell in cells if cell["text"])
            caption = _qa_text(text)
            if caption:
                blocks.append(caption)
                offset += len(caption) + 2
            if _qa_header(table):
                table = structure_table(table, shared_header_rows=1)
                if table.get("grid_errors") or table.get("fallback"):
                    raise ExtractionError("질의응답의 표 구조를 읽지 못했습니다")
                placed.append((offset, offset + len(table_text), table, heading))
            text = table_text
        else:
            text = _qa_text(text)
            if re.match(r"^[①-⑳]\s", text):
                heading = text
        if text:
            blocks.append(text)
            offset += len(text) + 2
    if pending:
        raise ExtractionError("질의응답의 표 위치를 확인하지 못했습니다")
    source = "\n\n".join(blocks)
    grids = [table for _, _, table, _ in placed]
    body, grids = entry_views(source, attachment["original_name"], grids, None, resolved=(grids, placed))
    return {"body": body, "source_body": source, "tables": grids}
