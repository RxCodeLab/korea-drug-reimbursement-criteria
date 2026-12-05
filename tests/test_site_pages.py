from urllib.parse import quote, unquote
import collections
import json
import re
import subprocess

import pytest

from drug_criteria.cli import build_site as publication_cli
from drug_criteria.contracts.product_names import ingredient_parts
from drug_criteria.search import indexes
from drug_criteria.search import names as permit_names
from drug_criteria.site import assets
from drug_criteria.site import criterion
from drug_criteria.site import data as site_data
from drug_criteria.site import home
from drug_criteria.site import inputs
from drug_criteria.site import metadata
from drug_criteria.site import urls
from drug_criteria.storage import class_names
from tests.site_test_support import normalized_document


def test_search_script_inlines_core_before_ui_with_no_placeholders_left():
    """drug_criteria/site/assets/의 search-core.js 뒤에 search-ui/order.txt 순서로 UI 모듈을 결합한다."""
    script = assets.search_script()
    assert script.index("const SearchCore=") < script.index("}=SearchCore;")
    assert "module.exports=SearchCore" in script  # Node 테스트가 잡을 수 있는 형태

    page = home.render_index_page([], "")
    assert "__SEARCH_JS__" not in page
    # 주입 플레이스홀더가 하나라도 남으면 문법 오류가 된다.
    assert not re.search(r"__[A-Z_]+__", page), "치환되지 않은 플레이스홀더가 남았습니다"
    assert "const SearchCore=" in page and "}=SearchCore;" in page


def test_static_page_has_footer_and_no_disclaimer(tmp_path, monkeypatch, site_class_names):
    normalized = tmp_path / "normalized"
    public = tmp_path / "public"
    normalized.mkdir()
    (normalized / "seq-1.json").write_text(json.dumps(normalized_document(), ensure_ascii=False), encoding="utf-8")

    publication_cli.publish(public.parent, public)
    page = (public / "index.html").read_text(encoding="utf-8")
    assert '<a href="https://github.com/RxCodeLab/korea-drug-reimbursement-criteria">데이터 수집·검증 과정 보기</a>' in page
    assert "수록 고시 중 최근 발령일: 2024-12-31" in page
    assert "new URLSearchParams(location.search).get('q')" in page
    assert "https://www.law.go.kr/LSW/admRulLsInfoP.do?admRulSeq=" in page
    assert "const mfdsTier=" not in page  # test-only reference, kept out of the page
    assert "fuzzyContains" not in page
    # 정확 일치는 순위만 올린다. 다른 검색어의 결과를 지우면 안내한 OR 검색 계약과 어긋난다.
    assert "matches.filter(match=>match[0]===0)" not in page
    assert "if(tier<4)matches.push([tier,r])" in page and "matches.sort((a,b)=>a[0]-b[0])" in page
    # Product data loads on demand; search keys are computed once at load; input is debounced.
    # The full product index is fetched only by fullIndex(); searches use fragment files first.
    assert "mfds/search-index.json" in page.split("function fullIndex()")[1].split("function productsFor")[0]
    assert page.count("mfds/search-index.json") == 1
    # Every product file is checked against the page's build.
    assert 'const mfdsBuild="' in page and "file.build!==mfdsBuild" in page
    assert "data.mfds.state==='loading')return;" in page.split("function ensureDocuments()")[1]
    assert "raw.map(searchableCriterion)" in page
    assert "setTimeout(render,150)" in page
    # Each dataset reports its own failure.
    assert "급여기준을 불러오지 못했습니다" in page and "허가 품목을 불러오지 못했습니다" in page and "사이트가 갱신되었습니다" in page
    # 상세 페이지 URL은 최신 제목이 아니라 항목 식별자에서 나온다
    assert 'href="criteria/219-dapagliflozin%EA%B2%BD%EA%B5%AC%EC%A0%9C.html"' in page
    # A group's representative is its best-tier product.
    assert "groupRepresentative(index,bucket)" in page
    # No product objects at load time; only drawn groups call materializeMfds.
    assert "function buildMfdsIndex(" in page and "function materializeMfds(" in page
    # Only the representative and history products of a drawn group become objects.
    assert "materializeMfds(index,best[1],best[0])" in page and "bucket.map(match=>materializeMfds" not in page
    # SEO: canonical·JSON-LD·크롤러 파일·정적 약제 목록
    assert '<link rel="canonical" href="https://rxcodelab.github.io/korea-drug-reimbursement-criteria/">' in page
    assert 'application/ld+json' in page and '"Dataset"' in page and '"SearchAction"' not in page
    assert "전체 수록 기준 목록 1개" in page
    assert "Dapagliflozin 경구제" in page  # JS 없이 크롤러가 읽는 정적 목록
    robots = (public / "robots.txt").read_text(encoding="utf-8")
    assert "Sitemap: https://rxcodelab.github.io/korea-drug-reimbursement-criteria/sitemap.xml" in robots
    sitemap = (public / "sitemap.xml").read_text(encoding="utf-8")
    assert "<loc>https://rxcodelab.github.io/korea-drug-reimbursement-criteria/</loc>" in sitemap
    # 항목별 정적 페이지: 파일 생성, 목록 링크, sitemap 등재, 본문·원문 링크 포함
    pages = list((public / "criteria").glob("*.html"))
    assert len(pages) == 1
    detail = pages[0].read_text(encoding="utf-8")
    assert "Dapagliflozin 경구제 급여기준 변경 이력" in detail
    assert "고시 제2024-1호" in detail
    assert "admRulLsInfoP.do?admRulSeq=seq-1" in detail
    assert 'rel="canonical"' in detail
    assert pages[0].name == "219-dapagliflozin경구제.html"
    assert sitemap.count("<loc>") == 2
    assert "<lastmod>2024-12-31</lastmod>" in sitemap
    assert '"BreadcrumbList"' in detail and '"dateModified":"2024-12-31"' in detail
    assert "history.replaceState" in page
    assert "비공식" not in page


def test_slugify_makes_stable_url_slugs():
    assert urls.slugify("Dapagliflozin 경구제 (품명: 포시가정 10밀리그램)") == (
        "dapagliflozin-경구제-품명-포시가정-10밀리그램"
    )
    assert urls.slugify("!!!") == "criteria"


def test_last_success_label_reads_state_file_and_omits_failure_detail(tmp_path, monkeypatch):
    """푸터는 마지막 수집 성공 날짜만 보여야 하고, 시도·실패 정보는 절대 담지 않아야 한다."""
    state = tmp_path / "collection.json"

    assert metadata.last_success_label(inputs.read_last_success_date(state)) == ""  # 파일이 없으면(최초 실행) 조용히 생략된다

    state.write_text(json.dumps({"last_success_date": "20260906"}), encoding="utf-8")
    label = metadata.last_success_label(inputs.read_last_success_date(state))
    assert label == "마지막 수집 성공: 2026-09-06 · "
    assert "실패" not in label and "시도" not in label and "warn" not in label

    state.write_text("not json", encoding="utf-8")
    with pytest.raises(RuntimeError):
        metadata.last_success_label(inputs.read_last_success_date(state))


def test_index_footer_shows_last_success_date_without_failure_markup(tmp_path, monkeypatch, site_class_names):
    normalized = tmp_path / "normalized"
    normalized.mkdir()
    (normalized / "seq-1.json").write_text(json.dumps(normalized_document(), ensure_ascii=False), encoding="utf-8")
    public = tmp_path / "public"
    publication_cli.publish(public.parent, public)

    def footer(content: str) -> str:
        return content.split("<footer>", 1)[1].split("</footer>", 1)[0]

    page = (tmp_path / "public" / "index.html").read_text(encoding="utf-8")
    detail = next((tmp_path / "public" / "criteria").glob("*.html")).read_text(encoding="utf-8")
    for content in (page, detail):
        section = footer(content)
        assert "수록 고시 중 최근 발령일: 2024-12-31" in section
        assert "실패" not in section and "시도" not in section and "warn" not in section

    (tmp_path / "collection.json").write_text(json.dumps({"last_success_date": "20260906"}), encoding="utf-8")
    publication_cli.publish(public.parent, public)
    page = (tmp_path / "public" / "index.html").read_text(encoding="utf-8")
    detail = next((tmp_path / "public" / "criteria").glob("*.html")).read_text(encoding="utf-8")
    for content in (page, detail):
        section = footer(content)
        assert "수록 고시 중 최근 발령일: 2024-12-31" in section
        assert "마지막 수집 성공: 2026-09-06" in section
        assert "실패" not in section and "시도" not in section and "warn" not in section


def test_identity_slug_is_stable_across_title_changes(tmp_path, monkeypatch, site_class_names):
    """같은 항목의 최신 품명이 바뀌어도 상세 페이지 URL은 그대로여야 한다(기존 URL 404 방지)."""
    normalized = tmp_path / "normalized"
    normalized.mkdir()
    first = normalized_document()
    (normalized / "seq-1.json").write_text(json.dumps(first, ensure_ascii=False), encoding="utf-8")
    public = tmp_path / "public"
    publication_cli.publish(public.parent, public)
    before = sorted(p.name for p in (tmp_path / "public" / "criteria").glob("*.html"))

    second = normalized_document()
    second["version"] = {**second["version"], "시행일자": "20260301", "발령번호": "2026-42", "행정규칙일련번호": "seq-2"}
    second["entries"][0]["title"] = "Dapagliflozin 경구제 (품명: 포시가정 10밀리그램 등)"
    (normalized / "seq-2.json").write_text(json.dumps(second, ensure_ascii=False), encoding="utf-8")
    publication_cli.publish(public.parent, public)
    after = sorted(p.name for p in (tmp_path / "public" / "criteria").glob("*.html"))

    assert before == after == ["219-dapagliflozin경구제.html"]
    assert urls.identity_slug("[일반원칙]고가의약품") == "일반원칙-고가의약품"


def test_colliding_slugs_get_order_independent_suffixes():
    """Ⅷ/Ⅸ처럼 슬러그가 겹치는 식별자는 정렬 순서와 무관하게 각자 고정 URL을 가져야 한다."""
    a = "[339]recombinantbloodcoagulationfactorⅷ-fcfusionproteinefmoroctocogα주사제"
    b = "[339]recombinantbloodcoagulationfactorⅸ-fcfusionproteineftrenonacogα주사제"
    # NFKC가 Ⅷ→viii, Ⅸ→ix로 풀어 슬러그가 애초에 다르다
    assert urls.identity_slug(a) != urls.identity_slug(b)
    assert urls.identity_slug(a).startswith("339-recombinantbloodcoagulationfactorviii")
    # 그래도 겹치는 경우(예: 특수문자만 다른 식별자)는 양쪽 모두 해시 접미어를 받는다
    c, d = "[100]drug+a", "[100]drug-a"
    assert urls.identity_slug(c) == urls.identity_slug(d)
    forward = urls.page_slugs([c, d])
    backward = urls.page_slugs([d, c])
    assert forward == backward
    assert forward[c] != forward[d] and all(slug.startswith("100-drug-a-") for slug in forward.values())
    assert urls.page_slugs([c]) == {c: "100-drug-a"}


def test_korean_names_prefer_shared_prefix_and_originator(monkeypatch):
    assert ingredient_parts("[M1]메글루민|[M1]메글루민|[M2]도타") == ["메글루민", "도타"]
    assert permit_names.brand_name("포시가정10밀리그램(다파글리플로진프로판디올수화물)") == "포시가정"
    labels = collections.Counter({"다파글리플로진프로판디올수화물": 5, "다파글리플로진": 1, "다파글리플로진 + 메트포르민": 3})
    assert permit_names.korean_ingredient(labels) == "다파글리플로진"
    assert permit_names.korean_ingredient(collections.Counter({"암피실린나트륨 + 설박탐나트륨": 2})) == "암피실린나트륨 + 설박탐나트륨"

    product = lambda seq, name, ingr, permit, status="정상", cancel="": {
        "item_seq": seq, "item_name": name, "main_item_ingr": ingr, "main_item_ingr_eng": "Dapagliflozin",
        "permit_date": permit, "status": status, "cancel_date": cancel}
    products = [
        product("3", "다파진정10밀리그램", "[M1]다파글리플로진프로판디올수화물", "20230101"),
        product("1", "포시가정10밀리그램(다파글리플로진프로판디올수화물)", "[M1]다파글리플로진프로판디올수화물", "20131126", "취하", "20240425"),
        product("2", "포시가정5밀리그램(다파글리플로진프로판디올수화물)", "[M1]다파글리플로진프로판디올수화물", "20131126", "취하", "20240425"),
        product("4", "무관정", "[M9]무관", "20200101"),
        product("7", "만료정10밀리그램", "[M1]다파글리플로진프로판디올수화물", "20200101", "유효기간만료", "20250101"),
    ]
    products[3]["main_item_ingr_eng"] = "Unrelated"
    # 만료정 is neither the originator nor marketed, so it is not listed.
    groups = [[{"identity": "k", "title": "Dapagliflozin 경구제 (품명: 다파엔정 등)"}]]
    names = permit_names.criteria_names(groups, products)["k"]
    assert names == {"ingredient": "다파글리플로진", "brands": [("포시가정", "2024-04-25 허가 취하"), ("다파진정", "")]}
    assert permit_names.withdrawal_label({"status": "유효기간만료", "cancel_date": "20250522"}) == "2025-05-22 허가 유효기간만료"
    assert permit_names.withdrawal_label({"status": "폐업", "cancel_date": "20230927"}) == "2023-09-27 업체 폐업"
    assert permit_names.withdrawal_label({"status": "정상", "cancel_date": ""}) == ""
    assert indexes.name_aliases(names) == "다파글리플로진\n포시가정, 다파진정"
    assert permit_names.base_ingredient("리오시구앗(미분화)") == "리오시구앗"
    assert permit_names.base_ingredient("펙수프라잔염산염") == "펙수프라잔"
    assert permit_names.base_ingredient("발프로산") == "발프로산"
    assert permit_names.base_ingredient("미분화부데소니드") == "부데소니드"
    assert permit_names.base_ingredient("오데빅시바트1.5수화물") == "오데빅시바트"
    # The notice's own title comes first; the 식약처 name follows in parentheses.
    assert criterion.page_heading("Dapagliflozin 경구제", {**names, "ingredient": "다파글리플로진"}) == (
        "Dapagliflozin 경구제 급여기준 변경 이력 (다파글리플로진)")
    # Long or missing Korean names are left out.
    assert criterion.page_heading("Agalsidase β 35mg 주사제", {**names, "ingredient": "아갈시다제베타(재조합인간알파갈락토시다제A)"}) == (
        "Agalsidase β 35mg 주사제 급여기준 변경 이력")
    assert criterion.page_heading("Dapagliflozin 경구제", None) == "Dapagliflozin 경구제 급여기준 변경 이력"
    # Injection criteria list injection products only.
    injection = [{**products[0], "item_seq": "5", "item_name": "다파주"}, {**products[0], "item_seq": "6", "item_name": "다파정"}]
    only = permit_names.criteria_names([[{"identity": "i", "title": "Dapagliflozin 주사제"}]], injection)["i"]
    assert only["brands"] == [("다파주", "")]


def test_page_receives_product_suffixes_longest_first():
    """productBase는 drug_criteria/site/assets/search-core.js에서 먼저 맞는 접미사를 사용한다."""
    lengths = [len(suffix) for suffix in permit_names.PRODUCT_STRIPPED]
    assert lengths == sorted(lengths, reverse=True)
    assert {"프로판디올수화물", "오수화물", "염산염"} <= set(permit_names.PRODUCT_STRIPPED)
    page = home.render_index_page([], "")
    injected = page.split("const productSuffixes=", 1)[1].split(";", 1)[0]
    assert json.loads(injected) == list(permit_names.PRODUCT_STRIPPED)


def test_criteria_page_links_general_principle_and_siblings(tmp_path, monkeypatch):
    public = tmp_path / "public"
    document = normalized_document()
    drug, notice = document["entries"]
    drug.update(class_no="396", class_header="[396] 당뇨병용제", block_identity="[396]dapagliflozin경구제",
                body="[일반원칙] 당뇨병용제 “세부사항” 범위 내")
    sibling = {**drug, "title": "Empagliflozin 경구제", "block_identity": "[396]empagliflozin경구제", "body": "본문"}
    general = {**drug, "class_no": "일반원칙", "class_header": "[일반원칙] 당뇨병용제", "title": "당뇨병용제",
               "block_identity": "[일반원칙]당뇨병용제", "body": "일반원칙 본문"}
    document["entries"] = [drug, sibling, general, notice]

    headings = class_names.resolve_class_headings([document], {})
    catalog = criterion.build_criteria_pages(site_data.criteria_groups([document]), "", class_headings=headings, public=public)

    page = (public / "criteria" / "396-dapagliflozin경구제.html").read_text(encoding="utf-8")
    assert '함께 적용되는 일반원칙: <a href="%EC%9D%BC%EB%B0%98%EC%9B%90%EC%B9%99-%EB%8B%B9%EB%87%A8%EB%B3%91%EC%9A%A9%EC%A0%9C.html">당뇨병용제</a>' in page
    assert "같은 분류의 급여기준" in page and "Empagliflozin 경구제" in page
    listing = home.static_drug_list(catalog)
    # General principles come first, then classes by number.
    assert "<h3>일반원칙</h3>" in listing and listing.index("<h3>일반원칙</h3>") < listing.index("[396] 당뇨병용제")


def test_site_files_are_copied_except_readme(tmp_path, monkeypatch):
    site = tmp_path / "site"
    public = tmp_path / "public"
    site.mkdir()
    public.mkdir()
    (site / "README.txt").write_text("notes", encoding="utf-8")
    (site / "naverabc.html").write_text("naver-site-verification: naverabc.html", encoding="utf-8")
    assets.copy_static_files(site, public=public)
    assert (public / "naverabc.html").is_file() and not (public / "README.txt").exists()


def test_korean_ingredient_handles_spelling_salts_and_forms():
    Counter = collections.Counter
    # Spelling variants: the majority name wins instead of their shared prefix (was '클래리').
    assert permit_names.korean_ingredient(Counter({"클래리트로마이신": 171, "클래리트로마이신제피과립": 41,
                                                 "클래리스로마이신제피과립": 1}), "Clarithromycin") == "클래리트로마이신"
    assert permit_names.korean_ingredient(Counter({"사이클로스포린": 33, "시클로스포린": 4}), "Cyclosporine") == "사이클로스포린"
    # A salt named in the English title stays (was '디메틸').
    assert permit_names.korean_ingredient(Counter({"디메틸푸마르산염(미분화)": 2, "디메틸푸마르산염": 2}),
                                        "Dimethyl fumarate") == "디메틸푸마르산염"
    # A shorter base covers longer products that start with it.
    assert permit_names.korean_ingredient(Counter({"아데노신트리포스페이트이나트륨삼수화물": 11, "아데노신": 2}),
                                        "Adenosine") == "아데노신"
    assert permit_names.korean_ingredient(Counter({"란소프라졸과립": 2}), "Lansoprazole") == "란소프라졸"
    # Products without a recorded ingredient do not blank the name.
    assert permit_names.korean_ingredient(Counter({"": 1, "아스피린": 5}), "Aspirin") == "아스피린"
    assert permit_names.korean_ingredient(Counter({"": 3}), "Aspirin") == ""


def test_criteria_listing_several_drugs_get_no_korean_name():
    item = {"item_seq": "1", "item_name": "란스톤캡슐", "main_item_ingr": "[M1]란소프라졸과립",
            "main_item_ingr_eng": "Lansoprazole", "permit_date": "20200101", "status": "정상"}
    title = "프로톤 펌프 억제 경구제 Omeprazole(품명: 유한로섹캡슐 등), Lansoprazole(품명: 란스톤캡슐 등)"
    assert permit_names.criteria_names([[{"identity": "k", "title": title}]], [item]) == {}


def test_unique_titles_fall_back_to_the_full_notice_title():
    group = lambda identity, title: [{"identity": identity, "title": title, "class_no": "395"}]
    groups = [group("a", "Agalsidase β 35mg 주사제 (품명: 파브라자임주)"), group("b", "Cyclosporine 경구제 (품명: 사이폴엔)"),
              group("c", "Cyclosporine 경구제 (품명: 산디문)")]
    names = {"a": {"ingredient": "아갈시다제베타", "brands": []}}
    titles = criterion.unique_titles(groups, names)
    assert titles == {"a": "Agalsidase β 35mg 주사제 급여기준 변경 이력 (아갈시다제베타)",
                      "b": "Cyclosporine 경구제 (품명: 사이폴엔) 급여기준 변경 이력",
                      "c": "Cyclosporine 경구제 (품명: 산디문) 급여기준 변경 이력"}


def test_catalog_groups_by_class_number_across_header_wordings():
    entry = lambda title, header: {"title": title, "path": f"criteria/{title}.html", "class_no": "142", "class_header": header}
    listing = home.static_drug_list([entry("A", "[142] 자격요법제"), entry("B", "[142] 자격료법제"),
                                           entry("C", "[142] 자격요법제")])
    assert listing.count("<h3>") == 1 and "<h3>[142] 자격요법제</h3>" in listing


def test_class_heading_resolver_uses_newest_named_notice_and_table_fallback():
    older, latest_named, latest_bare = [normalized_document() for _ in range(3)]
    older["entries"][0]["class_header"] = "[219] 이전 명칭"
    latest_named["version"]["발령일자"] = "20250101"
    latest_named["entries"][0]["class_header"] = "[219] 최근 명칭"
    latest_bare["version"]["발령일자"] = "20250102"
    latest_bare["entries"][0]["class_header"] = "[219]"
    latest_bare["entries"].extend([
        {**latest_bare["entries"][0], "class_header": "[219]   "},
        {**latest_bare["entries"][0], "class_no": "123", "class_header": "[123]"},
        {**latest_bare["entries"][0], "class_no": "999", "class_header": "[123] 다른 분류"},
    ])

    assert class_names.resolve_class_headings(
        [latest_bare, older, latest_named], {"219": "식약처 명칭", "123": "자율신경제"},
    ) == {"219": "[219] 최근 명칭", "123": "[123] 자율신경제"}


def test_resolved_class_headings_for_pages_and_bare_search_rows(tmp_path, monkeypatch):
    old, recent = [normalized_document() for _ in range(2)]
    old["entries"][0]["class_header"] = "[219] 고시 명칭"
    recent["version"].update(시행일자="20250201", 발령일자="20250130", 행정규칙일련번호="seq-2")
    recent["entries"][0]["class_header"] = "[219]"
    headings = class_names.resolve_class_headings([old, recent], {})
    catalog = criterion.build_criteria_pages(
        site_data.criteria_groups([old, recent]), "", class_headings=headings, public=tmp_path,
    )

    assert "<h3>[219] 고시 명칭</h3>" in home.static_drug_list(catalog)
    page = (tmp_path / unquote(catalog[0]["path"])).read_text(encoding="utf-8")
    assert "› [219] 고시 명칭</nav>" in page

    old["entries"][0]["class_header"] = "[219] 원래 검색 문구"
    rows = indexes.build_index([old, recent], class_headings=headings)
    assert [r["class_header"] for r in rows if r["class_no"]] == ["[219] 원래 검색 문구", "[219] 고시 명칭"]


def test_product_link_searches_names_without_punctuation():
    newest = {"title": "Tiotropium 흡입제 (품명: 스피리바)", "class_no": "229", "class_header": "[229] 기타",
              "effective_date": "20250101", "notice_date": "20241231", "notice_number": "2024-1", "sequence": "s",
              "action": "변경", "body": "본문"}
    names = {"ingredient": "티오트로퓸 · 브롬화티오트로피움", "brands": []}
    page = criterion.criteria_page(newest, [newest], "criteria/x.html", names)
    assert 'href="../?q=%ED%8B%B0%EC%98%A4%ED%8A%B8%EB%A1%9C%ED%93%B8"' in page  # '티오트로퓸' only: one phrase
    assert (
        '<p class="meta permit-names">식약처 허가 성분명: 티오트로퓸 · 브롬화티오트로피움</p>'
        f'<p class="ingredient-search"><a href="../?q={quote("티오트로퓸")}">이 성분으로 검색</a></p>'
    ) in page
    combo = {**newest, "title": "Nirmatrelvir+ Ritonavir 경구제 (품명: 팍스로비드정)"}
    page = criterion.criteria_page(combo, [combo], "criteria/y.html", {"ingredient": "니르마트렐비르 + 리토나비르", "brands": []})
    assert 'href="../?q=Nirmatrelvir"' in page


def test_search_and_detail_heading_landmarks():
    catalog = [{"class_no": "219", "class_header": "[219] 기타", "title": "시험약", "path": "criteria/drug.html"}]
    page = home.render_index_page(catalog, "")
    before_script = page.split("<script>", 1)[0]
    assert re.findall(r"<h([1-6])\b", before_script) == ["1", "2", "3"]
    assert re.search(r'<div class="bar-input" role="search" aria-label="[^"]+"><input id="q"', before_script)
    newest = site_data.criteria_groups([normalized_document()])[0][0]
    detail = criterion.criteria_page(newest, [newest], "criteria/drug.html")
    assert re.search(r'<main>\s*<h1>.*</article>\s*<div class="criterion-context">.*</div>\s*</main>\s*<footer>', detail, re.S)


def test_notice_dates_are_escaped_in_published_markup(tmp_path, monkeypatch, site_class_names):
    public = tmp_path / "public"
    normalized = tmp_path / "normalized"
    normalized.mkdir()
    document = normalized_document()
    document["version"].update({"발령일자": "<b>20261", "시행일자": "<b>20261", "발령번호": "<i>시험"})
    (normalized / "seq-1.json").write_text(json.dumps(document, ensure_ascii=False), encoding="utf-8")
    status = tmp_path / "collection.json"
    status.write_text(json.dumps({"last_success_date": "<u>20261"}), encoding="utf-8")
    publication_cli.publish(public.parent, public)
    index = (public / "index.html").read_text()
    detail = next((public / "criteria").glob("*.html")).read_text()
    for page in (index, detail):
        assert "최근 발령일: &lt;b&gt;2-02-61" in page
        assert "마지막 수집 성공: &lt;u&gt;2-02-61" in page
    assert "&lt;b&gt;2-02-61 시행" in detail
    assert "고시 제&lt;i&gt;시험호" in detail
    assert "<b>" not in index + detail and "<u>" not in index + detail
    assert "<lastmod>&lt;b&gt;2-02-61</lastmod>" in (public / "sitemap.xml").read_text()


@pytest.mark.parametrize(("url", "allowed"), [
    ("https://www.hira.or.kr/path", True),
    ("https://repository.hira.or.kr/path", True),
    ("http://www.hira.or.kr/path", False),
    ("https://www.hira.or.kr.example.invalid/", False),
    ("https://www.hira.or.kr@elsewhere.invalid/", False),
    ("mailto:review@example.invalid", False),
])
def test_criterion_hira_href_requires_official_https_host(url, allowed):
    newest = site_data.criteria_groups([normalized_document()])[0][0]
    newest["hira_url"] = url
    page = criterion.criteria_page(newest, [newest], "criteria/drug.html")
    assert (f'href="{url}"' in page) is allowed
    assert "건강보험심사평가원 보험인정기준" in page


def test_criterion_hira_href_normalizes_equivalent_default_port():
    newest = site_data.criteria_groups([normalized_document()])[0][0]
    newest["hira_url"] = "HTTPS://WWW.HIRA.OR.KR:0443/rc/"
    page = criterion.criteria_page(newest, [newest], "criteria/drug.html")
    assert 'href="https://www.hira.or.kr/rc/"' in page
    for url in ("https://www.hira.or.kr:444/rc/", "https://@www.hira.or.kr/",
                "https://www.hira.or.kr/\\path", "https://www.hira.or.kr/\tpath"):
        assert not urls.official_hira_url(url)


def test_mobile_sticky_search_keeps_date_hint_with_input_and_navigation_below():
    page = home.render_index_page([], "")
    assert re.search(r"@media\(width > 600px\)\{\.bar\{position:sticky;", page)
    assert re.search(r"@media\(max-width:600px\)\{\.bar\{display:contents\}\.bar-input\{position:sticky;", page)
    assert re.search(
        r'id="q"[^>]*aria-describedby="search-scope query-help"[^>]*><p id="search-scope">[^<]*</p><p id="query-help">[^<]*'
        r'<span>YYYY-MM-DD</span></p></div><nav[^>]*aria-label="검색 결과 바로가기"><p id="result-counts"',
        page,
    )
    assert re.search(r'<p id="search-scope">보건복지부 고시·심평원 보험인정기준과 식약처 허가사항을 찾습니다\. 심평원 책자 기준은 제목·분류·날짜로 찾습니다\.</p>', page)
    assert "바로 표시합니다" not in page and "search-guidance" not in page


def test_product_prose_wraps_by_word_without_the_latest_revision_box():
    page = home.render_index_page([], "")
    assert re.search(r"\.ee\{[^}]*word-break:keep-all;overflow-wrap:break-word;[^}]*background:var\(--soft\)", page)
    assert ".product+.product{border-block-start:1px solid var(--line)}" in page
    assert not re.search(r"(?:details\.product|\.product \.current)\{[^}]*border", page)


def test_mobile_revision_source_and_summary_have_separate_touch_targets():
    page = home.render_index_page([], "")
    assert re.search(r"@media\(max-width:600px\)\{[^@]*\.revision-source a[^{}]*\{[^}]*min-height:44px", page)
    assert re.search(r"@media\(max-width:600px\)\{[^@]*summary\{min-height:44px", page)
    assert ".criterion-revision>.rev{margin-top:.5rem}" in page


def test_search_section_heading_uses_spacing_and_sibling_dividers():
    page = home.render_index_page([], "")
    assert re.search(r"\.block>h2,\.related>summary>h2\{[^{}]*font-weight:700", page)
    assert re.search(r"\.single-criterion>\.criterion\{[^{}]*border-inline-start", page)
    assert re.search(r"\.criterion\+\.criterion[^{}]+\{border-top:1px solid var\(--line\)", page)


def test_search_scroll_margin_covers_nested_results_and_recovery():
    page = home.render_index_page([], "")
    selectors = re.search(r"^([^{}\n]+)\{scroll-margin-top:var\(--search-scroll-margin\)\}", page, re.M)
    assert selectors
    for target in (".block", ".criterion", ".product", "h4", "#section-recovery .search-failure"):
        assert target in selectors[1]


def test_home_examples_come_from_the_latest_revision():
    def document(date, entries):
        return {"version": {"시행일자": date}, "entries": [
            {"class_no": number, "action": action, "title": title} for number, action, title in entries
        ]}

    older = document("20260101", [("119", "신설", "Older 주사제")])
    latest = document("20260201", [
        ("119", "삭제", "Deleted 경구제"),
        ("119", "변경", "한글 성분 경구제"),
        ("일반원칙", "변경", "일반 기준"),
        ("119", "신설", "[119] A&B 주사제 (품명: 예시)"),
        ("119", "변경", "A&B 경구제"),
        ("", "notice", "고시문"),
    ])
    extra = document("20260201", [("119", "변경", "Second"), ("119", "변경", "Third"), ("119", "변경", "Fourth")])

    def chips(page):
        return re.findall(r'<button type="button" data-q="([^"]+)">([^<]+)</button>', page)

    page = home.render_index_page([], "", [latest, older])
    assert "recent-revisions" not in page and not any(label.startswith(("신설", "변경")) for _, label in chips(page))
    assert chips(page) == [("A&amp;B", "A&amp;B"), ("한글 성분", "한글 성분"), ("2026-02-01", "2026-02-01 시행분")]
    assert chips(home.render_index_page([], "", [latest, extra, older])) == [
        ("A&amp;B", "A&amp;B"), ("한글 성분", "한글 성분"), ("Second", "Second"), ("Third", "Third"),
        ("2026-02-01", "2026-02-01 시행분"),
    ]
    assert chips(home.render_index_page([], "", [])) == [("다파글리플로진", "다파글리플로진"), ("자렐토", "자렐토")]


def test_home_example_slots_are_unique_by_search_phrase():
    document = normalized_document()
    document["entries"] = [
        {"class_no": "119", "action": action, "title": title}
        for action, title in (
            ("신설", "Drug Name 주사제"), ("변경", "drug  name 경구제"),
            ("변경", "Second 경구제"), ("변경", "Third 경구제"), ("변경", "Fourth 경구제"),
        )
    ]
    chips = re.findall(r'data-q="([^"]+)"', home.intro_html([document]))
    assert chips[:-1] == ["Drug Name", "Second", "Third", "Fourth"]


def test_hira_search_and_static_detail_share_ascii_host_policy():
    url_cases = {
        "https://ｗｗｗ.hira.or.kr:0443/rc/": "",
        "https://www.hira.or.Kr:000443/rc/": "",
        "HTTPS://WWW.HIRA.OR.KR:0443/rc/": "https://www.hira.or.kr/rc/",
    }
    script = """
const vm = require('node:vm');
const { readFileSync } = require('node:fs');
const ui = readFileSync('drug_criteria/site/assets/search-ui/criteria.js', 'utf8');
const officialHiraUrl = vm.runInNewContext(
  ui.slice(ui.indexOf('function officialHiraUrl'), ui.indexOf('function revisionNode')) + 'officialHiraUrl',
  { URL, TypeError }
);
process.stdout.write(JSON.stringify(process.argv.slice(1).map(officialHiraUrl)));
"""
    result = subprocess.check_output(["node", "-e", script, *url_cases], text=True)
    assert json.loads(result) == list(url_cases.values())
    assert [urls.official_hira_url(url) for url in url_cases] == list(url_cases.values())


def test_mobile_result_count_and_recovery_links_have_touch_height():
    page = home.render_index_page([], "")
    assert re.search(r'@media\(max-width:600px\)\{[^@]*#result-counts a,#status a\[href="#recovery-mfds"\]'
                     r'\{[^}]*min-height:44px', page)


def test_mobile_sibling_criteria_separate_multiline_links():
    record = site_data.criteria_groups([normalized_document()])[0][0]
    page = criterion.criteria_page(record, [record], "criteria/drug.html", siblings=[("기준", "other.html")])
    assert re.search(r"@media\(max-width:600px\)\{[^@]*\.siblings li \+ li\{margin-top:\.75rem", page)
