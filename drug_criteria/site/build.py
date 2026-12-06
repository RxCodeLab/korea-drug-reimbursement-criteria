import json
from collections import defaultdict
from hashlib import sha256
from pathlib import Path
from urllib.parse import quote, unquote

from drug_criteria.search.indexes import build_index, criteria_index_bytes, document_index_bytes
from drug_criteria.search.mfds_indexes import mfds_index, mfds_item_rows, mfds_layout, mfds_shards, product_summary
from drug_criteria.search.names import criteria_names
from drug_criteria.site.annex import annex_pages
from drug_criteria.site.assets import SITE_FILES, copy_static_files, static_files
from drug_criteria.site.coverage import coverage_page
from drug_criteria.site.criterion import criteria_page, criterion_catalog, criterion_pages
from drug_criteria.site.data import annex_documents, criteria_groups
from drug_criteria.site.home import render_index_page
from drug_criteria.site.inputs import SiteInputs
from drug_criteria.site.metadata import FOOTER_LABEL_PLACEHOLDER, last_success_label, latest_notice_date, latest_notice_label
from drug_criteria.site.presentation.tables import browser_entry_fields
from drug_criteria.site.urls import SITE_URL, crawler_files, page_redirects, page_slugs


def project_output(inputs: SiteInputs, emit, *, semantic: bool, books=None):
    criteria_documents = [*inputs.documents, *inputs.hira_documents]
    layout = mfds_layout()
    mfds_rows = mfds_item_rows(inputs.mfds_items, lambda path, content: emit(f"mfds/{path}", content))
    encoded, mfds_build, mfds_content = mfds_index(mfds_rows, layout)
    emit("mfds/search-index.json", mfds_content)
    for path, content in mfds_shards(mfds_rows, encoded, mfds_build, layout):
        emit(f"mfds/{path}", content)

    drug_groups = criteria_groups(criteria_documents)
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
    for record in index:
        if record["key"] in new_paths:
            record["page_path"] = new_paths[record["key"]]
    emit("search-index.json", criteria_index_bytes(index))
    emit("documents-index.json", document_index_bytes(index))
    coverage = json.loads(inputs.coverage) if inputs.coverage is not None else None
    if coverage is not None:
        emit("coverage/phase1.json", inputs.coverage)

    footer = latest_notice_label(inputs.documents) + last_success_label(inputs.last_success_date)
    members = {(row["item_id"], row["revision_id"]): row for row in coverage["benefit_members"]} if coverage else None
    book_pages = approved_book_pages(books, inputs) if books is not None else {}
    for path, page in criterion_pages(groups, catalog, footer, names, members):
        emit(path, book_pages.pop(path, page).encode())
    if book_pages:
        raise ValueError("심평원 책자 이력 페이지의 허용 목록이 일치하지 않습니다.")
    for path, page in annex_pages(annex_documents(criteria_documents), footer, coverage=coverage is not None):
        emit(path, page.encode())
    for path, page in page_redirects(catalog, inputs.redirects):
        emit(path, page.encode())
    latest_notice = latest_notice_date(inputs.documents)
    for path, content in crawler_files([(SITE_URL, latest_notice)] +
                                      [(SITE_URL + entry["path"], entry["lastmod"]) for entry in catalog]):
        emit(path, content.encode())
    if coverage is not None:
        emit("coverage/index.html", coverage_page(coverage).encode())
    if books is None:
        home = render_index_page(catalog, footer, inputs.documents, latest_notice, mfds_build,
                                 series_notes=inputs.series_notes, semantic=semantic,
                                 coverage=coverage, coverage_bytes=inputs.coverage)
        emit("index.html", (home + "\n").encode())
    else:
        emit("index.html", approved_home(inputs, books, mfds_build, semantic=semantic))
    return (len(index), len(mfds_rows), len(catalog), len(names)), drug_groups, catalog


def approved_output(inputs: SiteInputs, books: dict, *, semantic: bool) -> dict[str, str]:
    manifest = {path: sha256(source.read_bytes()).hexdigest() for path, source in static_files(SITE_FILES)}

    def approve(path, content):
        manifest[path] = sha256(content).hexdigest()

    project_output(inputs, approve, semantic=semantic, books=books)
    return manifest


def build_output(public: Path, inputs: SiteInputs, *, semantic_builder=None) -> tuple[int, int, int, int]:
    public.mkdir()
    copy_static_files(SITE_FILES, public=public)
    (public / "mfds" / "blocks").mkdir(parents=True, exist_ok=True)
    if inputs.mfds_items is not None:
        (public / "mfds" / "items").mkdir(exist_ok=True)

    def write(path, content):
        target = public / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(content)

    counts, drug_groups, catalog = project_output(inputs, write, semantic=semantic_builder is not None)
    if semantic_builder is not None:
        semantic_builder(public, drug_groups, catalog)
    return counts


def approved_book_pages(books: dict, inputs: SiteInputs) -> dict[str, str]:
    groups = defaultdict(list)
    for row, notice_date in books.values():
        groups[row["page_path"]].append({
            **row, "notice_date": notice_date, "class_no": row["series_label"],
        })
    footer = latest_notice_label(inputs.documents) + last_success_label(inputs.last_success_date)
    pages = {}
    for path, records in groups.items():
        records.sort(key=lambda row: (row["effective_date"], row["sequence"]), reverse=True)
        newest = records[0]
        page = criteria_page(newest, records, path, heading=f'{newest["title"]} · {newest["series_label"]}',
                             class_label=newest["class_header"], coverage_members={})
        pages[unquote(path)] = page.replace(FOOTER_LABEL_PLACEHOLDER, footer) + "\n"
    return pages


def approved_home(inputs: SiteInputs, books: dict, mfds_build: str, *, semantic: bool) -> bytes:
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
                             series_notes=inputs.series_notes, semantic=semantic,
                             coverage=json.loads(inputs.coverage), coverage_bytes=inputs.coverage)
    return (home + "\n").encode()
