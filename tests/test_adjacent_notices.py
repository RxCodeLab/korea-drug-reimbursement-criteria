import json

from drug_criteria.l1 import adjacent
from drug_criteria.parsing.adjacent import article_match, comparable


def test_article_match_preserves_date_and_cites_matching_rendition():
    article = '제1조(목적) 「규정」에 따라 2026년 12월 1일부터 시행한다.'
    wrong = {"ordinal": 1}
    right = {"ordinal": 3}
    attachment = (
        '제1조(목적) 「규정」에 따라 2026년 12월\n- 1 -\n'
        '1일부터 시행한다.\n제2조(범위)'
    )
    identity, evidence = article_match(article, [
        (wrong, comparable(attachment.replace("2026년", "2025년"))),
        (right, comparable(attachment)),
    ])
    assert identity == ("article-1", "제1조", "제1조 목적")
    assert evidence == right


def test_same_effective_date_uses_last_version_and_reopens_after_gap(tmp_path, monkeypatch):
    def version(seq, effective, issued, number):
        return {
            "행정규칙일련번호": seq, "시행일자": effective, "발령일자": issued, "발령번호": number,
        }

    v1 = version("1", "20260101", "20251210", "2025-12")
    v2 = version("2", "20260101", "20251212", "2025-13")
    v3 = version("3", "20260201", "20260130", "2026-1")
    v4 = version("4", "20260301", "20260220", "2026-2")
    versions = tmp_path / "versions.json"
    versions.write_text(json.dumps([v4, v3, v2, v1]), encoding="utf-8")

    hit = {"title": "제1조 목적", "text": "기준", "source": {"locator": "제1조"}}
    missed = {"reason": "article_not_verified_in_attachment", "source": {"locator": "제1조"}}
    def parse(row, **_):
        assert row != v1
        if row == v3:
            return {}, [missed]
        return {"article-1": dict(hit, source=hit["source"].copy())}, []

    monkeypatch.setattr(adjacent, "parse_version", parse)

    output = tmp_path / "items"
    stats = adjacent.consolidate("test_series", tmp_path, output, 2)
    rows = [json.loads(line) for line in (output / "test_series.jsonl").read_text().splitlines()]
    assert stats == {
        "versions": 4, "effective_dates": 3, "revisions": 2, "unplaced": 1,
        "reasons": {"article_not_verified_in_attachment": 1},
    }
    assert rows[0]["valid_to"] == "20260301"
    assert rows[0]["source"]["unverified_from"] == "20260201"
    assert rows[1]["supersedes"] == rows[0]["revision_id"]


def test_price_sheet_prefers_row_effective_date_and_retains_deletion_grace():
    from datetime import date
    from types import SimpleNamespace

    from drug_criteria.parsing.drug_price import parse_sheet

    sheet = SimpleNamespace(title="별지2_변경('26.12.01.시행)", values=[
        ("품목별 상한금액 정리",),
        ("제품코드", "제품명", "상한금액", "시행일"),
        ("012345678", "제품 가", "2,390", date(2027, 1, 3)),
        ("", "", "", None),
    ])
    [(number, reason, row)] = list(parse_sheet(sheet, "20260101"))
    assert (number, reason) == (3, None)
    assert row["product_code"] == "012345678"
    assert row["ceiling_krw"] == 2390
    assert (row["valid_from"], row["date_source"]) == ("20270103", "row")

    sheet.title = "별지6_삭제('26.12.01.시행)~'27.05.31."
    sheet.values = [("제품코드", "제품명", "상한금액"), ("012345678", "제품 가", None)]
    [(_, reason, row)] = list(parse_sheet(sheet, "20260101"))
    assert reason is None
    assert (row["action"], row["valid_from"], row["grace_until"]) == ("삭제", "20261201", "20270531")
    assert row["ceiling_krw"] is None


def test_price_revision_links_existing_product_identity(tmp_path):
    from drug_criteria.ontology.build import build
    from drug_criteria.storage.l1 import write_jsonl

    code = "012345678"
    row = {
        "series": "mohw_drug_price", "item_id": f"mohw_drug_price:{code}", "revision_id": "test-revision",
        "title": "제품 가", "text": f"제품 가\n제품코드 {code}\n상한금액 2390원\n시행일 20261201",
        "product_code": code, "ceiling_krw": 2390, "valid_from": "20261201", "valid_to": None,
        "status": "in_force", "action": "신설",
        "source": {"kind": "drug_price", "locator": "별지1!17", "attachment_sha256": "a" * 64},
    }
    write_jsonl(tmp_path / "mohw_drug_price.jsonl", [row])
    graph, _, summary, _ = build(tmp_path)
    [edge] = [edge for edge in graph.edges.values() if edge["relation"] == "has_price_product"]
    evidence = edge["evidence"]
    assert row["text"][evidence["start"]:evidence["end"]] == code
    assert graph.nodes[edge["target"]]["system"] == "HIRA_PRODUCT"
    assert graph.nodes[edge["subject"]]["attributes"]["ceiling_krw"] == 2390
    assert summary["series"]["mohw_drug_price"]["revisions"] == 1


def test_hwpml_attachment_uses_xml_body_even_with_hwp_extension(tmp_path, monkeypatch):
    from drug_criteria.infra.common import file_sha256
    from drug_criteria.parsing.adjacent import document_text
    from drug_criteria.sources.law import drug

    payload = ('<?xml version="1.0"?><!DOCTYPE HWPML [<!ENTITY nbsp "&#160;">]>'
               '<HWPML><HEAD><P>머리말</P></HEAD><BODY><SECTION>'
               '<P><TEXT><CHAR>제1조(목적)&nbsp;법령에 따른다.</CHAR></TEXT></P>'
               '<P><TEXT><CHAR>제2조 범위</CHAR></TEXT></P>'
               '</SECTION></BODY></HWPML>').encode()
    monkeypatch.setattr(drug, "http_get", lambda _: payload)
    monkeypatch.setattr(drug.time, "sleep", lambda _: None)
    row, temporary = drug.download_attachment(tmp_path, 1, "https://law.go.kr/attach", "공식.hwp",
                                              extra_formats={"hml"})
    stored = temporary.rename(tmp_path / row["stored_name"])
    assert row["format"] == "hml"
    assert row["sha256"] == file_sha256(stored)
    text = document_text(stored, row["format"])
    assert text == "제1조(목적)\u00a0법령에 따른다.\n제2조 범위"
    assert article_match("제1조(목적) 「법령」에 따른다.", [(row, comparable(text))])[1] == row


def test_document_price_annex_uses_merged_product_header_and_annex_date(tmp_path, monkeypatch):
    from drug_criteria.parsing import drug_price

    table = {"index": 0, "section": 0, "paragraph": 1, "cols": 3, "cells": [
        {"row": 0, "col": 0, "colSpan": 2, "text": "제품명"},
        {"row": 0, "col": 2, "colSpan": 1, "text": "상한금액"},
        {"row": 1, "col": 0, "colSpan": 1, "text": "648903510"},
        {"row": 1, "col": 1, "colSpan": 1, "text": "빈다맥스캡슐"},
        {"row": 1, "col": 2, "colSpan": 1, "text": "100,000원"},
    ]}
    monkeypatch.setattr(drug_price, "annex_tables", lambda *_: [table])
    monkeypatch.setattr(drug_price, "_rhwp_json", lambda *_: {"truncated": False, "matches": [
        {"section": 0, "paragraph": 0, "text": "< 별지2. 목록 중 신설 >"},
    ]})
    [(locator, reason, row)] = drug_price.parse_document(
        tmp_path / "원문.hwpx", "hwpx", "원문.hwpx", "20250201",
        "이 고시는 2025년 2월 1일부터 시행한다. 다만, 별지2는 2025년 3월 1일부터 시행한다.",
    )
    assert (locator, reason) == ("별지 2 표 0 행 2", None)
    assert (row["product_code"], row["ceiling_krw"], row["valid_from"]) == ("648903510", 100000, "20250301")


def test_price_query_includes_last_grace_day_and_respects_supersession(tmp_path):
    from drug_criteria.ontology.build import build
    from drug_criteria.ontology.output import query, save
    from drug_criteria.storage.l1 import write_jsonl

    rows = [
        {"revision_id": "full", "valid_from": "20250101", "valid_to": "20260201",
         "status": "in_force", "ceiling_krw": 1700, "price_status": "priced"},
        {"revision_id": "grace", "valid_from": "20260201", "valid_to": None, "status": "deleted",
         "ceiling_krw": None, "price_status": "deleted", "grace_until": "20260731", "grace_ceiling_krw": 1639},
        {"revision_id": "superseded", "valid_from": "20260201", "valid_to": "20260701", "status": "deleted",
         "ceiling_krw": None, "price_status": "deleted", "grace_until": "20260731", "grace_ceiling_krw": 2000},
    ]
    for row, code in zip(rows, ("645102291", "645102291", "012345678"), strict=True):
        row.update(series="mohw_drug_price", item_id=f"mohw_drug_price:{code}", product_code=code,
                   title="제품", text=f"제품코드 {code}", source={"kind": "drug_price"})
    write_jsonl(tmp_path / "mohw_drug_price.jsonl", rows)
    graph, _, summary, unmatched = build(tmp_path)
    save(tmp_path, graph, summary, unmatched)

    def price(day, code="645102291"):
        return query(tmp_path / "ontology.sqlite", "price", code, day, None)

    assert price("20260131")[0]["ceiling_krw"] == 1700
    assert price("20260201")[0]["price_status"] == "grace"
    assert price("20260731")[0]["ceiling_krw"] == 1639
    assert price("20260801") == []
    assert price("20260701", "012345678") == []


def test_copay_exception_conditions_keep_table_row_evidence(tmp_path):
    from drug_criteria.ontology.build import build
    from drug_criteria.ontology.output import save
    from drug_criteria.rules.ontology import condition_candidates
    from drug_criteria.storage.l1 import write_jsonl

    row = {"series": "mohw_copay_exception", "item_id": "mohw_copay_exception:annex-1",
           "revision_id": "annex", "title": "가정간호", "text": "가정간호", "status": "in_force",
           "valid_from": "20210501", "valid_to": None, "source": {"kind": "adjacent_notice"},
           "tables": [{"index": 0, "cells": [
               {"row": 0, "col": 1, "text": "특정기호"},
               {"row": 2, "col": 0, "text": "등록일로부터 5년간 해당 상병(C00～C97, D00～D09)"},
               {"row": 2, "col": 1, "text": "V194"},
           ]}]}
    write_jsonl(tmp_path / "mohw_copay_exception.jsonl", [row])
    graph, _, summary, unmatched = build(tmp_path)
    save(tmp_path, graph, summary, unmatched)
    candidates = condition_candidates(tmp_path / "ontology.sqlite", row).values()

    assert {candidate["source"]["quote"] for candidate in candidates} >= {
        "등록일로부터 5년간", "C00～C97", "D00～D09", "V194",
    }
    assert all("표 0 행 2 열" in candidate["source"]["locator"] for candidate in candidates)
