import gzip
import json
from collections import defaultdict
from hashlib import sha256
from pathlib import Path
from urllib.parse import quote, unquote

from drug_criteria.contracts.hira_products import PRODUCT_INDEX_FILE
from drug_criteria.search.indexes import build_index, criteria_index_bytes, document_index_bytes
from drug_criteria.search.mfds_indexes import product_summary, project_mfds
from drug_criteria.search.names import criteria_names
from drug_criteria.search.drug_targets import (
    INDEX_GZIP_LIMIT, PAGE_GZIP_LIMIT, SHARD_GZIP_LIMIT, TARGET_INDEX, assemble_targets, prepare_membership, target_files,
    target_slugs,
)
from drug_criteria.search.hira_faq import faq_links
from drug_criteria.search.products import product_index
from drug_criteria.search.product_shards import product_shards
from drug_criteria.site.annex import annex_pages
from drug_criteria.site.assets import SITE_FILES, copy_static_files, static_files
from drug_criteria.site.changes import FEED, PAGE, atom_feed, change_page, revision_changes
from drug_criteria.site.coverage import coverage_page
from drug_criteria.site.criterion import criteria_page, criterion_catalog, criterion_pages
from drug_criteria.site.data import annex_documents, criteria_groups
from drug_criteria.site.home import render_index_page
from drug_criteria.site.inputs import SiteInputs
from drug_criteria.site.metadata import FOOTER_LABEL_PLACEHOLDER, last_success_label, latest_notice_date, latest_notice_label
from drug_criteria.site.presentation.tables import browser_entry_fields
from drug_criteria.site.targets import target_pages
from drug_criteria.site.urls import SITE_URL, crawler_files, page_redirects, page_slugs


LOOKUP_PATH = "search-lookup.json"


def project_output(inputs: SiteInputs, emit, *, lookup=None, books=None, prepared=None):
    criteria_documents = [*inputs.documents, *inputs.hira_documents]
    mfds_rows, mfds_build = project_mfds(inputs.mfds_items, lambda path, content: emit(f"mfds/{path}", content))

    drug_groups = criteria_groups(criteria_documents)
    for editions in drug_groups:
        for row in editions:
            locator = f'{row["sequence"]}:{row["attachment_ordinal"]}:{row["identity"]}'
            if restored := inputs.restored_drug_text.get((locator, row["attachment_sha256"])):
                row["operative_body"] = restored
    names = criteria_names(drug_groups, [product_summary(item) for _, item in inputs.mfds_items or ()])
    groups = [*drug_groups, *criteria_groups(inputs.series_documents)]
    catalog = criterion_catalog(groups, inputs.class_headings)
    index = build_index([*criteria_documents, *inputs.series_documents], names,
                        class_headings=inputs.class_headings, presentation=browser_entry_fields)
    if books is None:
        new_paths = {entry["identity"]: entry["path"] for entry in catalog if entry.get("series")}
    else:
        identifiers = [entry["block_identity"] for document in (*criteria_documents, *inputs.series_documents)
                       for entry in document["entries"] if entry["class_no"]]
        slugs = page_slugs(identifiers)
        new_paths = {entry["block_identity"]: f"criteria/{quote(slugs[entry['block_identity']])}.html"
                     for document in inputs.series_documents for entry in document["entries"] if entry["class_no"]}
    coverage = json.loads(inputs.coverage) if inputs.coverage is not None else None
    members = None
    drug_editions = set()
    if coverage:
        members = {}
        for row in (*coverage["benefit_members"], *coverage.get("date_members", ())):
            key = row["item_id"], row["revision_id"]
            if "attachment_ordinal" in row:
                drug_editions.add(key)
                key = (*key, row["attachment_ordinal"])
            members[key] = row
    for record in index:
        if (record["key"], record["sequence"]) in drug_editions:
            record["coverage_ordinal"] = record["ordinal"]
        if record["key"] in new_paths:
            record["page_path"] = new_paths[record["key"]]
    product_codes = {row["insurance_code"].lower() for row in inputs.hira_products}
    criteria_bytes = criteria_index_bytes(index, product_codes)
    emit("search-index.json", criteria_bytes)
    emit("documents-index.json", document_index_bytes(index))
    index_digest = sha256(criteria_bytes).hexdigest()
    lookup_bytes = lookup(drug_groups, catalog, index, index_digest) if lookup is not None else None
    if lookup_bytes is not None:
        emit(LOOKUP_PATH, lookup_bytes)
    product_digest = ""
    products = None
    if inputs.hira_products or inputs.mfds_items:
        prepared = prepared or prepare_targets(inputs)
        products = product_index(inputs.hira_products, [item for _, item in inputs.mfds_items or ()], index, catalog,
                                 membership=prepared["membership"] if prepared else None)
        product_bytes = product_shards(products, emit)
        product_digest = sha256(product_bytes).hexdigest()
        emit(PRODUCT_INDEX_FILE, product_bytes)
    if coverage is not None:
        emit("coverage/phase1.json", inputs.coverage)

    footer = latest_notice_label(inputs.documents) + last_success_label(inputs.last_success_date)
    target_digest, target_entries = "", []
    if inputs.relations is not None:
        permits = [item for _, item in inputs.mfds_items or ()]
        targets = assemble_targets(inputs.relations, inputs.title_targets, target_hira_entries(inputs),
                                   inputs.hira_products, permits, prepared=prepared)
        slugs = target_slugs(targets)
        index_bytes, files = target_files(targets, inputs.hira_products, slugs)
        budget(TARGET_INDEX, index_bytes, INDEX_GZIP_LIMIT)
        emit(TARGET_INDEX, index_bytes)
        for path, content in files.items():
            budget(path, content, SHARD_GZIP_LIMIT)
            emit(path, content)
        target_digest = sha256(index_bytes).hexdigest()
        faq = faq_links(inputs.hira_faq, targets, {row["insurance_code"]: row for row in inputs.hira_products},
                        {item["item_seq"]: item for item in permits}) if inputs.hira_faq else {}
        for path, page in target_pages(targets, slugs, groups=groups, catalog=catalog, members=members,
                                       products=inputs.hira_products, permits=permits, faq=faq,
                                       fetched_on=inputs.hira_products_fetched_on,
                                       mfds_checked=inputs.mfds_checked_through, footer=footer,
                                       collected=inputs.last_success_date, newest_notices=inputs.newest_notices):
            content = page.encode()
            budget(path, content, PAGE_GZIP_LIMIT)
            emit(path, content)
            target_entries.append(path)
    book_pages = approved_book_pages(books, inputs, members) if books is not None else {}
    for path, page in criterion_pages(groups, catalog, footer, names, members, inputs.last_success_date,
                                      inputs.newest_notices):
        emit(path, book_pages.pop(path, page).encode())
    if book_pages:
        raise ValueError("심평원 책자 이력 페이지의 허용 목록이 일치하지 않습니다.")
    for path, page in annex_pages(annex_documents(criteria_documents), footer, coverage=coverage is not None,
                                  collected=inputs.last_success_date):
        emit(path, page.encode())
    for path, page in page_redirects(catalog, inputs.redirects):
        emit(path, page.encode())
    latest_notice = latest_notice_date(inputs.documents)
    as_of = coverage["as_of"] if coverage else "19700101"
    changes = revision_changes(groups, catalog, members or {}, as_of)
    emit(PAGE, change_page(changes))
    emit(FEED, atom_feed(changes, as_of))
    for path, content in crawler_files([(SITE_URL, latest_notice)] +
                                      [(SITE_URL + entry["path"], entry["lastmod"]) for entry in catalog] +
                                      [(SITE_URL + path, latest_notice) for path in target_entries]):
        emit(path, content.encode())
    if coverage is not None:
        emit("coverage/index.html", coverage_page(coverage).encode())
    if books is None:
        home = render_index_page(catalog, footer, inputs.documents, latest_notice, mfds_build,
                                 series_notes=inputs.series_notes, lookup_bytes=lookup_bytes, product_digest=product_digest,
                                 coverage=coverage, coverage_bytes=inputs.coverage, target_digest=target_digest,
                                 collected=inputs.last_success_date, newest_notices=inputs.newest_notices)
        emit("index.html", (home + "\n").encode())
    else:
        emit("index.html", approved_home(inputs, books, mfds_build, lookup_bytes=lookup_bytes, product_digest=product_digest,
                                         target_digest=target_digest))
    return (len(index), len(mfds_rows), len(catalog), len(names)), drug_groups, catalog


def budget(path: str, content: bytes, limit: int) -> None:
    size = len(gzip.compress(content, 9, mtime=0))
    if size > limit:
        raise ValueError(f"약제 대상 게시 파일이 크기 한도를 넘었습니다: {path} {size:,}바이트 > {limit:,}바이트")


def approved_output(inputs: SiteInputs, books: dict, *, lookup=None, prepared=None) -> dict[str, str]:
    manifest = {path: sha256(source.read_bytes()).hexdigest() for path, source in static_files(SITE_FILES)}

    def approve(path, content):
        manifest[path] = sha256(content).hexdigest()

    project_output(inputs, approve, lookup=lookup, books=books, prepared=prepared)
    return manifest


def target_hira_entries(inputs: SiteInputs) -> list[dict]:
    return [{"block_identity": entry["block_identity"], "title": entry.get("title") or ""}
            for document in inputs.hira_documents for entry in document["entries"] if entry["class_no"]]


def prepare_targets(inputs: SiteInputs) -> dict | None:
    if inputs.relations is None or not inputs.hira_products:
        return None
    return prepare_membership(inputs.relations, inputs.title_targets, target_hira_entries(inputs), inputs.hira_products,
                              [item for _, item in inputs.mfds_items or ()])


def build_output(public: Path, inputs: SiteInputs, *, lookup=None, prepared=None) -> tuple[int, int, int, int]:
    public.mkdir()
    copy_static_files(SITE_FILES, public=public)
    (public / "mfds" / "blocks").mkdir(parents=True, exist_ok=True)
    if inputs.mfds_items is not None:
        (public / "mfds" / "items").mkdir(exist_ok=True)

    def write(path, content):
        target = public / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(content)

    counts, _, _ = project_output(inputs, write, lookup=lookup, prepared=prepared)
    return counts


def approved_book_pages(books: dict, inputs: SiteInputs, members: dict | None = None) -> dict[str, str]:
    groups = defaultdict(list)
    for row, notice_date in books.values():
        groups[row["page_path"]].append({
            **row, "notice_date": notice_date, "class_no": row["series_label"],
        })
    footer = latest_notice_label(inputs.documents) + last_success_label(inputs.last_success_date)
    paths = {row["key"]: row["page_path"].removeprefix("criteria/") for row, _ in books.values()}
    pages = {}
    for path, records in groups.items():
        records.sort(key=lambda row: (row["effective_date"], row["sequence"]), reverse=True)
        newest = records[0]
        page = criteria_page(newest, records, path, heading=f'{newest["title"]} · {newest["series_label"]}',
                             class_label=newest["class_header"], coverage_members=members or {}, notice_paths=paths,
                             collected=inputs.last_success_date)
        pages[unquote(path)] = page.replace(FOOTER_LABEL_PLACEHOLDER, footer) + "\n"
    return pages


def approved_home(inputs: SiteInputs, books: dict, mfds_build: str, *,
                  lookup_bytes: bytes | None = None, product_digest: str = "", target_digest: str = "") -> bytes:
    drug_documents = [*inputs.documents, *inputs.hira_documents]
    newest = {}
    for document in drug_documents:
        version = document["version"]
        order = version["시행일자"], version["행정규칙일련번호"]
        for row in document["entries"]:
            if not row["class_no"]:
                continue
            item = row["block_identity"]
            if item not in newest or order > newest[item][0]:
                newest[item] = order, row
    series_ids = {row["block_identity"] for document in inputs.series_documents for row in document["entries"]
                  if row["class_no"]}
    slugs = page_slugs([*newest, *series_ids])
    headings = {**inputs.class_headings, "일반원칙": "일반원칙"}
    catalog = [{
        "title": row["title"], "path": f"criteria/{quote(slugs[item])}.html",
        "class_no": row["class_no"], "class_header": headings.get(row["class_no"], f'[{row["class_no"]}]'),
    } for item, (_, row) in newest.items()]
    book_revisions = {}
    for (series, item, sequence), (row, _) in books.items():
        order = row["effective_date"], sequence
        key = series, item
        if key not in book_revisions or order > book_revisions[key][0]:
            book_revisions[key] = order, row
    catalog.extend({"series": series, "title": row["title"], "class_header": row["class_header"],
                    "path": row["page_path"]} for (series, _), (_, row) in book_revisions.items())
    catalog.sort(key=lambda row: row["title"].casefold())
    footer = latest_notice_label(inputs.documents) + last_success_label(inputs.last_success_date)
    home = render_index_page(catalog, footer, inputs.documents, latest_notice_date(inputs.documents), mfds_build,
                             series_notes=inputs.series_notes, lookup_bytes=lookup_bytes, product_digest=product_digest,
                             coverage=json.loads(inputs.coverage), coverage_bytes=inputs.coverage,
                             target_digest=target_digest, collected=inputs.last_success_date,
                             newest_notices=inputs.newest_notices)
    return (home + "\n").encode()
