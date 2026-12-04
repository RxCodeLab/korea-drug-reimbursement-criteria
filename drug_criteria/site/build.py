from pathlib import Path

from drug_criteria.search.indexes import build_index, write_search_indexes
from drug_criteria.search.mfds_indexes import build_mfds_public, product_summary
from drug_criteria.search.names import criteria_names
from drug_criteria.site.annex import write_annex_pages
from drug_criteria.site.assets import SITE_FILES, copy_static_files
from drug_criteria.site.criterion import build_criteria_pages
from drug_criteria.site.data import criteria_groups
from drug_criteria.site.home import render_index_page
from drug_criteria.site.inputs import SiteInputs
from drug_criteria.site.metadata import last_success_label, latest_notice_date, latest_notice_label
from drug_criteria.site.presentation.tables import browser_entry_fields
from drug_criteria.site.urls import SITE_URL, write_crawler_files, write_page_redirects


def build_output(public: Path, inputs: SiteInputs) -> tuple[int, int, int, int]:
    criteria_documents = [*inputs.documents, *inputs.hira_documents]
    public.mkdir()
    copy_static_files(SITE_FILES, public=public)
    mfds_rows, mfds_build = build_mfds_public(public, inputs.mfds_items)
    groups = criteria_groups(criteria_documents)
    names = criteria_names(groups, [product_summary(item) for _, item in inputs.mfds_items or ()])
    index = build_index(criteria_documents, names, class_headings=inputs.class_headings,
                        presentation=browser_entry_fields)
    write_search_indexes(public, index)
    footer_label = latest_notice_label(inputs.documents) + last_success_label(inputs.last_success_date)
    catalog = build_criteria_pages(groups, footer_label, names, class_headings=inputs.class_headings, public=public)
    write_annex_pages(criteria_documents, footer_label, public=public)
    write_page_redirects(catalog, inputs.redirects, public=public)
    latest_notice = latest_notice_date(inputs.documents)
    write_crawler_files(
        [(SITE_URL, latest_notice)] + [(SITE_URL + entry["path"], entry["lastmod"]) for entry in catalog],
        public=public,
    )
    page = render_index_page(catalog, footer_label, inputs.documents, latest_notice, mfds_build)
    (public / "index.html").write_text(page + "\n", encoding="utf-8")
    return len(index), len(mfds_rows), len(catalog), len(names)
