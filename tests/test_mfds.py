import contextlib
import hashlib
import html
import io
import json

import pytest

from drug_criteria.site import build as build_site
from drug_criteria.sources.mfds import collector as fetch_mfds
from drug_criteria.verify import runner as verify

SERVICE_KEY = "TEST-SERVICE-KEY/abc=="


class FakeApi:
    def __init__(self, responder):
        self.calls = []
        self.responder = responder

    def __call__(self, url, params=None, retries=3):
        self.calls.append((url, dict(params or {})))
        return self.responder(params or {})


def api_item(seq, ee="<p>이 약은</p>\n두통에 사용", **overrides):
    item = {
        "ITEM_SEQ": str(seq),
        "ITEM_NAME": f"제품{seq}",
        "ENTP_NAME": "제약사",
        "ITEM_PERMIT_DATE": "20200101",
        "CANCEL_DATE": "",
        "CANCEL_NAME": "정상",
        "MAIN_ITEM_INGR": "성분",
        "MAIN_INGR_ENG": "Clonazepam",  # mfds_match가 이 필드로 색인한다. 기본값은 대부분의 테스트 검색어(Clonazepam)와 맞추었다.
        "EDI_CODE": "642101470",
        "ATC_CODE": "N02BA01",
        "EE_DOC_ID": f"EE-{seq}",
        "EE_DOC_DATA": ee,
    }
    item.update(overrides)
    return item


def envelope(body):
    return json.dumps({
        "response": {
            "header": {"resultCode": "00", "resultMsg": "NORMAL SERVICE."},
            "body": body,
        },
    }, ensure_ascii=False).encode("utf-8")


def write_normalized(directory, titles):
    directory.mkdir(parents=True, exist_ok=True)
    (directory / "version.json").write_text(
        json.dumps({"entries": [{"title": title} for title in titles]}, ensure_ascii=False),
        encoding="utf-8",
    )
    return directory


@pytest.fixture(autouse=True)
def no_sleep(monkeypatch, tmp_path):
    monkeypatch.setattr(fetch_mfds, "REQUEST_SLEEP", 0)
    monkeypatch.setattr(fetch_mfds, "SYNC_PATH", tmp_path / "sync-state.json")
    monkeypatch.setattr(fetch_mfds, "CAUTIONS_PATH", tmp_path / "cautions" / "cautions.jsonl")
    monkeypatch.setattr(fetch_mfds, "BACKFILL_PATH", tmp_path / "backfill-state.json")


def test_normalize_ee_strips_tags_unescapes_and_collapses():
    raw = "<p>이 약은 &amp; 그람양성</p>\n<br/>균에 \t 작용합니다 .&nbsp;"
    assert fetch_mfds.normalize_ee(raw) == "이 약은 & 그람양성 균에 작용합니다 ."
    assert fetch_mfds.normalize_ee(None) == ""


def test_content_hash_is_sha256_of_normalized_text():
    text = fetch_mfds.normalize_ee("<p>두통</p>")
    assert fetch_mfds.content_sha256(text) == hashlib.sha256("두통".encode("utf-8")).hexdigest()


def history_page(*rows: str) -> bytes:
    """의약품안전나라 변경이력 페이지의 실제 구조(hist_list 표 안의 detailHist 링크)."""
    body = "".join(f'<tr><td class="pc-tr"><span>★</span></td><td>{row}</td></tr>' for row in rows)
    return (
        '<div id="list"><h2 class="title-t">변경이력</h2>'
        '<table id="hist_list" class="tb_list type2"><thead><tr><th>선택</th><th>순번</th><th>변경일자</th></tr></thead>'
        f"<tbody>{body}</tbody></table></div>"
    ).encode("utf-8")


def history_link(doc_id: str, date: str, cdata: str) -> str:
    return (
        f'<a href="#" data-docdata="&lt;DOC title=&quot;효능효과&quot;&gt;&lt;PARAGRAPH&gt;&lt;![CDATA[{cdata}]]&gt;'
        f'&lt;/PARAGRAPH&gt;&lt;/DOC&gt;" onclick="detailHist(&#39;{doc_id}&#39;, &#39;{date}&#39;, this); return false;">'
        f"<span>{date}</span></a>"
    )


def test_parse_history_extracts_official_revision():
    source = history_page(history_link("52", "2023-06-16", "과거 적응증"))

    (revision,) = fetch_mfds.parse_history(source, "201310308", "2026-08-21T00:00:00Z")

    assert revision["ee_text"] == "과거 적응증"
    assert revision["ee_doc_id"] == "52"
    assert revision["official_revision_date"] == "2023-06-16"


def test_parse_history_keeps_clinical_inequalities_inside_cdata():
    """`<[^>]+>` 태그 제거를 XML 파싱 뒤에 또 걸면 'CrCl < 30 또는 CrCl > 60'이 'CrCl 60'이 된다."""
    source = history_page(history_link("7", "2024-01-01", "CrCl &lt; 30 mL/min 또는 CrCl &gt; 60 mL/min인 환자"))
    (revision,) = fetch_mfds.parse_history(source, "1", "2026-08-21T00:00:00Z")
    assert revision["ee_text"] == "CrCl < 30 mL/min 또는 CrCl > 60 mL/min인 환자"


def test_normalize_ee_keeps_inequalities_in_xml_and_html():
    xml = "<DOC><PARAGRAPH><![CDATA[CrCl < 30 또는 CrCl > 60]]></PARAGRAPH></DOC>"
    assert fetch_mfds.normalize_ee(xml) == "CrCl < 30 또는 CrCl > 60"
    assert fetch_mfds.normalize_ee("<p>CrCl &lt; 30 또는 &gt; 60</p><p>두통</p>") == "CrCl < 30 또는 > 60 두통"


# nedrug.mfds.go.kr에서 직접 받은 투엑스비듀얼정(202003660) 변경이력 원문. 속성값 안의 &lt;sub&gt;는
# 이스케이프된 채가 정상이고(풀리면 속성값 안에서 태그가 열려 XML이 깨진다), API가 EE_DOC_DATA를
# 이미 한 번 더 이스케이프해 줄 수도 있으므로 둘 다 같은 결과가 나와야 한다.
TXB_DUAL_ONCE_ESCAPED = '<DOC title="효능효과" type="EE">\n  <SECTION title="">\n    <ARTICLE title="1. 다음 경우의 비타민 D, E, B&lt;sub&gt;1&lt;/sub&gt;, B&lt;sub&gt;2&lt;/sub&gt;, B&lt;sub&gt;6&lt;/sub&gt;, C의 보급">\n      <PARAGRAPH tagName="p" textIndent="" marginLeft=""><![CDATA[- 육체피로]]></PARAGRAPH>\n      <PARAGRAPH tagName="p" textIndent="" marginLeft=""><![CDATA[- 임신·수유기]]></PARAGRAPH>\n      <PARAGRAPH tagName="p" textIndent="" marginLeft=""><![CDATA[- 병중·병후(병을 앓는 동안이나 회복 후)의 체력저하시]]></PARAGRAPH>\n      <PARAGRAPH tagName="p" textIndent="" marginLeft=""><![CDATA[- 발육기]]></PARAGRAPH>\n      <PARAGRAPH tagName="p" textIndent="" marginLeft=""><![CDATA[- 노년기]]></PARAGRAPH>\n      <PARAGRAPH tagName="p" textIndent="" marginLeft=""><![CDATA[- 이 약에 함유된 비타민 등의 효능·효과는 다음과 같다.]]></PARAGRAPH>\n      <PARAGRAPH tagName="p" textIndent="0" marginLeft="2"><![CDATA[· 뼈, 이의 발육불량]]></PARAGRAPH>\n      <PARAGRAPH tagName="p" textIndent="0" marginLeft="2"><![CDATA[· 구루병의 예방]]></PARAGRAPH>\n      <PARAGRAPH tagName="p" textIndent="0" marginLeft="2"><![CDATA[· 다음 증상의 완화 : 신경통, 근육통, 관절통(요통, 어깨결림 등)]]></PARAGRAPH>\n      <PARAGRAPH tagName="p" textIndent="0" marginLeft="2"><![CDATA[· 각기]]></PARAGRAPH>\n      <PARAGRAPH tagName="p" textIndent="0" marginLeft="2"><![CDATA[· 눈의피로]]></PARAGRAPH>\n      <PARAGRAPH tagName="p" textIndent="0" marginLeft="2"><![CDATA[· 다음 증상의 완화 : 구각염(입꼬리염), 구순염(입술염), 구내염(입안염), 설염(혀염), 습진, 피부염]]></PARAGRAPH>\n    </ARTICLE>\n    <ARTICLE title="2. 아연의 보급" />\n  </SECTION>\n</DOC>'

TXB_DUAL_EXPECTED_EE_TEXT = '1. 다음 경우의 비타민 D, E, B1, B2, B6, C의 보급 - 육체피로 - 임신·수유기 - 병중·병후(병을 앓는 동안이나 회복 후)의 체력저하시 - 발육기 - 노년기 - 이 약에 함유된 비타민 등의 효능·효과는 다음과 같다. · 뼈, 이의 발육불량 · 구루병의 예방 · 다음 증상의 완화 : 신경통, 근육통, 관절통(요통, 어깨결림 등) · 각기 · 눈의피로 · 다음 증상의 완화 : 구각염(입꼬리염), 구순염(입술염), 구내염(입안염), 설염(혀염), 습진, 피부염 2. 아연의 보급'


def test_normalize_ee_matches_real_mfds_document_once_and_double_escaped():
    """nedrug 변경이력 페이지는 data-docdata 속성을 HTML에 맞게 한 번 더 이스케이프해서 내려준다.
    HTMLParser가 그 속성값을 읽으면 여기의 TXB_DUAL_ONCE_ESCAPED 가 되고, 이것이 normalize_ee 의 입력(EE_DOC_DATA)이다.
    API 가 이것을 한 번 더 이스케이프해 줄 수도 있으므로(이스케이프 깊이가 입력마다 다를 수 있다), 둘다 같은 결과여야 한다."""
    once = TXB_DUAL_ONCE_ESCAPED
    twice = html.escape(once, quote=True)
    assert once != twice

    result_once = fetch_mfds.normalize_ee(once)
    result_twice = fetch_mfds.normalize_ee(twice)

    assert result_once == result_twice == TXB_DUAL_EXPECTED_EE_TEXT
    assert '">' not in result_once
    assert "<sub>" not in result_once and "</sub>" not in result_once
    assert "B1" in result_once and "B2" in result_once and "B6" in result_once
    # 빈 title("")인 SECTION 은 본문에 들어오지 않는다(이 문서는 빈 문자열이라 구별 불가능하므로 실제로 들어오는것이 없음을 확인).
    assert result_once.count("  ") == 0


def test_normalize_ee_skips_empty_titles_but_keeps_non_empty_ones():
    xml = '<DOC title=""><SECTION title=""><ARTICLE title="1. 제목"><![CDATA[본문]]></ARTICLE></SECTION></DOC>'
    assert fetch_mfds.normalize_ee(xml) == "1. 제목 본문"


# 실측 재수집(42,985건 열거, 7,237건 저장) 전수 스캔에서 나온 사례. INLINE_MARKUP이 title 속성에만 걸리고
# CDATA/텍스트 노드 안의 마크업·엔티티는 손대지 않았을 때 사용자가 보는 적응증 문구에 <span style="...">가
# 그대로 노출되었다(징코케이정 202402750).
def test_normalize_ee_strips_body_span_markup_ginkoke():
    xml = (
        '<DOC title="효능효과"><ARTICLE title="1. 이상반응">'
        '<![CDATA[<span style="mso-fareast-font-family:한양신명조;font-size:11.0pt;">'
        '집중력 저하</span><span lang="EN-US">등</span>]]></ARTICLE></DOC>'
    )
    result = fetch_mfds.normalize_ee(xml)
    assert result == "1. 이상반응 집중력 저하등"
    assert "<span" not in result and "</span>" not in result


# 리바코르정(202106198) 실측: CDATA 안 리터럴 &nbsp;가 일반 공백으로 풀려야 말이 붙지 않는다.
def test_normalize_ee_unescapes_nbsp_in_body_rivacor():
    xml = (
        '<DOC title="효능효과"><ARTICLE title="1. 다음 경우">'
        '<![CDATA[1.&nbsp;심장표지자(cardiac biomarker) 상승을 동반한 급성관상동맥증후군을'
        ' 경험한 환자에서 아스피린과의 병용]]></ARTICLE></DOC>'
    )
    result = fetch_mfds.normalize_ee(xml)
    assert result == (
        "1. 다음 경우 1. 심장표지자(cardiac biomarker) 상승을 동반한 급성관상동맥증후군을"
        " 경험한 환자에서 아스피린과의 병용"
    )
    assert "&nbsp;" not in result
    assert "\xa0" not in result


# 디파글루정(202204518) 실측: 여러 군데 난 리터럴 &nbsp; 모두 정리되고 말이 붙지 않아야 한다.
def test_normalize_ee_unescapes_nbsp_in_body_dpaglu():
    xml = (
        '<DOC title="효능효과"><ARTICLE title="1. 제 2형 당뇨병">'
        '<![CDATA[제 2형 당뇨병:&nbsp;이 약은 제 2형 당뇨병&nbsp;'
        '환자의 혈당 조절을 향상시키기 위해]]></ARTICLE></DOC>'
    )
    result = fetch_mfds.normalize_ee(xml)
    assert result == (
        "1. 제 2형 당뇨병 제 2형 당뇨병: 이 약은 제 2형 당뇨병 환자의"
        " 혈당 조절을 향상시키기 위해"
    )
    assert "&nbsp;" not in result
    assert "\xa0" not in result


def test_normalize_ee_collapses_table_markup_without_gluing_cells():
    """<tr>/<td>가 들어간 표 형태 입력도 셀 경계에 구분 공백이 들어가 내용이 말붙지 않아야 한다."""
    xml = (
        '<DOC title="효능효과"><ARTICLE title="1. 표">'
        '<![CDATA[<table><tr><td>구분</td><td>용량</td></tr>'
        '<tr><td>성인</td><td>1정</td></tr></table>]]></ARTICLE></DOC>'
    )
    result = fetch_mfds.normalize_ee(xml)
    assert result == "1. 표 구분 용량 성인 1정"
    assert "<tr>" not in result and "<td>" not in result


def test_normalize_ee_fuses_body_subscript_without_space():
    """title이 아닌 본문(CDATA) 안의 B<sub>1</sub>도 title과 동일하게 공백 없이 B1로 붙어야 한다."""
    xml = (
        '<DOC title="효능효과"><ARTICLE title="1. 비타민">'
        '<![CDATA[비타민 B<sub>1</sub>, B<sub>2</sub> 보급]]></ARTICLE></DOC>'
    )
    result = fetch_mfds.normalize_ee(xml)
    assert result == "1. 비타민 비타민 B1, B2 보급"
    assert "<sub>" not in result and "</sub>" not in result


@pytest.mark.parametrize("page", [b"<html></html>", "<html><body>점검 중입니다</body></html>".encode("utf-8"), b""])
def test_parse_history_rejects_pages_without_history_table(page):
    """차단·점검 페이지나 바뀜 마크업을 '이력 없음'으로 취급하면 history_fetched_at이 기록돼 영원히 재시도하지 않는다."""
    with pytest.raises(RuntimeError, match="변경이력 표 없음"):
        fetch_mfds.parse_history(page, "1", "2026-08-21T00:00:00Z")


def test_parse_history_accepts_explicit_empty_table():
    assert fetch_mfds.parse_history(history_page(), "1", "2026-08-21T00:00:00Z") == []


def test_search_terms_drop_class_words_filenames_and_duplicates(tmp_path):
    titles = [
        "Clonazepam 경구제 (품명: 리보트릴정 등)",
        "clonazepam 경구제 (품명: 리보트릴정)",
        "[일반원칙] 향정신성약물",
        "당뇨병 용제",
        "고시개정문 1부(약제).hwp",
        "Quetiapine fumarate 경구제 (품명∶쎄로켈정 등)",
        "Fluvoxamine maleate (품명: 듀미록스정), Imipramine HCl (품명: 이미프라민정 등)",
    ]
    groups = fetch_mfds.term_groups_from_titles(fetch_mfds.load_titles(write_normalized(tmp_path, titles)))
    assert groups == [
        ("Clonazepam", ["리보트릴정"]),
        ("Quetiapine fumarate", ["쎄로켈정"]),
        ("Fluvoxamine maleate", ["듀미록스정", "이미프라민정"]),
    ]


def test_universe_request_carries_service_key_and_no_search_param(monkeypatch):
    fake = FakeApi(lambda params: envelope({"totalCount": "0"}))
    monkeypatch.setattr(fetch_mfds, "http_get", fake)
    fetch_mfds.collect_universe(SERVICE_KEY, page_size=100)
    (url, params), = fake.calls
    assert url == fetch_mfds.API_URL
    assert params["serviceKey"] == SERVICE_KEY
    assert params["type"] == "json"
    assert params["numOfRows"] == "100"
    assert "main_item_ingr" not in params
    assert "item_name" not in params


@pytest.mark.parametrize(
    "items",
    [
        {"ITEM_SEQ": "1"},
        [{"ITEM_SEQ": "1"}, {"ITEM_SEQ": "2"}],
        {"item": [{"ITEM_SEQ": "1"}, {"ITEM_SEQ": "2"}]},
    ],
)
def test_body_items_accepts_common_json_envelopes(items):
    assert fetch_mfds.body_items({"items": items})[0]["ITEM_SEQ"] == "1"


def test_universe_pagination_follows_total_count_and_stops(monkeypatch):
    rows = [api_item(i) for i in range(5)]

    def respond(params):
        page, size = int(params["pageNo"]), int(params["numOfRows"])
        chunk = rows[(page - 1) * size: page * size]
        return envelope({"pageNo": page, "numOfRows": size, "totalCount": str(len(rows)), "items": chunk})

    fake = FakeApi(respond)
    monkeypatch.setattr(fetch_mfds, "http_get", fake)
    collected = fetch_mfds.collect_universe(SERVICE_KEY, page_size=2)
    assert [item["ITEM_SEQ"] for item in collected] == [str(i) for i in range(5)]
    assert [params["pageNo"] for _, params in fake.calls] == ["1", "2", "3"]


def test_universe_single_dict_items_become_a_one_element_list(monkeypatch):
    fake = FakeApi(lambda params: envelope({"totalCount": "1", "items": api_item(7)}))
    monkeypatch.setattr(fetch_mfds, "http_get", fake)
    collected = fetch_mfds.collect_universe(SERVICE_KEY, page_size=100)
    assert [item["ITEM_SEQ"] for item in collected] == ["7"]
    assert len(fake.calls) == 1


def test_universe_missing_items_means_no_results(monkeypatch):
    fake = FakeApi(lambda params: envelope({"totalCount": "0"}))
    monkeypatch.setattr(fetch_mfds, "http_get", fake)
    assert fetch_mfds.collect_universe(SERVICE_KEY, page_size=100) == []
    assert len(fake.calls) == 1


def test_universe_count_mismatch_raises(monkeypatch):
    """첫 응답의 totalCount와 수집한 고유 ITEM_SEQ 수가 다르면 조용히 넘어가지 않고 실패한다."""
    def respond(params):
        page = int(params["pageNo"])
        items = [api_item(1)] if page == 1 else []
        return envelope({"totalCount": "5", "items": items})

    monkeypatch.setattr(fetch_mfds, "http_get", FakeApi(respond))
    with pytest.raises(RuntimeError, match="불일치"):
        fetch_mfds.collect_universe(SERVICE_KEY, page_size=2)


def test_universe_exact_multiple_of_page_size_stops_normally(monkeypatch):
    """totalCount가 page_size의 정확한 배수면 헛호출 1회(빈 마지막 페이지)가 붙는데,
    그게 페이지 상한 오판으로 실패하면 안 된다."""
    rows = [api_item(i) for i in range(4)]

    def respond(params):
        page, size = int(params["pageNo"]), int(params["numOfRows"])
        chunk = rows[(page - 1) * size: page * size]
        return envelope({"pageNo": page, "numOfRows": size, "totalCount": str(len(rows)), "items": chunk})

    fake = FakeApi(respond)
    monkeypatch.setattr(fetch_mfds, "http_get", fake)
    collected = fetch_mfds.collect_universe(SERVICE_KEY, page_size=2)
    assert [item["ITEM_SEQ"] for item in collected] == [str(i) for i in range(4)]
    assert [params["pageNo"] for _, params in fake.calls] == ["1", "2", "3"]


def test_universe_unbounded_full_pages_raises_page_cap_error(monkeypatch):
    """범위 밖 페이지에서 API가 작은 totalCount를 유지한 채 매 페이지마다 새 ITEM_SEQ를 계속 만들어
    꽉 찬 페이지를 준다면(진전 없음 감지에는 걸리지 않지만 종료도 안 되므로) 페이지 상한으로
    무한 루프를 막아야 한다."""
    def respond(params):
        page, size = int(params["pageNo"]), int(params["numOfRows"])
        chunk = [api_item(f"p{page}-{i}") for i in range(size)]
        return envelope({"pageNo": page, "numOfRows": size, "totalCount": "5", "items": chunk})

    fake = FakeApi(respond)
    monkeypatch.setattr(fetch_mfds, "http_get", fake)
    with pytest.raises(RuntimeError, match="페이지 상한"):
        fetch_mfds.collect_universe(SERVICE_KEY, page_size=2)
    # 무한 루프가 아니라 상한 근처에서 멈췄는지 확인한다.
    assert len(fake.calls) < 100


def test_universe_repeated_page_raises_no_progress_error(monkeypatch):
    """같은 꽉 찬 페이지가 그대로 반복되면(순환) 새 ITEM_SEQ가 늘지 않아 즉시 실패한다."""
    same_chunk = [api_item(1), api_item(2)]

    def respond(params):
        page, size = int(params["pageNo"]), int(params["numOfRows"])
        return envelope({"pageNo": page, "numOfRows": size, "totalCount": "999999", "items": same_chunk})

    fake = FakeApi(respond)
    monkeypatch.setattr(fetch_mfds, "http_get", fake)
    with pytest.raises(RuntimeError, match="진전 없음"):
        fetch_mfds.collect_universe(SERVICE_KEY, page_size=2)
    assert len(fake.calls) == 2


def test_universe_flat_envelope_without_response_wrapper(monkeypatch):
    """실제 DrugPrdtPrmsnInfoService07은 response 래퍼 없이 {header, body}를 반환한다."""
    flat = json.dumps({
        "header": {"resultCode": "00", "resultMsg": "NORMAL SERVICE."},
        "body": {"totalCount": "1", "items": [api_item(8)]},
    }, ensure_ascii=False).encode("utf-8")
    monkeypatch.setattr(fetch_mfds, "http_get", FakeApi(lambda params: flat))
    collected = fetch_mfds.collect_universe(SERVICE_KEY, page_size=100)
    assert [item["ITEM_SEQ"] for item in collected] == ["8"]


def test_first_capture_creates_revision(tmp_path):
    when = "2026-08-01T00:00:00Z"
    assert fetch_mfds.merge_item(api_item(11), tmp_path, when) == "new"
    document = json.loads((tmp_path / "11.json").read_text(encoding="utf-8"))
    assert document["schema_version"] == 1
    assert document["complete"] is True
    assert document["item_seq"] == "11"
    assert document["item_name"] == "제품11"
    assert document["entp_name"] == "제약사"
    assert document["permit_date"] == "20200101"
    assert document["cancel_date"] == ""
    assert document["status"] == "정상"
    assert document["main_item_ingr"] == "성분"
    assert document["edi_code"] == "642101470"
    assert document["atc_code"] == "N02BA01"
    assert document["source_url"] == "https://nedrug.mfds.go.kr/pbp/CCBBB01/getItemDetail?itemSeq=11"
    revision, = document["revisions"]
    expected = hashlib.sha256("이 약은 두통에 사용".encode("utf-8")).hexdigest()
    assert revision["content_sha256"] == expected
    assert revision["revision_id"] == f"11-{expected[:8]}"
    assert revision["ee_text"] == "이 약은 두통에 사용"
    assert revision["ee_doc_id"] == "EE-11"
    assert revision["first_observed_at"] == when
    assert revision["last_observed_at"] == when


def test_identical_capture_bumps_last_observed_at_only(tmp_path):
    first, second = "2026-08-01T00:00:00Z", "2026-08-02T00:00:00Z"
    fetch_mfds.merge_item(api_item(11), tmp_path, first)
    result = fetch_mfds.merge_item(api_item(11, ITEM_NAME="제품11개명"), tmp_path, second)
    assert result == "unchanged"
    document = json.loads((tmp_path / "11.json").read_text(encoding="utf-8"))
    revision, = document["revisions"]
    assert revision["first_observed_at"] == first
    assert revision["last_observed_at"] == second
    assert document["item_name"] == "제품11개명"


def test_changed_text_appends_revision_newest_first(tmp_path):
    t1, t2, t3 = ("2026-08-01T00:00:00Z", "2026-08-02T00:00:00Z", "2026-08-03T00:00:00Z")
    fetch_mfds.merge_item(api_item(12, ee="<p>초판</p>"), tmp_path, t1)
    fetch_mfds.merge_item(api_item(12, ee="<p>초판</p>"), tmp_path, t2)
    assert fetch_mfds.merge_item(api_item(12, ee="<p>개정</p>"), tmp_path, t3) == "changed"
    document = json.loads((tmp_path / "12.json").read_text(encoding="utf-8"))
    assert [revision["ee_text"] for revision in document["revisions"]] == ["개정", "초판"]
    assert [revision["first_observed_at"] for revision in document["revisions"]] == [t3, t1]
    assert document["revisions"][0]["last_observed_at"] == t3
    assert document["revisions"][1]["last_observed_at"] == t1
    assert len({revision["revision_id"] for revision in document["revisions"]}) == 2


def test_permit_date_is_normalized_to_yyyymmdd_or_empty(tmp_path):
    fetch_mfds.merge_item(api_item(13, ITEM_PERMIT_DATE="2020-01-01"), tmp_path, "2026-08-01T00:00:00Z")
    document = json.loads((tmp_path / "13.json").read_text(encoding="utf-8"))
    assert document["permit_date"] == ""
    fetch_mfds.merge_item(
        api_item(13, ITEM_PERMIT_DATE="20200304", CANCEL_DATE="20250101", CANCEL_NAME=""), tmp_path,
        "2026-08-02T00:00:00Z",
    )
    document = json.loads((tmp_path / "13.json").read_text(encoding="utf-8"))
    assert document["permit_date"] == "20200304"
    assert document["cancel_date"] == "20250101"
    assert document["status"] == "취소"


def test_skip_without_data_go_key(monkeypatch):
    monkeypatch.delenv("DATA_GO_KEY", raising=False)

    def bomb(url, params=None, retries=3):
        raise AssertionError("API를 호출하면 안 됩니다")

    monkeypatch.setattr(fetch_mfds, "http_get", bomb)
    buffer = io.StringIO()
    with contextlib.redirect_stdout(buffer):
        code = fetch_mfds.main([])
    assert code == 0
    lines = [line for line in buffer.getvalue().splitlines() if line.strip()]
    assert len(lines) == 1
    assert "DATA_GO_KEY" in lines[0]


@pytest.mark.parametrize("value", ["202601", "20260230", "99991231"])
def test_changes_since_validation_precedes_missing_key(monkeypatch, value):
    monkeypatch.delenv("DATA_GO_KEY", raising=False)
    with pytest.raises(SystemExit) as exc:
        fetch_mfds.main(["--changes-since", value])
    assert exc.value.code == 2


def test_valid_changes_since_still_skips_without_key(monkeypatch):
    monkeypatch.delenv("DATA_GO_KEY", raising=False)
    buffer = io.StringIO()
    with contextlib.redirect_stdout(buffer):
        assert fetch_mfds.main(["--changes-since", "20000101"]) == 0
    assert "DATA_GO_KEY" in buffer.getvalue()


def test_main_persists_items_without_service_key(monkeypatch, tmp_path):
    """--full은 전량 열거(검색어 없는 질의)로 받은 품목을 매칭 필터 없이 전부 저장한다."""
    monkeypatch.setenv("DATA_GO_KEY", SERVICE_KEY)
    monkeypatch.setattr(fetch_mfds, "NORMALIZED_DIR", write_normalized(
        tmp_path / "normalized", ["Clonazepam 경구제 (품명: 리보트릴정 등)"],
    ))
    monkeypatch.setattr(fetch_mfds, "ITEMS_DIR", tmp_path / "items")
    fake = FakeApi(lambda params: envelope({"totalCount": "2", "items": [api_item(21), api_item(22)]}))
    monkeypatch.setattr(fetch_mfds, "http_get", fake)
    buffer = io.StringIO()
    with contextlib.redirect_stdout(buffer):
        assert fetch_mfds.main(["--full"]) == 0
    assert fake.calls and fake.calls[0][1]["serviceKey"] == SERVICE_KEY
    assert "main_item_ingr" not in fake.calls[0][1]
    assert "item_name" not in fake.calls[0][1]
    files = sorted((tmp_path / "items").glob("*.json"))
    assert [path.name for path in files] == ["21.json", "22.json"]
    for path in files:
        content = path.read_text(encoding="utf-8")
        assert SERVICE_KEY not in content
        document = json.loads(content)
        assert document["schema_version"] == 1
        assert len(document["revisions"]) == 1
    assert "수집 항목=2건" in buffer.getvalue()
    assert "신규 개정=2건" in buffer.getvalue()
    assert "변동 없음=0건" in buffer.getvalue()
    sync = json.loads(fetch_mfds.SYNC_PATH.read_text(encoding="utf-8"))
    assert sync["last_full_run"]
    assert "seen_heads" not in sync


def test_full_saves_universe_without_notice_matching(monkeypatch, tmp_path):
    """--full은 mfds_match 필터가 사라졌다: 고시 제목과 전혀 연결되지 않는 성분도 그대로 저장된다
    (슈글렛정 사례: ipragliflozin이 고시 제목이 아니라 본문에만 등장해 검색어가 안 만들어지던 문제)."""
    monkeypatch.setenv("DATA_GO_KEY", SERVICE_KEY)
    # 고시 제목을 따로 깔지 않는다 — main()은 더 이상 NORMALIZED_DIR를 읽지 않으므로
    # 이 품목을 가리킬 검색어가 아예 없는 상태 그대로 전량 열거만으로 저장돼야 한다.
    monkeypatch.setattr(fetch_mfds, "ITEMS_DIR", tmp_path / "items")
    universe = [api_item(51, ITEM_NAME="슈글렛정", MAIN_INGR_ENG="Ipragliflozin")]
    fake = FakeApi(lambda params: envelope({"totalCount": "1", "items": universe}))
    monkeypatch.setattr(fetch_mfds, "http_get", fake)
    with contextlib.redirect_stdout(io.StringIO()):
        assert fetch_mfds.main(["--full", "--skip-history"]) == 0
    assert [path.stem for path in sorted((tmp_path / "items").glob("*.json"))] == ["51"]


def test_main_respects_max_items(monkeypatch, tmp_path):
    monkeypatch.setenv("DATA_GO_KEY", SERVICE_KEY)
    monkeypatch.setattr(fetch_mfds, "NORMALIZED_DIR", write_normalized(tmp_path / "normalized", ["Clonazepam 경구제"]))
    monkeypatch.setattr(fetch_mfds, "ITEMS_DIR", tmp_path / "items")
    fake = FakeApi(lambda params: envelope({"totalCount": "2", "items": [api_item(31), api_item(32)]}))
    monkeypatch.setattr(fetch_mfds, "http_get", fake)
    with contextlib.redirect_stdout(io.StringIO()):
        assert fetch_mfds.main(["--full", "--max-items", "1"]) == 0
    assert [path.name for path in sorted((tmp_path / "items").glob("*.json"))] == ["31.json"]


def test_api_error_fails_closed_with_redacted_message(monkeypatch):
    monkeypatch.setenv("DATA_GO_KEY", SERVICE_KEY)

    def respond(params):
        return json.dumps({"response": {"header": {
            "resultCode": "30",
            "resultMsg": f"SERVICE KEY IS INVALID {SERVICE_KEY}",
        }}}, ensure_ascii=False).encode("utf-8")

    monkeypatch.setattr(fetch_mfds, "http_get", FakeApi(respond))
    with pytest.raises(RuntimeError) as excinfo:
        fetch_mfds.fetch_page(SERVICE_KEY, {"main_item_ingr": "Clonazepam"}, 1, 100)
    assert SERVICE_KEY not in str(excinfo.value)
    assert "[REDACTED]" in str(excinfo.value)


def test_non_json_response_fails_closed_with_redacted_message(monkeypatch):
    monkeypatch.setenv("DATA_GO_KEY", SERVICE_KEY)
    monkeypatch.setattr(
        fetch_mfds, "http_get",
        lambda url, params=None, retries=3: f"<html>error {SERVICE_KEY}</html>".encode("utf-8"),
    )
    with pytest.raises(RuntimeError) as excinfo:
        fetch_mfds.fetch_page(SERVICE_KEY, {"main_item_ingr": "Clonazepam"}, 1, 100)
    assert SERVICE_KEY not in str(excinfo.value)


def test_verify_mfds_items_accepts_valid_revision(tmp_path):
    items = tmp_path / "items"
    items.mkdir()
    fetch_mfds.merge_item(api_item(41), items, "2026-08-21T00:00:00Z")

    assert verify.validate_mfds_items(items) == []


def test_verify_mfds_items_rejects_changed_text_without_new_hash(tmp_path):
    items = tmp_path / "items"
    items.mkdir()
    fetch_mfds.merge_item(api_item(42), items, "2026-08-21T00:00:00Z")
    path = items / "42.json"
    item = json.loads(path.read_text(encoding="utf-8"))
    item["revisions"][0]["ee_text"] = "변조된 효능·효과"
    path.write_text(json.dumps(item, ensure_ascii=False), encoding="utf-8")

    assert any("SHA-256" in error for error in verify.validate_mfds_items(items))


def test_merge_history_adds_past_revision_and_annotates_current(tmp_path):
    observed = "2026-08-21T00:00:00Z"
    current_item = api_item(51, ee="<DOC><P>현재 적응증</P></DOC>")
    fetch_mfds.merge_item(current_item, tmp_path, observed)
    current_text = fetch_mfds.normalize_ee(current_item["EE_DOC_DATA"])
    current_hash = fetch_mfds.content_sha256(current_text)
    past_text = "과거 적응증"
    past_hash = fetch_mfds.content_sha256(past_text)
    history = [
        {
            "revision_id": f"51-{current_hash[:8]}",
            "content_sha256": current_hash,
            "ee_text": current_text,
            "ee_doc_id": "new",
            "official_revision_date": "2023-06-16",
            "first_observed_at": observed,
            "last_observed_at": observed,
        },
        {
            "revision_id": f"51-{past_hash[:8]}",
            "content_sha256": past_hash,
            "ee_text": past_text,
            "ee_doc_id": "old",
            "official_revision_date": "2020-02-11",
            "first_observed_at": observed,
            "last_observed_at": observed,
        },
    ]

    assert fetch_mfds.merge_history("51", history, tmp_path) == 1
    item = json.loads((tmp_path / "51.json").read_text(encoding="utf-8"))
    assert [revision["ee_text"] for revision in item["revisions"]] == [current_text, past_text]
    assert item["revisions"][0]["official_revision_date"] == "2023-06-16"


def test_merge_history_keeps_undated_current_revision_first(tmp_path):
    """허가이력에 현재 개정이 없으면 현재 개정은 날짜가 없어 뒤로 밀린다."""
    observed = "2026-08-21T00:00:00Z"
    fetch_mfds.merge_item(api_item(52, ee="<DOC><P>현재 적응증</P></DOC>"), tmp_path, observed)
    past_text = "과거 적응증"
    past_hash = fetch_mfds.content_sha256(past_text)
    history = [{
        "revision_id": f"52-{past_hash[:8]}",
        "content_sha256": past_hash,
        "ee_text": past_text,
        "ee_doc_id": "old",
        "official_revision_date": "2099-01-01",
        "first_observed_at": observed,
        "last_observed_at": observed,
    }]

    assert fetch_mfds.merge_history("52", history, tmp_path, observed) == 1
    item = json.loads((tmp_path / "52.json").read_text(encoding="utf-8"))
    assert [revision["ee_text"] for revision in item["revisions"]] == ["현재 적응증", past_text]
    assert "official_revision_date" not in item["revisions"][0]
    assert item["history_fetched_at"] == observed


def test_merge_history_upgrades_stale_doc_id_text_without_new_revision(tmp_path):
    """저장된 이력 레코드가 구버전 normalize_ee 산출물을 가지고 있고 ee_doc_id가 같으면, 재수집은
    가짜 개정을 추가하지 않고 본문만 최신 정규화 결과로 갱신해야 한다."""
    observed = "2026-08-21T00:00:00Z"
    fetch_mfds.merge_item(api_item(53, ee="<DOC><P>현재 적응증</P></DOC>"), tmp_path, observed)
    path = tmp_path / "53.json"
    item = json.loads(path.read_text(encoding="utf-8"))
    stale_text = "효능효과 과거 적응증"
    stale_hash = fetch_mfds.content_sha256(stale_text)
    item["revisions"].append({
        "revision_id": f"53-{stale_hash[:8]}",
        "content_sha256": stale_hash,
        "ee_text": stale_text,
        "ee_doc_id": "old",
        "official_revision_date": "2020-02-11",
        "first_observed_at": observed,
        "last_observed_at": observed,
    })
    path.write_text(json.dumps(item, ensure_ascii=False), encoding="utf-8")

    fresh_text = "과거 적응증"
    fresh_hash = fetch_mfds.content_sha256(fresh_text)
    later = "2026-09-06T00:00:00Z"
    history = [{
        "revision_id": f"53-{fresh_hash[:8]}",
        "content_sha256": fresh_hash,
        "ee_text": fresh_text,
        "ee_doc_id": "old",
        "normalizer_version": fetch_mfds.NORMALIZER_VERSION,
        "official_revision_date": "2020-02-11",
        "first_observed_at": later,
        "last_observed_at": later,
    }]

    added = fetch_mfds.merge_history("53", history, tmp_path, later)

    assert added == 0
    document = json.loads(path.read_text(encoding="utf-8"))
    assert len(document["revisions"]) == 2
    assert [revision["ee_text"] for revision in document["revisions"]] == ["현재 적응증", "과거 적응증"]
    assert verify.validate_mfds_items(tmp_path) == []


HISTORY_PAGE = history_page(history_link("7", "2023-06-16", "과거 적응증"))


def test_main_backfills_history_for_unchanged_item_missing_it(monkeypatch, tmp_path):
    """허가이력 없이 저장된 기존 품목은 내용이 그대로여도 한 번은 백필한다."""
    monkeypatch.setenv("DATA_GO_KEY", SERVICE_KEY)
    monkeypatch.setattr(fetch_mfds, "NORMALIZED_DIR", write_normalized(
        tmp_path / "normalized", ["Clonazepam 경구제"],
    ))
    items = tmp_path / "items"
    items.mkdir()
    monkeypatch.setattr(fetch_mfds, "ITEMS_DIR", items)
    fetch_mfds.merge_item(api_item(61), items, "2026-08-01T00:00:00Z")
    history_calls: list[str] = []

    def respond(url, params=None, retries=3):
        if url == fetch_mfds.HISTORY_URL:
            history_calls.append((params or {})["itemSeq"])
            return HISTORY_PAGE
        return envelope({"totalCount": "1", "items": [api_item(61)]})

    monkeypatch.setattr(fetch_mfds, "http_get", respond)
    buffer = io.StringIO()
    with contextlib.redirect_stdout(buffer):
        assert fetch_mfds.main(["--full"]) == 0

    assert history_calls == ["61"]
    assert "변동 없음=1건" in buffer.getvalue()
    assert "과거 허가이력=1건" in buffer.getvalue()
    item = json.loads((items / "61.json").read_text(encoding="utf-8"))
    assert [revision["ee_text"] for revision in item["revisions"]] == [
        "이 약은 두통에 사용", "과거 적응증",
    ]

    history_calls.clear()
    with contextlib.redirect_stdout(io.StringIO()):
        assert fetch_mfds.main(["--full"]) == 0
    assert history_calls == []


def test_history_failure_skips_item_and_disables_after_streak(monkeypatch, tmp_path, capsys):
    """허가이력 실패는 품목 단위로 넘기고, 연속 실패가 쌓이면 이력 수집만 중단한다."""
    monkeypatch.setenv("DATA_GO_KEY", SERVICE_KEY)
    monkeypatch.setattr(fetch_mfds, "NORMALIZED_DIR", write_normalized(
        tmp_path / "normalized", ["Clonazepam 경구제"],
    ))
    items = tmp_path / "items"
    monkeypatch.setattr(fetch_mfds, "ITEMS_DIR", items)
    monkeypatch.setattr(fetch_mfds, "HISTORY_FAILURE_LIMIT", 2)
    rows = [api_item(80 + i) for i in range(4)]
    history_calls: list[str] = []

    def respond(url, params=None, retries=3):
        if url == fetch_mfds.HISTORY_URL:
            history_calls.append((params or {})["itemSeq"])
            raise RuntimeError("Remote end closed connection without response")
        return envelope({"totalCount": str(len(rows)), "items": rows})

    monkeypatch.setattr(fetch_mfds, "http_get", respond)
    assert fetch_mfds.main(["--full"]) == 0

    out = capsys.readouterr().out
    assert "이력 수집을 중단합니다" in out
    assert "이력 미수집=2건" in out
    assert history_calls == ["80", "81"]  # 연속 2회 실패 후 중단
    # 품목 수집은 계속되고, 이력은 전부 백필 대상으로 남는다
    assert sorted(p.stem for p in items.glob("*.json")) == ["80", "81", "82", "83"]
    for seq in ("80", "81", "82", "83"):
        assert fetch_mfds.history_pending(seq, items) is True


def test_full_no_longer_reports_notice_match_failures(monkeypatch, tmp_path, capsys):
    """mfds_match 필터가 없어졌으므로 고시 연결 없는 성분도 그대로 저장되고, 요약에 더 이상 "매칭 실패"가 나오지 않는다."""
    monkeypatch.setenv("DATA_GO_KEY", SERVICE_KEY)
    monkeypatch.setattr(fetch_mfds, "NORMALIZED_DIR", write_normalized(
        tmp_path / "normalized",
        ["Alpha 경구제", "Beta 경구제", "Gamma 경구제"],
    ))
    items = tmp_path / "items"
    monkeypatch.setattr(fetch_mfds, "ITEMS_DIR", items)
    universe = [
        api_item(71, MAIN_INGR_ENG="Alpha"),
        api_item(72, MAIN_INGR_ENG="Gamma"),
        api_item(73, MAIN_INGR_ENG="Delta"),  # 고시 제목 어느 검색어와도 연결되지 않지만 이제 저장된다.
    ]

    def respond(url, params=None, retries=3):
        return envelope({"totalCount": str(len(universe)), "items": universe})

    monkeypatch.setattr(fetch_mfds, "http_get", respond)
    assert fetch_mfds.main(["--full", "--skip-history"]) == 0

    out = capsys.readouterr().out
    assert "매칭 실패" not in out
    assert sorted(p.stem for p in items.glob("*.json")) == ["71", "72", "73"]


def test_full_enumeration_api_failure_exits_nonzero(monkeypatch, tmp_path):
    """전량 열거 자체가 실패하면 조용한 빈 수집을 막기 위해 크게 실패한다."""
    monkeypatch.setenv("DATA_GO_KEY", SERVICE_KEY)
    monkeypatch.setattr(fetch_mfds, "NORMALIZED_DIR", write_normalized(
        tmp_path / "normalized", ["Alpha 경구제"],
    ))
    monkeypatch.setattr(fetch_mfds, "ITEMS_DIR", tmp_path / "items")

    def respond(url, params=None, retries=3):
        raise RuntimeError("MFDS API 오류: 코드=01, 메시지=System Error!!")

    monkeypatch.setattr(fetch_mfds, "http_get", respond)
    with contextlib.redirect_stdout(io.StringIO()):
        assert fetch_mfds.main(["--full", "--skip-history"]) == 1


def test_incremental_mode_uses_change_feed(monkeypatch, tmp_path, capsys):
    """동기화 상태가 있으면 전량 열거 대신 변경분 질의로 갱신하고, 변경분은 고시 연결과 상관없이 전부 저장한다."""
    real_executor = fetch_mfds.ThreadPoolExecutor
    worker_counts = []

    def recording_executor(*args, **kwargs):
        worker_counts.append(kwargs.get("max_workers"))
        return real_executor(*args, **kwargs)

    monkeypatch.setattr(fetch_mfds, "ThreadPoolExecutor", recording_executor)
    monkeypatch.setattr(fetch_mfds, "today_kst", lambda: "20200131")
    monkeypatch.setenv("DATA_GO_KEY", SERVICE_KEY)
    monkeypatch.setattr(fetch_mfds, "NORMALIZED_DIR", write_normalized(
        tmp_path / "normalized", ["Clonazepam 경구제"],
    ))
    items = tmp_path / "items"
    items.mkdir()
    monkeypatch.setattr(fetch_mfds, "ITEMS_DIR", items)
    # 기존 저장 품목(클로나제팔)과 동기화 상태를 준비한다
    fetch_mfds.merge_item(
        api_item(61, MAIN_INGR_ENG="Clonazepam"), items, "2026-08-01T00:00:00Z",
    )
    fetch_mfds.save_sync("20260820", None)

    changed_rows = [
        api_item(61, ee="<p>개정된 적응증</p>", MAIN_INGR_ENG="Clonazepam"),  # 기존 품목의 갱신
        api_item(62, ITEM_NAME="새클로정", MAIN_INGR_ENG="Clonazepam Hydrochloride"),   # 신규
        api_item(63, ITEM_NAME="무관정", MAIN_INGR_ENG="Metformin Hydrochloride"),     # 고시와 무관해도 이제 저장된다
    ]

    def respond(url, params=None, retries=3):
        params = params or {}
        if url == fetch_mfds.HISTORY_URL:
            raise RuntimeError("이번 테스트는 이력 없음")
        if "start_change_date" in params:
            assert params["start_change_date"] == "20200101"
            return envelope({"totalCount": str(len(changed_rows)), "items": changed_rows})
        return envelope({"totalCount": "0"})

    monkeypatch.setattr(fetch_mfds, "http_get", respond)
    assert fetch_mfds.main([
        "--skip-history", "--incremental-workers", "2", "--changes-since", "20200101",
    ]) == 0

    assert worker_counts == [2]
    assert sorted(p.stem for p in items.glob("*.json")) == ["61", "62", "63"]
    updated = json.loads((items / "61.json").read_text(encoding="utf-8"))
    assert updated["revisions"][0]["ee_text"] == "개정된 적응증"
    sync = json.loads(fetch_mfds.SYNC_PATH.read_text(encoding="utf-8"))
    assert sync["last_change_date"] == "20260820"
    assert "변동 없음=0건" in capsys.readouterr().out


def test_incremental_change_feed_failure_exits_nonzero(monkeypatch, tmp_path):
    monkeypatch.setenv("DATA_GO_KEY", SERVICE_KEY)
    monkeypatch.setattr(fetch_mfds, "NORMALIZED_DIR", write_normalized(
        tmp_path / "normalized", ["Clonazepam 경구제"],
    ))
    items = tmp_path / "items"
    items.mkdir()
    monkeypatch.setattr(fetch_mfds, "ITEMS_DIR", items)
    fetch_mfds.merge_item(api_item(61), items, "2026-08-01T00:00:00Z")
    fetch_mfds.save_sync("20260820", None)

    def respond(url, params=None, retries=3):
        if "start_change_date" in (params or {}):
            raise RuntimeError("MFDS API 오류: 코드=01, 메시지=System Error!!")
        return envelope({"totalCount": "0"})

    monkeypatch.setattr(fetch_mfds, "http_get", respond)
    import contextlib, io
    with contextlib.redirect_stdout(io.StringIO()):
        assert fetch_mfds.main(["--skip-history"]) == 1


def test_main_skip_history_leaves_item_pending_backfill(monkeypatch, tmp_path):
    monkeypatch.setenv("DATA_GO_KEY", SERVICE_KEY)
    monkeypatch.setattr(fetch_mfds, "NORMALIZED_DIR", write_normalized(
        tmp_path / "normalized", ["Clonazepam 경구제"],
    ))
    items = tmp_path / "items"
    monkeypatch.setattr(fetch_mfds, "ITEMS_DIR", items)

    def bomb(url, params=None, retries=3):
        assert url != fetch_mfds.HISTORY_URL, "--skip-history에서는 허가이력을 받지 않습니다"
        return envelope({"totalCount": "1", "items": [api_item(71)]})

    monkeypatch.setattr(fetch_mfds, "http_get", bomb)
    with contextlib.redirect_stdout(io.StringIO()):
        assert fetch_mfds.main(["--full", "--skip-history"]) == 0

    assert fetch_mfds.history_pending("71", items) is True


def test_backfill_resumes_after_last_completed_month(monkeypatch, tmp_path):
    monkeypatch.setenv("DATA_GO_KEY", SERVICE_KEY)
    monkeypatch.setattr(fetch_mfds, "today_kst", lambda: "20200229")
    monkeypatch.setattr(fetch_mfds, "NORMALIZED_DIR", write_normalized(
        tmp_path / "normalized", ["Clonazepam 경구제"],
    ))
    items = tmp_path / "items"
    items.mkdir()
    monkeypatch.setattr(fetch_mfds, "ITEMS_DIR", items)
    fetch_mfds.merge_item(
        api_item(81, MAIN_INGR_ENG="Clonazepam"), items, "2020-01-01T00:00:00Z",
    )
    fetch_mfds.save_sync("20200229", None)
    calls = []

    def fail_february(url, params=None, retries=3):
        params = params or {}
        if "start_change_date" not in params:
            return envelope({"totalCount": "0"})
        calls.append(params["start_change_date"])
        if params["start_change_date"] == "20200201":
            raise RuntimeError("temporary")
        return envelope({"totalCount": "0", "items": []})

    monkeypatch.setattr(fetch_mfds, "http_get", fail_february)
    assert fetch_mfds.main(["--changes-since", "20200101", "--skip-history"]) == 1
    state = json.loads(fetch_mfds.BACKFILL_PATH.read_text(encoding="utf-8"))
    assert calls == ["20200101", "20200201"]
    assert state["next_date"] == "20200201"

    calls.clear()
    monkeypatch.setattr(
        fetch_mfds, "http_get",
        lambda url, params=None, retries=3: (
            calls.append(params["start_change_date"])
            or envelope({"totalCount": "0", "items": []})
        ),
    )
    assert fetch_mfds.main(["--changes-since", "20200101", "--skip-history"]) == 0
    assert calls == ["20200201"]
    assert not fetch_mfds.BACKFILL_PATH.exists()


def test_unchanged_recapture_keeps_official_revision_date(tmp_path):
    """허가이력 병합 뒤 같은 내용을 다시 받아도 official_revision_date·ee_doc_id가 남아야 한다."""
    observed = "2026-08-21T00:00:00Z"
    item = api_item(91, ee="<DOC><P>현재 적응증</P></DOC>")
    fetch_mfds.merge_item(item, tmp_path, observed)
    text = fetch_mfds.normalize_ee(item["EE_DOC_DATA"])
    digest = fetch_mfds.content_sha256(text)
    fetch_mfds.merge_history("91", [{
        "revision_id": f"91-{digest[:8]}", "content_sha256": digest, "ee_text": text,
        "ee_doc_id": "official-9", "official_revision_date": "2023-06-16",
        "first_observed_at": observed, "last_observed_at": observed,
    }], tmp_path, observed)

    path = tmp_path / "91.json"
    before = path.read_bytes()
    assert fetch_mfds.merge_item(item, tmp_path, "2026-08-22T00:00:00Z") == "unchanged"
    assert path.read_bytes() == before
    (revision,) = json.loads(before)["revisions"]
    assert revision["official_revision_date"] == "2023-06-16"
    assert revision["ee_doc_id"] == "official-9"
    assert revision["first_observed_at"] == observed
    assert revision["last_observed_at"] == observed
    assert json.loads((tmp_path / "91.json").read_text(encoding="utf-8"))["history_fetched_at"] == observed


def test_reverted_text_moves_known_revision_to_front_without_duplicate(tmp_path):
    """A→B→A 복귀는 같은 해시를 두 번 넣지 않고 기존 개정을 현행으로 되돌린다(verify 중복 오류 방지)."""
    t1, t2, t3 = "2026-08-01T00:00:00Z", "2026-08-02T00:00:00Z", "2026-08-03T00:00:00Z"
    fetch_mfds.merge_item(api_item(92, ee="<p>A</p>"), tmp_path, t1)
    fetch_mfds.merge_item(api_item(92, ee="<p>B</p>"), tmp_path, t2)
    assert fetch_mfds.merge_item(api_item(92, ee="<p>A</p>"), tmp_path, t3) == "changed"
    document = json.loads((tmp_path / "92.json").read_text(encoding="utf-8"))
    assert [revision["ee_text"] for revision in document["revisions"]] == ["A", "B"]
    assert document["revisions"][0]["first_observed_at"] == t1
    assert document["revisions"][0]["last_observed_at"] == t3
    assert verify.validate_mfds_items(tmp_path) == []


def test_merge_item_upgrades_stale_normalizer_output_without_new_revision(tmp_path):
    """저장된 레코드가 구버전 normalize_ee가 만든 깨진 텍스트를 가지고 있고 EE_DOC_DATA 자체는 안
    바뀌었으면, 재수집은 가짜 개정을 추가하지 않고 현행 레코드를 제자리 갱신해야 한다
    (실측: 투엑스비듀얼정 202003660 재수집 시 변경이력이 설명 없이 부풀려서는 안 된다)."""
    observed_at = "2026-08-28T13:25:18Z"
    item = api_item(94, ee="<DOC title=\"효능효과\"><ARTICLE title=\"1. 제목\"><![CDATA[본문]]></ARTICLE></DOC>")
    fetch_mfds.merge_item(item, tmp_path, observed_at)
    path = tmp_path / "94.json"
    document = json.loads(path.read_text(encoding="utf-8"))
    # 구버전(예: DOC title 포함, ARTICLE title 미포함)이 만든 것처럼 깨진 텍스트로 되돌리고
    # normalizer_version을 지워 "구버전 산출물"을 흉내낸다.
    stale_text = "효능효과 본문"
    stale_hash = fetch_mfds.content_sha256(stale_text)
    document["revisions"][0]["ee_text"] = stale_text
    document["revisions"][0]["content_sha256"] = stale_hash
    document["revisions"][0]["revision_id"] = f"94-{stale_hash[:8]}"
    document["revisions"][0].pop("normalizer_version", None)
    path.write_text(json.dumps(document, ensure_ascii=False), encoding="utf-8")

    later = "2026-09-06T00:00:00Z"
    result = fetch_mfds.merge_item(item, tmp_path, later)

    assert result == "unchanged"
    updated = json.loads(path.read_text(encoding="utf-8"))
    assert len(updated["revisions"]) == 1
    assert updated["revisions"][0]["ee_text"] == "1. 제목 본문"
    assert updated["revisions"][0]["normalizer_version"] == fetch_mfds.NORMALIZER_VERSION
    assert updated["revisions"][0]["last_observed_at"] == later
    assert verify.validate_mfds_items(tmp_path) == []


def test_merge_item_still_detects_real_change_at_same_normalizer_version(tmp_path):
    """정규화 버전이 같으면(구버전 마이그레이션 경로가 아니면) 실제 내용 변경은 여전히 새 개정으로 쌓인다."""
    t1, t2 = "2026-08-01T00:00:00Z", "2026-08-02T00:00:00Z"
    fetch_mfds.merge_item(api_item(95, ee="<p>원래 적응증</p>"), tmp_path, t1)
    result = fetch_mfds.merge_item(api_item(95, ee="<p>진짜 바뀐 적응증</p>"), tmp_path, t2)
    assert result == "changed"
    document = json.loads((tmp_path / "95.json").read_text(encoding="utf-8"))
    assert [revision["ee_text"] for revision in document["revisions"]] == ["진짜 바뀐 적응증", "원래 적응증"]
    assert verify.validate_mfds_items(tmp_path) == []


def test_change_feed_saves_all_rows_without_notice_matching(monkeypatch, tmp_path):
    """평일 증분도 고시 검색어와 연결되는지와 무관하게 변경분 전부를 저장한다(mfds_match 필터 제거)."""
    monkeypatch.setattr(fetch_mfds, "today_kst", lambda: "20260901")
    monkeypatch.setenv("DATA_GO_KEY", SERVICE_KEY)
    monkeypatch.setattr(fetch_mfds, "NORMALIZED_DIR", write_normalized(tmp_path / "normalized", ["Alpha 경구제"]))
    items = tmp_path / "items"
    items.mkdir()
    monkeypatch.setattr(fetch_mfds, "ITEMS_DIR", items)
    fetch_mfds.merge_item(api_item(1, MAIN_INGR_ENG="Alpha"), items, "2026-08-01T00:00:00Z")
    fetch_mfds.save_sync("20260820", None)
    changed_rows = [
        api_item(3, MAIN_INGR_ENG="Alpha Hydrochloride"),   # 기존 검색어와 연결됨
        api_item(4, MAIN_INGR_ENG="Gamma"),                 # 연결 없는 성분이어도 이제 함께 저장된다
    ]

    def respond(url, params=None, retries=3):
        params = params or {}
        if "start_change_date" in params:
            return envelope({"totalCount": str(len(changed_rows)), "items": changed_rows})
        return envelope({"totalCount": "0"})

    monkeypatch.setattr(fetch_mfds, "http_get", respond)
    with contextlib.redirect_stdout(io.StringIO()):
        assert fetch_mfds.main(["--skip-history"]) == 0
    assert sorted(p.stem for p in items.glob("*.json")) == ["1", "3", "4"]


def test_pending_history_is_backfilled_after_change_feed(monkeypatch, tmp_path, capsys):
    """변경분에 다시 나타나지 않는 이력 미수집 품목도 실행 끝에 상한 안에서 백필한다."""
    monkeypatch.setattr(fetch_mfds, "today_kst", lambda: "20260901")
    monkeypatch.setenv("DATA_GO_KEY", SERVICE_KEY)
    monkeypatch.setattr(fetch_mfds, "NORMALIZED_DIR", write_normalized(tmp_path / "normalized", ["Alpha 경구제"]))
    items = tmp_path / "items"
    items.mkdir()
    monkeypatch.setattr(fetch_mfds, "ITEMS_DIR", items)
    for seq in (1, 2, 3):
        fetch_mfds.merge_item(api_item(seq, MAIN_INGR_ENG="Alpha"), items, "2026-08-01T00:00:00Z")
    fetch_mfds.save_sync("20260820", None)
    history_calls: list[str] = []

    def respond(url, params=None, retries=3):
        params = params or {}
        if url == fetch_mfds.HISTORY_URL:
            history_calls.append(params["itemSeq"])
            return HISTORY_PAGE
        return envelope({"totalCount": "0"})

    monkeypatch.setattr(fetch_mfds, "http_get", respond)
    assert fetch_mfds.main(["--history-backfill-limit", "2"]) == 0
    assert history_calls == ["1", "2"]
    assert fetch_mfds.history_pending("3", items) is True
    assert "과거 허가이력=2건" in capsys.readouterr().out

    history_calls.clear()
    with contextlib.redirect_stdout(io.StringIO()):
        assert fetch_mfds.main(["--history-backfill-limit", "2"]) == 0
    assert history_calls == ["3"]


def test_max_items_truncation_does_not_advance_sync(monkeypatch, tmp_path):
    """상한으로 잘린 실행이 전량 열거를 완료로 기록하면 미처리 품목이 영원히 빠진다."""
    monkeypatch.setenv("DATA_GO_KEY", SERVICE_KEY)
    monkeypatch.setattr(fetch_mfds, "NORMALIZED_DIR", write_normalized(tmp_path / "normalized", ["Clonazepam 경구제"]))
    monkeypatch.setattr(fetch_mfds, "ITEMS_DIR", tmp_path / "items")
    fake = FakeApi(lambda params: envelope({"totalCount": "2", "items": [api_item(31), api_item(32)]}))
    monkeypatch.setattr(fetch_mfds, "http_get", fake)
    cautions = fetch_mfds.CAUTIONS_PATH
    cautions.parent.mkdir()
    cautions.write_bytes(b"previous")
    buffer = io.StringIO()
    with contextlib.redirect_stdout(buffer):
        assert fetch_mfds.main(["--full", "--max-items", "1", "--skip-history"]) == 0
    assert not fetch_mfds.SYNC_PATH.exists()
    assert cautions.read_bytes() == b"previous"
    assert not list(cautions.parent.glob("*.tmp"))
    assert "동기화 상태를 갱신하지 않습니다" in buffer.getvalue()


def test_whitespace_only_differences_do_not_create_phantom_revisions(tmp_path):
    """API 본문과 변경이력 본문이 띄어쓰기만 다르면 같은 개정으로 본다(저장 자료의 1%가 이 유령 개정)."""
    observed = "2026-08-21T00:00:00Z"
    fetch_mfds.merge_item(api_item(93, ee="<DOC><P>1. 수분 보급</P><P>2. 희석제</P></DOC>"), tmp_path, observed)
    spaced = "1. 수분 보급  2. 희석제"
    fetch_mfds.merge_history("93", [{
        "revision_id": f"93-{fetch_mfds.content_sha256(spaced)[:8]}", "content_sha256": fetch_mfds.content_sha256(spaced),
        "ee_text": spaced, "ee_doc_id": "19", "official_revision_date": "2017-09-20",
        "first_observed_at": observed, "last_observed_at": observed,
    }], tmp_path, observed)
    (revision,) = json.loads((tmp_path / "93.json").read_text(encoding="utf-8"))["revisions"]
    assert revision["official_revision_date"] == "2017-09-20"
    assert fetch_mfds.merge_item(api_item(93, ee="<DOC><P>1.  수분 보급</P><P>2. 희석제</P></DOC>"), tmp_path, "2026-08-22T00:00:00Z") == "unchanged"
    assert len(json.loads((tmp_path / "93.json").read_text(encoding="utf-8"))["revisions"]) == 1


def test_usage_document_is_kept_with_its_own_revisions(tmp_path):
    items = tmp_path / "items"
    items.mkdir()
    statuses = fetch_mfds.merge_item_docs(api_item(7, UD_DOC_ID="UD-7", UD_DOC_DATA="<p>1일 1회</p>"), items,
                                          "2026-10-01T00:00:00Z")
    assert statuses == {"EE": "new", "UD": "new"}
    record = json.loads((items / "7.json").read_text(encoding="utf-8"))
    (usage,) = record["usage_revisions"]
    assert usage["text"] == "1일 1회" and usage["doc_id"] == "UD-7"
    assert usage["revision_id"] == f"7-{usage['content_sha256'][:8]}"
    assert "ee_text" in record["revisions"][0]
    statuses = fetch_mfds.merge_item_docs(api_item(7, UD_DOC_DATA="<p>1일 2회</p>"), items, "2026-10-02T00:00:00Z")
    assert statuses == {"EE": "unchanged", "UD": "changed"}
    record = json.loads((items / "7.json").read_text(encoding="utf-8"))
    assert [r["text"] for r in record["usage_revisions"]] == ["1일 2회", "1일 1회"]
    assert record["revisions"][0]["last_observed_at"] == "2026-10-01T00:00:00Z"
    observed = "2026-10-03T00:00:00Z"
    history = fetch_mfds.parse_history(history_page(
        history_link("2", "2026-10-02", "1일 2회"),
        history_link("1", "2026-10-01", "1일 1회"),
    ), "7", observed, fetch_mfds.UD)
    assert fetch_mfds.merge_history("7", history, items, observed, fetch_mfds.UD) == 0
    record = json.loads((items / "7.json").read_bytes())
    assert [r["official_revision_date"] for r in record["usage_revisions"]] == ["20261002", "20261001"]
    assert not fetch_mfds.history_pending("7", items, fetch_mfds.UD)
    fetch_mfds.merge_item_docs(api_item(7, UD_DOC_DATA="<p>1일 3회</p>"), items, observed)
    assert fetch_mfds.history_pending("7", items, fetch_mfds.UD)
    assert fetch_mfds.merge_item_docs(api_item(8), items, "2026-10-01T00:00:00Z")["UD"] == "absent"
    assert "usage_revisions" not in json.loads((items / "8.json").read_text(encoding="utf-8"))
    assert not fetch_mfds.history_pending("8", items, fetch_mfds.UD)


def test_usage_history_is_backfilled_not_fetched_on_first_capture(monkeypatch, tmp_path):
    monkeypatch.setattr(fetch_mfds, "today_kst", lambda: "20261003")
    monkeypatch.setenv("DATA_GO_KEY", SERVICE_KEY)
    items = tmp_path / "items"
    items.mkdir()
    monkeypatch.setattr(fetch_mfds, "ITEMS_DIR", items)
    for seq in (1, 2, 3):
        fetch_mfds.merge_item(api_item(seq), items, "2026-09-01T00:00:00Z")
        fetch_mfds.merge_history(str(seq), [], items, "2026-09-01T00:00:00Z")
    universe = [api_item(seq, UD_DOC_DATA=f"<p>용법 {seq}</p>", NB_DOC_ID=f"NB-{seq}", NB_DOC_DATA="<p>주의</p>")
                for seq in (1, 2, 3)]
    history_calls: list[tuple[str, str]] = []

    def respond(url, params=None, retries=3):
        params = params or {}
        if url == fetch_mfds.HISTORY_URL:
            history_calls.append((params["itemSeq"], params["docType"]))
            return HISTORY_PAGE
        return envelope({"totalCount": "3", "items": universe})

    monkeypatch.setattr(fetch_mfds, "http_get", respond)
    with contextlib.redirect_stdout(io.StringIO()):
        assert fetch_mfds.main(["--full", "--usage-history-backfill-limit", "2"]) == 0
    assert history_calls == [("1", "UD"), ("2", "UD")]
    assert fetch_mfds.history_pending("3", items, fetch_mfds.UD)
    lines = [json.loads(line) for line in fetch_mfds.CAUTIONS_PATH.read_text(encoding="utf-8").splitlines()]
    assert [(line["item_seq"], line["text"], line["doc_id"]) for line in lines] == [
        ("1", "주의", "NB-1"), ("2", "주의", "NB-2"), ("3", "주의", "NB-3")]


def test_incremental_run_writes_no_cautions_file(monkeypatch, tmp_path):
    monkeypatch.setattr(fetch_mfds, "today_kst", lambda: "20261003")
    monkeypatch.setenv("DATA_GO_KEY", SERVICE_KEY)
    items = tmp_path / "items"
    items.mkdir()
    monkeypatch.setattr(fetch_mfds, "ITEMS_DIR", items)
    fetch_mfds.merge_item(api_item(1), items, "2026-09-01T00:00:00Z")
    fetch_mfds.save_sync("20261001", None)
    monkeypatch.setattr(fetch_mfds, "http_get", FakeApi(lambda params: envelope({"totalCount": "0"})))
    with contextlib.redirect_stdout(io.StringIO()):
        assert fetch_mfds.main(["--skip-history"]) == 0
    assert not fetch_mfds.CAUTIONS_PATH.exists()


def test_verify_mfds_items_checks_usage_revisions(tmp_path):
    items = tmp_path / "items"
    items.mkdir()
    fetch_mfds.merge_item(api_item(43, UD_DOC_DATA="<p>1일 1회</p>"), items, "2026-10-01T00:00:00Z")
    assert verify.validate_mfds_items(items) == []
    path = items / "43.json"
    item = json.loads(path.read_text(encoding="utf-8"))
    item["usage_revisions"][0]["text"] = "1일 3회"
    path.write_text(json.dumps(item, ensure_ascii=False), encoding="utf-8")
    assert any("용법·용량 SHA-256" in error for error in verify.validate_mfds_items(items))


def test_usage_enrichment_preserves_existing_published_bytes(monkeypatch, tmp_path):
    items, public = tmp_path / "items", tmp_path / "public"
    monkeypatch.setattr(build_site, "MFDS_ITEMS", items)
    monkeypatch.setattr(build_site, "PUBLIC", public)
    fetch_mfds.merge_item(api_item(7), items, "2026-10-01T00:00:00Z")
    build_site.build_mfds_public()
    before = {path.relative_to(public): path.read_bytes() for path in public.rglob("*") if path.is_file()}
    assert (public / "mfds" / "items" / "7.json").relative_to(public) in before

    fetch_mfds.merge_item_docs(api_item(7, UD_DOC_DATA="<p>1일 1회</p>"), items, "2026-10-02T00:00:00Z")
    build_site.build_mfds_public()
    assert before == {path.relative_to(public): path.read_bytes() for path in public.rglob("*") if path.is_file()}


@pytest.mark.parametrize(("field", "value"), [
    ("official_revision_date", "2026-10-03"),
    ("official_revision_date", "20260230"),
    ("source_url", "https://example.com/?serviceKey="),
    ("first_observed_at", 20261003),
])
def test_verify_rejects_malformed_usage_metadata(tmp_path, field, value):
    fetch_mfds.merge_item_docs(api_item(43, UD_DOC_DATA="용법"), tmp_path, "2026-10-01T00:00:00Z")
    path = tmp_path / "43.json"
    item = json.loads(path.read_bytes())
    item["usage_revisions"][0][field] = value
    path.write_text(json.dumps(item), encoding="utf-8")
    assert len(verify.validate_mfds_items(tmp_path)) == 1


@pytest.mark.parametrize(("page_size", "response"), [
    pytest.param("1", envelope({"totalCount": "2", "items": [api_item(61)]}), id="repeated-page"),
    pytest.param("2", envelope({"totalCount": "2", "items": [api_item(61)]}), id="short-page"),
    pytest.param("2", envelope({"totalCount": "3", "items": [api_item(61), api_item(62)]}), id="repeated-full-page"),
    pytest.param("2", b'{"response":{"header":{"resultCode":"00"}}}', id="missing-body"),
])
def test_incomplete_incremental_pages_keep_sync(monkeypatch, tmp_path, page_size, response):
    items = tmp_path / "items"
    fetch_mfds.merge_item(api_item(61), items, "2026-12-03T00:00:00Z")
    fetch_mfds.save_sync("20261203", None)
    before = fetch_mfds.SYNC_PATH.read_bytes()
    monkeypatch.setattr(fetch_mfds, "ITEMS_DIR", items)
    monkeypatch.setattr(fetch_mfds, "today_kst", lambda: "20261204")
    monkeypatch.setenv("DATA_GO_KEY", SERVICE_KEY)
    fake = FakeApi(lambda params: response)
    monkeypatch.setattr(fetch_mfds, "http_get", fake)

    status = fetch_mfds.main(["--skip-history", "--page-size", page_size])
    assert (status, fetch_mfds.SYNC_PATH.read_bytes()) == (1, before)


def test_incremental_counts_distinct_sequences_across_overlapping_pages(monkeypatch):
    pages = [[api_item(1), api_item(2)], [api_item(2), api_item(3)], [api_item(4)]]
    monkeypatch.setattr(fetch_mfds, "http_get", FakeApi(
        lambda params: envelope({"totalCount": "4", "items": pages[int(params["pageNo"]) - 1]}),
    ))

    rows = fetch_mfds.collect_changed(SERVICE_KEY, "20261203", "20261204", 2)

    assert [row["ITEM_SEQ"] for row in rows] == ["1", "2", "3", "4"]


def test_conflicting_incremental_overlap_keeps_sync_and_items(monkeypatch, tmp_path):
    items = tmp_path / "items"
    earlier = "2026-12-03T00:00:00Z"
    fetch_mfds.merge_item(api_item(1, "A", EE_DOC_ID="A"), items, earlier)
    fetch_mfds.save_sync("20261203", None)
    sync_before = fetch_mfds.SYNC_PATH.read_bytes()
    item_before = (items / "1.json").read_bytes()
    pages = [[api_item(1, "A", EE_DOC_ID="A"), api_item(2)],
             [api_item(1, "B", EE_DOC_ID="B"), api_item(3)]]
    monkeypatch.setattr(fetch_mfds, "ITEMS_DIR", items)
    monkeypatch.setattr(fetch_mfds, "today_kst", lambda: "20261204")
    monkeypatch.setenv("DATA_GO_KEY", SERVICE_KEY)
    monkeypatch.setattr(fetch_mfds, "http_get", FakeApi(
        lambda params: envelope({"totalCount": "3", "items": pages[int(params["pageNo"]) - 1]}),
    ))

    assert fetch_mfds.main(["--skip-history", "--page-size", "2"]) == 1
    assert fetch_mfds.SYNC_PATH.read_bytes() == sync_before
    assert {path.name: path.read_bytes() for path in items.glob("*.json")} == {"1.json": item_before}


@pytest.mark.parametrize("changes", [
    {"EE_DOC_ID": "B", "EE_DOC_DATA": "B"},
    {"NB_DOC_ID": "B", "NB_DOC_DATA": "B"},
    {"NB_DOC_ID": "B"},
    {"NB_DOC_DATA": "B"},
], ids=["efficacy", "caution", "caution-id", "caution-text"])
def test_conflicting_universe_overlap_keeps_items_cautions_and_sync(monkeypatch, tmp_path, changes):
    items = tmp_path / "items"
    first = api_item(1, "A", EE_DOC_ID="A", NB_DOC_ID="A", NB_DOC_DATA="A")
    fetch_mfds.merge_item(first, items, "2026-12-03T00:00:00Z")
    fetch_mfds.save_sync("20261203", None)
    cautions = fetch_mfds.CAUTIONS_PATH
    cautions.parent.mkdir()
    cautions.write_text('{"item_seq":"1","text":"A","doc_id":"A","observed_at":"2026-12-03T00:00:00Z"}\n')
    saved_paths = [items / "1.json", cautions, fetch_mfds.SYNC_PATH]
    before = [path.read_bytes() for path in saved_paths]
    pages = [[first, api_item(2)], [{**first, **changes}, api_item(3)], []]
    fake = FakeApi(lambda params: envelope({"totalCount": "3", "items": pages[int(params["pageNo"]) - 1]}))
    collect_universe = fetch_mfds.collect_universe
    monkeypatch.setattr(fetch_mfds, "collect_universe", lambda key: collect_universe(key, page_size=2))
    monkeypatch.setattr(fetch_mfds, "http_get", fake)
    monkeypatch.setattr(fetch_mfds, "ITEMS_DIR", items)
    monkeypatch.setattr(fetch_mfds, "today_kst", lambda: "20261204")
    monkeypatch.setenv("DATA_GO_KEY", SERVICE_KEY)

    assert fetch_mfds.main(["--full", "--skip-history"]) == 1
    assert [params["pageNo"] for _, params in fake.calls] == ["1", "2"]
    assert sorted(path.name for path in items.glob("*.json")) == ["1.json"]
    assert [path.read_bytes() for path in saved_paths] == before


@pytest.mark.parametrize("pages", [
    [("3", [api_item(1), api_item(2)]), ("4", [api_item(3)])],
    [("invalid", [])],
    [("0", [])],
    [("3", [api_item(1), api_item(2)]), ("3", [])],
], ids=["changed-count", "invalid-count", "zero-count", "incomplete"])
def test_full_sweep_with_invalid_or_empty_results_preserves_state(monkeypatch, tmp_path, pages):
    items = tmp_path / "items"
    observed = "2026-12-03T00:00:00Z"
    fetch_mfds.merge_item(api_item(1), items, observed)
    fetch_mfds.save_sync("20261203", observed)
    cautions = fetch_mfds.CAUTIONS_PATH
    cautions.parent.mkdir()
    cautions.write_text('{"item_seq":"1","text":"A","doc_id":"A","observed_at":"2026-12-03T00:00:00Z"}\n')
    saved_paths = [items / "1.json", cautions, fetch_mfds.SYNC_PATH]
    before = [path.read_bytes() for path in saved_paths]

    def respond(params):
        count, rows = pages[int(params["pageNo"]) - 1]
        return envelope({"totalCount": count, "items": rows})

    fake = FakeApi(respond)
    collect_universe = fetch_mfds.collect_universe
    monkeypatch.setattr(fetch_mfds, "collect_universe", lambda key: collect_universe(key, page_size=2))
    monkeypatch.setattr(fetch_mfds, "http_get", fake)
    monkeypatch.setattr(fetch_mfds, "ITEMS_DIR", items)
    monkeypatch.setattr(fetch_mfds, "today_kst", lambda: "20261204")
    monkeypatch.setenv("DATA_GO_KEY", SERVICE_KEY)

    result = fetch_mfds.main(["--full", "--skip-history"])
    assert (result, cautions.read_bytes() == before[1], fetch_mfds.SYNC_PATH.read_bytes() == before[2]) == (
        1, True, True,
    )
    assert sorted(path.name for path in items.glob("*.json")) == ["1.json"]
    assert [path.read_bytes() for path in saved_paths] == before


@pytest.mark.parametrize("spec", [fetch_mfds.EE, fetch_mfds.UD], ids=["efficacy", "usage"])
def test_same_content_new_document_id_invalidates_history(tmp_path, spec):
    earlier, later = "2026-12-03T00:00:00Z", "2026-12-04T00:00:00Z"
    doc_id_field = f"{spec.doc_type}_DOC_ID"
    original = api_item(1, **{doc_id_field: "A", f"{spec.doc_type}_DOC_DATA": "same"})
    fetch_mfds.merge_item_docs(original, tmp_path, earlier)
    fetch_mfds.merge_history("1", [], tmp_path, earlier, spec)
    assert not fetch_mfds.history_pending("1", tmp_path, spec)

    updated = {**original, doc_id_field: "B"}
    assert fetch_mfds.merge_item_docs(updated, tmp_path, later)[spec.doc_type] == "unchanged"
    path = tmp_path / "1.json"
    (revision,) = json.loads(path.read_bytes())[spec.revisions]
    assert revision[spec.doc_id] == "B"
    assert fetch_mfds.history_pending("1", tmp_path, spec)
    fetch_mfds.merge_history("1", [], tmp_path, later, spec)
    before = path.read_bytes()
    assert fetch_mfds.merge_item_docs(updated, tmp_path, "2026-12-05T00:00:00Z")[spec.doc_type] == "unchanged"
    assert path.read_bytes() == before
    assert not fetch_mfds.history_pending("1", tmp_path, spec)


@pytest.mark.parametrize("legacy_marker", [True, False], ids=["legacy", "linked"])
def test_reactivated_revision_retries_history_completed_for_other_revision(tmp_path, legacy_marker):
    first, second, third = (f"2026-12-0{day}T00:00:00Z" for day in (2, 3, 4))
    path = tmp_path / "1.json"
    fetch_mfds.merge_item(api_item(1, "A", EE_DOC_ID="A"), tmp_path, first)
    fetch_mfds.merge_item(api_item(1, "B", EE_DOC_ID="B"), tmp_path, second)
    fetch_mfds.merge_history("1", [], tmp_path, second)
    completed_for_b = json.loads(path.read_bytes())
    assert not fetch_mfds.history_pending("1", tmp_path)
    fetch_mfds.merge_item(api_item(1, "A", EE_DOC_ID="A"), tmp_path, third)
    reactivated = json.loads(path.read_bytes())
    saved = reactivated if legacy_marker else {**completed_for_b, "revisions": reactivated["revisions"]}
    saved["history_fetched_at"] = second
    path.write_text(json.dumps(saved), encoding="utf-8")

    assert fetch_mfds.history_pending("1", tmp_path)
    fetch_mfds.merge_history("1", [], tmp_path, third)
    assert not fetch_mfds.history_pending("1", tmp_path)


@pytest.mark.parametrize("spec", [fetch_mfds.EE, fetch_mfds.UD], ids=["efficacy", "usage"])
@pytest.mark.parametrize("same_second", [False, True], ids=["later-completion", "all-same-second"])
def test_legacy_reactivation_retries_history_when_first_observations_tie(tmp_path, spec, same_second):
    first = "2026-12-04T00:00:00Z"
    completed = first if same_second else "2026-12-04T00:00:01Z"
    reactivated = first if same_second else "2026-12-04T00:00:02Z"
    doc_id_field = f"{spec.doc_type}_DOC_ID"
    doc_data_field = f"{spec.doc_type}_DOC_DATA"
    original = api_item(1, **{doc_id_field: "A", doc_data_field: "A"})
    replacement = {**original, doc_id_field: "B", doc_data_field: "B"}
    fetch_mfds.merge_item_docs(original, tmp_path, first)
    fetch_mfds.merge_item_docs(replacement, tmp_path, first)
    fetch_mfds.merge_history("1", [], tmp_path, completed, spec)
    fetch_mfds.merge_item_docs(original, tmp_path, reactivated)
    path = tmp_path / "1.json"
    legacy = json.loads(path.read_bytes())
    assert [revision["first_observed_at"] for revision in legacy[spec.revisions]] == [first, first]
    assert legacy[spec.revisions][0]["last_observed_at"] == reactivated
    assert spec.history_revision not in legacy
    legacy[spec.fetched_at] = completed
    path.write_text(json.dumps(legacy), encoding="utf-8")

    assert fetch_mfds.history_pending("1", tmp_path, spec)
    fetch_mfds.merge_history("1", [], tmp_path, reactivated, spec)
    linked = json.loads(path.read_bytes())
    assert linked[spec.history_revision] == [linked[spec.revisions][0]["content_sha256"], "A"]
    assert not fetch_mfds.history_pending("1", tmp_path, spec)


def test_changed_document_id_preserves_stale_normalizer_revision(tmp_path):
    first, second = "2026-12-03T00:00:00Z", "2026-12-04T00:00:00Z"
    fetch_mfds.merge_item(api_item(61, "A", EE_DOC_ID="old"), tmp_path, first)
    path = tmp_path / "61.json"
    item = json.loads(path.read_bytes())
    del item["revisions"][0]["normalizer_version"]
    path.write_text(json.dumps(item), encoding="utf-8")

    assert fetch_mfds.merge_item(api_item(61, "B", EE_DOC_ID="new"), tmp_path, second) == "changed"
    revisions = json.loads(path.read_bytes())["revisions"]
    assert [revision["ee_doc_id"] for revision in revisions] == ["new", "old"]
    assert verify.validate_mfds_items(tmp_path) == []


def test_history_migration_keeps_current_with_changed_hash(tmp_path):
    observed = "2026-12-03T00:00:00Z"
    fetch_mfds.merge_item(api_item(61, "A"), tmp_path, observed)
    path = tmp_path / "61.json"
    item = json.loads(path.read_bytes())
    del item["revisions"][0]["normalizer_version"]
    path.write_text(json.dumps(item), encoding="utf-8")
    official = fetch_mfds.parse_history(history_page(
        history_link("EE-61", "2026-01-01", "B"),
        history_link("older", "2026-01-02", "C"),
    ), "61", observed)

    assert fetch_mfds.merge_history("61", official, tmp_path, observed) == 1
    assert [revision["ee_doc_id"] for revision in json.loads(path.read_bytes())["revisions"]] == ["EE-61", "older"]


def test_failed_history_after_change_is_retried_without_change_feed(monkeypatch, tmp_path):
    items = tmp_path / "items"
    observed = "2026-12-03T00:00:00Z"
    fetch_mfds.merge_item(api_item(61, "A"), items, observed)
    fetch_mfds.merge_history("61", [], items, observed)
    fetch_mfds.save_sync("20261203", None)
    monkeypatch.setattr(fetch_mfds, "ITEMS_DIR", items)
    monkeypatch.setattr(fetch_mfds, "today_kst", lambda: "20261204")
    monkeypatch.setattr(fetch_mfds, "now_utc", lambda: observed)
    monkeypatch.setenv("DATA_GO_KEY", SERVICE_KEY)
    calls = []

    def fetch_history(seq, observed_at, spec):
        calls.append(seq)
        if len(calls) == 1:
            raise RuntimeError("일시적인 허가이력 조회 실패")
        return []

    monkeypatch.setattr(fetch_mfds, "fetch_history", fetch_history)
    monkeypatch.setattr(fetch_mfds, "collect_changed", lambda *args: [api_item(61, "B")])
    assert fetch_mfds.main([]) == 0
    assert fetch_mfds.history_pending("61", items)
    monkeypatch.setattr(fetch_mfds, "collect_changed", lambda *args: [])

    assert fetch_mfds.main([]) == 0
    assert calls == ["61", "61"]
    assert not fetch_mfds.history_pending("61", items)


def test_history_marker_older_than_current_revision_is_pending(tmp_path):
    first, second = "2026-12-03T00:00:00Z", "2026-12-04T00:00:00Z"
    fetch_mfds.merge_item(api_item(61, "A"), tmp_path, first)
    fetch_mfds.merge_item(api_item(61, "B"), tmp_path, second)
    path = tmp_path / "61.json"
    item = json.loads(path.read_bytes())
    item["history_fetched_at"] = first
    path.write_text(json.dumps(item), encoding="utf-8")

    assert fetch_mfds.history_pending("61", tmp_path)


@pytest.mark.parametrize("scope", ["item", "revision", "nested"])
def test_verify_rejects_credentials_in_additional_url_fields(tmp_path, scope):
    fetch_mfds.merge_item(api_item(61), tmp_path, "2026-12-04T00:00:00Z")
    path = tmp_path / "61.json"
    item = json.loads(path.read_bytes())
    url = "https://example.test/?item=61&amp;%73erviceKey=fixture"
    if scope == "nested":
        item["references"] = [{"link": url}]
    else:
        record = item if scope == "item" else item["revisions"][0]
        record["documentation_url"] = url
    path.write_text(json.dumps(item), encoding="utf-8")

    errors = verify.validate_mfds_items(tmp_path)
    assert len(errors) == 1
    assert "인증정보" in errors[0]
    assert url not in errors[0]


@pytest.mark.parametrize("scope", ["item", "revision"])
@pytest.mark.parametrize("url", [
    "https://user:pass@example.test/1",
    "https://user&#58;pass&#64;example.test/1",
    "https:///user:pass@example.test/1",
    "https:///missing-host",
    "https://bad host.example.test/1",
], ids=["userinfo", "encoded-userinfo", "extra-slash", "missing-host", "invalid-host"])
def test_verify_rejects_invalid_or_credentialed_source_url(tmp_path, scope, url):
    fetch_mfds.merge_item(api_item(61), tmp_path, "2026-12-04T00:00:00Z")
    path = tmp_path / "61.json"
    item = json.loads(path.read_bytes())
    record = item if scope == "item" else item["revisions"][0]
    record["source_url"] = url
    path.write_text(json.dumps(item), encoding="utf-8")

    errors = verify.validate_mfds_items(tmp_path)
    assert len(errors) == 1
    assert "인증정보" in errors[0]
    assert url not in errors[0]


@pytest.mark.parametrize("url", [
    "https://user:pass@example.test/1",
    "https://user&#58;pass&#64;example.test/1",
    "https:///user:pass@example.test/1",
    "https:///missing-host",
    "https://bad host.example.test/1",
], ids=["userinfo", "encoded-userinfo", "extra-slash", "missing-host", "invalid-host"])
def test_public_item_rejects_invalid_or_credentialed_source_url(monkeypatch, tmp_path, url):
    items, public = tmp_path / "items", tmp_path / "public"
    monkeypatch.setattr(build_site, "MFDS_ITEMS", items)
    monkeypatch.setattr(build_site, "PUBLIC", public)
    fetch_mfds.merge_item(api_item(61), items, "2026-12-04T00:00:00Z")
    path = items / "61.json"
    item = json.loads(path.read_bytes())
    item["source_url"] = url
    path.write_text(json.dumps(item), encoding="utf-8")

    with pytest.raises(ValueError, match="인증정보") as error:
        build_site.build_mfds_public()
    assert url not in str(error.value)
    assert not (public / "mfds" / "items" / path.name).exists()


def test_public_item_drops_unlisted_product_and_revision_fields(monkeypatch, tmp_path):
    items, public = tmp_path / "items", tmp_path / "public"
    monkeypatch.setattr(build_site, "MFDS_ITEMS", items)
    monkeypatch.setattr(build_site, "PUBLIC", public)
    fetch_mfds.merge_item(api_item(61), items, "2026-12-04T00:00:00Z")
    path = items / "61.json"
    expected = json.loads(path.read_bytes())
    item = json.loads(path.read_bytes())
    item["documentation_url"] = "https://example.test/?token=fixture"
    item["revisions"][0]["internal_note"] = "fixture"
    item["revisions"][0]["source_url"] = "https://fixture-user:fixture-password@example.test/61"
    path.write_text(json.dumps(item), encoding="utf-8")

    rows, _ = build_site.build_mfds_public()

    published = json.loads((public / "mfds" / "items" / path.name).read_bytes())
    assert published.pop("detail_version") == rows[0][-1]
    assert published.keys() == expected.keys()
    assert published["revisions"][0].keys() == expected["revisions"][0].keys()
    assert published == expected


def test_full_sweep_logs_elapsed_time_for_each_phase(monkeypatch, tmp_path, capsys):
    monkeypatch.setenv("DATA_GO_KEY", SERVICE_KEY)
    monkeypatch.setattr(fetch_mfds, "ITEMS_DIR", tmp_path / "items")
    monkeypatch.setattr(fetch_mfds, "collect_universe", lambda service_key: [api_item(61)])
    ticks = iter([0, 1.5, 4, 10, 11, 14])
    monkeypatch.setattr(fetch_mfds, "perf_counter", lambda: next(ticks), raising=False)

    assert fetch_mfds.main(["--full", "--skip-history"]) == 0

    output = capsys.readouterr().out
    assert "전량 열거 소요 시간 1.50초" in output
    assert "품목 처리 소요 시간 6.00초" in output
    assert "이력 백필 소요 시간 3.00초" in output
