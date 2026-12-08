import argparse
import re
import sys
import webbrowser
from pathlib import Path

from drug_criteria.contracts.hira_products import PRODUCT_CARD_PREVIEW, product_route
from drug_criteria.contracts.paths import DATA
from drug_criteria.contracts.site_series import attachment_label, book_page_label, notice_heading, notice_history_lines, series_evidence
from drug_criteria.search.local import (
    SIMILAR_NOTE, TIER_LABELS, CriterionGroup, checked_lookup, collapse_search_whitespace, date_label, group_documents, lookup_candidates, matches,
    rank_criteria, role_rank, search_phrase,
)
from drug_criteria.contracts.criterion_codes import code_key, criterion_code_postings
from drug_criteria.search.drug_targets import TARGET_CODES, TARGET_INDEX, TARGET_LINK, code_shard, resolve_targets
from drug_criteria.search.products import product_groups, product_results
from drug_criteria.search.query_shape import brand_query, criteria_phrase, product_query, products_first, query_shape, title_names_brand
from drug_criteria.site.presentation.search_report import action_label, build_html_report, product_facts, revision_date, revision_header
from drug_criteria.storage import search_records
from drug_criteria.storage.search_records import LookupProblem, SearchFallback


_WARNINGS = {
    SearchFallback.DATABASE_UNREADABLE: "경고: 검색 DB를 읽을 수 없어 게시 색인을 사용합니다.",
    SearchFallback.INDEX_UNPAIRED: (
        "경고: 게시 색인과 검색 DB의 일치를 확인할 수 없어 제품명 별칭과 추가 기준 이력을 검색에 포함하지 않습니다. "
        "`python build_site.py`를 실행하세요."
    ),
    SearchFallback.INGEST_REQUIRED: (
        "경고: 게시 색인과 검색 DB의 일치를 확인할 수 없어 제품명 별칭과 추가 기준 이력을 검색에 포함하지 않습니다. "
        "`python ingest.py` 실행 후 `python build_site.py`를 실행하세요."
    ),
}


_LOOKUP_WARNINGS = {
    LookupProblem.CHECKSUM: "경고: 유사 기준 자료의 체크섬이 게시 페이지와 달라 유사 기준을 표시하지 않습니다.",
    LookupProblem.UNREADABLE: "경고: 유사 기준 자료를 읽을 수 없어 유사 기준을 표시하지 않습니다.",
}


def published_lookup(site: Path | None, index_hashes: dict[str, str] | None) -> dict | None:
    value, problem = search_records.read_published_lookup(site)
    if problem is not None:
        print(_LOOKUP_WARNINGS[problem], file=sys.stderr)
        return None
    if value is None:
        return None
    try:
        lookup = checked_lookup(value)
    except ValueError:
        print("경고: 유사 기준 자료 형식을 확인할 수 없어 유사 기준을 표시하지 않습니다.", file=sys.stderr)
        return None
    if index_hashes is None or lookup["index_sha256"] != index_hashes.get("search-index.json"):
        print("경고: 유사 기준 자료가 검색에 사용한 색인과 같은 빌드가 아니어서 유사 기준을 표시하지 않습니다.",
              file=sys.stderr)
        return None
    return lookup


def published_targets(site: Path | None, phrase: str) -> list[dict]:
    shard = code_shard(code_key(phrase))
    index, shards, problem = search_records.read_published_targets(
        site, TARGET_INDEX, f"{TARGET_CODES}/{shard}.json" if shard else "", shard)
    if problem is not None:
        print("경고: 약제 대상 자료를 확인할 수 없습니다.", file=sys.stderr)
    root = site if site is not None else search_records.PUBLIC
    return [{**target, "path": str(root / target["path"])} for target in resolve_targets(index, shards, phrase)]


class SearchArgumentParser(argparse.ArgumentParser):
    def error(self, message: str) -> None:
        self.exit(2, "오류: 명령줄 인수가 올바르지 않습니다. 사용법은 `python search.py --help`로 확인하세요.\n")


class KoreanHelpFormatter(argparse.HelpFormatter):
    def add_usage(self, usage, actions, groups, prefix=None):
        super().add_usage(usage, actions, groups, "사용법: ")


def main() -> None:
    parser = SearchArgumentParser(description="급여기준 변경 이력을 검색합니다.",
                                  add_help=False, formatter_class=KoreanHelpFormatter)
    parser.add_argument_group("위치 인수").add_argument(
        "terms", metavar="검색어", nargs="*", help="검색할 기준명·성분명·제품명 또는 문구")
    options = parser.add_argument_group("선택 인수")
    options.add_argument("-h", "--help", action="help", help="도움말을 표시하고 종료")
    options.add_argument("--no-open", action="store_true", help="HTML 보고서를 브라우저에서 열지 않음")
    options.add_argument("--site", type=Path, help="검색할 로컬 게시 빌드 경로")
    args = parser.parse_args()
    terms = [collapse_search_whitespace(" ".join(args.terms))]
    if not search_phrase(terms):
        parser.exit(2, "오류: 검색어가 필요합니다.\n")
    try:
        if args.site:
            published = search_records.read_published_indexes(args.site)
            if published is None:
                raise RuntimeError("지정한 경로의 게시 색인을 읽을 수 없습니다.")
            source, everything = "게시 색인", published[0]
            index_hashes = published[1]
        else:
            snapshot = search_records.search_records()
            source = "게시 색인" if snapshot.published else "SQLite 검색 DB"
            if snapshot.fallback is not None:
                print(_WARNINGS[snapshot.fallback], file=sys.stderr)
            everything = snapshot.records
            index_hashes = snapshot.index_hashes
    except RuntimeError as exc:
        parser.exit(2, f"오류: {exc}\n")
    lookup = published_lookup(args.site, index_hashes)
    phrase = search_phrase(terms)
    key, _ = product_query(phrase)
    products_index, product_problem = search_records.read_published_products(
        args.site, key=key, route=product_route(key, code_key(phrase)))
    if product_problem is not None or (products_index is not None and (
            not isinstance(products_index, dict) or products_index.get("version") != 1)):
        print("경고: 약가기준 품목 자료를 확인할 수 없습니다.", file=sys.stderr)
        products_index = None
    aliases = products_index["aliases"] if products_index else {}
    effective = criteria_phrase(phrase, aliases, lookup)
    brand = brand_query(products_index, phrase)
    posted_codes = criterion_code_postings(everything)
    by_key: dict[str, list[dict]] = {}
    for record in everything:
        if not record.get("role"):
            by_key.setdefault(record["key"], []).append(record)
    documents = [record for record in everything if record.get("role") and matches(record, effective)]
    criterion_groups = rank_criteria(
        [record for record in everything if not record.get("role")
         and (matches(record, effective) or brand and title_names_brand(record["title"], brand[0]))],
        effective, lookup_candidates(lookup, effective, posted_codes.get(code_key(effective), ())),
        lambda key: by_key.get(key, []), brand=brand)
    products = product_results(products_index, phrase)
    grouped_products = product_groups(products)
    lead_products = products_first(query_shape(phrase, aliases,
                                               {code.lower() for row in products
                                                for code in (row["insurance_code"], row["ingredient_code"])},
                                               posted_codes.keys() | (lookup["codes"].keys() if lookup else set())),
                                   any(group.tier == "exact_code" for group in criterion_groups))
    direct = [group for group in criterion_groups if group.tier != "semantic"]
    similar = len(criterion_groups) - len(direct)
    criteria = [record for group in direct for record in group.records]
    document_groups = group_documents(documents)

    print(f"검색 출처: {source}")
    for target in published_targets(args.site, phrase):
        print(f"약제 대상: {target['label']} ({target['level']}) · {target['reason']}")
        print(f"  {TARGET_LINK} {target['path']}")
    count_label = "수록 이력" if any(record.get("book_pages") for record in criteria) else "개정 이력"
    similar_label = f" · 유사 기준 {similar}개" if similar else ""
    print(f"검색어: {terms} — 급여기준 {len(direct)}개 · {count_label} {len(criteria)}건{similar_label} · "
          f"관련 문서 {len(documents)}건" + (f" · 약가기준 품목 {len(products)}개" if products else ""))
    if lead_products:
        print_products(grouped_products[:1])
    for position, group in enumerate(criterion_groups):
        items = group.records
        newest = items[0]
        label = f" · {TIER_LABELS[group.tier]}" if group.tier in TIER_LABELS else ""
        if group.tier == "semantic" and position == len(direct):
            print(f"\n{SIMILAR_NOTE}")
        print(f"\n== {newest['title'][:80]}{label}")
        if newest.get("series_label"):
            print(f"  {newest['series_label']}")
        for record in items:
            label = action_label(record["action"])
            if record.get("series"):
                facts = [revision_date(record), notice_heading(record), *series_evidence(record, date_label)]
                if record.get("notice_url"):
                    facts.append(record["notice_url"])
                if record.get("book_pages"):
                    facts.extend((book_page_label(record), record["source_url"]))
                elif not record.get("notice_url"):
                    facts.append(label)
                    if record.get("attachment_name"):
                        facts.append(attachment_label(record))
                print("  " + " · ".join(filter(None, facts)))
                for line in notice_history_lines(record, date_label):
                    print("    " + line)
            else:
                print(f"  {revision_header(record['effective_date'], record['notice_number'])} · {label}")
    print_products(grouped_products[1:] if lead_products else grouped_products)
    if documents:
        print(f"\n관련 고시문 및 첨부자료 {len(documents)}건")
        for items in document_groups:
            head = items[0]
            roles = " ".join(action_label(role) for role in sorted({record["role"] for record in items}, key=role_rank))
            print(f"\n  {revision_header(head['effective_date'], head['notice_number'])} · {roles}")
            for record in items:
                print(f"    [{action_label(record['role'])}] {record.get('source_name') or record['title']}")

    out = DATA / f"report_{re.sub(r'[^A-Za-z0-9가-힣]+', '_', '_'.join(terms))[:50]}.html"
    try:
        latest = search_records.latest_notice()
        restored = search_records.restore_truncated_bodies([*documents, *(record for group in criterion_groups
                                                                           for record in group.records)])
        report_groups, position = [], len(documents)
        for group in criterion_groups:
            report_groups.append(CriterionGroup(group.tier, restored[position:position + len(group.records)]))
            position += len(group.records)
        out.write_text(build_html_report(terms, restored[:len(documents)], latest, criterion_groups=report_groups,
                                         products=grouped_products, lead_products=lead_products), encoding="utf-8")
    except OSError:
        parser.exit(2, f"오류: HTML 보고서를 저장할 수 없습니다: {out}\n")
    print(f"\nHTML 보고서: {out}")
    if not args.no_open:
        try:
            webbrowser.open(out.as_uri())
        except Exception:
            pass


def print_products(groups: list[tuple[str, list[dict]]]) -> None:
    for ingredient, products in groups:
        if len(products) == 1:
            heading = f"{products[0]['name']} · {products[0]['insurance_code']}"
        else:
            label = products[0]["ingredient_name"] or ingredient.partition(":")[2] or ingredient
            heading = f"{label} · {len(products):,}개 품목"
        print(f"\n== {heading} · 약가기준")
        for product in products[:PRODUCT_CARD_PREVIEW]:
            print(f"  {product['name']} · " + " · ".join(product_facts(product)))
            if product.get("criterion_title"):
                print(f"  급여기준 {product['criterion_title']} · {product['criterion_path']}")


if __name__ == "__main__":
    sys.argv[0] = "python -m drug_criteria.cli.search"
    main()
