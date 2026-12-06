from __future__ import annotations

import collections
import hashlib
import json
import re
import shutil
from dataclasses import dataclass
from pathlib import Path

from drug_criteria.contracts.product_names import ingredient_parts
from drug_criteria.search.names import withdrawal_label


MFDS_INDEX_FIELDS = (
    "item_seq", "item_name", "entp_name", "main_item_ingr", "main_item_ingr_eng",
    "permit_date", "revision_count", "content_key", "withdrawn", "detail_version",
)
MFDS_INDEX_DICT_FIELDS = ("entp_name", "main_item_ingr", "main_item_ingr_eng", "permit_date", "withdrawn")
MFDS_BLOCK_ROWS = 128
MFDS_GRAM_BUCKETS = 256
MFDS_GRAM = re.compile(r"[0-9a-z²³¹¼-¾à-öø-ɏα-ωℓⅰ-ⅿ①-⑳ㄱ-ㆎ一-鿿가-힣]{2}")
MFDS_SHARD_FORMAT_VERSION = 1
PRODUCT_FIELDS = ("item_seq", "item_name", "main_item_ingr", "main_item_ingr_eng", "permit_date", "status", "cancel_date")


@dataclass(frozen=True)
class MfdsLayout:
    block_rows: int
    gram_buckets: int
    gram: re.Pattern
    shard_format_version: int


def mfds_layout() -> MfdsLayout:
    return MfdsLayout(MFDS_BLOCK_ROWS, MFDS_GRAM_BUCKETS, MFDS_GRAM, MFDS_SHARD_FORMAT_VERSION)


def _compact_json(value: object) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")) + "\n"


def encode_mfds_index(rows: list[list[object]]) -> dict:
    """Column-oriented index: one array per field, which compresses better than rows.

    Product numbers become integers, and each current-indication hash becomes a small group id
    (the browser only compares them).
    """
    columns: dict[str, list[object]] = {field: [row[i] for row in rows] for i, field in enumerate(MFDS_INDEX_FIELDS)}
    dicts: dict[str, list[object]] = {}
    for field in MFDS_INDEX_DICT_FIELDS:
        ids: dict[object, int] = {}
        columns[field] = [ids.setdefault(value, len(ids)) for value in columns[field]]
        dicts[field] = list(ids)
    groups: dict[object, int] = {}
    columns["content_group"] = [groups.setdefault(value, len(groups)) for value in columns.pop("content_key")]
    columns["item_seq"] = [int(value) for value in columns["item_seq"]]
    return {**columns, "dicts": dicts}


def gram_bucket(gram: str, buckets: int = MFDS_GRAM_BUCKETS) -> int:
    """Same formula as gramBucket in drug_criteria/site/assets/search-core.js."""
    return (ord(gram[0]) * 65599 + ord(gram[1])) % buckets


def row_texts(row: list[object]) -> list[str]:
    """The lowercased texts matchMfds searches: product name, ingredients, English ingredients, maker."""
    return [str(row[1]).lower(), str(row[3]).lower(), str(row[4]).lower(), str(row[2]).lower()]


def mfds_build_id(encoded: dict, settings: MfdsLayout) -> str:
    layout = {
        "block_rows": settings.block_rows,
        "gram_buckets": settings.gram_buckets,
        "gram_pattern": settings.gram.pattern,
        "gram_flags": settings.gram.flags,
        "shard_format_version": settings.shard_format_version,
    }
    return hashlib.sha256(_compact_json({"layout": layout, "index": encoded}).encode("utf-8")).hexdigest()[:12]


def write_mfds_shards(output, rows: list[list[object]], encoded: dict, build: str, layout: MfdsLayout) -> None:
    """Blocks of product rows plus, per two-character fragment, the blocks that contain it.

    Every block holding a term holds all of the term's fragments, so the blocks listed for all of them
    are a complete candidate set. Only fragments of letters and digits are listed; punctuation and spaces
    are not searched for. Each file carries the build id so the browser never mixes builds.
    """
    (output / "blocks").mkdir()
    (output / "grams").mkdir()
    for path, content in mfds_shards(rows, encoded, build, layout):
        (output / path).write_bytes(content)


def mfds_shards(rows, encoded, build, layout):
    order = sorted(range(len(rows)), key=lambda r: (rows[r][3], r))
    grams: list[dict[str, set[int]]] = [collections.defaultdict(set) for _ in range(layout.gram_buckets)]
    for block, start in enumerate(range(0, len(order), layout.block_rows)):
        ids = order[start:start + layout.block_rows]
        payload = {"build": build, "row": ids,
                   **{field: [encoded[field][r] for r in ids]
                      for field in ("item_seq", "item_name", "revision_count", "content_group", "detail_version")},
                   **{field: [rows[r][MFDS_INDEX_FIELDS.index(field)] for r in ids] for field in MFDS_INDEX_DICT_FIELDS}}
        yield f"blocks/{block}.json", _compact_json(payload).encode()
        for r in ids:
            for text in row_texts(rows[r]):
                for i in range(len(text) - 1):
                    gram = text[i:i + 2]
                    if layout.gram.fullmatch(gram):
                        grams[gram_bucket(gram, layout.gram_buckets)][gram].add(block)
    for bucket, table in enumerate(grams):
        payload = {"build": build, "grams": {gram: sorted(blocks) for gram, blocks in table.items()}}
        yield f"grams/{bucket}.json", _compact_json(payload).encode()


def write_mfds_indexes(output, rows: list[list[object]], layout: MfdsLayout | None = None) -> str:
    """Full index plus search shards; returns the build id."""
    layout = layout or mfds_layout()
    encoded, build, content = mfds_index(rows, layout)
    (output / "search-index.json").write_bytes(content)
    write_mfds_shards(output, rows, encoded, build, layout)
    return build


def mfds_index(rows, layout):
    encoded = encode_mfds_index(rows)
    build = mfds_build_id(encoded, layout)
    return encoded, build, _compact_json({**encoded, "build": build}).encode()


def product_summary(record: dict) -> dict:
    return {key: record.get(key) or "" for key in PRODUCT_FIELDS}


def build_mfds_public(public: Path, items: tuple[tuple[str, dict], ...] | None) -> tuple[list[list[object]], str]:
    """Writes the MFDS search index and per-item JSON, regardless of reimbursement status.

    Returns the index rows and the build id.
    """
    layout = mfds_layout()
    output = public / "mfds"
    items_dir = output / "items"
    if output.exists():
        shutil.rmtree(output)
    output.mkdir(parents=True)
    if items is not None:
        items_dir.mkdir()
    rows = mfds_item_rows(items, lambda path, content: (output / path).write_bytes(content))
    return rows, write_mfds_indexes(output, rows, layout)


def mfds_item_rows(items, emit):
    rows = []
    for filename, record in items or ():
        revisions = record.get("revisions") or []
        detail_version = hashlib.sha256(_compact_json(record).encode("utf-8")).hexdigest()[:16]
        rows.append([
            record["item_seq"],
            record["item_name"],
            record["entp_name"],
            "|".join(ingredient_parts(record["main_item_ingr"])),
            record.get("main_item_ingr_eng", ""),
            record["permit_date"],
            len(revisions),
            revisions[0]["content_sha256"] if revisions else "",
            withdrawal_label(record),
            detail_version,
        ])
        emit(f"items/{filename}", _compact_json({**record, "detail_version": detail_version}).encode())
    rows.sort(key=lambda r: (r[1], r[0]))
    return rows
