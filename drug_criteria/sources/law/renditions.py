from __future__ import annotations

import hashlib
import json
import re
import unicodedata
from collections import Counter
from pathlib import Path
from typing import Any
from zipfile import BadZipFile, ZipFile

from drug_criteria.infra.common import LAW_ATTACHMENT_FORMAT_RANK


def _canonical(value: Any) -> bytes:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")


def _fingerprint(meta: dict[str, Any]) -> str:
    return hashlib.sha256(_canonical({"version": meta["version"], "attachments": meta["attachments"]})).hexdigest()


def _normalized_stem(name: str) -> str:
    stem = unicodedata.normalize("NFKC", Path(name).stem).casefold()
    return re.sub(r"[^0-9a-z가-힣]+", "", stem)


def _rendition_content(path: Path, attachment: dict[str, Any]) -> str:
    if attachment["format"] != "hwpx":
        return attachment["sha256"]
    try:
        with ZipFile(path) as archive:
            members = [
                (item.filename, hashlib.sha256(archive.read(item)).hexdigest())
                for item in archive.infolist() if not item.is_dir()
            ]
    except (BadZipFile, OSError, RuntimeError):
        return attachment["sha256"]
    return hashlib.sha256(_canonical(sorted(members))).hexdigest()


def select_renditions(
    attachments: list[dict[str, Any]], version_dir: Path | None = None,
) -> list[dict[str, Any]]:
    groups: dict[tuple[str, str], list[dict[str, Any]]] = {}
    for item in attachments:
        groups.setdefault((_normalized_stem(item["original_name"]), item["role"]), []).append(item)
    eligible = []
    for _, group in sorted(groups.items()):
        best_format: dict[str, int] = {}
        for item in group:
            stem = Path(item["original_name"]).stem
            rank = LAW_ATTACHMENT_FORMAT_RANK[item["format"]]
            best_format[stem] = min(best_format.get(stem, rank), rank)
        eligible.extend(item for item in sorted(group, key=lambda item: item["ordinal"])
                        if LAW_ATTACHMENT_FORMAT_RANK[item["format"]] == best_format[Path(item["original_name"]).stem])
    seen: set[tuple[str, str, str]] = set()
    ordinals = set()
    role_formats = Counter((item["role"], item["format"]) for item in eligible)
    for item in sorted(eligible, key=lambda item: item["ordinal"]):
        role, fmt = item["role"], item["format"]
        content = item["sha256"]
        if version_dir is not None and fmt == "hwpx" and role_formats[role, fmt] > 1:
            try:
                content = _rendition_content(_attachment_path(version_dir, item), item)
            except RuntimeError:
                pass
        signature = role, fmt, content
        if signature not in seen:
            ordinals.add(item["ordinal"])
            seen.add(signature)
    return [item for item in eligible if item["ordinal"] in ordinals]


def _stored_attachment_path(version_dir: Path, attachment: dict[str, Any]) -> Path:
    path = version_dir / attachment["stored_name"]
    if path.parent != version_dir or not path.is_file():
        raise RuntimeError(f"첨부파일 경로가 잘못되었거나 파일이 없습니다: {path}")
    return path


def _attachment_path(version_dir: Path, attachment: dict[str, Any]) -> Path:
    path = _stored_attachment_path(version_dir, attachment)
    hasher = hashlib.sha256()
    with path.open("rb") as source:
        for chunk in iter(lambda: source.read(1024 * 1024), b""):
            hasher.update(chunk)
    digest = hasher.hexdigest()
    if digest != attachment["sha256"] or path.stat().st_size != attachment["size"]:
        raise RuntimeError(f"첨부파일 SHA-256 또는 크기가 일치하지 않습니다: {path}")
    return path


def verified_attachment(version_dir: Path, attachment: dict[str, Any]) -> tuple[Path, bytes]:
    path = _stored_attachment_path(version_dir, attachment)
    content = path.read_bytes()
    if hashlib.sha256(content).hexdigest() != attachment["sha256"] or len(content) != attachment["size"]:
        raise RuntimeError(f"첨부파일 SHA-256 또는 크기가 일치하지 않습니다: {path}")
    return path, content
