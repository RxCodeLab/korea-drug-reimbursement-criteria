from hashlib import sha256
from pathlib import Path
import re
from tempfile import TemporaryDirectory
import unicodedata
import zipfile
from xml.etree.ElementTree import parse, ParseError

from drug_criteria.parsing.documents import PARSER_VERSION as DOCUMENT_PARSER_VERSION
from drug_criteria.parsing.documents import ExtractionError, _extract_text_payload, _rhwp_json, extract_pdf


PARSER_VERSION = f"adjacent-2-{DOCUMENT_PARSER_VERSION}"
ARTICLE = re.compile(r"^(제\s*\d+\s*조(?:\s*의\s*\d+)?)(?:\s*\(([^)]+)\))?")
PAGE_NUMBER = re.compile(r"(?m)^\s*-\s*\d+\s*-\s*$")
LAW_PAGE_HEADER = re.compile(
    r"(?m)^[ \t]*법제처[ \t]*\n[ \t]*-\s*\d*\s*/\s*\d+\s*-[ \t]*\n"
    r"[ \t]*국가법령정보센터[ \t]*\n[^\n]+\n"
)
PUNCTUATION = str.maketrans({"“": '"', "”": '"', "‘": "'", "’": "'", "ᆞ": "·", "‧": "·"})
LIST_SEPARATOR = re.compile(r"(?<=[가-힣])[?·.](?=[가-힣])")
IGNORED_FOR_MATCH = re.compile(r"[\s\u00ad\u200b\ufeff「」]+")


def comparable(text):
    text = PAGE_NUMBER.sub("", LAW_PAGE_HEADER.sub("", text).strip())
    text = unicodedata.normalize("NFKC", text).translate(PUNCTUATION)
    return LIST_SEPARATOR.sub("·", IGNORED_FOR_MATCH.sub("", text))


def document_text(path, fmt):
    if fmt == "hwp":
        with path.open("rb") as stream:
            if not stream.read(8).startswith(bytes.fromhex("D0CF11E0A1B11AE1")):
                fmt = "hml"
    if fmt == "hml":
        try:
            root = parse(path).getroot()
            if root.tag != "HWPML":
                raise ValueError("HWPML 루트가 없습니다")
            return "\n".join("".join(paragraph.itertext()) for paragraph in root.findall("./BODY/SECTION/P"))
        except (OSError, ParseError, ValueError) as exc:
            raise ExtractionError("HWPML 본문을 읽을 수 없습니다") from exc
    return _extract_text_payload(path) if fmt in {"hwp", "hwpx"} else str(extract_pdf(path))


def document_renditions(path, fmt):
    if fmt != "zip":
        yield document_text(path, fmt), {}
        return
    try:
        try:
            archive = zipfile.ZipFile(path, metadata_encoding="cp949")
        except UnicodeDecodeError:
            archive = zipfile.ZipFile(path)
        with archive, TemporaryDirectory() as temporary:
            members = [item for item in archive.infolist() if not item.is_dir()
                       and Path(item.filename).suffix.lower() in {".hwp", ".hwpx", ".hml", ".pdf"}
                       and not Path(item.filename).name.lstrip().startswith(("[별표", "[별지", "[별첨"))
                       and not item.filename.startswith("__MACOSX/")]
            for item in sorted(members, key=lambda entry: "전문" not in entry.filename):
                if item.file_size > 32 * 1024 * 1024:
                    raise ExtractionError("압축 첨부 내 문서가 용량 제한을 초과했습니다")
                data = archive.read(item)
                suffix = Path(item.filename).suffix.lower()
                target = Path(temporary) / f"member{suffix}"
                target.write_bytes(data)
                try:
                    text = document_text(target, suffix[1:])
                except ExtractionError:
                    continue
                yield text, {"member": item.filename, "member_sha256": sha256(data).hexdigest()}
    except (OSError, ValueError, zipfile.BadZipFile) as exc:
        raise ExtractionError("압축 첨부를 읽을 수 없습니다") from exc


def article_match(text, renditions):
    match = ARTICLE.match(text)
    if match is None:
        return None, None
    locator = re.sub(r"\s+", "", match[1])
    title = f"{locator} {match[2]}" if match[2] else locator
    target = comparable(text)
    key = "article-" + "-".join(re.findall(r"\d+", locator))
    pattern = re.compile(re.escape(target[:-1]) + r"[.·]" if target.endswith(".") else re.escape(target))
    return (key, locator, title), next((row for row, candidate in renditions if pattern.search(candidate)), None)


def table_cells(table):
    return {
        **{key: table[key] for key in ("index", "section", "paragraph", "rows", "cols")},
        "cells": [
            {
                **{key: cell[key] for key in ("row", "col", "rowSpan", "colSpan", "text", "isHeader")},
                **({"nested": [table_cells(child) for child in cell["nested"]]} if cell.get("nested") else {}),
            }
            for cell in table["cells"]
        ],
    }


def annex_tables(path, fmt):
    if fmt not in {"hwp", "hwpx"}:
        raise ExtractionError("셀 좌표를 확인할 수 없는 별표 형식입니다")
    payload = _rhwp_json(path, "export-tables")
    tables = payload["tables"]
    if payload["tableCount"] != len(tables):
        raise ExtractionError("별표의 표 건수가 일치하지 않습니다")
    return [table_cells(table) for table in tables]
