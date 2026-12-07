from dataclasses import replace
from hashlib import sha256
import os
from pathlib import Path

import pytest

from drug_criteria.contracts.ledger import ledger_from_json
from drug_criteria.l1.conversion_factor import (
    NOT_LISTED, REHABILITATION, UNKNOWN_STATE, Attachment, Source, assemble, factor_on, merge_readings, read_source,
)
from drug_criteria.parsing.conversion_factor import PENDING, FactorRow, NoticeText, Reading, notice_text, table_rows


LABELS = {
    "hospital": "「의료법」제3조제2항제3호에 따른 의료기관 중 병원, 요양병원 및 종합병원",
    "clinic": "「의료법」제3조제2항제1호에 따른 의료기관 중 의원",
    "dental": "「의료법」제3조제2항제1호 및 같은 항 제3호에 따른 의료기관 중 치과의원 및 치과병원",
    "korean_medicine": "「의료법」제3조제2항제1호 및 같은 항 제3호에 따른 의료기관 중 한의원 및 한방병원",
    "midwifery": "「의료법」제3조제2항제2호에 따른 조산원",
    "pharmacy": "「약사법」제2조제3호에 따른 약국 및 같은 법 제 91조에 따른 한국희귀의약품센터",
    "public_health": "「지역보건법」에 따른 보건소․보건의료원 및 보건지소와 「농어촌 등 보건의료를 위한 "
                     "특별조치법」에 따라 설치된 보건진료소",
}
SPLIT_LABELS = {
    **LABELS,
    "hospital": "「의료법」 제3조제2항제3호에 따른 의료기관 중 병원 및 종합병원",
    "care_psychiatric_hospital": "「의료법」 제3조제2항제3호에 따른 의료기관 중 요양병원(단, 「장애인복지법」 "
                                 "제58조제1항제4호에 따른 의료재활시설은 제외) 및 정신병원",
}
DIGEST = "a" * 64


def source(identifier, notice, issued, effective, *roles):
    return Source(identifier, notice, issued, effective, f"https://www.law.go.kr/{identifier}", tuple(
        Attachment(ordinal, f"fl-{identifier}-{ordinal}", DIGEST, "hwp", role,
                   f"https://www.law.go.kr/{identifier}/{ordinal}")
        for ordinal, role in enumerate(roles or ("notice",), 1)))


def reading(spec, values, *, labels=LABELS, notice=None, effective=None, drop=(), extra=()):
    rows = tuple(FactorRow(labels[code], values.get(code, "70.0"), PENDING if values.get(code, "70.0") is None
                           else None, "table-1", index + 2)
                 for index, code in enumerate(code for code in labels if code not in drop))
    return Reading(DIGEST, (rows + tuple(extra),), NoticeText(notice or spec.notice, effective or spec.effective, None))


def edition(spec, values, **options):
    return merge_readings(spec, (reading(spec, values, **options),))


def test_changed_attachment_hash_fails_closed(tmp_path):
    spec = source("e1", "2015-190", "20151105", "20160101")
    (tmp_path / spec.attachments[0].filename).write_bytes(b"changed")
    assert sha256(b"changed").hexdigest() != DIGEST
    with pytest.raises(ValueError, match="해시"):
        read_source(tmp_path, spec)


def test_missing_category_row_fails_closed():
    spec = source("e1", "2015-190", "20151105", "20160101")
    with pytest.raises(ValueError, match="누락 \\['pharmacy'\\]"):
        edition(spec, {}, drop=("pharmacy",))


def test_conflicting_values_in_one_edition_fail_closed():
    spec = source("e1", "2015-190", "20151105", "20160101", "notice", "reason")
    readings = (reading(spec, {"hospital": "71.0"}), reading(spec, {"hospital": "71.1"}))
    with pytest.raises(ValueError, match="서로 다릅니다"):
        merge_readings(spec, readings)
    duplicate = FactorRow(LABELS["hospital"], "72.0", None, "table-1", 9)
    with pytest.raises(ValueError, match="둘 이상"):
        edition(source("e1", "2015-190", "20151105", "20160101"), {}, extra=(duplicate,))


def test_misidentified_attachment_fails_closed():
    spec = source("e1", "2013-170", "20131105", "20140101")
    with pytest.raises(ValueError, match="원문으로 확인되지"):
        edition(spec, {}, notice="2012-166", effective="20130101")


def test_hospital_membership_must_follow_split():
    spec = source("e1", "2024-241", "20241128", "20250101")
    labels = {**SPLIT_LABELS, "hospital": LABELS["hospital"]}
    with pytest.raises(ValueError, match="요양병원"):
        edition(spec, {}, labels=labels)


def test_years_correction_and_split_replay():
    first = source("e1", "2022-276", "20221209", "20230101")
    pending = source("e2", "2023-215", "20231116", "20240101")
    corrected = source("e3", "2023-271", "20231226", "20240101")
    split = source("e4", "2024-241", "20241128", "20250101")
    editions = (
        edition(first, {"hospital": "79.7", "clinic": "92.1"}),
        edition(pending, {"hospital": "81.2", "clinic": None}),
        edition(corrected, {"hospital": "81.2", "clinic": "93.6"}),
        edition(split, {"hospital": "82.2", "care_psychiatric_hospital": "82.5", "clinic": "95.0"},
                labels=SPLIT_LABELS),
    )
    data = assemble(editions)
    assert data["covered_until"] == "20260101"
    correction, = [event for event in data["editions"][2]["events"]]
    assert (correction["operation"], correction["corrects"], correction["replacement"]) == (
        "correction", "e2:clinic:new", "new")
    ledger = ledger_from_json(**data)
    assert factor_on(ledger, "20240101", code="clinic")["krw_per_point"] == "93.6"
    assert factor_on(ledger, "20231231", code="clinic")["krw_per_point"] == "92.1"
    assert {segment.key.identity.scope for segment in ledger.replay("20240601")} == {"service_year:2024"}
    assert factor_on(ledger, "20240601", institution_type="요양병원")["code"] == "hospital"
    assert factor_on(ledger, "20250601", institution_type="요양병원")["krw_per_point"] == "82.5"
    rehabilitation = factor_on(ledger, "20250601", institution_type=REHABILITATION)
    assert (rehabilitation["code"], rehabilitation["krw_per_point"]) == ("hospital", "82.2")
    assert rehabilitation["residual_types"] == REHABILITATION
    assert factor_on(ledger, "20240601", institution_type=REHABILITATION)["code"] == "hospital"
    split_row = factor_on(ledger, "20250601", code="care_psychiatric_hospital")
    assert split_row["excluded_types"] == REHABILITATION
    assert factor_on(ledger, "20250601", institution_type="정신병원")["code"] == "care_psychiatric_hospital"
    assert factor_on(ledger, "20221231", code="clinic")["state"] == UNKNOWN_STATE
    assert factor_on(ledger, "20260101", code="clinic")["state"] == UNKNOWN_STATE


def test_psychiatric_hospital_follows_medical_service_act_membership():
    labels_2022 = {**LABELS, "hospital": "「의료법」제3조제2항제3호에 따른 의료기관 중 병원, 요양병원, 정신병원 및 종합병원"}
    ledger = ledger_from_json(**assemble((
        edition(source("e1", "2020-263", "20201124", "20210101"), {"hospital": "77.3"}),
        edition(source("e2", "2021-276", "20211111", "20220101"), {"hospital": "78.4"}, labels=labels_2022),
    )))
    states = {day: factor_on(ledger, day, institution_type="정신병원")
              for day in ("20210304", "20210305", "20211229", "20211230", "20220101")}
    assert (states["20210304"]["code"], states["20210304"]["krw_per_point"]) == ("hospital", "77.3")
    assert [states[day]["state"] for day in ("20210305", "20211229", "20211230")] == [NOT_LISTED] * 3
    assert states["20220101"]["krw_per_point"] == "78.4"
    assert factor_on(ledger, "20210601", institution_type="한국희귀·필수의약품센터")["code"] == "pharmacy"
    with pytest.raises(ValueError, match="알 수 없는 분류 코드"):
        factor_on(ledger, "20210601", code="nosuch")
    with pytest.raises(ValueError, match="알 수 없는 기관 유형"):
        factor_on(ledger, "20210601", institution_type="동물병원")


def test_mid_year_table_notice_fails_with_specific_error():
    first = source("e1", "2022-276", "20221209", "20230101")
    mid_year = source("e2", "2023-100", "20230601", "20230701")
    with pytest.raises(ValueError, match="연중에 시행되는"):
        assemble((edition(first, {}), edition(mid_year, {"clinic": "99.0"})))


def test_unreviewed_proviso_fails_and_reviewed_one_passes():
    clause = "다만,의원의점수당단가는2024년3월1일부터시행한다."
    text = "보건복지부 고시 제2023-215호\n부 칙\n이 고시는 2024년 1월 1일부터 시행한다. 다만, 의원의 점수당 단가는 2024년 3월 1일부터 시행한다."
    parsed = notice_text(text)
    assert parsed.provisos == (clause,)
    spec = source("e1", "2023-215", "20231116", "20240101")
    rows = reading(spec, {})
    with pytest.raises(ValueError, match="검토되지 않은 부칙 단서"):
        merge_readings(spec, (replace(rows, text=parsed),))
    reviewed = replace(spec, provisos=((clause, "legal_basis_wording"),))
    assert merge_readings(reviewed, (replace(rows, text=parsed),)).rows


def test_rhwp_table_count_mismatch_fails(tmp_path, monkeypatch):
    from drug_criteria.parsing import conversion_factor

    path = tmp_path / "notice.hwp"
    path.write_bytes(b"hwp")
    monkeypatch.setattr(conversion_factor, "_rhwp_json", lambda *_: {"tableCount": 2, "tables": [{}]})
    monkeypatch.setattr(conversion_factor, "_extract_text_payload", lambda *_: ("", set()))
    with pytest.raises(ValueError, match="표 건수"):
        conversion_factor.hwp_reading(path, sha256(b"hwp").hexdigest())


def test_build_writes_nothing_when_checks_fail(tmp_path, monkeypatch):
    import sys

    from drug_criteria.cli import conversion_factor as cli

    def failing(_):
        raise ValueError("검증점 기대값과 재생값이 다릅니다")

    output = tmp_path / "ledger.json"
    monkeypatch.setattr(cli, "build_checked_ledger", failing)
    monkeypatch.setattr(sys, "argv", ["conversion_factor", "build", str(tmp_path), str(output)])
    with pytest.raises(SystemExit) as stopped:
        cli.main()
    assert stopped.value.code == 1 and not output.exists()
    monkeypatch.setattr(cli, "build_checked_ledger",
                        lambda _: ({"url": "https://www.law.go.kr/x?serviceKey=secret"}, {}))
    with pytest.raises(SystemExit) as stopped:
        cli.main()
    assert stopped.value.code == 1 and not output.exists()


def test_checkpoint_mismatch_raises():
    from drug_criteria.verify.conversion_factor import checkpoint_values

    ledger = ledger_from_json(**assemble((edition(source("e1", "2015-190", "20151105", "20160101"), {}),)))
    with pytest.raises(ValueError, match="검증점"):
        checkpoint_values(ledger)


def test_restating_a_baseline_value_cannot_be_corrected():
    first = source("e1", "2022-276", "20221209", "20230101")
    again = source("e2", "2022-300", "20221220", "20230101")
    with pytest.raises(ValueError, match="정정할 수 없습니다"):
        assemble((edition(first, {}), edition(again, {"clinic": "99.0"})))


def test_notice_text_and_table_cells():
    text = ("보건복지부 고시 제2016 – 179 호\n“건강보험요양급여비용의 \n내역”(보건복지부 고시 제2015-190호, 2015.11.5.)을 "
            "다음과 같이 개정\n부 칙\n이 고시는 2017년 1월 1일부터 시행한다.")
    assert notice_text(text) == NoticeText("2016-179", "20170101", "2015-190", "20151105")
    table = dict(rows=3, cols=2, cells=[
        dict(row=row, col=col, rowSpan=1, colSpan=1, text=text)
        for row, pair in enumerate((("유형별 분류", "점수당 단가"), (LABELS["clinic"], "별도 고시 예정"),
                                    (LABELS["dental"], "96.0원")))
        for col, text in enumerate(pair)])
    pending, dental = table_rows(table, "table-1")
    assert (pending.value, pending.note, pending.row) == (None, PENDING, 2)
    assert (dental.value, dental.row) == ("96.0", 3)
    table["cells"][-1]["text"] = "96.0"
    with pytest.raises(ValueError, match="알 수 없는 점수당 단가"):
        table_rows(table, "table-1")


ORIGINALS = os.environ.get("CONVERSION_FACTOR_ORIGINALS")


@pytest.mark.skipif(not ORIGINALS, reason="CONVERSION_FACTOR_ORIGINALS가 없어 원문 검증을 건너뜁니다.")
def test_official_originals_replay():
    from drug_criteria.verify.conversion_factor import build_checked_ledger

    data, report = build_checked_ledger(Path(ORIGINALS))
    assert len(data["editions"]) == 21
    restated = next(edition for edition in data["editions"] if edition["notice"] == "2023-271")
    assert [event["operation"] for event in restated["events"]] == ["correction"]
    assert all(row["matches"] for row in report["checkpoints"])
    assert (report["covered_from"], report["covered_until"]) == ("20090101", "20280101")
    assert all(row["matches"] for row in report["mapping"])
    assert [row["notice"] for row in report["provisos"]] == ["2009-231"]
    states = {row["day"]: row for row in report["boundaries"]}
    assert states["20081231"]["state"] == states["20280101"]["state"] == UNKNOWN_STATE
    assert (states["20110601"]["notice"], states["20120601"]["notice"]) == ("2010-112", "2011-158")
