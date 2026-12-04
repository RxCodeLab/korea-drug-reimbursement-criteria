import hashlib
import html
import json

import pytest

from drug_criteria.site import build as build_site
from drug_criteria.sources.mfds import collector as fetch_mfds
from drug_criteria.verify import runner as verify
from mfds_test_support import (
    api_item,
    history_link,
    history_page,
    no_sleep,
)


def test_normalize_ee_strips_tags_unescapes_and_collapses():
    raw = "<p>이 약은 &amp; 그람양성</p>\n<br/>균에 \t 작용합니다 .&nbsp;"
    assert fetch_mfds.normalize_ee(raw) == "이 약은 & 그람양성 균에 작용합니다 ."
    assert fetch_mfds.normalize_ee(None) == ""


def test_content_hash_is_sha256_of_normalized_text():
    text = fetch_mfds.normalize_ee("<p>두통</p>")
    assert fetch_mfds.content_sha256(text) == hashlib.sha256("두통".encode("utf-8")).hexdigest()


def test_parse_history_extracts_official_revision():
    source = history_page(history_link("52", "2023-06-16", "과거 적응증"))

    (revision,) = fetch_mfds.parse_history(source, "201310308", "2026-08-21T00:00:00Z")

    assert revision["ee_text"] == "과거 적응증"
    assert revision["ee_doc_id"] == "52"
    assert revision["official_revision_date"] == "2023-06-16"


def test_normalize_ee_keeps_inequalities_in_xml_and_html():
    xml = "<DOC><PARAGRAPH><![CDATA[CrCl < 30 또는 CrCl > 60]]></PARAGRAPH></DOC>"
    assert fetch_mfds.normalize_ee(xml) == "CrCl < 30 또는 CrCl > 60"
    assert fetch_mfds.normalize_ee("<p>CrCl &lt; 30 또는 &gt; 60</p><p>두통</p>") == "CrCl < 30 또는 > 60 두통"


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


def test_normalize_ee_strips_body_span_markup_ginkoke():
    xml = (
        '<DOC title="효능효과"><ARTICLE title="1. 이상반응">'
        '<![CDATA[<span style="mso-fareast-font-family:한양신명조;font-size:11.0pt;">'
        '집중력 저하</span><span lang="EN-US">등</span>]]></ARTICLE></DOC>'
    )
    result = fetch_mfds.normalize_ee(xml)
    assert result == "1. 이상반응 집중력 저하등"
    assert "<span" not in result and "</span>" not in result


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
