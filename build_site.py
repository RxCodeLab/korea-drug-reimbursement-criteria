from __future__ import annotations

import collections
import fcntl
import hashlib
import json
import os
import re
import shutil
import tempfile
import unicodedata
from pathlib import Path
from urllib.parse import quote, unquote, urlsplit, urlunsplit

from html import escape as html_escape

import mfds_match
from class_names import CLASS_NAMES_PATH, resolve_class_headings
from common import BASE, DATA, validate_mfds_source
from fetch_mfds import CLASS_HEADER, FORM_SUFFIX, term_groups_from_titles
from search import ACTION_LABELS, ROLE_ORDER
from tables import body_views, browser_table_views, cells_in_prose, human_view, walk_tables

ASSETS = BASE / "assets"
# Static files deployed as-is (e.g. search-engine verification files).
SITE_FILES = BASE / "site"
NORMALIZED = DATA / "normalized"
MFDS_ITEMS = DATA / "mfds" / "items"
COLLECTION_STATUS_PATH = DATA / "collection.json"
PUBLIC = BASE / "public"
SITE_URL = "https://rxcodelab.github.io/korea-drug-reimbursement-criteria/"
SITE_NAME = "약제 급여기준 변경 이력 검색"
REPO_URL = "https://github.com/RxCodeLab/korea-drug-reimbursement-criteria"
DB_DOWNLOAD_URL = REPO_URL + "/releases/latest/download/criteria.db"
OG_IMAGE = "og.png"
FOOTER_LABEL_PLACEHOLDER = "__FOOTER_LABEL__"
MAX_BODY_CHARS = 50_000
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


def load_normalized() -> list[dict]:
    if not NORMALIZED.is_dir():
        return []
    documents = []
    for path in sorted(NORMALIZED.glob("*.json")):
        document = json.loads(path.read_text(encoding="utf-8"))
        if document.get("complete") is not True:
            raise RuntimeError(f"incomplete normalized document: {path}")
        documents.append(document)
    return documents




def annex_page_path(entry: dict) -> str:
    identifier = hashlib.sha256(entry["block_identity"].encode()).hexdigest()[:16]
    return f"criteria/annex-{identifier}.html"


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
            source_body = entry.get("source_body", entry["body"])
            body = source_body[:MAX_BODY_CHARS]
            table_views = browser_table_views(body, entry.get("tables", ()), entry["title"])
            class_no = entry["class_no"]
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


def gram_bucket(gram: str) -> int:
    """Same formula as gramBucket in assets/search-core.js."""
    return (ord(gram[0]) * 65599 + ord(gram[1])) % MFDS_GRAM_BUCKETS


def row_texts(row: list[object]) -> list[str]:
    """The lowercased texts matchMfds searches: product name, ingredients, English ingredients, maker."""
    return [str(row[1]).lower(), str(row[3]).lower(), str(row[4]).lower(), str(row[2]).lower()]


def mfds_build_id(encoded: dict) -> str:
    layout = {
        "block_rows": MFDS_BLOCK_ROWS,
        "gram_buckets": MFDS_GRAM_BUCKETS,
        "gram_pattern": MFDS_GRAM.pattern,
        "gram_flags": MFDS_GRAM.flags,
        "shard_format_version": MFDS_SHARD_FORMAT_VERSION,
    }
    return hashlib.sha256(_compact_json({"layout": layout, "index": encoded}).encode("utf-8")).hexdigest()[:12]


def withdrawal_label(record: dict) -> str:
    """'2024-04-25 허가 취하' for products whose permit ended; empty while it is valid.

    The MFDS status is kept as written; '허가' says it is the permit that ended, so '유효기간만료' is not read
    as the drug's shelf life.
    """
    status = record.get("status") or ""
    if status in ("", "정상"):
        return ""
    # 폐업 is the company closing, not the permit.
    subject = "업체" if status == "폐업" else "허가"
    return f"{iso_date(str(record.get('cancel_date') or ''))} {subject} {status}".strip()


def write_mfds_shards(output, rows: list[list[object]], encoded: dict, build: str) -> None:
    """Blocks of product rows plus, per two-character fragment, the blocks that contain it.

    Every block holding a term holds all of the term's fragments, so the blocks listed for all of them
    are a complete candidate set. Only fragments of letters and digits are listed; punctuation and spaces
    are not searched for. Each file carries the build id so the browser never mixes builds.
    """
    order = sorted(range(len(rows)), key=lambda r: (rows[r][3], r))
    grams: list[dict[str, set[int]]] = [collections.defaultdict(set) for _ in range(MFDS_GRAM_BUCKETS)]
    (output / "blocks").mkdir()
    for block, start in enumerate(range(0, len(order), MFDS_BLOCK_ROWS)):
        ids = order[start:start + MFDS_BLOCK_ROWS]
        payload = {"build": build, "row": ids,
                   **{field: [encoded[field][r] for r in ids]
                      for field in ("item_seq", "item_name", "revision_count", "content_group", "detail_version")},
                   **{field: [rows[r][MFDS_INDEX_FIELDS.index(field)] for r in ids] for field in MFDS_INDEX_DICT_FIELDS}}
        (output / "blocks" / f"{block}.json").write_text(_compact_json(payload), encoding="utf-8")
        for r in ids:
            for text in row_texts(rows[r]):
                for i in range(len(text) - 1):
                    gram = text[i:i + 2]
                    if MFDS_GRAM.fullmatch(gram):
                        grams[gram_bucket(gram)][gram].add(block)
    (output / "grams").mkdir()
    for bucket, table in enumerate(grams):
        payload = {"build": build, "grams": {gram: sorted(blocks) for gram, blocks in table.items()}}
        (output / "grams" / f"{bucket}.json").write_text(_compact_json(payload), encoding="utf-8")


def write_mfds_indexes(output, rows: list[list[object]]) -> str:
    """Full index plus search shards; returns the build id."""
    encoded = encode_mfds_index(rows)
    build = mfds_build_id(encoded)
    (output / "search-index.json").write_text(_compact_json({**encoded, "build": build}), encoding="utf-8")
    write_mfds_shards(output, rows, encoded, build)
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


def build_mfds_public(products: list[dict] | None = None, *, public: Path | None = None) -> tuple[list[list[object]], str]:
    """Writes the MFDS search index and per-item JSON, regardless of reimbursement status.

    Returns the index rows and the build id. When given, products receives a summary of every published
    item for criteria_names().
    """
    rows: list[list[object]] = []
    output = (PUBLIC if public is None else public) / "mfds"
    items_dir = output / "items"
    if output.exists():
        shutil.rmtree(output)
    output.mkdir(parents=True)
    if not MFDS_ITEMS.is_dir():
        return rows, write_mfds_indexes(output, rows)
    items_dir.mkdir()
    for path in sorted(MFDS_ITEMS.glob("*.json")):
        record = json.loads(path.read_text(encoding="utf-8"))
        if record.get("complete") is not True:
            raise RuntimeError(f"incomplete MFDS item: {path}")
        if not has_clean_current_text(record):
            continue
        validate_mfds_source(record)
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
            products.append({key: record.get(key) or "" for key in PRODUCT_FIELDS})
        (items_dir / path.name).write_text(_compact_json({**published, "detail_version": detail_version}), encoding="utf-8")
    rows.sort(key=lambda r: (r[1], r[0]))
    return rows, write_mfds_indexes(output, rows)


PRODUCT_DOSE = re.compile(
    r"[0-9][0-9./]*(?:밀리그램|밀리그람|그램|그람|밀리리터|리터|마이크로그램|mg|㎎|㎍|ml|㎖|g|iu|%|만단위|단위).*$", re.I
)
INGREDIENT_CODE = re.compile(r"^\s*\[M\d+\]")
HANGUL = re.compile(r"[가-힣]")
TITLE_NAME_MAX = 20
BRANDS_SHOWN = 3
TRAILING_QUALIFIER = re.compile(r"\s*\([^()]*\)$")
# Korean salt and hydrate suffixes, with the English words that name them in a criterion title. A suffix is
# dropped (펙수프라잔염산염 -> 펙수프라잔) unless the English title names it too (Dimethyl fumarate keeps 푸마르산염).
KOREAN_SALT_SUFFIXES = {
    "프로판디올수화물": ("propanediol", "hydrate"), "반수화물": ("hydrate",), "일수화물": ("hydrate",),
    "이수화물": ("hydrate",), "삼수화물": ("hydrate",), "수화물": ("hydrate",), "무수물": ("anhydrous",),
    "황산수소염": ("sulfate", "bisulfate"), "염산염": ("hydrochloride", "hcl"), "황산염": ("sulfate", "sulphate"),
    "시트르산염": ("citrate",), "메실산염": ("mesylate", "mesilate"), "말레산염": ("maleate",),
    "푸마르산염": ("fumarate",), "타르타르산염": ("tartrate",), "베실산염": ("besylate", "besilate"),
    "숙신산염": ("succinate",), "아세트산염": ("acetate",), "브롬화물": ("bromide",), "인산염": ("phosphate",),
    "탄산염": ("carbonate",), "이나트륨": ("sodium",), "디나트륨": ("sodium",), "나트륨": ("sodium",),
    "칼륨": ("potassium",), "칼슘": ("calcium",), "마그네슘": ("magnesium",),
}
# Dosage-form words inside ingredient names (란소프라졸과립, 클래리트로마이신제피과립).
KOREAN_FORM_SUFFIXES = ("제피과립", "장용과립", "과립", "펠렛")
# A second ingredient is named only when it covers this share of the matched products; below it,
# it is a spelling variant (시클로스포린) or a stray match.
SECOND_INGREDIENT_SHARE = 0.25
STRIPPED_SUFFIXES = (*KOREAN_FORM_SUFFIXES, *sorted(KOREAN_SALT_SUFFIXES, key=len, reverse=True))
# Product-name markers for the dosage forms that criteria titles name.
FORM_MARKERS = {
    "주사제": re.compile(r"주"),
    "경구제": re.compile(r"정|캡슐|시럽|과립|현탁|내용액|산$|환$"),
    "흡입제": re.compile(r"흡입|레스피맷|엘립타|디스커스|에어로|헬러"),
    "점안제": re.compile(r"점안"),
    "외용제": re.compile(r"점안|크림|연고|겔|로션|외용|패취|패치|스프레이|액$"),
}


def ingredient_parts(raw: str) -> list[str]:
    """Same rule as ingredientParts in assets/search-core.js."""
    parts = (INGREDIENT_CODE.sub("", part).strip() for part in str(raw).split("|"))
    return list(dict.fromkeys(part for part in parts if part))


def brand_name(item_name: str) -> str:
    """Same rule as brandName in assets/search-core.js, without lowercasing."""
    return PRODUCT_DOSE.sub("", item_name.split("(", 1)[0]).strip()


def base_ingredient(label: str, english: str = "") -> str:
    """Ingredient name without qualifiers, dosage-form words, and salts the English title does not name."""
    english_words = set(re.findall(r"[a-z]+", english.casefold()))
    label = TRAILING_QUALIFIER.sub("", label).strip() or label
    label = label.removeprefix("미분화").replace(" ", "") or label
    stripped = True
    while stripped:
        stripped = False
        for suffix in STRIPPED_SUFFIXES:
            rest = label[:-len(suffix)]
            if (label.endswith(suffix) and len(rest) >= 3 and HANGUL.search(rest)
                    and not english_words & set(KOREAN_SALT_SUFFIXES.get(suffix, ()))):
                label, stripped = rest, True
                break
    # Hydrate counts left behind, e.g. 오데빅시바트1.5(수화물).
    return re.sub(r"(?<=[가-힣])[\d.]+$", "", label)


# Salt, hydrate and formulation words the search page drops from product ingredient names to group salt variants
# under one heading (productBase in assets/search-core.js). The criteria title salts plus words seen in product names.
PRODUCT_SUFFIXES = ("무수유당혼합물", "비스L-프롤린", "2L-프롤린", "L-프롤린", "포르메이트", "시트르산", "고체분산체",
                    "이토실산염", "토실산염", "브롬화수소산염", "아스파르트산염", "니코틴산염", "살리실산염", "히벤즈산염",
                    "마그네슘염", "나트륨염", "칼륨염", "칼슘염", "사수화물", "오수화물", "육수화물", "칠수화물", "팔수화물", "구수화물", "십수화물")
PRODUCT_STRIPPED = tuple(sorted({*STRIPPED_SUFFIXES, *PRODUCT_SUFFIXES}, key=lambda suffix: (-len(suffix), suffix)))


def korean_ingredient(labels: collections.Counter, english: str = "") -> str:
    """The base name covering most matched products (a shorter base covers its salt variants)."""
    bases: collections.Counter = collections.Counter()
    for label, count in labels.items():
        # Products with no recorded ingredient have an empty label; it must not win.
        if label and " + " not in label:
            bases[base_ingredient(label, english)] += count
    if not bases:
        return next((label for label, _ in labels.most_common() if label), "")
    support = {base: sum(count for other, count in bases.items() if other.startswith(base)) for base in bases}
    ranked = sorted(support, key=lambda base: (-support[base], len(base)))
    named = [ranked[0]]
    total = sum(bases.values())
    for base in ranked[1:]:
        if support[base] >= total * SECOND_INGREDIENT_SHARE and not any(base.startswith(n) for n in named):
            named.append(base)
    return " · ".join(named)


def title_form(title: str) -> str:
    return next((form for form in FORM_MARKERS if form in title_head(title)), "")


def criteria_names(groups: list[list[dict]], products: list[dict]) -> dict[str, dict]:
    """Korean ingredient and product names per criterion, from the MFDS items its title matches.

    Uses the same title-to-item matching as MFDS collection (fetch_mfds, mfds_match).
    """
    if not products:
        return {}
    index = mfds_match.build_index([
        {"ITEM_SEQ": item["item_seq"], "ITEM_NAME": item["item_name"], "MAIN_INGR_ENG": item["main_item_ingr_eng"]}
        for item in products
    ])
    by_seq = {item["item_seq"]: item for item in products}
    names: dict[str, dict] = {}
    for items in groups:
        newest = items[0]
        matching_title = newest.get("matching_title", newest["title"])
        terms = term_groups_from_titles([matching_title])
        # Titles listing several drugs, each with its own (품명 …), get no single Korean name.
        if not terms or matching_title.count("(품명") > 1:
            continue
        # matched is a set; sorted so hash-seed order never decides ties in the chosen names.
        matched = [by_seq[seq] for seq in sorted(mfds_match.match_terms(index, terms).matched) if seq in by_seq]
        form = title_form(matching_title)
        if form:
            matched = [item for item in matched if FORM_MARKERS[form].search(brand_name(item["item_name"]) or item["item_name"])] or matched
        if not matched:
            continue
        labels = collections.Counter(" + ".join(ingredient_parts(item["main_item_ingr"])) for item in matched)
        single = [item for item in matched if len(ingredient_parts(item["main_item_ingr"])) == 1] or matched
        # Earliest permit first, so the originator leads even when it has been withdrawn.
        statuses: dict[str, str] = {}
        for item in sorted(single, key=lambda item: (item["permit_date"] or "99999999", item["item_name"])):
            brand = brand_name(item["item_name"])
            if not brand:
                continue
            label = withdrawal_label(item)
            if brand not in statuses or not label:
                statuses[brand] = label
        # The originator is shown whatever its status; the rest only while marketed.
        ordered = list(statuses.items())
        brands = ordered[:1] + [(brand, state) for brand, state in ordered[1:] if not state]
        names[newest["identity"]] = {
            "ingredient": korean_ingredient(labels, title_head(matching_title)),
            "brands": brands[:BRANDS_SHOWN],
        }
    return names


def name_aliases(names: dict | None) -> str:
    """Extra search text for a criterion; only names that its page also shows.

    The ingredient on the first line and the brands, comma-separated, on the second; the search page
    shows them under the title.
    """
    if not names:
        return ""
    return "\n".join([names["ingredient"], ", ".join(brand for brand, _ in names["brands"])]).strip()


# Shared by the search page and the static criteria pages.
BASE_CSS = (
    ":root{--fg:#1d2433;--muted:#5b6575;--line:#d3d9e2;--control-line:#7b8595;--soft:#f3f5f8;--bg:#fff;--accent:#1b5fc1;"
    "--new:#16703a;--new-bg:#e2f3e7;--chg:#34507a;--chg-bg:#e6ecf5;--del:#a3261f;--del-bg:#fbe5e3;color-scheme:light}"
    "@media(prefers-color-scheme:dark){:root{--fg:#e4e8ef;--muted:#9ba5b5;--line:#343d4b;--control-line:#626e80;--soft:#1a2029;--bg:#11151b;"
    "--accent:#7eb0ff;--new:#8fdca7;--new-bg:#16321f;--chg:#b5c8e8;--chg-bg:#1f2a3b;--del:#ffaaa3;--del-bg:#3d1c1a;"
    "color-scheme:dark}}"
    'body{font-family:system-ui,"Apple SD Gothic Neo","Malgun Gothic",sans-serif;max-width:1000px;margin:0 auto;padding:2rem 1rem;'
    "font-size:1rem;line-height:1.55;color:var(--fg);background:var(--bg)}"
    "h1,h2,h3,summary{word-break:keep-all;overflow-wrap:anywhere;line-height:1.35}h1{font-size:clamp(1.4rem,5vw,1.9rem);margin:0 0 .4rem}"
    "a{color:var(--accent)}:focus-visible{outline:2px solid var(--accent);outline-offset:2px}[hidden]{display:none!important}"
    ".meta,.hint{color:var(--muted)}.notice-body{font-family:inherit;font-size:1rem;line-height:1.65;word-break:keep-all;"
    "white-space:pre-wrap;overflow-wrap:anywhere;background:var(--soft);padding:.75rem;border-radius:.25rem}"
    ".notice-paragraph-gap{display:block;white-space:normal;height:1lh}"
    ".notice-heading{font-weight:600}.revision-date,.revision-badges{display:inline-block;white-space:nowrap}"
    ".revision-badges .badge+.badge{margin-inline-start:.25rem}"
    ".badge{display:inline-block;padding:0 .5rem;border-radius:999px;font-size:.875rem;font-weight:600;line-height:1.5;color:var(--muted);background:var(--soft)}"
    '.badge[data-kind="신설"]{color:var(--new);background:var(--new-bg)}.badge[data-kind="변경"]{color:var(--chg);background:var(--chg-bg)}'
    '.badge[data-kind="삭제"]{color:var(--del);background:var(--del-bg)}.badge[data-kind="latest"]{color:var(--muted);background:var(--soft);margin-inline-start:.25rem}'
    ".notice-content{background:var(--soft);padding:.8rem;border-radius:4px;min-width:0;max-width:100%;box-sizing:border-box}"
    ".notice-content>.notice-body{padding:0;margin:0}"
    ".notice-table{margin:.65rem 0;scroll-margin-top:1rem;min-width:0}"
    ".table-scroll{overflow:auto;max-height:28rem;isolation:isolate;background:var(--bg);border:1px solid var(--line)}"
    ".table-scroll table{width:100%;border-collapse:separate;border-spacing:0;font-size:.875rem;line-height:1.5}"
    ".table-scroll caption{text-align:start;padding:.5rem .65rem;font-weight:600;background:var(--soft)}"
    ".table-scroll td,.table-scroll th{min-width:5rem;white-space:pre-wrap;overflow-wrap:anywhere;text-align:start;"
    "vertical-align:top;padding:.4rem .6rem;border-inline-end:1px solid var(--line);border-bottom:1px solid var(--line);"
    "background:var(--bg)}"
    ".table-scroll thead{position:sticky;top:0;z-index:2}"
    ".table-scroll th,.table-scroll [data-first]{background:var(--soft)}"
    ".table-scroll [data-first]{position:sticky;inset-inline-start:0;z-index:1}"
    ".table-scroll thead [data-first]{z-index:3}"
    ".table-check{color:var(--new);font-weight:700}"
    ".table-toggle>summary,.table-source>summary{cursor:pointer;padding:.3rem .2rem}"
    ".table-toggle[open] .table-to-list,.table-toggle:not([open]) .table-to-grid,.table-toggle[open]+.table-scroll{display:none}"
    "footer{margin-top:2rem;padding-top:.8rem;border-top:1px solid var(--line);color:var(--muted);font-size:.875rem;line-height:1.5}"
)


HTML = r'''<!doctype html>
<html lang="ko"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>약제 급여기준 변경 이력 검색 - 건강보험 약제 급여기준·식약처 허가사항 조회</title>
__HEAD_META__
<style>
__BASE_CSS__
h1{font-size:1.125rem;font-weight:600;line-height:1.4;margin:0 0 .5rem}
#q{width:100%;min-height:52px;box-sizing:border-box;padding:.5rem .8rem;font:inherit;font-size:1.25rem;font-weight:600;line-height:1.35;color:var(--fg);background:var(--bg);border:1px solid var(--muted);border-radius:.375rem}
#q:focus{border-color:var(--accent)}#q::placeholder{color:var(--muted);opacity:1}
.has-results h1,.has-results .scope,.has-results #query-help{font-size:.875rem;font-weight:400;line-height:1.5;color:var(--muted)}
.has-results #q{font-size:1.125rem;line-height:1.4}
#result-counts{display:flex;flex-wrap:wrap;gap:0 .5rem;margin:.5rem 0 0;font-size:1rem;line-height:1.5}#result-counts:empty{display:none}
@media(width > 600px){.bar{position:sticky;top:0;z-index:1;background:var(--bg);padding:0 0 .1rem}}
@media(max-width:600px){.bar{display:contents}.bar-input{position:sticky;top:0;z-index:1;background:var(--bg);padding:0 0 .1rem}}
#result-counts a{text-decoration:underline}
#result-counts .documents-shortcut{color:var(--muted);font-size:.875rem;font-weight:400}
#status,.item-status{font-size:.875rem;line-height:1.5}#status>p,.item-status{margin:.25rem 0 0}
#status a[href="#recovery-mfds"]{color:inherit}
.search-failure{display:grid;justify-items:start;gap:.5rem;margin:1rem 0 0;font-size:1rem;line-height:1.5;color:var(--fg)}
.search-failure h2{font-size:1.125rem;font-weight:600;line-height:1.4;margin:0}
#search-recovery .search-failure{padding:.75rem;background:var(--soft);border-radius:.25rem}
#search-recovery .search-failure h2{font-size:1.25rem;font-weight:700;line-height:1.35}
.failure-source{display:grid;justify-items:start;gap:.5rem}.failure-source p{margin:0}
#section-recovery .search-failure{margin-top:2rem}
.scope,#query-help{margin:.5rem 0 0;font-size:1rem;line-height:1.5;color:var(--fg)}
.has-results #search-guidance{margin-top:2rem}
.has-results .scope{margin-top:0}
#query-help span{white-space:nowrap}
.intro{margin:.5rem 0 0}.examples{display:flex;flex-wrap:wrap;gap:.5rem;align-items:center;margin:0}
.retry{font:inherit;font-weight:600;color:var(--accent);background:var(--bg);border:1px solid var(--control-line);border-radius:.375rem;padding:.2rem .55rem;cursor:pointer}
.examples button{font:inherit;color:var(--fg);background:var(--soft);border:1px solid var(--line);border-radius:999px;padding:.3rem .9rem;cursor:pointer}
#results>.block{margin:2rem 0 0}
#results :is(.block,.criterion,.product,h2,h3,h4,summary,[tabindex]),#section-recovery .search-failure{scroll-margin-top:var(--search-scroll-margin)}
.block>h2,.related>summary>h2{font-size:1.125rem;font-weight:600;line-height:1.4;margin:0}.block>h2{margin-bottom:.5rem}
.criterion,.mfds,.related{word-break:keep-all;overflow-wrap:anywhere}
.criterion>h3,.product>summary h4{font-size:1.25rem;font-weight:700;line-height:1.35;margin:0}
.criterion>.meta,.mfds>.meta,.group-meta,.attachment,.document-scope{margin:.25rem 0 0;font-size:.875rem;line-height:1.5}
.criterion-revision,.criterion>.older{margin-top:1rem}
.revision{display:flex;flex-wrap:wrap;align-items:baseline;gap:.25rem;font-size:1.125rem;font-weight:600;line-height:1.4;margin:0}
.revision-badges:empty{display:none}
.recent-revision{font-size:inherit}
.revision-source,.group-source{margin:.25rem 0 0;font-size:1.125rem;font-weight:600;line-height:1.4;overflow-wrap:anywhere}
.criterion .revision-source .source-label{color:var(--muted);font-size:.875rem;font-weight:400}
.criterion-revision>.rev{margin-top:.5rem}
.criterion-revision.is-primary>.rev:not([open])>summary{font-size:1.25rem;font-weight:700;line-height:1.35;color:var(--accent)}
.criterion-revision.is-primary>.rev[open]>summary{color:var(--muted)}
.older>.criterion-revision,.product .older>.rev{margin-inline-start:.5rem}
.older>.criterion-revision,.product .older>.rev,.notice>.rev{margin-top:.5rem}
.criterion+.criterion,#sec-mfds>.product+.product,.older>.criterion-revision+.criterion-revision,
.product .older>.rev+.rev,.notice>.rev+.rev{border-top:1px solid var(--line);padding-top:1rem;margin-top:1rem}
#sec-mfds>h3{font-size:1.125rem;font-weight:600;line-height:1.4;margin:1.5rem 0 .5rem}
.group-meta{margin:0}.group-source{display:inline-block}
@media(width > 600px){.group-source::before{content:"· "}}
.notice>details h4,.product .older h5{font-size:1rem;font-weight:600;line-height:1.5;margin:0}
.product-info,.history-source{display:block;margin:.25rem 0 0;color:var(--muted);font-size:.875rem;font-weight:400;line-height:1.5}
.product-status,.badge[data-kind="삭제"]{font-size:1rem;font-weight:600;line-height:1.5}
.product-status{display:block;margin:.25rem 0 0}
.product{--product-indent:1rem}.product>summary{padding-inline-start:var(--product-indent)}.product-content{margin:.5rem 0 0 var(--product-indent)}
.group-members,.product .current,.product-content .older{margin-top:1rem}
.product .current>.revision{display:block}
.revision-date-end{white-space:nowrap}
.group-members ul{margin:.25rem 0;padding-inline-start:1.2rem;color:var(--muted);font-size:.875rem;line-height:1.5}
.ee{font-size:1rem;white-space:pre-line;word-break:keep-all;overflow-wrap:break-word;line-height:1.65;margin:.5rem 0 0;padding:.75rem;background:var(--soft);border-radius:.25rem}
.product .older>p{margin:.25rem 0 0;font-size:.875rem;line-height:1.5}
summary{cursor:pointer;font-size:1rem;font-weight:600;line-height:1.5;display:block;position:relative;padding-inline-start:1rem;box-sizing:border-box}
summary::-webkit-details-marker{display:none}
summary::before{content:"";position:absolute;inset-inline-start:.05rem;top:calc(var(--summary-padding,0px) + .42em);width:.38em;height:.38em;border:solid currentColor;border-width:0 1.5px 1.5px 0;transform:rotate(-45deg)}
details[open]>summary::before{transform:rotate(45deg)}
.notice-body{margin:.5rem 0}.notice>.rev{margin-inline-start:.75rem}
.document-scope{margin-top:.5rem}
.related>.notice{margin-top:1rem}.related>.notice+.notice{margin-top:1.5rem}
.related>summary h2 span{white-space:nowrap}
.related.documents-only>summary h2{font-size:1.25rem;font-weight:700;line-height:1.35}
.related.documents-only>summary{color:var(--accent)}
.related.documents-only[open]>summary,.related.documents-only[open]>summary .hide-body{color:var(--muted)}
.related.documents-only[open]>summary h2{color:var(--fg)}
.related.documents-only[open]>summary .hide-body{font-size:1rem;font-weight:600}
.rev:not([open])>summary .hide-body,.rev[open]>summary .show-body,
.related:not([open])>summary .hide-body,.related[open]>summary .show-body{display:none}
.empty{margin:2rem 0;color:var(--fg)}.empty h2{font-size:1.25rem;font-weight:700;margin:0 0 .5rem}.empty p{font-size:1rem;margin:0 0 .5rem}
.empty .retry{min-height:44px;font-size:1.25rem;font-weight:700;line-height:1.35}
.more{display:block;width:auto;max-width:100%;margin:.75rem 0 0;padding:.6rem .75rem;font:inherit;font-weight:600;color:var(--fg);background:var(--bg);border:1px solid var(--control-line);border-radius:.375rem;cursor:pointer}
.more:hover,.examples button:hover{border-color:var(--muted)}
.catalog{margin-top:2rem}.catalog>summary h2{font-size:1rem;font-weight:600;line-height:1.5;margin:0}
.has-results #search-guidance+.catalog{margin-top:.5rem}
.catalog h3{font-size:1rem;font-weight:600;margin:1rem 0 .25rem}.catalog ul{columns:2;margin:.25rem 0;padding-inline-start:1.2rem}
#catalog-stats{font-size:.875rem;line-height:1.5;margin:.25rem 0 0}#catalog-stats:empty{display:none}
@media(prefers-color-scheme:dark){.examples button{border-color:var(--control-line)}}
@media(max-width:600px){
  #result-counts a,#status a[href="#recovery-mfds"]{display:inline-flex;align-items:center;min-height:44px}
  .revision-source a,.group-source a,.search-failure a,.rev>a,.catalog li a,footer a{display:inline-flex;align-items:center;min-height:44px;box-sizing:border-box}
  .group-source{display:block}
  summary{min-height:44px;--summary-padding:.6rem;padding-block:var(--summary-padding)}
  .retry,.examples button,.more{min-height:44px}
  .product{--product-indent:16px}.product>summary::before{inset-inline-start:2px}
  .catalog ul{columns:1}
}
</style></head><body>
<h1>약제 급여기준 변경 이력 검색</h1>
<div class="bar"><div class="bar-input" role="search" aria-label="약제 급여기준 검색"><input id="q" type="search" autocomplete="off" placeholder="성분명·제품명·시행일" aria-label="검색어" aria-describedby="query-help" enterkeyhint="search"></div><p id="result-counts" class="meta" role="status"></p></div>
<div id="search-guidance">
<p class="scope">보건복지부 고시·심평원 보험인정기준과 식약처 허가사항을 찾습니다.</p>
<p id="query-help">입력한 문구가 포함된 결과를 바로 표시합니다. 시행일은 <span>YYYY-MM-DD</span>로 입력하세요.</p>
</div>
__INTRO__
<div id="search-recovery" aria-live="polite"></div>
<main><div id="status" class="meta" aria-live="polite"><p>급여기준 검색 자료를 불러오는 중…</p></div>
<div id="results"></div><div id="section-recovery"></div></main>
__DRUG_CATALOG__<p id="catalog-stats" class="meta"></p>
<footer>__FOOTER_LABEL__<a href="https://github.com/RxCodeLab/korea-drug-reimbursement-criteria">데이터 수집·검증 과정 보기</a></footer>
<script>
__SEARCH_JS__
</script></body></html>'''


def latest_notice_label(documents: list[dict]) -> str:
    latest = ("", "")
    for document in documents:
        version = document.get("version") or {}
        key = (str(version.get("발령일자") or ""), str(version.get("발령번호") or ""))
        if key[0] > latest[0]:
            latest = key
    if not latest[0]:
        return ""
    date = f"{latest[0][:4]}-{latest[0][4:6]}-{latest[0][6:8]}"
    return f"수록 고시 중 최근 발령일: {html_escape(date)} · "


def last_success_label() -> str:
    """Last successful collection date only; never expose failures or attempts."""
    if not COLLECTION_STATUS_PATH.is_file():
        return ""
    try:
        status = json.loads(COLLECTION_STATUS_PATH.read_text(encoding="utf-8"))
        raw_date = str(status["last_success_date"])
    except (ValueError, KeyError, TypeError, json.JSONDecodeError):
        raise RuntimeError(f"malformed {COLLECTION_STATUS_PATH}") from None
    if not raw_date:
        return ""
    date = f"{raw_date[:4]}-{raw_date[4:6]}-{raw_date[6:8]}"
    return f"마지막 수집 성공: {html_escape(date)} · "


SLUG_STRIP = re.compile("[^0-9a-z가-힣]+")


def slugify(title: str) -> str:
    slug = SLUG_STRIP.sub("-", title.casefold()).strip("-")
    return slug[:80].rstrip("-") or "criteria"


def identity_slug(block_identity: str) -> str:
    """Slug from block_identity, so URLs survive title changes.

    NFKC keeps identities differing only by Roman numerals (Ⅷ/Ⅸ) from collapsing into one slug.
    """
    return slugify(unicodedata.normalize("NFKC", block_identity).replace("[", "").replace("]", "-"))


def page_slugs(identities: list[str]) -> dict[str, str]:
    """Colliding slugs all get a hash suffix, so URLs do not depend on ordering."""
    base = {identity: identity_slug(identity) for identity in identities}
    counts: dict[str, int] = {}
    for slug in base.values():
        counts[slug] = counts.get(slug, 0) + 1
    return {
        identity: slug if counts[slug] == 1 else f"{slug}-{hashlib.sha256(identity.encode('utf-8')).hexdigest()[:6]}"
        for identity, slug in base.items()
    }


def criteria_groups(documents: list[dict]) -> list[list[dict]]:
    groups: dict[str, list[dict]] = {}
    for document in documents:
        version = document["version"]
        for entry in document["entries"]:
            if not entry["class_no"]:
                continue
            groups.setdefault(entry["block_identity"], []).append({
                "identity": entry["block_identity"],
                "title": entry["title"],
                "class_no": entry["class_no"],
                **({"matching_title": entry["matching_title"]} if "matching_title" in entry else {}),
                "class_header": entry["class_header"],
                "action": entry["action"],
                "body": entry["body"],
                **({"tables": entry["tables"]} if entry.get("tables") else {}),
                "effective_date": version["시행일자"],
                "notice_date": str(version.get("발령일자") or ""),
                "notice_number": version["발령번호"],
                "sequence": version["행정규칙일련번호"],
                **({"hira_url": entry["hira_url"]} if "hira_url" in entry else {}),
            })
    ordered = [
        sorted(items, key=lambda r: (r["effective_date"], r["sequence"]), reverse=True)
        for items in groups.values()
    ]
    ordered.sort(key=lambda items: items[0]["title"].casefold())
    return ordered


def iso_date(value: str) -> str:
    return f"{value[:4]}-{value[4:6]}-{value[6:8]}" if len(value) >= 8 else ""


def json_ld(value: dict) -> str:
    text = json.dumps(value, ensure_ascii=False, separators=(",", ":")).replace("<", "\\u003c")
    return f'<script type="application/ld+json">{text}</script>'


def social_meta(title: str, description: str, url: str, kind: str) -> list[str]:
    tags = [
        f'<meta property="og:type" content="{kind}">',
        f'<meta property="og:site_name" content="{SITE_NAME}">',
        '<meta property="og:locale" content="ko_KR">',
        f'<meta property="og:title" content="{html_escape(title)}">',
        f'<meta property="og:description" content="{html_escape(description)}">',
        f'<meta property="og:url" content="{html_escape(url)}">',
    ]
    if (ASSETS / OG_IMAGE).is_file():
        tags += [
            f'<meta property="og:image" content="{SITE_URL}{OG_IMAGE}">',
            '<meta property="og:image:width" content="1200"><meta property="og:image:height" content="630">',
            '<meta name="twitter:card" content="summary_large_image">',
        ]
    return tags


def title_head(title: str) -> str:
    """The title without the class header and the '(품명 …)' example list."""
    return CLASS_HEADER.sub("", title.split("(품명", 1)[0]).strip()


def korean_suffix(names: dict | None) -> str:
    """' (다파글리플로진)': the 식약처 ingredient name, added after the notice's own title, never in place of it."""
    korean = (names or {}).get("ingredient", "")
    if not korean or len(korean) > TITLE_NAME_MAX or not HANGUL.search(korean):
        return ""
    return f" ({korean})"


def page_heading(title_text: str, names: dict | None) -> str:
    return f"{title_text} 급여기준 변경 이력{korean_suffix(names)}"


def page_description(items: list[dict], names: dict | None) -> str:
    newest = items[0]
    name = (title_head(newest["title"]) or newest["title"]) + korean_suffix(names)
    text = (f"{name} 급여기준. 최근 개정 {iso_date(newest['effective_date'])} 시행"
            f"(고시 제{newest['notice_number']}호), 개정 이력 {len(items)}건.")
    if names and names["brands"]:
        text += f" 허가 품목: {', '.join(brand for brand, _ in names['brands'])} 등."
    text += " " + " ".join(newest["body"].split())
    return text if len(text) <= 160 else text[:159].rstrip() + "…"


NOTICE_HEADING = r"(?:^|(?<=[\r\n]))([ \t]{0,2}(?:[가나다라마바사아자차카타파하]|[1-9][0-9]?)\.)[ \t]+\S[^\r\n]*"
NOTICE_LINE_BREAK = r"(?:\r\n|\r(?!\n)|\n)"
HIRA_BODY_PARTS = rf"{NOTICE_HEADING}|{NOTICE_LINE_BREAK}(?:[ \t]*{NOTICE_LINE_BREAK})+"
SENTENCE_END = r"(?:[.!?。！？]|함|됨|임|있음|없음|한다|된다|있다|없다)[ \t]*$"


def notice_body_html(body: str, hira: bool, has_sections: bool | None = None) -> tuple[str, bool]:
    matches = list(re.finditer(HIRA_BODY_PARTS if hira else NOTICE_HEADING, body))
    if has_sections is None:
        has_sections = sum(match[1] is not None for match in matches) >= 2
    parts = []
    start = 0
    for match in matches:
        part, marker = match[0], match[1]
        if marker and not hira and not has_sections:
            continue
        styled = marker if marker and hira and re.search(SENTENCE_END, part) else part
        css_class = "notice-heading" if marker else "notice-paragraph-gap"
        parts.append(html_escape(body[start:match.start()]))
        parts.append(f'<span class="{css_class}">{html_escape(styled)}</span>')
        start = match.start() + len(styled)
    parts.append(html_escape(body[start:]))
    return "".join(parts).replace("\r", "&#13;"), has_sections


def table_html(view: dict, anchor: str) -> str:
    parts = [f'<div class="notice-table" id="{anchor}">']
    if view.get("also_in_prose"):
        parts.append('<p class="table-overlap">본문에도 같은 서식이 있습니다.</p>')
    if "text" in view:
        parts.extend([
            '<details class="table-toggle"><summary><span class="table-to-list">조합 목록으로 보기</span>'
            '<span class="table-to-grid">표로 보기</span></summary>',
            f'<pre class="notice-body">{html_escape(view["text"])}</pre></details>',
        ])
    parts.extend([
        '<div class="table-scroll" tabindex="0" role="region" aria-label="표">',
        f'<table><caption>{html_escape(view["caption"])}</caption>',
    ])
    for tag, rows in (("thead", view["rows"][:view["headers"]]), ("tbody", view["rows"][view["headers"]:])):
        if not rows:
            continue
        parts.append(f"<{tag}>")
        for row in rows:
            parts.append("<tr>")
            for cell in row:
                element = "th" if cell["scope"] else "td"
                attributes = ""
                if cell["scope"]:
                    attributes = f' id="{anchor}-h{cell["header_id"]}"'
                    if cell["scope"] in {"col", "row"}:
                        attributes += f' scope="{cell["scope"]}"'
                elif cell.get("headers"):
                    ids = " ".join(f"{anchor}-h{index}" for index in cell["headers"])
                    attributes = f' headers="{ids}"'
                first = " data-first" if cell["first"] else ""
                check = '<span class="table-check" aria-hidden="true">✓ </span>' if cell["check"] else ""
                parts.append(f'<{element}{attributes}{first} rowspan="{cell["rowSpan"]}" colspan="{cell["colSpan"]}">'
                             f'{check}{html_escape(cell["text"]).replace(chr(13), "&#13;")}</{element}>')
            parts.append("</tr>")
        parts.append(f"</{tag}>")
    parts.append("</table></div></div>")
    return "".join(parts)


def criterion_body_html(record: dict, hira: bool, revision_id: str) -> tuple[str, bool]:
    if not record.get("tables"):
        body, has_sections = notice_body_html(record["body"], hira)
        return f'<pre class="notice-body">\n{body}</pre>', has_sections
    sections = body_views(record["body"], record["tables"], record["title"])
    has_sections = sum(len(re.findall(NOTICE_HEADING, part)) for part in sections if isinstance(part, str)) >= 2
    html = []
    number = 0
    for part in sections:
        if isinstance(part, str):
            if part:
                prose, _ = notice_body_html(part, hira, has_sections)
                html.append(f'<pre class="notice-body">\n{prose}</pre>')
        else:
            number += 1
            html.append(table_html(part, f"{revision_id}-table-{number}"))
    compact_prose = re.sub(r"\s+", "", "".join(part for part in sections if isinstance(part, str)))
    original_tables = [{**human_view(table, record["title"]), "also_in_prose": cells_in_prose(table, compact_prose)}
                       for table in walk_tables(record["tables"]) if "view" in table and not table["view"]["inline"]]
    if original_tables:
        html.append('<details class="table-source"><summary>고시 원문 표</summary>')
        html.extend(table_html(view, f"{revision_id}-table-{index}")
                    for index, view in enumerate(original_tables, number + 1))
        html.append("</details>")
    return f'<div class="notice-content">{"".join(html)}</div>', has_sections


def official_hira_url(url: str) -> str:
    if (not isinstance(url, str) or re.search(r"[\\\x00-\x20\x7f]", url)
            or not re.match(r"https://[a-z.]+(?::[0-9]*)?(?:[/?#]|$)", url, re.ASCII | re.IGNORECASE)):
        return ""
    try:
        parsed = urlsplit(url)
        if (parsed.scheme == "https" and parsed.hostname in ("www.hira.or.kr", "repository.hira.or.kr")
                and parsed.username is None and parsed.password is None and parsed.port in (None, 443)):
            return urlunsplit(("https", parsed.hostname, parsed.path or "/", parsed.query, parsed.fragment))
    except ValueError:
        return ""
    return ""


def criteria_page(newest: dict, items: list[dict], url_path: str, names: dict | None = None,
                  related: list[tuple[str, str]] = (), siblings: list[tuple[str, str]] = (),
                  heading: str | None = None, class_label: str | None = None) -> str:
    title = newest["title"]
    heading = heading or page_heading(title_head(title) or title, names)
    description = page_description(items, names)
    canonical = SITE_URL + url_path
    modified = iso_date(max(record["notice_date"] for record in items))
    graph = [
        {"@type": "WebPage", "@id": canonical, "url": canonical, "name": heading, "description": description,
         "inLanguage": "ko", "isPartOf": {"@id": SITE_URL + "#website"},
         **({"dateModified": modified} if modified else {})},
        {"@type": "BreadcrumbList", "itemListElement": [
            {"@type": "ListItem", "position": 1, "name": SITE_NAME, "item": SITE_URL},
            {"@type": "ListItem", "position": 2, "name": title, "item": canonical},
        ]},
    ]
    parts = [
        '<!doctype html>',
        '<html lang="ko"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width,initial-scale=1">',
        f"<title>{html_escape(heading)}</title>",
        f'<meta name="description" content="{html_escape(description)}">',
        '<meta name="robots" content="index,follow">',
        *social_meta(heading, description, canonical, "article"),
        f'<link rel="canonical" href="{html_escape(canonical)}">',
        json_ld({"@context": "https://schema.org", "@graph": graph}),
        f"<style>{BASE_CSS}main>h1{{font-size:1.25rem;font-weight:700;margin:0 0 .5rem}}"
        "main>article{margin-top:1rem}"
        "main>article + article{margin-top:1rem;padding-top:1rem;border-top:1px solid var(--line)}"
        "article>h2,article>.meta a{font-size:1.125rem;font-weight:600;line-height:1.4}"
        "article>h2{display:flex;flex-wrap:wrap;align-items:baseline;gap:.25rem;margin:0}"
        ".crumbs,.criterion-context,.general-principles:not(a){font-size:.875rem;line-height:1.5}"
        "article,.criterion-context{word-break:keep-all;overflow-wrap:anywhere}"
        ".criterion-context,.general-principles{margin:1rem 0 0}"
        ".criterion-context p{margin:.25rem 0 0}"
        ".criterion-context a,.general-principles a,article>a,.siblings a{font-size:1rem;line-height:1.5}"
        "article>.meta{margin:.25rem 0 0;font-size:.875rem;line-height:1.5}article>.notice-body{margin:.5rem 0}"
        ".badge[data-kind='삭제']{font-size:1rem}"
        ".siblings{margin-top:2rem}.siblings h2{font-size:1rem;font-weight:600;line-height:1.5;margin:0 0 .5rem}"
        ".siblings ul{columns:2;padding-inline-start:1.2rem}"
        "@media(max-width:600px){.siblings ul{columns:1}.siblings li + li{margin-top:.75rem}"
        ".siblings a,article a,.ingredient-search a,.general-principles a,.crumbs a,footer a"
        "{display:inline-flex;align-items:center;min-height:44px}}</style></head><body>",
        f'<nav class="crumbs meta"><a href="../">{SITE_NAME}</a> › '
        f'{html_escape(class_label or newest["class_header"] or "[" + newest["class_no"] + "]")}</nav>',
        f"<main><h1>{html_escape(title)}</h1>",
    ]
    facts = ["기준 1건 수록" if len(items) == 1 and newest.get("hira_url") else f"개정 이력 {len(items)}건"]
    context = [f'<p class="meta">{" · ".join(facts)}</p>']
    if names:
        brands = ", ".join(html_escape(brand + (f"({state})" if state else "")) for brand, state in names["brands"])
        # The search box takes one phrase: combinations use their first English name, others the first Korean name.
        query = (re.findall(r"[A-Za-z0-9]+", title_head(title))[0] if " + " in names["ingredient"]
                 else names["ingredient"].split(" · ")[0])
        context.append(
            f'<p class="meta permit-names">식약처 허가 성분명: {html_escape(names["ingredient"])}'
            + (f" · 허가 품목: {brands} 등" if brands else "")
            + f'</p><p class="ingredient-search"><a href="../?q={quote(query)}">이 성분으로 검색</a></p>'
        )
    for number, record in enumerate(items, 1):
        date = record["effective_date"]
        hira = bool(record.get("hira_url"))
        notice_url = ("https://www.law.go.kr/LSW/admRulLsInfoP.do?admRulSeq="
                      + quote(str(record["sequence"])))
        source_label = "보건복지부 고시 원문"
        source_prefix = ""
        if hira:
            notice_url = html_escape(official_hira_url(record["hira_url"]))
            source_label = "건강보험심사평가원 보험인정기준"
            source_prefix = "기준 본문 출처 · "
        source = (f'<a href="{notice_url}" target="_blank" rel="noopener">{source_label}</a>'
                  if notice_url else source_label)
        revision_id = f"revision-{number}"
        raw_body = record["body"]
        body, has_sections = criterion_body_html(record, hira, revision_id)
        back_link = ""
        if has_sections or len(raw_body) >= 600:
            back_link = f'<a href="#{revision_id}">시행일·원문 링크로 돌아가기</a>'
        action = html_escape(record["action"])
        badge = '<span class="badge">수록 기준</span>' if hira else ""
        if not hira and record is newest:
            badge = '<span class="badge" data-kind="latest">최신</span>'
        if not hira or record["action"] != "기준":
            badge += f'<span class="badge" data-kind="{action}">{action}</span>'
        notice_prefix = "· 관련 " if hira else ""
        recent = (f'<span>최근 개정 {html_escape(iso_date(newest["effective_date"]))} 시행</span>'
                  if number == 1 and record is not newest else "")
        parts.append(
            "<article>"
            f'<h2 id="{revision_id}" tabindex="-1"><span class="revision-date">{html_escape(iso_date(date))} 시행</span> '
            f'<span class="revision-date">{notice_prefix}고시 제{html_escape(record["notice_number"])}호</span> '
            f'<span class="revision-badges">{badge}</span>{recent}</h2>'
            f'<p class="meta">{source_prefix}{source}</p>'
            f'{body}{back_link}</article>'
        )
        if number == 1 and related:
            links = ", ".join(f'<a href="{path}">{html_escape(label)}</a>' for label, path in related)
            parts.append(f'<p class="meta general-principles">함께 적용되는 일반원칙: {links}</p>')
    parts.append('<div class="criterion-context">' + "".join(context) + '</div>')
    if siblings:
        links = "".join(f'<li><a href="{path}">{html_escape(label)}</a></li>' for label, path in siblings)
        parts.append(f'<section class="siblings"><h2>같은 분류의 급여기준</h2><ul>{links}</ul></section>')
    parts.append("</main>\n<footer>" + FOOTER_LABEL_PLACEHOLDER + '<a href="'
                 + REPO_URL + '">데이터 수집·검증 과정 보기</a></footer></body></html>')
    return chr(10).join(parts)


GENERAL_CLASS = "[일반원칙]"


def unique_titles(groups: list[list[dict]], names: dict[str, dict]) -> dict[str, str]:
    """Page headings that differ between pages: the notice's title without its product list, then the full
    title, then the full title with the class number."""
    choices = [
        lambda items: title_head(items[0]["title"]) or items[0]["title"],
        lambda items: items[0]["title"],
        lambda items: f'{items[0]["title"]} [{items[0]["class_no"]}]',
    ]
    titles: dict[str, str] = {}
    pending = groups
    for choose in choices:
        heading = lambda items: page_heading(choose(items), names.get(items[0]["identity"]))
        counts = collections.Counter(heading(items) for items in pending)
        taken = set(titles.values())
        for items in pending:
            title = heading(items)
            if (counts[title] == 1 and title not in taken) or choose is choices[-1]:
                titles[items[0]["identity"]] = title
        pending = [items for items in pending if items[0]["identity"] not in titles]
    return titles


def build_criteria_pages(groups: list[list[dict]], footer_label: str,
                         names: dict[str, dict] | None = None, *,
                         class_headings: dict[str, str], public: Path | None = None) -> list[dict]:
    """Writes one page per criterion and returns catalog entries (title, path, class_header, class_no, lastmod)."""
    names = names or {}
    output = (PUBLIC if public is None else public) / "criteria"
    if output.exists():
        shutil.rmtree(output)
    slugs = page_slugs([items[0]["identity"] for items in groups])
    titles = unique_titles(groups, names)
    headings = {**class_headings, "일반원칙": "일반원칙"}
    entries = [{
        "identity": items[0]["identity"],
        "title": items[0]["title"],
        "path": f"criteria/{quote(slugs[items[0]['identity']])}.html",
        "class_no": items[0]["class_no"],
        "class_header": headings.get(items[0]["class_no"], f'[{items[0]["class_no"]}]'),
        "lastmod": iso_date(max(record["notice_date"] for record in items)),
    } for items in groups]
    by_class: dict[str, list[dict]] = collections.defaultdict(list)
    for entry in entries:
        by_class[entry["class_no"]].append(entry)
    general = by_class.get("일반원칙", [])
    own = lambda other: other["path"].removeprefix("criteria/")
    for items, entry in zip(groups, entries):
        newest = items[0]
        # A criterion cites the general principles it depends on as '[일반원칙] 이름'.
        body = " ".join(newest["body"].split())
        related = [(other["title"], own(other)) for other in general
                   if other is not entry and f"{GENERAL_CLASS} {' '.join(other['title'].split())}" in body]
        siblings = [(other["title"], own(other)) for other in by_class[entry["class_no"]]
                    if entry["class_no"] != "미상" and other is not entry]
        page = criteria_page(newest, items, entry["path"], names.get(entry["identity"]), related, siblings,
                             titles[entry["identity"]], entry["class_header"])
        output.mkdir(parents=True, exist_ok=True)
        (output / f"{slugs[entry['identity']]}.html").write_text(
            page.replace(FOOTER_LABEL_PLACEHOLDER, footer_label) + chr(10), encoding="utf-8")
    return entries


def write_page_redirects(catalog: list[dict], *, public: Path | None = None) -> None:
    public = PUBLIC if public is None else public
    mapping_path = NORMALIZED.parent / "page_redirects.json"
    if not mapping_path.exists():
        return

    redirects = json.loads(mapping_path.read_text(encoding="utf-8"))
    criteria_paths = {unquote(entry["path"]) for entry in catalog}
    for old_slug, new_slug in redirects.items():
        if not re.fullmatch(r"[0-9a-z가-힣]+(?:-[0-9a-z가-힣]+)*", old_slug):
            raise ValueError(f"이전 기준 주소 형식이 잘못되었습니다: {old_slug}")
        if f"criteria/{old_slug}.html" in criteria_paths:
            raise ValueError(f"이전 기준 주소가 실제 기준 페이지와 겹칩니다: {old_slug}")
        if f"criteria/{new_slug}.html" not in criteria_paths:
            raise ValueError(f"이동할 기준 페이지가 생성되지 않았습니다: {old_slug} → {new_slug}")

    for old_slug, new_slug in redirects.items():
        target = f"{quote(new_slug)}.html"
        page = f"""<!doctype html>
<html lang="ko">
<head>
<meta charset="utf-8">
<title>기준 주소 변경</title>
<meta http-equiv="refresh" content="0; url={target}">
<link rel="canonical" href="{target}">
<meta name="robots" content="noindex">
</head>
<body>
<a href="{target}">이 기준은 새 주소로 옮겨졌습니다</a>
</body>
</html>
"""
        (public / "criteria" / f"{old_slug}.html").write_text(page, encoding="utf-8")


def class_sort_key(class_no: str) -> tuple:
    return (0, 0) if not class_no.isdigit() else (1, int(class_no))


def static_drug_list(catalog: list[dict]) -> str:
    """Static list of criteria pages grouped by class, so crawlers can reach them without JS."""
    if not catalog:
        return ""
    by_class: dict[str, list[dict]] = collections.defaultdict(list)
    for entry in catalog:
        by_class[entry["class_no"]].append(entry)
    sections = "".join(
        f'<h3>{html_escape(by_class[class_no][0]["class_header"])}</h3><ul>'
        + "".join(f'<li><a href="{entry["path"]}">{html_escape(entry["title"])}</a></li>' for entry in by_class[class_no])
        + "</ul>"
        for class_no in sorted(by_class, key=class_sort_key)
    )
    return (f'<details class="catalog"><summary><h2>수록된 약제 급여기준 {len(catalog):,}개 목록</h2></summary>'
            f"{sections}</details>")


def write_crawler_files(pages: list[tuple[str, str]], *, public: Path | None = None) -> None:
    """Takes (url, lastmod) pairs. robots.txt has no effect on a project page; it only documents the sitemap."""
    public = PUBLIC if public is None else public
    urls = "".join(
        f"<url><loc>{html_escape(url)}</loc>" + (f"<lastmod>{html_escape(lastmod)}</lastmod>" if lastmod else "") + "</url>"
        for url, lastmod in pages
    )
    sitemap_lines = [
        '<?xml version="1.0" encoding="UTF-8"?>',
        f'<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">{urls}</urlset>',
        "",
    ]
    (public / "sitemap.xml").write_text(chr(10).join(sitemap_lines), encoding="utf-8")
    robots_lines = ["User-agent: *", "Allow: /", "", f"Sitemap: {SITE_URL}sitemap.xml", ""]
    (public / "robots.txt").write_text(chr(10).join(robots_lines), encoding="utf-8")


def copy_static_files(*, public: Path | None = None) -> None:
    public = PUBLIC if public is None else public
    if (ASSETS / OG_IMAGE).is_file():
        shutil.copyfile(ASSETS / OG_IMAGE, public / OG_IMAGE)
    if not SITE_FILES.is_dir():
        return
    for source in SITE_FILES.rglob("*"):
        if source.is_file() and source.name != "README.txt":
            target = public / source.relative_to(SITE_FILES)
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(source, target)


def search_script() -> str:
    """Inlined to avoid extra requests. Core must come first: ui destructures SearchCore."""
    return "\n".join((ASSETS / name).read_text(encoding="utf-8").strip()
                     for name in ("search-core.js", "search-ui.js"))


def search_chips(examples: list[tuple[str, str]]) -> str:
    return "".join(
        f'<button type="button" data-q="{html_escape(query)}">{html_escape(label)}</button>' for query, label in examples
    )


def intro_html(documents: list[dict]) -> str:
    latest_effective = latest_effective_date(documents)
    if not latest_effective:
        chips = [("다파글리플로진", "다파글리플로진"), ("자렐토", "자렐토")]
        return f'<section id="intro" class="intro"><p class="examples">예시 {search_chips(chips)}</p></section>'
    entries = [entry for document in documents if str(document["version"]["시행일자"]) == latest_effective
               for entry in document["entries"] if entry["class_no"] and entry["class_no"] != "일반원칙"]
    ingredients = {}
    for action in ("신설", "변경"):
        for entry in entries:
            ingredient = FORM_SUFFIX.sub("", title_head(entry["title"])) if entry["action"] == action else ""
            if ingredient:
                ingredients.setdefault(" ".join(ingredient.lower().split()), ingredient)
    date = iso_date(latest_effective)
    chips = [(name, name) for name in list(ingredients.values())[:4]] + [(date, f"{date} 시행분")]
    return f'<section id="intro" class="intro"><p class="examples">예시 {search_chips(chips)}</p></section>'


INDEX_DESCRIPTION = ("건강보험 약제 급여기준(보건복지부 고시 「요양급여의 적용기준 및 방법에 관한 세부사항(약제)」)의 "
                     "신설·변경·삭제 이력을 성분명(한글·영문), 제품명, 시행일, 고시번호로 조회합니다. "
                     "식약처 허가 효능·효과(적응증)와 그 변경 이력도 함께 보여 줍니다.")


def index_head(latest_notice: str) -> str:
    website = {"@type": "WebSite", "@id": SITE_URL + "#website", "name": SITE_NAME, "url": SITE_URL,
               "description": INDEX_DESCRIPTION, "inLanguage": "ko"}
    dataset = {
        "@type": "Dataset", "name": "약제 급여기준 변경 이력 데이터", "url": SITE_URL, "inLanguage": "ko",
        "description": ("보건복지부 고시 「요양급여의 적용기준 및 방법에 관한 세부사항(약제)」의 시행일별 급여기준 "
                        "원문과 신설·변경·삭제 이력. 국가법령정보센터 Open API에서 수집해 검증한 SQLite 파일입니다."),
        "isBasedOn": "https://www.law.go.kr/",
        "distribution": {"@type": "DataDownload", "encodingFormat": "application/vnd.sqlite3", "contentUrl": DB_DOWNLOAD_URL},
        **({"dateModified": latest_notice} if latest_notice else {}),
    }
    return chr(10).join([
        f'<meta name="description" content="{INDEX_DESCRIPTION}">',
        '<meta name="robots" content="index,follow">',
        *social_meta(SITE_NAME, INDEX_DESCRIPTION, SITE_URL, "website"),
        f'<link rel="canonical" href="{SITE_URL}">',
        json_ld({"@context": "https://schema.org", "@graph": [website, dataset]}),
    ])


def latest_notice_date(documents: list[dict]) -> str:
    return iso_date(max((str(document["version"].get("발령일자") or "") for document in documents), default=""))


def latest_effective_date(documents: list[dict]) -> str:
    return max((str(document["version"]["시행일자"]) for document in documents), default="")


def render_index_page(catalog: list[dict], footer_label: str, documents: list[dict] | None = None,
                      latest_notice: str = "", mfds_build: str = "") -> str:
    role_ranks = {role: rank for rank, role in enumerate(ROLE_ORDER)}
    return (
        HTML.replace("__HEAD_META__", index_head(latest_notice))
        .replace("__BASE_CSS__", BASE_CSS)
        .replace("__INTRO__", intro_html(documents or []))
        .replace("__SEARCH_JS__", search_script())
        .replace("__ACTION_LABELS__", json.dumps(ACTION_LABELS, ensure_ascii=False, separators=(",", ":")))
        .replace("__ROLE_RANKS__", json.dumps(role_ranks, ensure_ascii=False, separators=(",", ":")))
        .replace("__MFDS_BUILD__", json.dumps(mfds_build))
        .replace("__PRODUCT_SUFFIXES__", json.dumps(PRODUCT_STRIPPED, ensure_ascii=False, separators=(",", ":")))
        .replace(FOOTER_LABEL_PLACEHOLDER, footer_label)
        .replace("__DRUG_CATALOG__", static_drug_list(catalog))
    )


def build_output(public: Path, include_hira: bool) -> tuple[int, int, int, int]:
    from hira_drug_site import ingest_site_baselines

    documents = load_normalized()
    table_names = json.loads(CLASS_NAMES_PATH.read_text(encoding="utf-8"))["names"]
    class_headings = resolve_class_headings(documents, table_names)
    criteria_documents = documents + ingest_site_baselines(documents, NORMALIZED.parent, required=include_hira)
    public.mkdir()
    copy_static_files(public=public)
    products: list[dict] = []
    mfds_rows, mfds_build = build_mfds_public(products, public=public)
    groups = criteria_groups(criteria_documents)
    names = criteria_names(groups, products)
    index = build_index(criteria_documents, names, class_headings=class_headings)
    # Criteria load first; notices and attachments are fetched after them (assets/search-ui.js).
    criteria_rows = [browser_record(row, CRITERIA_INDEX_FIELDS) for row in index if row["class_no"]]
    document_rows = [browser_record(row, DOCUMENT_INDEX_FIELDS) for row in index if not row["class_no"]]
    (public / "search-index.json").write_text(_compact_json(criteria_rows), encoding="utf-8")
    (public / "documents-index.json").write_text(_compact_json(document_rows), encoding="utf-8")
    footer_label = latest_notice_label(documents) + last_success_label()
    catalog = build_criteria_pages(groups, footer_label, names, class_headings=class_headings, public=public)
    for document in criteria_documents:
        version = document["version"]
        for entry in document["entries"]:
            if entry["class_no"] or not entry.get("tables"):
                continue
            path = annex_page_path(entry)
            record = {**entry, "action": "별지", "effective_date": version["시행일자"],
                      "notice_date": version["발령일자"], "notice_number": version["발령번호"],
                      "sequence": version["행정규칙일련번호"]}
            page = criteria_page(record, [record], path, class_label="별지")
            (public / path).write_text(page.replace(FOOTER_LABEL_PLACEHOLDER, footer_label), encoding="utf-8")
    write_page_redirects(catalog, public=public)
    latest_notice = latest_notice_date(documents)
    write_crawler_files(
        [(SITE_URL, latest_notice)] + [(SITE_URL + entry["path"], entry["lastmod"]) for entry in catalog],
        public=public,
    )
    page = render_index_page(catalog, footer_label, documents, latest_notice, mfds_build)
    (public / "index.html").write_text(page + "\n", encoding="utf-8")
    return len(index), len(mfds_rows), len(catalog), len(names)


def recover_output() -> None:
    backups = sorted(PUBLIC.parent.glob(f".{PUBLIC.name}-*/previous"))
    if PUBLIC.is_symlink() or PUBLIC.is_file():
        return
    if PUBLIC.is_dir():
        for backup in backups:
            shutil.rmtree(backup.parent)
        return
    if len(backups) > 1:
        raise RuntimeError(f"복구할 게시물 백업이 여러 개입니다: {', '.join(map(str, backups))}")
    if backups:
        backup = backups[0]
        backup.rename(PUBLIC)
        shutil.rmtree(backup.parent)


def main(*, include_hira: bool = False, replace_output: bool = True) -> None:
    parent_fd = os.open(PUBLIC.parent, os.O_RDONLY)
    try:
        fcntl.flock(parent_fd, fcntl.LOCK_EX)
        if replace_output:
            recover_output()
        if PUBLIC.is_symlink() or (PUBLIC.exists() and (not replace_output or not PUBLIC.is_dir())):
            raise FileExistsError(f"출력 디렉터리를 바꿀 수 없습니다: {PUBLIC}")
        staging = Path(tempfile.mkdtemp(prefix=f".{PUBLIC.name}-", dir=PUBLIC.parent))
        staged = staging / "site"
        previous = staging / "previous"
        try:
            records, items, pages, named_pages = build_output(staged, include_hira)
            try:
                if PUBLIC.exists():
                    PUBLIC.rename(previous)
                staged.rename(PUBLIC)
            except BaseException as error:
                if previous.exists() and not PUBLIC.exists():
                    try:
                        previous.rename(PUBLIC)
                    except BaseException as restore_error:
                        raise RuntimeError(f"게시 실패: {error}. 백업 복원 실패: {restore_error}. 백업: {previous}") from error
                raise
        finally:
            if PUBLIC.is_dir() or not previous.exists():
                shutil.rmtree(staging)
    finally:
        os.close(parent_fd)
    print(f"wrote {records} search records, {items} MFDS items and "
          f"{pages} criteria pages ({named_pages} with Korean names) to {PUBLIC}")


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser()
    parser.add_argument("--output", type=Path, help="새 로컬 출력 디렉터리")
    parser.add_argument("--include-hira", action="store_true", help="HIRA 스냅샷이 없으면 빌드를 중단")
    args = parser.parse_args()
    if args.output is not None:
        if args.output.exists() or args.output.is_symlink():
            parser.error("--output은 새 디렉터리여야 합니다")
        PUBLIC = args.output
    main(include_hira=args.include_hira, replace_output=args.output is None)
