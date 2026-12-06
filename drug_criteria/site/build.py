import json
from collections import defaultdict
from pathlib import Path
from urllib.parse import quote, unquote

from drug_criteria.search.indexes import build_index, document_index_bytes, write_search_indexes
from drug_criteria.search.mfds_indexes import build_mfds_public, mfds_layout, product_summary
from drug_criteria.search.names import criteria_names
from drug_criteria.site.annex import write_annex_pages
from drug_criteria.site.assets import ASSETS, OG_IMAGE, SITE_FILES, copy_static_files
from drug_criteria.site.coverage import write_coverage
from drug_criteria.site.criterion import build_criteria_pages, criteria_page
from drug_criteria.site.data import annex_documents, criteria_groups
from drug_criteria.site.home import render_index_page
from drug_criteria.site.inputs import SiteInputs
from drug_criteria.site.metadata import FOOTER_LABEL_PLACEHOLDER, last_success_label, latest_notice_date, latest_notice_label
from drug_criteria.site.presentation.tables import browser_entry_fields
from drug_criteria.site.urls import SITE_URL, page_slugs, write_crawler_files, write_page_redirects


def build_output(public: Path, inputs: SiteInputs, *, semantic_builder=None, inventory=None) -> tuple[int, int, int, int]:
    criteria_documents = [*inputs.documents, *inputs.hira_documents]
    public.mkdir()
    copy_static_files(SITE_FILES, public=public)
    mfds_rows, mfds_build = build_mfds_public(public, inputs.mfds_items)
    drug_groups = criteria_groups(criteria_documents)
    names = criteria_names(drug_groups, [product_summary(item) for _, item in inputs.mfds_items or ()])
    groups = [*drug_groups, *criteria_groups(inputs.series_documents)]
    footer_label = latest_notice_label(inputs.documents) + last_success_label(inputs.last_success_date)
    coverage = json.loads(inputs.coverage) if inputs.coverage is not None else None
    members = {(row["item_id"], row["revision_id"]): row for row in coverage["benefit_members"]} if coverage else {}
    catalog = build_criteria_pages(groups, footer_label, names, class_headings=inputs.class_headings, public=public,
                                  coverage_members=members if coverage is not None else None)
    index = build_index([*criteria_documents, *inputs.series_documents], names,
                        class_headings=inputs.class_headings, presentation=browser_entry_fields)
    new_paths = {entry["identity"]: entry["path"] for entry in catalog if entry.get("series")}
    for record in index:
        if record["key"] in new_paths:
            record["page_path"] = new_paths[record["key"]]
    write_search_indexes(public, index)
    annexes = write_annex_pages(annex_documents(criteria_documents), footer_label, public=public,
                               coverage=coverage is not None)
    write_page_redirects(catalog, inputs.redirects, public=public)
    latest_notice = latest_notice_date(inputs.documents)
    write_crawler_files(
        [(SITE_URL, latest_notice)] + [(SITE_URL + entry["path"], entry["lastmod"]) for entry in catalog],
        public=public,
    )
    semantic_paths = semantic_builder(public, drug_groups, catalog) if semantic_builder is not None else ()
    if coverage is not None:
        write_coverage(public, inputs.coverage, coverage)
    page = render_index_page(catalog, footer_label, inputs.documents, latest_notice, mfds_build,
                             series_notes=inputs.series_notes, semantic=semantic_builder is not None,
                             coverage=coverage, coverage_bytes=inputs.coverage)
    (public / "index.html").write_text(page + "\n", encoding="utf-8")
    if inventory is not None:
        layout = mfds_layout()
        block_count = (len(mfds_rows) + layout.block_rows - 1) // layout.block_rows
        inventory.update({"index.html", "sitemap.xml", "robots.txt", "search-index.json",
                          "documents-index.json", "mfds/search-index.json"})
        if (ASSETS / OG_IMAGE).is_file():
            inventory.add(OG_IMAGE)
        inventory.update(path.relative_to(SITE_FILES).as_posix() for path in SITE_FILES.rglob("*")
                         if path.is_file() and path.name != "README.txt")
        inventory.update(f"mfds/blocks/{block}.json" for block in range(block_count))
        inventory.update(f"mfds/grams/{bucket}.json" for bucket in range(layout.gram_buckets))
        inventory.update(f"mfds/items/{name}" for name, _ in inputs.mfds_items or ())
        inventory.update(unquote(entry["path"]) for entry in catalog)
        inventory.update(f"criteria/{slug}.html" for slug in inputs.redirects)
        inventory.update(annexes)
        inventory.update(semantic_paths)
        if coverage is not None:
            inventory.update({"coverage/index.html", "coverage/phase1.json"})
    return len(index), len(mfds_rows), len(catalog), len(names)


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
        pages[path] = page.replace(FOOTER_LABEL_PLACEHOLDER, footer) + "\n"
    return pages


def approved_search_surfaces(inputs: SiteInputs, books: dict, *, semantic: bool) -> tuple[bytes, bytes]:
    drug_documents = [*inputs.documents, *inputs.hira_documents]
    related_documents = []
    newest = {}
    for document in drug_documents:
        version = document["version"]
        order = version["시행일자"], version["행정규칙일련번호"]
        related_documents.append({**document, "entries": [row for row in document["entries"] if not row["class_no"]]})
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
    home = render_index_page(catalog, footer, inputs.documents, latest_notice_date(inputs.documents),
                             series_notes=inputs.series_notes, semantic=semantic,
                             coverage=json.loads(inputs.coverage), coverage_bytes=inputs.coverage)
    index = build_index(related_documents, presentation=browser_entry_fields)
    return (home + "\n").encode(), document_index_bytes(index)
