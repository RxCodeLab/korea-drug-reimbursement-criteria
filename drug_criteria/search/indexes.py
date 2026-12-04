from __future__ import annotations

import collections
import hashlib
import json
import re
import shutil
from dataclasses import dataclass
from pathlib import Path

from drug_criteria.infra.common import validate_mfds_source
from drug_criteria.contracts.criteria_constants import MAX_BODY_CHARS
from drug_criteria.contracts.criterion_text import criterion_text
from drug_criteria.site.data import annex_page_path, ingredient_parts, withdrawal_label
from drug_criteria.parsing.tables import browser_table_views


BRAND_ALIASES = 3
# Fields of an MFDS product row, in order. The index is written column by column (encode_mfds_index).
MFDS_INDEX_FIELDS = (
    "item_seq", "item_name", "entp_name", "main_item_ingr", "main_item_ingr_eng",
    "permit_date", "revision_count", "content_key", "withdrawn", "detail_version",
)
# Low-cardinality columns hold integer ids into "dicts".
MFDS_INDEX_DICT_FIELDS = ("entp_name", "main_item_ingr", "main_item_ingr_eng", "permit_date", "withdrawn")
# Product search downloads only the blocks that can match a term (productResults in assets/search-core.js).
# Rows are clustered by ingredient so one drug's products share a few blocks.
MFDS_BLOCK_ROWS = 128
# Must equal GRAM_BUCKETS in assets/search-core.js.
MFDS_GRAM_BUCKETS = 256
MFDS_GRAM = re.compile(r"[0-9a-z²³¹¼-¾à-öø-ɏα-ωℓⅰ-ⅿ①-⑳ㄱ-ㆎ一-鿿가-힣]{2}")
MFDS_SHARD_FORMAT_VERSION = 1
PRODUCT_FIELDS = ("item_seq", "item_name", "main_item_ingr", "main_item_ingr_eng", "permit_date", "status", "cancel_date")
# HTML tags or unresolved entities left in ee_text by normalize_ee before v3.
EE_MARKUP_LEFTOVER = re.compile(r"<[a-zA-Z/][^>]*>|&[a-zA-Z#][a-zA-Z0-9]*;")


@dataclass(frozen=True)
class MfdsLayout:
    block_rows: int = MFDS_BLOCK_ROWS
    gram_buckets: int = MFDS_GRAM_BUCKETS
    gram: re.Pattern = MFDS_GRAM
    shard_format_version: int = MFDS_SHARD_FORMAT_VERSION


def name_aliases(names: dict | None) -> str:
    """Extra search text for a criterion from selected permit names.

    The ingredient on the first line and the brands, comma-separated, on the second; the search page
    shows them under the title.
    """
    if not names:
        return ""
    return "\n".join([names["ingredient"], ", ".join(brand for brand, _ in names["brands"][:BRAND_ALIASES])]).strip()


def build_index(documents: list[dict], names: dict[str, dict] | None = None, *,
                class_headings: dict[str, str] | None = None) -> list[dict]:
    names = names or {}
    class_headings = class_headings or {}
    records: list[dict] = []
    for document in documents:
        version = document["version"]
        attachments = {a["ordinal"]: a for a in document["attachments"]}
        for entry in document["entries"]:
            source = attachments[entry["attachment_ordinal"]]
            entry = criterion_text(entry, source)
            source_body = entry.get("source_body", entry["body"])
            class_no = entry["class_no"]
            body = source_body[:MAX_BODY_CHARS] if class_no else source_body
            table_views = browser_table_views(body, entry.get("tables", ()), entry["title"])
            class_header = entry["class_header"]
            if class_header.strip() == f"[{class_no}]":
                class_header = class_headings.get(class_no, class_header)
            records.append({
                "key": entry["block_identity"],
                "title": entry["title"],
                "body": body,
                **({"table_views": table_views} if table_views else {}),
                **({"annex_path": annex_page_path(entry)} if not class_no and entry.get("tables") else {}),
                "truncated": len(source_body) > len(body),
                "action": entry["action"],
                "class_no": class_no,
                "class_header": class_header,
                "effective_date": version["시행일자"],
                "notice_number": version["발령번호"],
                "sequence": version["행정규칙일련번호"],
                "source_name": source["original_name"],
                "source_sha256": source["sha256"],
                "role": "" if entry["class_no"] else source["role"],
                "ordinal": source["ordinal"],
                **({"hira_url": source["hira_url"]} if "hira_url" in source else {}),
            })
            aliases = name_aliases(names.get(entry["block_identity"])) if entry["class_no"] else ""
            if aliases:
                records[-1]["aliases"] = aliases
    return sorted(records, key=lambda r: (r["key"], r["effective_date"], r["sequence"], r["source_sha256"]))


# Fields the search page reads. Hashes and the other bookkeeping fields stay in the SQLite snapshot.
CRITERIA_INDEX_FIELDS = ("key", "title", "body", "action", "class_header", "effective_date", "notice_number",
                         "sequence", "source_name", "aliases", "hira_url", "table_views")
DOCUMENT_INDEX_FIELDS = ("title", "body", "role", "ordinal", "effective_date", "notice_number", "sequence",
                         "table_views", "annex_path")


def browser_record(record: dict, fields: tuple[str, ...]) -> dict:
    slim = {field: record[field] for field in fields if field in record}
    if record["truncated"]:
        slim["truncated"] = True
    return slim


def _compact_json(value: object) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")) + "\n"


def has_clean_current_text(record: dict) -> bool:
    """Every collected item is published unless its current text still has pre-v3 markup."""
    revisions = record.get("revisions") or []
    if not revisions:
        return False
    return not EE_MARKUP_LEFTOVER.search(str(revisions[0].get("ee_text") or ""))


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
    """Same formula as gramBucket in assets/search-core.js."""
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
    order = sorted(range(len(rows)), key=lambda r: (rows[r][3], r))
    grams: list[dict[str, set[int]]] = [collections.defaultdict(set) for _ in range(layout.gram_buckets)]
    (output / "blocks").mkdir()
    for block, start in enumerate(range(0, len(order), layout.block_rows)):
        ids = order[start:start + layout.block_rows]
        payload = {"build": build, "row": ids,
                   **{field: [encoded[field][r] for r in ids]
                      for field in ("item_seq", "item_name", "revision_count", "content_group", "detail_version")},
                   **{field: [rows[r][MFDS_INDEX_FIELDS.index(field)] for r in ids] for field in MFDS_INDEX_DICT_FIELDS}}
        (output / "blocks" / f"{block}.json").write_text(_compact_json(payload), encoding="utf-8")
        for r in ids:
            for text in row_texts(rows[r]):
                for i in range(len(text) - 1):
                    gram = text[i:i + 2]
                    if layout.gram.fullmatch(gram):
                        grams[gram_bucket(gram, layout.gram_buckets)][gram].add(block)
    (output / "grams").mkdir()
    for bucket, table in enumerate(grams):
        payload = {"build": build, "grams": {gram: sorted(blocks) for gram, blocks in table.items()}}
        (output / "grams" / f"{bucket}.json").write_text(_compact_json(payload), encoding="utf-8")


def write_mfds_indexes(output, rows: list[list[object]], layout: MfdsLayout) -> str:
    """Full index plus search shards; returns the build id."""
    encoded = encode_mfds_index(rows)
    build = mfds_build_id(encoded, layout)
    (output / "search-index.json").write_text(_compact_json({**encoded, "build": build}), encoding="utf-8")
    write_mfds_shards(output, rows, encoded, build, layout)
    return build


MFDS_PUBLIC_ITEM_FIELDS = (
    "schema_version", "complete", "item_seq", "item_name", "entp_name", "permit_date",
    "cancel_date", "status", "main_item_ingr", "main_item_ingr_eng", "edi_code", "atc_code",
    "source_url", "history_fetched_at",
)
MFDS_PUBLIC_REVISION_FIELDS = (
    "revision_id", "content_sha256", "ee_text", "ee_doc_id", "first_observed_at",
    "last_observed_at", "normalizer_version", "official_revision_date",
)


def iter_mfds_records(items: Path):
    for path in sorted(items.glob("*.json")):
        record = json.loads(path.read_text(encoding="utf-8"))
        if record.get("complete") is not True:
            raise RuntimeError(f"incomplete MFDS item: {path}")
        if has_clean_current_text(record):
            validate_mfds_source(record)
            yield path, record


def product_summary(record: dict) -> dict:
    return {key: record.get(key) or "" for key in PRODUCT_FIELDS}


def build_mfds_public(public: Path, items: Path, products: list[dict] | None = None, *,
                      layout: MfdsLayout) -> tuple[list[list[object]], str]:
    """Writes the MFDS search index and per-item JSON, regardless of reimbursement status.

    Returns the index rows and the build id. When given, products receives a summary of every published
    item for criteria_names().
    """
    rows: list[list[object]] = []
    output = public / "mfds"
    items_dir = output / "items"
    if output.exists():
        shutil.rmtree(output)
    output.mkdir(parents=True)
    if not items.is_dir():
        return rows, write_mfds_indexes(output, rows, layout)
    items_dir.mkdir()
    for path, record in iter_mfds_records(items):
        revisions = record.get("revisions") or []
        published = {field: record[field] for field in MFDS_PUBLIC_ITEM_FIELDS if field in record}
        if "revisions" in record:
            published["revisions"] = [
                {field: revision[field] for field in MFDS_PUBLIC_REVISION_FIELDS if field in revision}
                for revision in revisions
            ]
        detail_version = hashlib.sha256(_compact_json(published).encode("utf-8")).hexdigest()[:16]
        rows.append([
            record["item_seq"],
            record["item_name"],
            record["entp_name"],
            # Ingredient codes ([M258339]) are not shown or searched.
            "|".join(ingredient_parts(record["main_item_ingr"])),
            record.get("main_item_ingr_eng", ""),
            record["permit_date"],
            len(revisions),
            revisions[0]["content_sha256"] if revisions else "",
            withdrawal_label(record),
            detail_version,
        ])
        if products is not None:
            products.append(product_summary(record))
        (items_dir / path.name).write_text(_compact_json({**published, "detail_version": detail_version}), encoding="utf-8")
    rows.sort(key=lambda r: (r[1], r[0]))
    return rows, write_mfds_indexes(output, rows, layout)


def write_search_indexes(public: Path, index: list[dict]) -> None:
    # Criteria load first; notices and attachments are fetched after them (assets/search-ui/documents.js).
    criteria_rows = [browser_record(row, CRITERIA_INDEX_FIELDS) for row in index if row["class_no"]]
    document_rows = [browser_record(row, DOCUMENT_INDEX_FIELDS) for row in index if not row["class_no"]]
    (public / "search-index.json").write_text(_compact_json(criteria_rows), encoding="utf-8")
    (public / "documents-index.json").write_text(_compact_json(document_rows), encoding="utf-8")
