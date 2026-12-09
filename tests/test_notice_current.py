import json

from drug_criteria.site.criterion import kind_date, stale_notice
from drug_criteria.site.inputs import read_newest_notices
from drug_criteria.site.targets import criterion_row

NEWEST = {"": "2100000288752", "mohw_benefit": "2100000288946"}
MEMBER = {"kind": "operative", "valid_from": "20250201", "valid_to": None, "unverified_from": None,
          "proof": [{"checked_through": "20261208"}]}


def test_newest_notice_per_rule_comes_from_the_version_lists(tmp_path):
    rows = [{"행정규칙일련번호": "1", "발령일자": "20261126", "발령번호": "2026-242"},
            {"행정규칙일련번호": "2", "발령일자": "20261130", "발령번호": "2026-248"},
            {"행정규칙일련번호": "3", "발령일자": "20261130", "발령번호": "2026-47"}]
    (tmp_path / "versions_benefit.json").write_text(json.dumps(rows))
    assert read_newest_notices(tmp_path) == {"mohw_benefit": "2"}


def test_a_notice_issued_but_not_yet_in_effect_is_not_the_newest(tmp_path):
    rows = [{"행정규칙일련번호": "1", "시행일자": "20261201", "발령일자": "20261126", "발령번호": "2026-242"},
            {"행정규칙일련번호": "2", "시행일자": "20261215", "발령일자": "20261208", "발령번호": "2026-260"}]
    (tmp_path / "versions.json").write_text(json.dumps(rows))
    assert read_newest_notices(tmp_path, "20261208") == {"": "1"}
    assert read_newest_notices(tmp_path, "20261215") == {"": "2"}


def test_only_older_law_notices_of_rows_with_a_state_get_the_line():
    benefit = {"series": "mohw_benefit", "sequence": "2100000254104:e604d8074067ace8", "effective_date": "20250201",
               "action": "변경", "title": "찬11", "notice_number": "2025-23", "notice_label": "고시"}
    assert stale_notice(benefit, MEMBER, NEWEST)
    assert not stale_notice({**benefit, "sequence": "2100000288946:aa"}, MEMBER, NEWEST)
    assert not stale_notice(benefit, None, NEWEST)
    assert not stale_notice({**benefit, "series": "hira_onc"}, MEMBER, NEWEST)
    assert not stale_notice({**benefit, "hira_url": "https://www.hira.or.kr/x"}, MEMBER, NEWEST)
    assert kind_date(benefit) == "2025-02-01 시행 · 변경"
    assert kind_date({**benefit, "action": "수록 기준"}).endswith("시행")


def test_target_rows_lead_with_the_title_and_carry_the_line_scope():
    drug = {"sequence": "2100000221352", "effective_date": "20220801", "action": "신설", "title": "Etomidate 주사제",
            "notice_number": "2022-184", "notice_label": "고시", "source_url": "https://www.law.go.kr/x"}
    row = criterion_row(drug, MEMBER, "../../criteria/a.html#r", newest_notices=NEWEST)
    assert row.startswith('<li data-target-row data-order="20220801" data-current-scope><a href=')
    assert ('보건복지부 고시 원문</a> · 2022-08-01 시행 · 신설 · 고시 제2022-184호'
            '<span class="notice-current" data-notice-current hidden></span> <span class="coverage-state"') in row
    assert "data-current-scope" not in criterion_row(drug, MEMBER, "p", newest_notices={"": "2100000221352"})
