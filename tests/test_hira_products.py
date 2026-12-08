import gzip
import json
import os
from hashlib import sha256
from pathlib import Path

import pytest

from drug_criteria.cli.fetch_hira_products import collect_products
from drug_criteria.contracts.hira_products import API_FIELDS, PRODUCTS_FILE, PRODUCT_FIELDS, PROVENANCE_FILE, product_route, product_shard_path
from drug_criteria.contracts.criterion_codes import cited_codes, code_key, criterion_code_postings
from drug_criteria.search.indexes import criteria_index_bytes
from drug_criteria.search.local import lookup_candidates, rank_criteria
from drug_criteria.search.products import product_groups, product_index, product_results
from drug_criteria.search.product_shards import gzip_size, product_shards
from drug_criteria.search.query_shape import brand_query, compact_name, criteria_phrase, product_query_key, products_first, query_shape
from drug_criteria.site.presentation.search_report import product_facts
from drug_criteria.sources.hira import products
from drug_criteria.storage import hira_products
from drug_criteria.storage.hira_products import product_snapshot_path, read_products, store_products
from drug_criteria.storage.search_records import LookupProblem, read_published_products


FIXTURES = Path(__file__).with_name("fixtures")
LIPITOR = (FIXTURES / "hira-products" / "lipitor.xml").read_bytes()


def source_product(sample, **changes):
    row = sample | changes
    source = dict(zip(API_FIELDS, [row[field] for field in PRODUCT_FIELDS], strict=True))
    if row.get("class_no"):
        source["meftDivNo"] = row["class_no"]
    return row | {"source_fields": source}


def test_query_shapes_and_order():
    fixture = json.loads((FIXTURES / "query_shapes.json").read_bytes())
    for phrase, shape, exact_criterion, leads in fixture["cases"]:
        actual = query_shape(phrase, fixture["names"], fixture["product_codes"], fixture["citations"])
        assert actual == shape, phrase
        assert products_first(actual, exact_criterion) == leads, phrase
    assert product_query_key("리피토 정", fixture["names"]) == "리피토"
    lookup = {"terms": {"고지혈증치료제": [1, []]}, "title_terms": {}}
    assert criteria_phrase("고지혈증 치료제", {}, lookup) == "고지혈증치료제"
    assert {criteria_phrase(phrase, fixture["names"], None)
            for phrase in ("키트루다", "펨브롤리주맙", "pembrolizumab")} == {"pembrolizumab"}


def test_printed_procedure_codes_share_the_exact_posting():
    fixture = json.loads((FIXTURES / "query_shapes.json").read_bytes())
    codes = cited_codes("진정관리료(나-799) 기준")
    assert codes == {"나799"}
    postings = criterion_code_postings([{"key": "sedation", "cited_codes": codes}])
    for phrase in fixture["procedure_queries"]:
        assert code_key(phrase) == "나799"
        assert lookup_candidates(None, phrase, postings[code_key(phrase)]).codes == ("sedation",)


def test_fee_code_requires_a_whole_token_and_an_exact_posting():
    codes = cited_codes("HLA-B5801 또는 HLA–B5801 검사. 진정내시경(나759-1, EZ942) 기준.")
    assert codes == {"나759-1", "ez942"}
    for phrase in ("B5801", "999999", "EZ941"):
        assert query_shape(phrase, citations=codes) == "general"
    assert query_shape("EZ942", citations=codes) == "code"


def test_shared_product_routes_and_groups():
    fixture = json.loads((FIXTURES / "query_shapes.json").read_bytes())
    for query, expected in fixture["routes"].items():
        assert product_route(compact_name(query), code_key(query)) == expected
    for query, names, expected in fixture["groups"]:
        products = [{"insurance_code": str(i), "ingredient_name": name, "ingredient_code": ""}
                    for i, name in enumerate(names)]
        groups = product_groups(products)
        assert [[key, len(rows)] for key, rows in groups] == expected
        assert products_first(query_shape(query, {compact_name(query): query}), False)


def test_product_shards_are_pinned_routed_and_bounded(tmp_path):
    _, _, [row] = products.parse_page(LIPITOR)
    permit = {"item_name": row["name"], "main_item_ingr": "[M1]아토르바스타틴",
              "main_item_ingr_eng": "Atorvastatin"}
    index = product_index([row], [permit], [], [])
    emitted = {}

    def emit(path, content):
        emitted[path] = content
        target = tmp_path / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(content)

    manifest = product_shards(index, emit)
    (tmp_path / "search-products.json").write_bytes(manifest)
    (tmp_path / "index.html").write_text(
        '<meta name="search-products" content="search-products.json" data-sha256="'
        + sha256(manifest).hexdigest() + '">')
    for query in ("073400340", "111501ATB", "리피토 정", "atorvastatin"):
        key = compact_name(query)
        route = product_route(key, code_key(query))
        result, problem = read_published_products(tmp_path, key=key, route=route)
        assert problem is None
        assert product_results(result, query) == product_results(index, query)
    with pytest.raises(ValueError, match="한도"):
        product_shards(index, lambda *_: None, limit=max(map(gzip_size, [manifest, *emitted.values()])))
    selected = tmp_path / product_shard_path(product_route("리피토"))
    selected.write_bytes(selected.read_bytes() + b" ")
    assert read_published_products(tmp_path, key="리피토", route=product_route("리피토")) == (
        None, LookupProblem.CHECKSUM,
    )


def test_recorded_products_and_provenance(tmp_path, monkeypatch):
    seen = []

    def request(url, params, **kwargs):
        seen.append((url, params["pageNo"], params["numOfRows"], params["itmNm"]))
        return LIPITOR

    monkeypatch.setattr(products, "http_get", request)
    receipt = collect_products(tmp_path, "fixture-key", page_size=1)
    path = product_snapshot_path(tmp_path, receipt)
    data = path.read_bytes()
    assert receipt == json.loads((tmp_path / PROVENANCE_FILE).read_bytes())
    assert receipt["totalCount"] == 1 and receipt["sha256"] == sha256(data).hexdigest()
    assert seen == [(f"{products.API_BASE}/{products.OPERATION}", 1, 1, "_")]
    [row] = read_products(tmp_path)
    assert row["class_no"] == "218"
    assert row["source_fields"]["injcPthNm"] == "내복"
    assert row["source_fields"]["chgBfMdsCd"] == "648900250"
    assert (row["insurance_code"], row["ingredient_code"], row["ceiling_price"], row["effective_date"],
            row["coverage"], row["prescription"], row["unit"]) == (
        "073400340", "111501ATB", "638", "20260101", "급여", "전문", "정",
    )
    path.write_bytes(data + b"\n")
    with pytest.raises(ValueError, match="SHA-256"):
        read_products(tmp_path)


def test_catalogue_preserves_unmapped_fields_with_blank_values(tmp_path, monkeypatch):
    reply = LIPITOR.replace(b"</item>", b"<futureField>  source text  </futureField><blankField/></item>")
    monkeypatch.setattr(products, "http_get", lambda *_args, **_kwargs: reply)
    collect_products(tmp_path, "fixture-key", page_size=1)
    [row] = read_products(tmp_path, required=True)
    assert row["source_fields"]["futureField"] == "  source text  "
    assert row["source_fields"]["blankField"] == ""


def test_source_fields_with_credentials_abort_before_publication(tmp_path, monkeypatch):
    reply = LIPITOR.replace(b"</item>", b"<futureField>encoded%2Bkey</futureField></item>")
    monkeypatch.setattr(products, "http_get", lambda *_args, **_kwargs: reply)
    with pytest.raises(RuntimeError, match="인증정보"):
        collect_products(tmp_path, "encoded+key", page_size=1)
    assert not (tmp_path / PROVENANCE_FILE).exists()


@pytest.mark.parametrize("field,bad", [
    ("coverage", ""), ("coverage", "임의값"), ("effective_date", ""), ("effective_date", "20260230"),
    ("prescription", ""), ("prescription", "기타"), ("insurance_code", ""), ("insurance_code", "INVALID"),
    ("ceiling_price", ""), ("ceiling_price", "42원"),
    ("manufacturer", ""), ("ingredient_code", ""), ("unit", ""),
])
def test_malformed_product_fails_collection_and_snapshot(tmp_path, monkeypatch, field, bad):
    _, _, [row] = products.parse_page(LIPITOR)
    invalid = row | {field: bad}
    monkeypatch.setattr(products, "fetch_page", lambda *_: (1, 1, [invalid]))
    raw = json.dumps([invalid]).encode()
    dest = tmp_path / PRODUCTS_FILE
    receipt = tmp_path / PROVENANCE_FILE
    dest.write_bytes(raw)
    receipt.write_text(json.dumps({"endpoint": products.API_BASE, "operation": products.OPERATION,
                                  "totalCount": 1, "insurance_codes": 1, "sha256": sha256(raw).hexdigest()}))
    before = receipt.read_bytes()
    with pytest.raises(ValueError, match="필수 품목 값"):
        collect_products(tmp_path, "fixture-key", page_size=1)
    with pytest.raises(ValueError, match="필수 품목 값"):
        read_products(tmp_path)
    with pytest.raises(ValueError, match="필수 품목 값"):
        product_index([invalid], [], [], [])
    assert dest.read_bytes() == raw and receipt.read_bytes() == before


@pytest.mark.parametrize("coverage,price", [("삭제", ""), ("비급여", "0")])
def test_hira_reported_blank_prescription_is_preserved(tmp_path, monkeypatch, coverage, price):
    _, _, [row] = products.parse_page(LIPITOR)
    row = source_product(row, coverage=coverage, prescription="", ceiling_price=price)
    monkeypatch.setattr(products, "fetch_page", lambda *_: (1, 1, [row]))
    receipt = collect_products(tmp_path, "fixture-key", page_size=1)
    assert receipt["insurance_codes"] == receipt["totalCount"] == 1
    assert read_products(tmp_path, required=True) == [row]
    [result] = product_results(product_index([row], [], [], []), row["insurance_code"])
    assert result["prescription"] == ""
    assert all("전문/일반" not in fact for fact in product_facts(result))
    with pytest.raises(ValueError, match="필수 품목 값"):
        product_index([row | {"prescription": "자료 없음"}], [], [], [])
    if coverage == "비급여":
        with pytest.raises(ValueError, match="필수 품목 값"):
            product_index([row | {"ceiling_price": ""}], [], [], [])
    with pytest.raises(ValueError, match="필수 품목 값"):
        product_index([row | {"coverage": "급여정지", "ceiling_price": "0"}], [], [], [])


def test_catalogue_rejects_filter_metadata_and_a_drop_over_two_percent(tmp_path):
    _, _, [sample] = products.parse_page(LIPITOR)
    rows = [source_product(sample, insurance_code=f"{73000000 + i:09}") for i in range(100)]
    receipt = store_products(tmp_path, rows, "20261208")
    manifest = tmp_path / PROVENANCE_FILE
    for changes in ({"query": {"mdsCd": sample["insurance_code"]}},
                    {"transport": {"itmNm": "_", "mdsCd": sample["insurance_code"]}}, {"query": None}):
        manifest.write_text(json.dumps(receipt | changes))
        with pytest.raises(ValueError, match="전체 품목 조회"):
            read_products(tmp_path, required=True)
    manifest.write_text(json.dumps(receipt))
    with pytest.raises(ValueError, match="2%"):
        store_products(tmp_path, rows[:97], "20261208")
    assert read_products(tmp_path, required=True) == rows
    store_products(tmp_path, rows[:98], "20261208")
    assert len(read_products(tmp_path, required=True, previous_count=100)) == 98
    with pytest.raises(ValueError, match="2%"):
        read_products(tmp_path, required=True, previous_count=101)


def test_snapshot_hashes_deterministic_gzip_bytes(tmp_path):
    _, _, [row] = products.parse_page(LIPITOR)
    first = store_products(tmp_path, [row], "20261208")
    second = store_products(tmp_path, [row], "20261209")
    path = product_snapshot_path(tmp_path, first)
    payload = path.read_bytes()
    assert first["sha256"] == second["sha256"] == sha256(payload).hexdigest()
    assert list(path.parent.iterdir()) == [path]
    assert path.name == first["sha256"] + ".json.gz"
    assert payload[3] & 8 == 0 and payload[4:8] == bytes(4)
    assert json.loads(gzip.decompress(payload)) == read_products(tmp_path, required=True) == [row]
    path.write_bytes(payload + b"\0")
    with pytest.raises(ValueError, match="SHA-256"):
        read_products(tmp_path, required=True)


def test_manifest_failure_leaves_the_previous_catalogue_readable(tmp_path, monkeypatch):
    _, _, [row] = products.parse_page(LIPITOR)
    receipt = store_products(tmp_path, [row], "20261208")
    manifest = tmp_path / PROVENANCE_FILE
    before = manifest.read_bytes()
    atomic_json = hira_products.atomic_json

    def interrupt(path, value):
        if path == manifest:
            raise OSError("interrupted")
        atomic_json(path, value)

    monkeypatch.setattr(hira_products, "atomic_json", interrupt)
    with pytest.raises(OSError, match="interrupted"):
        store_products(tmp_path, [row | {"ceiling_price": "637"}], "20261208")
    assert manifest.read_bytes() == before
    assert product_snapshot_path(tmp_path, receipt).is_file()
    assert read_products(tmp_path, required=True) == [row]


def test_snapshot_checks_normalized_facts_against_embedded_source(tmp_path):
    _, _, [sample] = products.parse_page(LIPITOR)
    store_products(tmp_path, [sample | {"ceiling_price": "9999999"}], "20261208")
    with pytest.raises(ValueError, match="API 원본"):
        read_products(tmp_path, required=True)


def test_snapshot_requires_class_for_covered_products(tmp_path):
    _, _, [sample] = products.parse_page(LIPITOR)
    rows = [source_product(sample, insurance_code=f"{73000000 + i:09}",
                           class_no="218" if i else "") for i in range(100)]
    store_products(tmp_path, rows, "20261208")
    with pytest.raises(ValueError, match="급여 품목"):
        read_products(tmp_path, required=True)


def test_snapshot_enforces_99_percent_class_coverage(tmp_path):
    _, _, [sample] = products.parse_page(LIPITOR)
    rows = [source_product(sample, insurance_code=f"{73000000 + i:09}", coverage="비급여",
                           class_no="" if i < 2 else "218") for i in range(100)]
    store_products(tmp_path, rows, "20261208")
    with pytest.raises(ValueError, match="99%"):
        read_products(tmp_path, required=True)


def test_single_use_tear_scope_and_current_revision():
    _, _, [sample] = products.parse_page(LIPITOR)
    old = "[131]일회용인공누액제sodiumhyaluronate"
    new = "[일반원칙]일회용인공누액제"
    title = ("일회용 인공누액제 Sodium hyaluronate (품명: 알론점안액 등), "
             "Carboxymethylcellulose (품명: 눈앤점안액 등)")
    records = [
        {"key": old, "class_no": "131", "title": title, "effective_date": "20241201", "sequence": "1", "action": "신설"},
        {"key": new, "class_no": "일반원칙", "title": title + ", Polysorbate 80 (품명: 아이듀점안액 등)",
         "effective_date": "20260701", "sequence": "2", "action": "변경"},
    ]
    rows = [
        sample | {"insurance_code": "643500221", "name": "눈앤점안액0.5%(카르복시메틸셀룰로오스나트륨)(1회용)", "unit": "mL/관", "class_no": "131"},
        sample | {"insurance_code": "643507061", "name": "눈앤점안액0.5%(카르복시메틸셀룰로오스나트륨)", "unit": "mL/병", "class_no": "131"},
        sample | {"insurance_code": "624900471", "name": "리프레쉬티어즈점안액0.5%(카르복시메틸셀룰로오스나트륨)", "unit": "mL/병", "class_no": "131"},
    ]
    permit = {"item_name": rows[0]["name"], "main_item_ingr": "[M1]카르복시메틸셀룰로오스나트륨",
              "main_item_ingr_eng": "Carboxymethylcellulose"}
    catalog = [{"identity": x["key"], "title": x["title"], "path": f'criteria/{x["sequence"]}.html'} for x in records]
    index = product_index(rows, [permit], records, catalog)
    assert set(index["links"]) == {"643500221"}
    assert index["links"]["643500221"][0] == new
    records[1]["effective_date"] = "20990101"
    assert product_index(rows, [permit], records, catalog)["links"]["643500221"][0] == old


def test_brand_ranking_prioritizes_named_or_matching_class_over_other_ingredient_criteria():
    _, _, [sample] = products.parse_page(LIPITOR)
    rows = [sample | {"insurance_code": code, "name": name, "class_no": number}
            for code, name, number in (("653601521", "써티칸정0.5밀리그램", "142"), ("653601520", "아피니토정5밀리그램", "421"))]
    permits = [{"item_name": row["name"], "main_item_ingr": "[M1]에베로리무스", "main_item_ingr_eng": "Everolimus"} for row in rows]
    index = product_index(rows, permits, [], [])
    transplant = {"key": "transplant", "title": "Everolimus 경구제 (품명: 써티칸정 등)", "class_no": "142",
                  "effective_date": "20230601", "sequence": "1", "body": "", "aliases": "아피니토정"}
    oncology = {"key": "oncology", "title": "everolimus", "series": "hira_onc", "class_no": "",
                "effective_date": "20260101", "sequence": "2", "body": ""}
    for query, preferred in (("써티칸", "transplant"), ("써티칸정 0.5mg", "transplant"), ("아피니토", "oncology")):
        ranked = rank_criteria([transplant, oncology], "everolimus", brand=brand_query(index, query))
        assert ranked[0].records[0]["key"] == preferred
        assert [group.tier for group in ranked] == ["exact_title_alias", "whole_phrase"]


def test_korean_ingredient_base_and_salt_route_to_the_same_products():
    _, _, [sample] = products.parse_page(LIPITOR)
    rows = [sample | {"insurance_code": code, "ingredient_code": ingredient, "name": name}
            for code, ingredient, name in (("652101570", "136901ATB", "플라빅스정75밀리그램"),
                                           ("652101571", "136902ATB", "다른정75밀리그램"))]
    permits = [
        {"item_name": rows[0]["name"], "main_item_ingr": "[M1]클로피도그렐황산염", "main_item_ingr_eng": "Clopidogrel Bisulfate"},
        {"item_name": rows[1]["name"], "main_item_ingr": "[M2]클로피도그렐황산수소염", "main_item_ingr_eng": "Clopidogrel Hydrogen Sulfate"},
    ]
    index = product_index(rows, permits, [], [])
    for query in ("clopidogrel", "클로피도그렐", "클로피도그렐황산염"):
        assert {row["insurance_code"] for row in product_results(index, query)} == {"652101570", "652101571"}


def test_lantus_solostar_and_prefilled_glargine_share_a_formulation_group():
    _, _, [sample] = products.parse_page(LIPITOR)
    rows = [sample | {"insurance_code": code, "ingredient_code": "461830BIJ", "name": name, "unit": "mL/관"}
            for code, name in (("652000581", "란투스주솔로스타(인슐린글라진)_(300IU/3mL)"),
                               ("643605551", "글라지아프리필드펜(인슐린글라진)_(300IU/3mL)"))]
    permits = [{"item_name": row["name"].split("_(")[0], "main_item_ingr": "[M1]인슐린글라진",
                "main_item_ingr_eng": "Insulin Glargine"} for row in rows]
    index = product_index(rows, permits, [], [])
    [(_, members)] = product_groups(product_results(index, "461830BIJ"))
    assert {row["insurance_code"] for row in members} == {"652000581", "643605551"}


def test_product_projection_rejects_a_duplicate_even_bypassing_snapshot_reader():
    _, _, [row] = products.parse_page(LIPITOR)
    with pytest.raises(ValueError, match="게시 품목 수"):
        product_index([row, row], [], [], [])


def test_incomplete_pagination_keeps_existing_snapshot(tmp_path, monkeypatch):
    _, _, rows = products.parse_page(LIPITOR)
    monkeypatch.setattr(products, "fetch_page", lambda key, page, *_: (1, 2, rows))
    dest = tmp_path / PRODUCTS_FILE
    dest.write_text("previous")
    with pytest.raises(RuntimeError, match="품목 건수"):
        collect_products(tmp_path, "fixture-key", page_size=1)
    assert dest.read_text() == "previous"
    assert not (tmp_path / PROVENANCE_FILE).exists()


def test_failed_large_page_is_recovered_from_two_smaller_pages(tmp_path, monkeypatch):
    _, _, [lipitor] = products.parse_page(LIPITOR)
    second = source_product(lipitor, insurance_code="073400341")
    requests = []

    def fetch(key, page, size, filters):
        requests.append((page, size))
        if size == 2:
            raise RuntimeError("upstream")
        return page, 2, [lipitor if page == 1 else second]

    monkeypatch.setattr(products, "fetch_page", fetch)
    receipt = collect_products(tmp_path, "fixture-key", page_size=2)
    assert receipt["totalCount"] == 2
    assert requests == [(1, 2), (1, 1), (2, 1)]
    assert [row["insurance_code"] for row in read_products(tmp_path)] == ["073400340", "073400341"]


@pytest.mark.parametrize("recover_on_retry", [True, False])
def test_short_page_retries_then_splits(tmp_path, monkeypatch, recover_on_retry):
    requests, delays = [], []
    one = LIPITOR.replace(b"<totalCount>1</totalCount>", b"<totalCount>2</totalCount>")
    two = one.replace(b"<pageNo>1</pageNo>", b"<pageNo>2</pageNo>").replace(b"073400340", b"073400341")
    item = one[one.index(b"<item>"):one.index(b"</item>") + len(b"</item>")]
    full = one.replace(b"</items>", item.replace(b"073400340", b"073400341") + b"</items>")

    def request(url, params, **kwargs):
        page, size = params["pageNo"], params["numOfRows"]
        requests.append((page, size))
        if size == 1:
            return one if page == 1 else two
        return full if recover_on_retry and len(requests) == 2 else one

    monkeypatch.setattr(products, "http_get", request)
    monkeypatch.setattr(products.time, "sleep", delays.append)
    assert collect_products(tmp_path, "fixture-key", page_size=2)["insurance_codes"] == 2
    assert requests == ([(1, 2)] * 2 if recover_on_retry else [(1, 2)] * 4 + [(1, 1), (2, 1)])
    assert delays == ([2] if recover_on_retry else [2, 4, 8])


@pytest.mark.parametrize("overlap", [True, False])
def test_duplicate_codes_fail_collection_and_receipt(tmp_path, monkeypatch, overlap):
    _, _, [a] = products.parse_page(LIPITOR)
    b = a | {"insurance_code": "073400341"}
    c = a | {"insurance_code": "073400342"}
    pages = [[a, b], [b, c]] if overlap else [[a, a], [b, c]]
    monkeypatch.setattr(products, "fetch_page", lambda key, page, *args: (page, 4, pages[page - 1]))
    path = tmp_path / PRODUCTS_FILE
    path.write_text("previous")
    with pytest.raises(RuntimeError, match="중복"):
        collect_products(tmp_path, "fixture-key", page_size=2)
    assert path.read_text() == "previous"
    manifest = tmp_path / PROVENANCE_FILE
    assert not manifest.exists()
    data = json.dumps(pages[0] + pages[1]).encode()
    path.write_bytes(data)
    receipt = {"endpoint": products.API_BASE, "operation": products.OPERATION,
               "totalCount": 4, "insurance_codes": 3, "sha256": sha256(data).hexdigest()}
    manifest.write_text(json.dumps(receipt))
    with pytest.raises(ValueError, match="고유 보험코드"):
        read_products(tmp_path)


def test_live_hira_api():
    key = os.environ.get("HIRA_DATA_GO_KEY")
    if not key:
        pytest.skip("HIRA_DATA_GO_KEY required for the live API")
    page, count, rows = products.fetch_page(key, 1, 1, {"mdsCd": "073400340"})
    assert (page, count, rows[0]["insurance_code"]) == (1, 1, "073400340")


def test_product_links_require_exact_evidence():
    _, _, [row] = products.parse_page(LIPITOR)
    permits = [{"item_name": row["name"].split("_(")[0], "main_item_ingr": "[M1]아토르바스타틴칼슘삼수화물",
                "main_item_ingr_eng": "Atorvastatin Calcium Trihydrate"}]
    record = {"key": "k", "class_no": "219", "sequence": "350", "effective_date": "20260101", "action": "변경",
              "title": "고지혈증치료제", "body": "적용 범위"}
    catalog = [{"identity": "k", "path": "criteria/k.html", "title": record["title"]}]
    index = product_index([row], permits, [record], catalog)
    assert not index["links"]
    assert product_results(index, "리피토 정") == product_results(index, "리피토")
    assert product_results(index, "073400340")[0]["ceiling_price"] == "638"
    legacy = product_index([row | {"insurance_code": "A00250131"}], permits, [record], catalog)
    assert product_results(legacy, "a00250131")[0]["insurance_code"] == "A00250131"
    record["body"] = "적용 제품 리피토정10밀리그램(아토르바스타틴칼슘삼수화물)"
    assert not product_index([row], permits, [record], catalog)["links"]
    record["title"] += " (품명: 리피토정10밀리그램)"
    assert not product_index([row], permits, [record], catalog)["links"]
    record["title"] = "Atorvastatin Calcium Trihydrate 10mg 경구제 (품명: 리피토정10밀리그램)"
    assert product_index([row], permits, [record], catalog)["links"]["073400340"][:3] == [
        "k", "literal_criterion_text", ["atorvastatin calcium trihydrate"],
    ]
    record["title"] = "Atorvastatin Calcium Trihydrate 경구제"
    assert product_index([row], permits, [record], catalog)["links"]["073400340"] == [
        "k", "ingredient_title_or_alias", ["atorvastatin calcium trihydrate"],
    ]


def test_permit_host_qualifiers_preserve_the_ingredient_search():
    _, _, [example] = products.parse_page(LIPITOR)
    row = example | {"insurance_code": "644913431", "ingredient_code": "520430BIJ",
                     "name": "악템라주(토실리주맙)(유전자재조합)_(80mg/4mL)"}
    permit = {"item_name": "악템라주(토실리주맙)(유전자재조합)",
              "main_item_ingr": "[M1]토실리주맙(숙주: 허가정보)",
              "main_item_ingr_eng": "Tocilizumab (Host: permit information)"}
    records = [{"key": "k", "class_no": "142", "sequence": "1", "effective_date": "20260101", "action": "변경",
                "title": "Tocilizumab 주사제", "body": "적용 범위"}]
    catalog = [{"identity": "k", "path": "criteria/k.html", "title": records[0]["title"]}]
    index = product_index([row], [permit], records, catalog)
    for query in ("악템라", "토실리주맙", "Tocilizumab"):
        assert criteria_phrase(query.lower(), index["aliases"], None) == "tocilizumab"
        assert product_results(index, query)[0]["criterion_path"] == "criteria/k.html"


def test_only_cited_code_values_are_posted():
    codes = cited_codes("자658주1과 M6561 및 (250650), 상병코드 E78 / C34.9, 고시 제2025-26호.\n"
                        "630000원과 2025-12-01. NS5A 변이 L31/Y93. 비타민 B12. 123456789.\n"
                        "J45, J46\n보험코드 073400340.")
    assert codes == {"자658주1", "m6561", "250650", "e78", "c34.9", "2025-26",
                     "j45", "j46", "123456789", "073400340"}
    rows = [{"key": "page", "cited_codes": sorted(codes), "class_no": "218", "truncated": False}]
    postings = criterion_code_postings(json.loads(criteria_index_bytes(rows, {"073400340"})))
    for query in ("자658주1", "E78", "C34.9", "고시 제2025-26호", "073400340", "J45"):
        assert postings[code_key(query)] == {"page"}
    for query in ("C34", "123456789", "B12", "L31", "Y93"):
        assert code_key(query) not in postings


@pytest.mark.parametrize(
    "edi, label, ingredient_code, english, title",
    [
        ("628901160", "베나신정5밀리그램(솔리페나신숙신산염)_(5mg/1정)", "493801ATB", "Solifenacin Succinate",
         "Solifenacin succinate 6mg, Tamsulosin hydrochloride 0.4mg 복합경구제 (품명:베솜니 서방정)"),
        ("A05705601", "심바틴정10mg", "227803ATB", "Simvastatin",
         "Ezetimibe + Simvastatin 복합경구제 (품명: 바이토린정 등)"),
        ("A22450531", "인펜스정600mg", "172807ATB", "Ibuprofen",
         "Paracetamol 250㎎, Ibuprofen 200㎎, Codeine phosphate 10㎎ 복합 제제 (품명: 마이폴캡슐 등)"),
        ("645301520", "카르논정(카르베딜롤)_(25mg/1정)", "125002ATB", "Carvedilol",
         "Carvedilol 6.25mg 경구제 (품명: 딜라트렌정 6.25mg 등)"),
    ],
)
def test_reported_false_links_are_rejected(edi, label, ingredient_code, english, title):
    _, _, [sample] = products.parse_page(LIPITOR)
    row = sample | {"insurance_code": edi, "ingredient_code": ingredient_code, "name": label,
                    "coverage": "삭제", "effective_date": "20181006"}
    permit = {"item_name": label.split("_(")[0], "main_item_ingr": "[M1]성분", "main_item_ingr_eng": english}
    controls = [
        {"item_name": f"품목{number}", "main_item_ingr": f"[M{number}]성분{number}", "main_item_ingr_eng": name}
        for number, name in enumerate(("Tamsulosin Hydrochloride", "Ezetimibe", "Paracetamol", "Codeine Phosphate"), 2)
    ]
    record = {"key": "k", "class_no": "219", "sequence": "1", "effective_date": "20260101", "action": "변경",
              "title": title, "approved_aliases": english}
    catalog = [{"identity": "k", "path": "criteria/k.html", "title": title}]
    index = product_index([row], [permit, *controls], [record], catalog)
    assert not index["links"]
    matched, = product_results(index, edi)
    assert (matched["coverage"], matched["effective_date"]) == ("삭제", "20181006")


def test_exact_compound_and_component_strengths_are_required():
    _, _, [sample] = products.parse_page(LIPITOR)
    row = sample | {"insurance_code": "677200350", "ingredient_code": "748800ATR",
                    "name": "베솜니서방정6/0.4밀리그램(솔리페나신숙신산염,탐스로신염산염)_(1정)"}
    permits = [
        {"item_name": row["name"].split("_(")[0],
         "main_item_ingr": "[M1]솔리페나신숙신산염|[M2]탐스로신염산염",
         "main_item_ingr_eng": "Solifenacin Succinate/Tamsulosin Hydrochloride"},
        {"item_name": "성분1제품", "main_item_ingr": "[M1]솔리페나신숙신산염", "main_item_ingr_eng": "Solifenacin Succinate"},
        {"item_name": "성분2제품", "main_item_ingr": "[M2]탐스로신염산염", "main_item_ingr_eng": "Tamsulosin Hydrochloride"},
    ]
    title = "Solifenacin succinate 6mg, Tamsulosin hydrochloride 0.4mg 복합경구제 (품명: 베솜니 서방정)"
    record = {"key": "k", "class_no": "259", "sequence": "1", "effective_date": "20260101", "action": "변경", "title": title}
    catalog = [{"identity": "k", "path": "criteria/k.html", "title": title}]
    index = product_index([row], permits, [record], catalog)
    assert index["links"]["677200350"][:3] == [
        "k", "literal_criterion_text", ["solifenacin succinate", "tamsulosin hydrochloride"],
    ]
    record["title"] = title.replace("6mg", "0.4mg", 1).replace("hydrochloride 0.4mg", "hydrochloride 6mg", 1)
    assert not product_index([row], permits, [record], catalog)["links"]


def test_deleted_products_follow_current_products_in_same_ingredient_card():
    _, _, [sample] = products.parse_page(LIPITOR)
    deleted = sample | {"coverage": "삭제", "effective_date": "20181006"}
    current = sample | {"insurance_code": "073400341"}
    permit = {"item_name": sample["name"], "main_item_ingr": "[M1]아토르바스타틴", "main_item_ingr_eng": "Atorvastatin"}
    index = product_index([deleted, current], [permit], [], [])
    [(_, rows)] = product_groups(product_results(index, "리피토"))
    assert [row["insurance_code"] for row in rows] == ["073400341", "073400340"]
    assert rows[-1]["coverage"] == "삭제"


@pytest.mark.parametrize("package", ["(25mg/1정)", "(6.25mg/2정)", "(6.25mg/1mL)"])
def test_same_ingredient_or_named_brand_does_not_override_incompatible_strength(package):
    _, _, [sample] = products.parse_page(LIPITOR)
    row = sample | {"insurance_code": "645301520", "ingredient_code": "125002ATB",
                    "name": "카르논정(카르베딜롤)_" + package}
    permit = {"item_name": "카르논정(카르베딜롤)", "main_item_ingr": "[M1]카르베딜롤", "main_item_ingr_eng": "Carvedilol"}
    title = "Carvedilol 경구제 (품명: 카르논정 등), Carvedilol 6.25mg 경구제 (품명: 카르논정 등)"
    record = {"key": "k", "class_no": "219", "sequence": "1", "effective_date": "20260101", "action": "변경", "title": title}
    catalog = [{"identity": "k", "path": "criteria/k.html", "title": title}]
    assert not product_index([row], [permit], [record], catalog)["links"]
    row["name"] = "카르논정(카르베딜롤)_(6.25mg/1정)"
    assert product_index([row], [permit], [record], catalog)["links"]


@pytest.mark.parametrize(
    "title",
    [
        "Famotidine 주사제 (품명: 가스터주 등)",
        "H2 수용체 길항 주사제 cimetidine(품명: 타가메트주 등), Famotidine(품명: 가스터주 등)",
    ],
)
def test_explicit_injection_criterion_rejects_tablet_with_same_ingredient(title):
    _, _, [sample] = products.parse_page(LIPITOR)
    tablet = sample | {"insurance_code": "663300990", "ingredient_code": "158601ATB",
                       "name": "파모티린정20밀리그램(파모티딘)_(20mg/1정)"}
    injection = sample | {"insurance_code": "643603790", "ingredient_code": "158602BIJ",
                          "name": "가스터주(파모티딘)_(20mg/1병)"}
    permits = [{"item_name": row["name"].split("_(")[0], "main_item_ingr": "[M1]파모티딘",
                "main_item_ingr_eng": "Famotidine"} for row in (tablet, injection)]
    record = {"key": "k", "class_no": "232", "sequence": "1", "effective_date": "20260101", "action": "변경", "title": title}
    catalog = [{"identity": "k", "path": "criteria/k.html", "title": title}]
    index = product_index([tablet, injection], permits, [record], catalog)
    assert set(index["links"]) == {"643603790"}


def test_scope_excludes_methotrexate_class_114_formulation():
    _, _, [sample] = products.parse_page(LIPITOR)
    meto = sample | {"insurance_code": "659901751", "ingredient_code": "192132BIJ", "unit": "mL/관",
                     "name": "메토젝트주50mg/mL(메토트렉세이트)_(10mg/0.2mL)"}
    other = sample | {"insurance_code": "679700999", "ingredient_code": "192132BIJ",
                      "name": "다른메토트렉세이트주(메토트렉세이트)_(10mg/0.2mL)"}
    permits = [{"item_name": meto["name"].split("_(")[0], "main_item_ingr": "[M1]메토트렉세이트",
                "main_item_ingr_eng": "Methotrexate"}]
    baseline = {"sequence": "1", "effective_date": "20251001", "action": "기준"}
    records = [
        baseline | {"key": "421", "class_no": "421", "title": "Methotrexate 제제",
                    "body": '※ 동 고시는 분류번호 [421: 항악성종양제]에 해당하는 약제에 한함. '
                            '[114: 해열ㆍ진통ㆍ소염제]에 해당하는 Methotrexate 주(품명 : 메토젝트주)는 "세부사항" 참조.'},
        baseline | {"key": "114", "class_no": "114", "title": "Methotrexate 프리필드시린지 주사제(품명: 메토젝트주)",
                    "body": '※ [421: 항악성종양제] Methotrexate 제제 “세부사항" 참조'},
    ]
    catalog = [{"identity": r["key"], "path": f'criteria/{r["key"]}.html', "title": r["title"]} for r in records]
    links = product_index([meto, other], permits, records, catalog)["links"]
    assert {code: link[0] for code, link in links.items()} == {"659901751": "114"}
    oncology = other | {"class_no": "421"}
    links = product_index([meto, oncology], permits, records, catalog)["links"]
    assert {code: link[0] for code, link in links.items()} == {"659901751": "114", "679700999": "421"}
    records[1]["body"] = "※ 다만, 메토젝트주는 별도 기준 적용."
    assert "659901751" not in product_index([meto, other], permits, records, catalog)["links"]


def test_withdrawn_records_use_only_a_verified_current_successor():
    _, _, [sample] = products.parse_page(LIPITOR)
    tel = sample | {"insurance_code": "698004370", "ingredient_code": "630100ATB", "name": "텔로바틴정80/10밀리그램_(1정)"}
    car = sample | {"insurance_code": "643300370", "ingredient_code": "125003ATB", "name": "딜라트렌정6.25mg(카르베딜롤)"}
    permits = [
        {"item_name": "텔로바틴정80/10밀리그램", "main_item_ingr": "[M1]텔미사르탄|[M2]로수바스타틴칼슘",
         "main_item_ingr_eng": "Telmisartan/Rosuvastatin Calcium"},
        {"item_name": car["name"], "main_item_ingr": "[M3]카르베딜롤", "main_item_ingr_eng": "Carvedilol"},
    ]
    baseline = {"sequence": "1", "effective_date": "20150101", "class_no": "미상", "action": "기준"}
    records = [
        baseline | {"key": "old-tel", "title": "Telmisartan + Rosuvastatin calcium 경구제(품명: 듀오웰정 등)",
                    "body": "※ 동 고시는 고시 제2017-180호(2017.10.1.)로 삭제 및 고혈압치료제+고지혈증치료제 복합경구제"
                            "(고시 제2017-180호)로 통합되었습니다."},
        baseline | {"key": "old-car", "title": "Carvedilol 6.25mg 경구제(품명: 딜라트렌정 6.25mg 등)",
                    "body": "동 고시는 고시 제2015-205호(2015.12.1)로 삭제 되었습니다."},
        baseline | {"key": "219", "class_no": "219", "title": "고혈압치료제 + 고지혈증 치료제 복합경구제",
                    "body": "※ 대상약제\n · Telmisartan + Rosuvastatin,", "effective_date": "20260501"},
    ]
    catalog = [{"identity": r["key"], "path": f'criteria/{r["key"]}.html', "title": r["title"]} for r in records]
    links = product_index([tel, car], permits, records, catalog)["links"]
    assert {code: link[0] for code, link in links.items()} == {"698004370": "219"}
    records[-1]["body"] = "Telmisartan + Rosuvastatin 언급만 포함"
    assert not product_index([tel, car], permits, records, catalog)["links"]


def test_strengths_group_by_compatible_prefix_and_english_alias():
    _, _, [sample] = products.parse_page(LIPITOR)
    high = sample | {"insurance_code": "073400341", "ingredient_code": "111503ATB",
                     "name": "리피토정40밀리그램_(40mg/1정)"}
    conflict = sample | {"insurance_code": "073400342", "ingredient_code": "111504ATB", "name": "다른정40밀리그램"}
    permits = [
        {"item_name": sample["name"].split("_(")[0], "main_item_ingr": "[M1]아토르바스타틴칼슘삼수화물",
         "main_item_ingr_eng": "Atorvastatin Calcium Trihydrate"},
    ]
    index = product_index([sample, high], permits, [], [])
    [(_, rows)] = product_groups(product_results(index, "atorvastatin"))
    assert {row["insurance_code"] for row in rows} == {"073400340", "073400341"}
    permits.append({"item_name": conflict["name"], "main_item_ingr": "[M2]다른성분", "main_item_ingr_eng": "Carvedilol"})
    index = product_index([sample, high, conflict], permits, [], [])
    assert [row["insurance_code"] for row in product_results(index, "atorvastatin")] == ["073400340"]


def test_named_combination_strengths_with_confirmed_composition_group_across_prefixes():
    _, _, [sample] = products.parse_page(LIPITOR)
    rows, permits = [], []
    for code, ingredient, ratio in (("643507260", "640800ATB", "10/10"), ("643507270", "640900ATB", "10/20")):
        label = f"로수젯정{ratio}밀리그램"
        rows.append(sample | {"insurance_code": code, "ingredient_code": ingredient, "name": label})
        permits.append({"item_name": label, "main_item_ingr": "[M1]에제티미브|[M2]로수바스타틴칼슘",
                        "main_item_ingr_eng": "Ezetimibe/Rosuvastatin Calcium"})
    index = product_index(rows, permits, [], [])
    [(_, grouped)] = product_groups(product_results(index, "로수젯"))
    assert {row["insurance_code"] for row in grouped} == {"643507260", "643507270"}


@pytest.mark.parametrize("code,label,english,korean,title", [
    ("653501460", "자디앙정10밀리그램(엠파글리플로진)", "Empagliflozin", "[M1]엠파글리플로진",
     "Empagliflozin 경구제 (품명: 자디앙정 10밀리그램 등)"),
    ("658700560", "엘리퀴스정5밀리그램(아픽사반)", "Apixaban Micronized", "[M1]아픽사반(미분화)",
     "Apixaban 경구제(품명: 엘리퀴스정 등)"),
    ("655401520", "오구멘틴정625밀리그램(아목시실린·클라불란산칼륨(4:1))",
     "Amoxicillin·Clavulanate Potassium (4:1)", "[M1]아목시실린ㆍ클라불란산칼륨(4:1)",
     "Amoxicillin + Clavulanate 경구제 (품명: 오구멘틴정 등)"),
    ("643507260", "로수젯정10/10밀리그램", "Ezetimibe/Rosuvastatin Calcium",
     "[M1]에제티미브|[M2]로수바스타틴칼슘|[M1]에제티미브|[M2]로수바스타틴칼슘",
     "Ezetimibe + Atorvastatin 복합경구제 (품명: 아토젯정 등) "
     "Ezetimibe + Rosuvastatin calcium 복합경구제 (품명: 로수젯정 등)"),
])
def test_official_brand_uses_its_own_permit_composition(code, label, english, korean, title):
    _, _, [sample] = products.parse_page(LIPITOR)
    row = sample | {"insurance_code": code, "name": label + "_(1정)"}
    permit = {"item_name": label, "main_item_ingr": korean, "main_item_ingr_eng": english}
    conflicting = {"item_name": "다른정25밀리그램", "main_item_ingr": "[M9]다른성분", "main_item_ingr_eng": "Carvedilol"}
    same_code = sample | {"insurance_code": "073400341", "name": conflicting["item_name"]}
    record = {"key": "k", "class_no": "219", "effective_date": "20260101", "sequence": "1", "action": "기준", "title": title}
    catalog = [{"identity": "k", "path": "criteria/k.html", "title": title}]
    index = product_index([row, same_code], [permit, conflicting], [record], catalog)
    assert set(index["links"]) == {code}
    record["title"] = title.replace("경구제", "주사제")
    assert not product_index([row, same_code], [permit, conflicting], [record], catalog)["links"]


def test_newer_explicit_list_replaces_an_unmarked_baseline_link():
    _, _, [sample] = products.parse_page(LIPITOR)
    row = sample | {"insurance_code": "668902670", "name": "로바티탄정20/80밀리그램_(1정)"}
    permits = [{"item_name": "로바티탄정20/80밀리그램", "main_item_ingr": "[M1]로수바스타틴|[M2]발사르탄",
                "main_item_ingr_eng": "Rosuvastatin Calcium Micronized/Valsartan"}]
    baseline = {"key": "baseline", "class_no": "219", "action": "기준", "effective_date": "20170701",
                "sequence": "1", "title": "Rosuvastatin calcium + Valsartan(품명: 로바티탄정)", "body": "허가사항 범위"}
    successor = baseline | {"key": "successor", "action": "변경", "effective_date": "20260501",
                            "title": "고혈압치료제 + 고지혈증 치료제 복합경구제",
                            "body": "※ 대상약제\n · Valsartan + Rosuvastatin,"}
    catalog = [{"identity": r["key"], "title": r["title"], "path": f'criteria/{r["key"]}.html'} for r in (baseline, successor)]
    assert product_index([row], permits, [baseline, successor], catalog)["links"]["668902670"][0] == "successor"
    for text in ("임상 본문에서만 Valsartan + Rosuvastatin", "※ 대상약제\n · Valsartan + Rosuvastatin + Ezetimibe"):
        successor["body"] = text
        assert product_index([row], permits, [baseline, successor], catalog)["links"]["668902670"][0] == "baseline"


def test_named_product_in_positive_body_branch_matches_only_its_strength_and_route():
    _, _, [sample] = products.parse_page(LIPITOR)
    name = "듀피젠트프리필드펜300밀리그램"
    pen = sample | {"insurance_code": "652001441", "name": name}
    lower = pen | {"insurance_code": "652001431", "name": name.replace("300", "200")}
    record = {"key": "rule", "class_no": "142", "action": "기준", "effective_date": "20260801", "sequence": "1",
              "title": "Dupilumab 주사제 (품명: 듀피젠트프리필드주400밀리그램)",
              "body": "중증 천식의 경우 듀피젠트프리필드펜300mg에 한함."}
    permits = [{"item_name": row["name"], "main_item_ingr": "[M1]두필루맙", "main_item_ingr_eng": "Dupilumab"}
               for row in (pen, lower)]
    catalog = [{"identity": "rule", "title": record["title"], "path": "criteria/rule.html"}]
    links = product_index([pen, lower], permits, [record], catalog)["links"]
    assert set(links) == {"652001441"}
    assert "프리필드펜300mg" in links["652001441"][-1]
    record["body"] = "중증 천식의 경우 듀피젠트프리필드펜300mg은 제외함."
    assert not product_index([pen, lower], permits, [record], catalog)["links"]
    record["body"] = "듀피젠트프리필드펜300mg에 한함."
    record["title"] = record["title"].replace("주사제", "경구제")
    assert not product_index([pen, lower], permits, [record], catalog)["links"]


def test_symbicort_pack_and_strength_share_one_formulation_card():
    _, _, [sample] = products.parse_page(LIPITOR)
    rows, permits = [], []
    for edi, code, strength, pack in (
        ("650700251", "543800CSI", "160/4.5", "60"),
        ("650700271", "543900CSI", "160/4.5", "120"),
        ("650700281", "544100CSI", "320/9", "60"),
    ):
        label = f"심비코트터부헬러{strength}마이크로그램"
        rows.append(sample | {"insurance_code": edi, "name": f"{label}_({pack}회)", "ingredient_code": code})
        permits.append({"item_name": label, "main_item_ingr": "[M1]부데소니드|[M2]포르모테롤푸마르산염수화물",
                        "main_item_ingr_eng": "Budesonide Micronized/Formoterol Fumarate Hydrate"})
    rows.append(sample | {"insurance_code": "650700291", "name": rows[0]["name"].replace("터부헬러", "흡입액")})
    permits.append(permits[0] | {"item_name": rows[-1]["name"].split("_(")[0]})
    index = product_index(rows, permits, [], [])
    (_, grouped), *others = product_groups(product_results(index, "심비코트터부헬러"))
    assert [row["insurance_code"] for row in grouped] == ["650700251", "650700271", "650700281"]
    assert [[row["insurance_code"] for row in rows] for _, rows in others] == [["650700291"]]
    assert index["rows"][-1][10] != index["rows"][0][10]
    assert {row[9] for row in index["rows"]} == {"budesonide + formoterol"}


@pytest.mark.parametrize("brand,full,low,high", [
    ("리피토", "리피토정", "10", "20"),
    ("엔트레스토", "엔트레스토필름코팅정", "50", "100"),
])
def test_brand_strength_search_prefers_the_requested_strength(brand, full, low, high):
    _, _, [sample] = products.parse_page(LIPITOR)
    rows = [sample | {"insurance_code": code, "name": f"{full}{mg}밀리그램_({mg}mg/1정)"}
            for code, mg in (("073400340", low), ("073400341", high))]
    record = product_index(rows, [], [], [])
    assert [r["insurance_code"] for r in product_results(record, f"{brand} {high}mg")] == ["073400341", "073400340"]


def test_same_ingredient_different_permit_class_cannot_use_named_scope():
    _, _, [sample] = products.parse_page(LIPITOR)
    rows = [sample | {"insurance_code": code, "name": name, "class_no": hira_class}
            for code, name, hira_class in (
                ("653601520", "아피니토정5밀리그램", "421"), ("653601521", "써티칸정5밀리그램", ""),
                ("653601522", "동일계열정5밀리그램", "000"), ("653601523", "분류미상정5밀리그램", ""))]
    permits = [{"item_name": row["name"], "edi_code": row["insurance_code"], "class_no": class_no,
                "main_item_ingr": "[M1]에베로리무스", "main_item_ingr_eng": "Everolimus"}
               for row, class_no in zip(rows, ("142", "", "0142", ""), strict=True)]
    criterion = {"key": "transplant", "class_no": "142", "title": "Everolimus 경구제 (품명: 써티칸정 등)",
                 "body": "이식 환자에 투여 시 인정함.", "action": "기준", "effective_date": "20230501", "sequence": "1"}
    catalog = [{"identity": "transplant", "title": criterion["title"], "path": "criteria/transplant.html"}]
    index = product_index(rows, permits, [criterion], catalog)
    assert set(index["links"]) == {"653601521", "653601522"}


def test_missing_class_requires_the_brand_in_the_criterion_title():
    _, _, [sample] = products.parse_page(LIPITOR)
    rows = [
        sample | {"class_no": "", "name": "사례캡슐10밀리그램"},
        sample | {"insurance_code": "073400341", "class_no": "", "name": "다른캡슐10밀리그램"},
    ]
    permits = [{"item_name": row["name"], "main_item_ingr": "[M1]가바펜틴",
                "main_item_ingr_eng": "Gabapentin"} for row in rows]
    criterion = {"key": "rule", "class_no": "113", "action": "기준", "sequence": "1",
                 "effective_date": "20260801", "title": "Gabapentin 경구제(품명: 사례캡슐 등)",
                 "body": "품목명 다른캡슐10밀리그램에 한함."}
    catalog = [{"identity": "rule", "title": criterion["title"], "path": "criteria/rule.html"}]
    assert set(product_index(rows, permits, [criterion], catalog)["links"]) == {"073400340"}
    criterion["title"] = "Gabapentin 경구제"
    assert not product_index(rows, permits, [criterion], catalog)["links"]


@pytest.mark.parametrize("name,korean,english,number,title", [
    ("싱귤레어정10밀리그램", "몬테루카스트나트륨", "Montelukast Sodium", "149",
     "Leukotriene 조절제 Montelukast 경구제 (품명: 싱귤레어정 등)"),
    ("타미플루캡슐75밀리그램", "인산오셀타미비르", "Oseltamivir Phosphate", "629",
     "Oseltamivir 경구제(품명: 타미플루캡슐 등)"),
    ("플라빅스정75밀리그램", "클로피도그렐황산염", "Clopidogrel Bisulfate", "218",
     "Clopidogrel 경구제 (품명: 피도글정 등)"),
])
def test_salt_and_title_family_words_preserve_verified_coverage(name, korean, english, number, title):
    _, _, [sample] = products.parse_page(LIPITOR)
    row = sample | {"name": name, "class_no": number}
    permit = {"item_name": name, "main_item_ingr": "[M1]" + korean, "main_item_ingr_eng": english}
    criterion = {"key": "rule", "class_no": number, "title": title, "body": "허가사항 범위 내 인정",
                 "action": "기준", "effective_date": "20230501", "sequence": "1"}
    catalog = [{"identity": "rule", "title": title, "path": "criteria/rule.html"}]
    assert product_index([row], [permit], [criterion], catalog)["links"]["073400340"][0] == "rule"
    criterion["title"] = title.replace("경구제", "주사제")
    assert not product_index([row], [permit], [criterion], catalog)["links"]


def test_ingredient_base_and_device_brand_reach_all_supported_permits():
    _, _, [sample] = products.parse_page(LIPITOR)
    rows, permits = [], []
    for i, (name, korean, english) in enumerate([
        ("란투스주솔로스타", "인슐린글라진", "Insulin Glargine (rDNA)"),
        ("란투스주바이알", "인슐린글라진", "Insulin Glargine"),
        ("타미플루캡슐75밀리그램", "인산오셀타미비르", "Oseltamivir Phosphate"),
        ("시험캡슐75밀리그램", "오셀타미비르", "Oseltamivir"),
    ], 1):
        rows.append(sample | {"insurance_code": f"07340034{i}", "ingredient_code": f"12000{i}ATB", "name": name})
        permits.append({"item_name": name, "main_item_ingr": "[M1]" + korean, "main_item_ingr_eng": english})
    index = product_index(rows, permits, [], [])
    for query, codes in (("란투스", {"073400341", "073400342"}), ("인슐린글라진", {"073400341", "073400342"}),
                         ("oseltamivir", {"073400343", "073400344"})):
        assert {row["insurance_code"] for row in product_results(index, query)} == codes


def test_device_form_after_ingredient_parenthetical_groups_strengths():
    _, _, [sample] = products.parse_page(LIPITOR)
    rows, permits = [], []
    for i, dose in enumerate(("0.75", "1.5"), 1):
        name = f"트루리시티 {dose}밀리그램/0.5밀리리터(둘라글루타이드,유전자재조합) 일회용 펜"
        rows.append(sample | {"insurance_code": f"07340034{i}", "ingredient_code": f"63970{i}BIJ",
                              "name": f"{name}_({dose}mg/0.5mL)"})
        permits.append({"item_name": name, "main_item_ingr": "[M1]둘라글루타이드", "main_item_ingr_eng": "Dulaglutide"})
    index = product_index(rows, permits, [], [])
    [(_, grouped)] = product_groups(product_results(index, "트루리시티"))
    assert len(grouped) == 2


def test_deleted_exact_brand_strength_leads_active_alternatives():
    _, _, [sample] = products.parse_page(LIPITOR)
    rows = [sample | {"name": "포시가정10밀리그램", "coverage": "삭제", "insurance_code": "650700840"},
            sample | {"name": "포시가정5밀리그램", "insurance_code": "650700841"}]
    index = product_index(rows, [], [], [])
    match = product_results(index, "포시가정 10 mg")
    assert (match[0]["insurance_code"], match[0]["coverage"]) == ("650700840", "삭제")
    assert product_results(index, "포시가정")[0]["coverage"] == "급여"


def test_unitless_strength_vector_matches_the_brand_and_dose():
    _, _, [sample] = products.parse_page(LIPITOR)
    rows = [sample | {"name": f"심비코트터부헬러{dose}마이크로그램", "insurance_code": f"65070025{i}"}
            for i, dose in enumerate(("80/4.5", "160/4.5"))]
    index = product_index(rows, [], [], [])
    assert product_results(index, "심비코트터부헬러 160/4.5")[0]["insurance_code"] == "650700251"


def test_a_brand_with_its_dosage_form_reduced_finds_the_product_and_prefers_covered_then_current_ingredients():
    _, _, [sample] = products.parse_page(LIPITOR)
    rows = [sample | {"insurance_code": code, "ingredient_code": ingredient, "name": name, "coverage": coverage}
            for code, ingredient, name, coverage in (
                ("652101580", "148601ATB", "도넬필름코팅정5밀리그램", "급여"),
                ("652101581", "148402ATB", "도넬정10밀리그램", "삭제"),
                ("652101582", "523101ATB", "엔트레스토필름코팅정50밀리그램", "급여"),
                ("652101583", "645300ACH", "푸록스캡슐50밀리그램", "급여"),
                ("652101584", "645400ACH", "푸록스캅셀", "비급여"))]
    permits = [
        {"item_name": rows[0]["name"], "main_item_ingr": "[M1]도네페질염산염", "main_item_ingr_eng": "Donepezil Hydrochloride"},
        {"item_name": rows[1]["name"], "main_item_ingr": "[M2]돔페리돈", "main_item_ingr_eng": "Domperidone"},
        {"item_name": rows[2]["name"], "main_item_ingr": "[M3]사쿠비트릴발살탄나트륨수화물",
         "main_item_ingr_eng": "Sacubitril Valsartan Sodium Hydrate"},
        {"item_name": rows[3]["name"], "main_item_ingr": "[M4]플루코나졸", "main_item_ingr_eng": "Fluconazole"},
        {"item_name": rows[4]["name"], "main_item_ingr": "[M5]니푸록사지드", "main_item_ingr_eng": "Nifuroxazide"},
    ]
    index = product_index(rows, permits, [], [])
    assert index["names"]["엔트레스토정"] == ["652101582"]
    assert index["names"]["도넬정"] == ["652101580", "652101581"]
    assert index["aliases"]["도넬정"] == "donepezil"
    assert index["names"]["푸록스캡슐"] == ["652101583", "652101584"]
    assert index["aliases"]["푸록스캡슐"] == "fluconazole"
    assert [row["insurance_code"] for row in product_results(index, "엔트레스토정")] == ["652101582"]
