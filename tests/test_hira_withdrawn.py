import json
from copy import deepcopy

import pytest

from drug_criteria.contracts.coverage_dates import member_state, parse_date, serialize_date
from drug_criteria.contracts.paths import DATA
from drug_criteria.contracts.publication import PublicationRecords, hira_document
from drug_criteria.l1.drug_evidence import REVIEWED_WITHDRAWALS
from drug_criteria.site.urls import page_slugs
from drug_criteria.storage.hira_snapshot import read_snapshot
from drug_criteria.storage.normalized import load_normalized
from drug_criteria.verify.coverage import assemble_coverage
from drug_criteria.verify.hira_snapshot import REVIEWED_AS_OF, select_baselines, validate_snapshot


WITHDRAWN = {
    "20151201/0005/1": ("2015-205", "20151201"),
    "20161101/0004/1": ("2017-180", "20171001"),
    "20170701/0013/1": ("2017-180", "20171001"),
    "20170701/0014/1": ("2017-180", "20171001"),
    "20170701/0015/1": ("2017-180", "20171001"),
    "20170701/0016/1": ("2017-180", "20171001"),
    "20170701/0017/1": ("2017-180", "20171001"),
    "20170701/0018/1": ("2017-180", "20171001"),
    "20170801/0002/1": ("2017-180", "20171001"),
}


def previous_day(value):
    return serialize_date(parse_date(value).fromordinal(parse_date(value).toordinal() - 1))


@pytest.fixture(scope="module")
def tracked():
    documents = load_normalized()
    rows, _ = select_baselines(documents, DATA, REVIEWED_AS_OF, required=True)
    publication = PublicationRecords([], [hira_document(row) for row in rows])
    content, _ = assemble_coverage(publication, [], {}, page_slugs, as_of=REVIEWED_AS_OF,
                                   hira_reviewed_through=REVIEWED_AS_OF, reviewed_conflicts=[],
                                   reviewed_successions=[])
    members = {}
    for member in json.loads(content)["date_members"]:
        members.setdefault(member["item_id"], []).append(member)
    return {row["popup_id"]: row for row in rows}, members


def test_withdrawn_baselines_end_on_the_withdrawal_date(tracked):
    rows, members = tracked
    assert {popup_id: (evidence["notice_no"], evidence["effective"])
            for popup_id, evidence in REVIEWED_WITHDRAWALS.items()} == WITHDRAWN
    for popup_id, (notice, end) in WITHDRAWN.items():
        row = rows[popup_id]
        assert row["valid_to"] == end and row["end_evidence"]["notice_no"] == notice
        member, = members[row["item_id"]]
        assert member["valid_to"] == end
        assert member_state(member, previous_day(end)) == "해당일 확인 불가"
        assert member_state(member, end) == "종료"
        assert member_state(member, REVIEWED_AS_OF) == "종료"


def test_other_baselines_stay_in_force_on_the_reviewed_date(tracked):
    rows, members = tracked
    others = [row for popup_id, row in rows.items() if popup_id not in WITHDRAWN]
    assert others and all(row["valid_to"] is None and "end_evidence" not in row for row in others)
    for row in others:
        member, = members[row["item_id"]]
        assert member_state(member, REVIEWED_AS_OF) == "시행 중"


def test_snapshot_rejects_missing_or_unreviewed_end_dates():
    rows, manifest = read_snapshot(DATA, required=True)
    notices = {notice["행정규칙일련번호"]: notice
               for notice in json.loads((DATA / "versions.json").read_text(encoding="utf-8"))}
    index = ({}, {}, {})
    reopened = deepcopy(rows)
    for row in reopened:
        if row["popup_id"] == "20170701/0013/1":
            row["valid_to"] = None
            del row["end_evidence"]
    with pytest.raises(ValueError, match="시행일 근거"):
        validate_snapshot(reopened, manifest, notices, REVIEWED_AS_OF, index)
    ended = deepcopy(rows)
    for row in ended:
        if row["popup_id"] == "20131001/0008/1":
            row["valid_to"] = "20171001"
    with pytest.raises(ValueError, match="시행일 근거"):
        validate_snapshot(ended, manifest, notices, REVIEWED_AS_OF, index)


def test_withdrawn_baselines_leave_the_similar_criterion_lookup(tracked):
    from types import SimpleNamespace

    from drug_criteria.site.semantic.publication import approved_criterion_spans

    rows, _ = tracked
    inputs = SimpleNamespace(documents=[], hira_documents=[hira_document(row) for row in rows.values()],
                             series_documents=[], class_headings={})
    withdrawn = {rows[popup_id]["item_id"] for popup_id in WITHDRAWN}
    approved = approved_criterion_spans(inputs, REVIEWED_AS_OF)
    assert not withdrawn & approved.keys()
    assert len(approved) == len(rows) - len(WITHDRAWN)
    earlier = approved_criterion_spans(inputs, "20170930")
    assert {rows[popup_id]["item_id"] for popup_id in WITHDRAWN if popup_id != "20151201/0005/1"} <= earlier.keys()


@pytest.fixture(scope="module")
def site_criteria():
    from drug_criteria.cli.build_site import prepare_publication
    from drug_criteria.site.criterion import criterion_catalog
    from drug_criteria.site.data import criteria_groups
    from drug_criteria.site.inputs import load_site_inputs

    publication = prepare_publication(DATA, load_normalized(), paired=False, include_hira=True)
    inputs = load_site_inputs(DATA, publication=publication, include_hira=True)
    groups = criteria_groups([*inputs.documents, *inputs.hira_documents])
    return inputs, groups, criterion_catalog(groups, inputs.class_headings)


@pytest.mark.parametrize("as_of", ["20170930", "20171001", REVIEWED_AS_OF])
def test_similar_criterion_inputs_match_the_approved_spans(site_criteria, as_of):
    from drug_criteria.site.semantic.publication import approved_criterion_spans, current_criteria, span_receipt

    inputs, groups, catalog = site_criteria
    current = {item["item_id"]: span_receipt(item) for item in current_criteria(groups, catalog, as_of)}
    assert current == approved_criterion_spans(inputs, as_of)


def test_refresh_checks_the_withdrawal_notice_and_date(tmp_path):
    from drug_criteria.cli.hira_drug import verify_withdrawal

    rows, _ = read_snapshot(DATA, required=True)
    carvedilol, = (row for row in rows if row["popup_id"] == "20151201/0005/1")
    evidence = REVIEWED_WITHDRAWALS["20151201/0005/1"]
    assert verify_withdrawal(evidence, carvedilol["text"], tmp_path, "20151201/0005/1")
    for change in ({"effective": "20151202"}, {"effective": "20151101"}, {"notice_no": "2015-184"}):
        assert not verify_withdrawal({**evidence, **change}, carvedilol["text"], tmp_path, "20151201/0005/1")
    with pytest.raises(ValueError, match="삭제 고시 원문"):
        verify_withdrawal(REVIEWED_WITHDRAWALS["20170701/0013/1"], "", tmp_path, "20170701/0013/1")
