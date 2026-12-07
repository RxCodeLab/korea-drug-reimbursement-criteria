from copy import deepcopy
from dataclasses import replace
from hashlib import sha256
import json
import os
from pathlib import Path
import sys
import zipfile

import pytest

from drug_criteria.cli import selective_benefit as cli
from drug_criteria.contracts.ledger import ledger_from_json
from drug_criteria.l1 import selective_benefit as l1
from drug_criteria.l1.selective_benefit import NOT_LISTED, UNKNOWN_STATE, assemble, read_source, selective_benefit_on
from drug_criteria.l1.selective_benefit_sources import (
    AmendTable, Attachment, Carried, Delisting, FieldCorrection, OwnAmendment, Proviso, RowDate, Source,
    UnsourcedListing,
)
from drug_criteria.parsing import selective_benefit as parsing
from drug_criteria.parsing.selective_benefit import (
    Cell, ListRow, ListTable, annex_lists, code_level, column_rows, document_lines, list_tables, normalized_code,
    printed_codes, rates, stated_tables, supplement, table_rows,
)
from drug_criteria.verify import selective_benefit as verify


ROOT = Path(__file__).resolve().parents[1]
LEDGER = ROOT / "data" / "ledgers" / "selective_benefit_43592.json"
DIGEST = "0" * 64
PROCEDURE = ("item", "code", "copay", "applied_from")


def row(code, item, copay, applied="", number=2, table="table-1"):
    texts = dict(item=item, code=code, copay=copay, applied_from=applied)
    fields = tuple(sorted((name, Cell(texts[name], number, column))
                          for column, name in enumerate(PROCEDURE, 1)))
    level = "material_class" if code.isdigit() else "procedure"
    return ListRow("selective", "1. 선별급여 가. 행위", table, number, level, normalized_code(code), code,
                   item.replace(" ", ""), fields)


def source(identifier, notice, issued, effective, count, **extra):
    attachments = (Attachment(1, f"{identifier}1", DIGEST, "notice"),
                   Attachment(101, f"{identifier}2", DIGEST, "list", "annex2_2021"))
    return Source(identifier, notice, issued, effective, count, attachments + extra.pop("more", ()), **extra)


def supplement_lines(effective, proviso=""):
    year, month, day = effective[:4], int(effective[4:6]), int(effective[6:])
    return ("부      칙", f"이 고시는 {year}년 {month}월 {day}일부터 시행한다. {proviso}", "[별표 1] 평가 기준")


@pytest.fixture
def fake_originals(monkeypatch):
    tables, texts = {}, {}

    def fake_annex(path, expected, layout):
        return (ListTable("selective", "1. 선별급여 가. 행위", "table-1", 1, tuple(tables[path.name])),)

    def fake_document(path, expected):
        return texts[path.name]

    def fake_stated(path, expected):
        return tuple(tables.get(f"stated:{path.name}", ())), ()

    monkeypatch.setattr(l1, "annex_lists", fake_annex)
    monkeypatch.setattr(l1, "document_lines", fake_document)
    monkeypatch.setattr(l1, "stated_tables", fake_stated)
    return tables, texts


def stated(originals, item, *rows):
    originals[0][f"stated:fl-{item.id}1"] = [ListTable("selective", "1. 선별급여 가. 행위", "amendment-1", 1, rows)]


def register(originals, item, rows, lines):
    tables, texts = originals
    tables[f"fl-{item.id}2"] = rows
    issued = f"{item.issued[:4]}년 {int(item.issued[4:6])}월 {int(item.issued[6:])}일 보건복지부장관"
    texts[f"fl-{item.id}1"] = (issued,) + tuple(lines)


def build(originals, items):
    editions = [read_source(Path("."), item) for item in items]
    return ledger_from_json(**assemble(editions))


def three_editions(originals):
    first = source("e1", "9001-1", "20191220", "20200101", 2)
    register(originals, first, [row("자658", "경피적 대동맥판삽입", "80%", "2020-01-01"),
                                row("다339다", "양전자방출 F-18", "50%", "2020-01-01", 3)], supplement_lines("20200101"))
    second = source("e2", "9001-9", "20200220", "20200301", 3)
    register(originals, second, [row("자658", "경피적 대동맥판삽입", "90%", "2020-03-01"),
                                 row("다339다", "양전자방출 F-18", "50%", "2020-01-01", 3),
                                 row("자658주", "경피적 대동맥판삽입-필터형", "80%", "2020-03-01", 4)],
             supplement_lines("20200301"))
    third = source("e3", "9001-20", "20200420", "20200501", 2,
                   more=(Attachment(2, "e3r", DIGEST, "reason"),),
                   delistings=(Delisting(2, "경피적대동맥판삽입은선별급여에서급여로전환되어목록삭제", "급여 전환",
                                         (("procedure", "자658"),)),))
    register(originals, third, [row("다339다", "양전자방출 F-18", "50%", "2020-01-01", 3),
                                row("자658주", "경피적 대동맥판삽입-필터형", "80%", "2020-03-01", 4)],
             supplement_lines("20200501"))
    originals[1]["fl-e3r"] = ("나. 경피적 대동맥판삽입은 선별급여에서 급여로 전환되어 목록 삭제",)
    return [first, second, third]


def test_changed_attachment_hash_fails_closed(tmp_path):
    path = tmp_path / "fl-1"
    path.write_bytes(b"annex")
    with pytest.raises(ValueError, match="해시"):
        annex_lists(path, sha256(b"other").hexdigest(), "annex2_2021")
    with pytest.raises(ValueError, match="해시"):
        document_lines(path, sha256(b"other").hexdigest())


def test_missing_row_fails_closed(fake_originals):
    item = source("e1", "9001-1", "20191220", "20200101", 2)
    register(fake_originals, item, [row("자658", "경피적 대동맥판삽입", "80%")], supplement_lines("20200101"))
    with pytest.raises(ValueError, match="목록 행 수"):
        read_source(Path("."), item)


def test_two_values_for_one_key_fail_closed(fake_originals):
    item = source("e1", "9001-1", "20191220", "20200101", 2)
    register(fake_originals, item, [row("자658", "경피적 대동맥판삽입", "80%"),
                                    row("자-658", "경피적 대동맥판삽입", "90%", number=3)], supplement_lines("20200101"))
    with pytest.raises(ValueError, match="같은 항목 행"):
        read_source(Path("."), item)


def test_unreviewed_proviso_fails_closed(fake_originals):
    item = source("e1", "9001-1", "20191220", "20200101", 1)
    register(fake_originals, item, [row("자658", "경피적 대동맥판삽입", "80%")],
             supplement_lines("20200101", "다만, 자658은 2020년 2월 1일부터 시행한다."))
    with pytest.raises(ValueError, match="검토되지 않은 부칙 단서"):
        read_source(Path("."), item)
    reviewed = replace(item, proviso=Proviso("다만,자658은2020년2월1일부터시행한다."))
    assert read_source(Path("."), reviewed).rows


def test_supplement_effective_must_match_edition(fake_originals):
    item = source("e1", "9001-1", "20191220", "20200101", 1)
    register(fake_originals, item, [row("자658", "경피적 대동맥판삽입", "80%")], supplement_lines("20200201"))
    with pytest.raises(ValueError, match="부칙 시행일"):
        read_source(Path("."), item)


def test_unpinned_deferred_row_fails_and_pinned_row_starts_on_its_date(fake_originals):
    first = source("e1", "9001-1", "20191220", "20200101", 1)
    register(fake_originals, first, [row("자658", "경피적 대동맥판삽입", "80%")], supplement_lines("20200101"))
    second = source("e2", "9001-9", "20200220", "20200301", 2)
    register(fake_originals, second, [row("자658", "경피적 대동맥판삽입", "80%"),
                                      row("자700", "신설 행위", "50%", "2020-05-01", 3)], supplement_lines("20200301"))
    with pytest.raises(ValueError, match="적용일"):
        read_source(Path("."), second)
    ledger = build(fake_originals, [first, replace(second, deferred=(("20200501", 1),))])
    assert selective_benefit_on(ledger, "20200430", "자700")["state"] == NOT_LISTED
    assert selective_benefit_on(ledger, "20200501", "자700")["rows"][0]["copay_rates"] == ["50"]


def test_reviewed_proviso_row_takes_the_proviso_date(fake_originals):
    first = source("e1", "9001-1", "20191220", "20200101", 1)
    register(fake_originals, first, [row("자658", "경피적 대동맥판삽입", "80%")], supplement_lines("20200101"))
    second = source("e2", "9001-9", "20200220", "20200301", 2, proviso=Proviso(
        "다만,자700은2020년4월1일부터시행한다.", (RowDate("procedure", "자700", "20200401"),)))
    register(fake_originals, second, [row("자658", "경피적 대동맥판삽입", "80%"),
                                      row("자700", "신설 행위", "50%", "2020-04-01", 3)],
             supplement_lines("20200301", "다만, 자700은 2020년 4월 1일부터 시행한다."))
    ledger = build(fake_originals, [first, second])
    assert selective_benefit_on(ledger, "20200331", "자700")["state"] == NOT_LISTED
    assert selective_benefit_on(ledger, "20200401", "자700")["state"] == "선별급여"
    mismatch = replace(second, proviso=Proviso(second.proviso.clause, (RowDate("procedure", "자700", "20200501"),)))
    with pytest.raises(ValueError, match="부칙 단서 시행일"):
        read_source(Path("."), mismatch)


def test_edition_boundaries_rate_change_delisting_and_exact_codes(fake_originals):
    items = three_editions(fake_originals)
    ledger = build(fake_originals, items)
    assert selective_benefit_on(ledger, "20191231", "자658")["state"] == UNKNOWN_STATE
    assert selective_benefit_on(ledger, "20200101", "자658")["rows"][0]["copay_rates"] == ["80"]
    assert selective_benefit_on(ledger, "20200229", "자658")["rows"][0]["copay_rates"] == ["80"]
    assert selective_benefit_on(ledger, "20200301", "자658")["rows"][0]["copay_rates"] == ["90"]
    assert selective_benefit_on(ledger, "20200430", "자-658")["rows"][0]["rate_notice"] == "9001-9"
    ended = selective_benefit_on(ledger, "20200501", "자658")
    assert ended["state"] == NOT_LISTED
    assert ended["ended"] == [dict(list="별표 2 제1호 선별급여", notice="9001-20", ended_on="20200501",
                                   disposition="급여 전환")]
    condition = selective_benefit_on(ledger, "20200501", "자658주")
    assert [row["copay_rates"] for row in condition["rows"]] == [["80"]]
    assert selective_benefit_on(ledger, "20200229", "자658주")["state"] == NOT_LISTED
    assert selective_benefit_on(ledger, ledger.covered_until, "자658주")["state"] == UNKNOWN_STATE
    assert selective_benefit_on(ledger, "20200501", "250031")["state"] == UNKNOWN_STATE


def test_reviewed_delisting_must_match_a_deleted_row(fake_originals):
    items = three_editions(fake_originals)
    items[2] = replace(items[2], delistings=(Delisting(2, "경피적대동맥판삽입은선별급여에서급여로전환되어목록삭제",
                                                       "급여 전환", (("procedure", "다339다"),)),))
    editions = [read_source(Path("."), item) for item in items]
    with pytest.raises(ValueError, match="삭제 행이 없습니다"):
        assemble(editions)


def test_checkpoint_mismatch_fails(fake_originals, monkeypatch):
    ledger = build(fake_originals, three_editions(fake_originals))
    monkeypatch.setattr(verify, "CHECKPOINTS", (("자658", "20200301", "선별급여",
                                                  (("경피적 대동맥판삽입", ("90",), "9001-1"),), ()),))
    with pytest.raises(ValueError, match="검증점"):
        verify.checkpoint_values(ledger)


def test_build_writes_nothing_on_failure(tmp_path, monkeypatch):
    output = tmp_path / "ledger.json"

    def fail(root):
        raise ValueError("검증점 기대값과 재생값이 다릅니다")

    monkeypatch.setattr(cli, "build_checked_ledger", fail)
    monkeypatch.setattr(sys, "argv", ["selective_benefit", "build", str(tmp_path), str(output)])
    with pytest.raises(SystemExit) as raised:
        cli.main()
    assert raised.value.code == 1
    assert not output.exists()


def test_parsing_helpers():
    assert rates("50/80%") == (("50", "80"), None)
    assert rates("95%") == (("95",), None)
    assert rates("추후결정") == ((), "추후결정")
    with pytest.raises(ValueError):
        rates("80%이상")
    assert normalized_code("누132가-(2)-(나)-1)") == "누132가(2)(나)1)"
    assert normalized_code("자-658") == "자658"
    assert normalized_code("자658-2") == "자658-2"
    assert printed_codes("다339가\n다-339라\n다-339마") == ["다339가", "다-339라", "다-339마"]
    lines = ("부칙 <제2020-1호, 2020.1.1.>", "이 고시는 2020년 2월 1일부터 시행한다.",
             "부칙 <제2020-5호, 2020.2.1.>", "이 고시는 2020년 3월 1일부터 시행한다. 다만, 자700은 2020년 4월 1일부터 시행한다.")
    found = supplement(lines, "2020-5")
    assert (found.notice, found.effective, found.remainder) == ("2020-5", "20200301",
                                                                 "다만,자700은2020년4월1일부터시행한다.")
    assert supplement(lines, "2020-1").effective == "20200201"


def test_tracked_ledger_checkpoints():
    ledger = ledger_from_json(**json.loads(LEDGER.read_text(encoding="utf-8")))
    assert (ledger.covered_from, ledger.covered_until) == ("20180901", "20261209")
    assert len(ledger.editions) == len(l1.SOURCES)
    assert all(row["matches"] for row in verify.checkpoint_values(ledger))
    assert all(row["matches"] for row in verify.item_states(ledger))
    assert all(row["matches"] for row in verify.boundary_states(ledger))
    assert all(row["matches"] for row in verify.field_values(ledger))
    text = LEDGER.read_text(encoding="utf-8")
    assert "hira.or.kr" not in text and "LAW_OC" not in text


@pytest.mark.skipif(not os.environ.get("SELECTIVE_BENEFIT_ORIGINALS"), reason="원문 디렉터리가 지정되지 않았습니다.")
def test_originals_rebuild_tracked_ledger():
    data, report = verify.build_checked_ledger(Path(os.environ["SELECTIVE_BENEFIT_ORIGINALS"]))
    assert data == json.loads(LEDGER.read_text(encoding="utf-8"))
    assert len(report["editions"]) == len(l1.SOURCES)


def test_unreviewed_scheduled_omission_fails(fake_originals):
    first = source("e1", "9001-1", "20191220", "20200101", 1)
    register(fake_originals, first, [row("자658", "경피적 대동맥판삽입", "80%")], supplement_lines("20200101"))
    second = source("e2", "9001-9", "20200220", "20200301", 2, deferred=(("20200601", 1),))
    register(fake_originals, second, [row("자658", "경피적 대동맥판삽입", "80%"),
                                      row("자700", "신설 행위", "50%", "2020-06-01", 3)], supplement_lines("20200301"))
    third = source("e3", "9001-20", "20200320", "20200401", 1)
    register(fake_originals, third, [row("자658", "경피적 대동맥판삽입", "80%")], supplement_lines("20200401"))
    editions = [read_source(Path("."), item) for item in (first, second, third)]
    with pytest.raises(ValueError, match="검토하지 않은 예외 처리"):
        assemble(editions)
    reviewed = {("9001-20", "scheduled_omitted", "annex2:selective|신설행위#자700")}
    assert assemble(editions, reviewed)["editions"][2]["events"] == []


def test_note_line_joins_its_code_and_stays_a_separate_row():
    assert printed_codes("나759\n주2") == ["나759주2"]
    assert printed_codes("자658\n자658주") == ["자658", "자658주"]
    assert code_level("주2") is None
    assert code_level(normalized_code("나759주2")) == "procedure"


def test_tracked_note_rows_stay_separate_from_their_parent():
    data = json.loads(LEDGER.read_text(encoding="utf-8"))
    values = {event["key"]["value"] for edition in data["editions"] for event in edition["events"]}
    notes = {value for value in values if "주" in value and not value.isdigit()}
    assert {"자658주", "나759주2"} <= notes
    assert not any(value.startswith("주") for value in values)
    assert "나759" not in values
    assert "자658" in values


def test_delete_without_notice_text_fails_closed(fake_originals):
    first = source("e1", "9001-1", "20191220", "20200101", 2)
    register(fake_originals, first, [row("자658", "경피적 대동맥판삽입", "80%", "2020-01-01"),
                                     row("자700", "신설 행위", "50%", "2020-01-01", 3)], supplement_lines("20200101"))
    second = source("e2", "9001-9", "20200220", "20200301", 1)
    register(fake_originals, second, [row("자658", "경피적 대동맥판삽입", "80%", "2020-01-01")],
             supplement_lines("20200301"))
    editions = [read_source(Path("."), item) for item in (first, second)]
    with pytest.raises(ValueError, match="검토하지 않은 예외 처리"):
        assemble(editions)
    reviewed = {("9001-9", "delete_without_text", "annex2:selective|신설행위#자700")}
    assert [event["operation"] for event in assemble(editions, reviewed)["editions"][1]["events"]] == ["delete"]


def test_amendment_text_drives_events_when_the_annex_is_stale(fake_originals, monkeypatch):
    first = source("e1", "9001-1", "20191220", "20200101", 1)
    register(fake_originals, first, [row("자658", "경피적 대동맥판삽입", "80%", "2020-01-01")],
             supplement_lines("20200101"))
    second = source("e2", "9001-9", "20200220", "20200301", 1,
                    own=OwnAmendment(1, (AmendTable(0, "selective", "1. 선별급여 가. 행위"),)))
    register(fake_originals, second, [row("자658", "경피적 대동맥판삽입", "80%", "2020-01-01")],
             supplement_lines("20200301"))
    added = ListTable("selective", "1. 선별급여 가. 행위", "amendment-1", 1,
                      (row("자700", "신설 행위", "50%", "2020-03-01", table="amendment-1"),))
    monkeypatch.setattr(l1, "amendment_tables", lambda path, expected, specs: (added,))
    editions = [read_source(Path("."), item) for item in (first, second)]
    with pytest.raises(ValueError, match="검토하지 않은 예외 처리"):
        assemble(editions)
    reviewed = {("9001-9", "annex_differs", "annex2:selective|신설행위#자700")}
    events = assemble(editions, reviewed)["editions"][1]["events"]
    assert [(event["operation"], event["key"]["value"]) for event in events] == [("new", "자700")]


def test_missing_notice_rows_take_the_date_of_their_own_supplement(fake_originals):
    first = source("e1", "9001-1", "20191220", "20200101", 1)
    register(fake_originals, first, [row("자658", "경피적 대동맥판삽입", "80%", "2020-01-01")],
             supplement_lines("20200101"))
    second = source("e2", "9001-9", "20200220", "20200301", 1,
                    carried=(Carried("9001-5", "20200201", (("procedure", "자658"),)),))
    register(fake_originals, second, [row("자658", "경피적 대동맥판삽입", "50%", "2020-02-01")],
             ("부칙<제9001-5호, 2020.1.20.>", "이 고시는 2020년 2월 1일부터 시행한다.") + supplement_lines("20200301"))
    ledger = build(fake_originals, [first, second])
    assert selective_benefit_on(ledger, "20200131", "자658")["rows"][0]["copay_rates"] == ["80"]
    assert selective_benefit_on(ledger, "20200201", "자658")["rows"][0]["copay_rates"] == ["50"]
    other = source("e3", "9001-9", "20200220", "20200301", 1, carried=second.carried)
    register(fake_originals, other, [row("자658", "경피적 대동맥판삽입", "50%", "2020-02-02")],
             ("부칙<제9001-5호, 2020.1.20.>", "이 고시는 2020년 2월 1일부터 시행한다.") + supplement_lines("20200301"))
    with pytest.raises(ValueError, match="누락 고시 행의 적용일"):
        read_source(Path("."), other)


def test_first_listing_after_its_stated_date_is_unknown_in_between(fake_originals):
    first = source("e1", "9001-1", "20191220", "20200101", 1)
    register(fake_originals, first, [row("자658", "경피적 대동맥판삽입", "80%", "2020-01-01")],
             supplement_lines("20200101"))
    second = source("e2", "9001-9", "20200220", "20200301", 2)
    register(fake_originals, second, [row("자658", "경피적 대동맥판삽입", "80%", "2020-01-01"),
                                      row("자700", "신설 행위", "50%", "2020-02-01", 3)], supplement_lines("20200301"))
    editions = [read_source(Path("."), item) for item in (first, second)]
    reviewed = {("9001-9", "applied_before_event", "annex2:selective|신설행위#자700")}
    ledger = ledger_from_json(**assemble(editions, reviewed))
    assert selective_benefit_on(ledger, "20200131", "자700")["state"] == NOT_LISTED
    assert selective_benefit_on(ledger, "20200215", "자700")["state"] == UNKNOWN_STATE
    assert selective_benefit_on(ledger, "20200301", "자700")["state"] == "선별급여"


def test_notice_date_and_supplement_chain_fail_closed(fake_originals):
    first = source("e1", "9001-1", "20191220", "20200101", 1)
    register(fake_originals, first, [row("자658", "경피적 대동맥판삽입", "80%", "2020-01-01")],
             supplement_lines("20200101"))
    with pytest.raises(ValueError, match="발령일"):
        read_source(Path("."), replace(first, issued="20191221"))
    second = source("e2", "9001-9", "20200220", "20200301", 1)
    register(fake_originals, second, [row("자658", "경피적 대동맥판삽입", "80%", "2020-01-01")],
             ("부칙<제9001-7호, 2020.2.1.>", "이 고시는 2020년 2월 1일부터 시행한다.") + supplement_lines("20200301"))
    editions = tuple(read_source(Path("."), item) for item in (first, second))
    with pytest.raises(ValueError, match="9001-7"):
        l1.check_chain(editions, missing={})
    l1.check_chain(editions, missing={"9001-7": "검토함"})


def test_delete_disposition_is_part_of_the_ledger_contract():
    data = json.loads(LEDGER.read_text(encoding="utf-8"))
    deleted = [event for edition in data["editions"] for event in edition["events"] if event.get("disposition")]
    assert {event["operation"] for event in deleted} == {"delete"}
    ledger = ledger_from_json(**data)
    ended = selective_benefit_on(ledger, "20241101", "누763가")["ended"]
    assert [(row["notice"], row["disposition"]) for row in ended] == [("2024-216", "비급여 전환")]
    event = deleted[0]
    edition = next(item for item in data["editions"] if event in item["events"])
    broken = dict(data, editions=[dict(edition, events=[dict(event, disposition=dict(event["disposition"], value="기타"))])
                                  if item is edition else item for item in data["editions"]])
    with pytest.raises(ValueError, match="disposition"):
        ledger_from_json(**broken)
    moved = dict(data, editions=[dict(item, events=[dict(other, disposition=event["disposition"])
                                                    if other["operation"] == "change" else other
                                                    for other in item["events"]]) for item in data["editions"]])
    with pytest.raises(ValueError, match="Disposition requires a delete event"):
        ledger_from_json(**moved)


def unconfirmed_editions(originals):
    first = source("e1", "9001-1", "20191220", "20200101", 2)
    register(originals, first, [row("자658", "경피적 대동맥판삽입", "80%", "2020-01-01"),
                                row("자700", "신설 행위", "50%", "2020-01-01", 3)], supplement_lines("20200101"))
    second = source("e2", "9001-9", "20200220", "20200301", 1)
    register(originals, second, [row("자658", "경피적 대동맥판삽입", "80%", "2020-01-01")],
             supplement_lines("20200301"))
    third = source("e3", "9001-20", "20200420", "20200501", 2)
    register(originals, third, [row("자658", "경피적 대동맥판삽입", "80%", "2020-01-01"),
                                row("자700", "신설 행위", "50%", "2020-05-01", 3)], supplement_lines("20200501"))
    editions = [read_source(Path("."), item) for item in (first, second, third)]
    reviewed = {("9001-9", "delete_without_text", "annex2:selective|신설행위#자700")}
    return ledger_from_json(**assemble(editions, reviewed)), reviewed


def test_unconfirmed_delete_is_unknown_until_the_next_listing(fake_originals):
    ledger, reviewed = unconfirmed_editions(fake_originals)
    assert selective_benefit_on(ledger, "20200229", "자700", reviewed)["state"] == "선별급여"
    assert selective_benefit_on(ledger, "20200301", "자700", reviewed) == dict(
        state=UNKNOWN_STATE, code="자700", rows=[], ended=[])
    assert selective_benefit_on(ledger, "20200430", "자700", reviewed)["state"] == UNKNOWN_STATE
    assert selective_benefit_on(ledger, "20200501", "자700", reviewed)["state"] == "선별급여"
    assert selective_benefit_on(ledger, "20200301", "자658", reviewed)["state"] == "선별급여"
    assert selective_benefit_on(ledger, "20200301", "자700", set())["state"] == NOT_LISTED


def test_delete_confirmed_by_notice_text_stays_not_listed(fake_originals):
    ledger = build(fake_originals, three_editions(fake_originals))
    assert selective_benefit_on(ledger, "20200501", "자658")["state"] == NOT_LISTED
    assert selective_benefit_on(ledger, "20200501", "자658", set())["state"] == NOT_LISTED


def amendment_lines(effective, *directives):
    return (("「선별급여 지정 및 실시 등에 관한 기준」 일부를 다음과 같이 개정한다.",) + directives
            + supplement_lines(effective))


def text_checked_editions(originals, extra_rows=(), directives=()):
    originals[0].setdefault("stated:fl-e21", [ListTable("selective", "1. 선별급여 가. 행위", "amendment-1", 1,
                                                        (row("자700", "신설 행위", "50%", "2020-03-01", 3),))])
    first = source("e1", "9001-1", "20191220", "20200101", 1, amendment=(1,))
    register(originals, first, [row("자658", "경피적 대동맥판삽입", "80%", "2020-01-01")],
             amendment_lines("20200101"))
    second = source("e2", "9001-9", "20200220", "20200301", 2 + len(extra_rows), amendment=(1,))
    register(originals, second, [row("자658", "경피적 대동맥판삽입", "80%", "2020-01-01"),
                                 row("자700", "신설 행위", "50%", "2020-03-01", 3)] + list(extra_rows),
             amendment_lines("20200301", "[별표2] 1. 행위 ‘경피적 대동맥판삽입’란 다음에 ‘신설 행위’란을 다음과 같이 신설한다.",
                             *directives))
    editions = [read_source(Path("."), item) for item in (first, second)]
    return editions, assemble(editions)["editions"]


def test_events_match_their_own_amendment_text(fake_originals):
    editions, records = text_checked_editions(fake_originals)
    assert l1.text_check(editions, records, {}) == []


def test_event_outside_amendment_text_needs_a_pinned_reason(fake_originals):
    editions, records = text_checked_editions(fake_originals, [row("자800", "다른 행위", "50%", "2020-03-01", 4)])
    with pytest.raises(ValueError, match="개정문과 다른 사건"):
        l1.text_check(editions, records, {})
    pin = {("9001-9", "event_outside_text", "annex2:selective|다른행위#자800"): "통합 별표에만 있는 행",
           ("9001-9", "value_unstated", "annex2:selective|다른행위#자800@applied_from=20200301"): "통합 별표의 값",
           ("9001-9", "value_unstated", "annex2:selective|다른행위#자800@copay=50"): "통합 별표의 값"}
    assert [(item["kind"], item["key"]) for item in l1.text_check(editions, records, pin)] == [
        ("event_outside_text", "annex2:selective|다른행위#자800"),
        ("value_unstated", "annex2:selective|다른행위#자800@applied_from=20200301"),
        ("value_unstated", "annex2:selective|다른행위#자800@copay=50")]
    orphan = dict(pin) | {("9001-9", "text_without_event", "없는 행위"): "검토 사유"}
    with pytest.raises(ValueError, match="개정문과 다른 사건"):
        l1.text_check(editions, records, orphan)


def test_amendment_name_without_event_needs_a_pinned_reason(fake_originals):
    editions, records = text_checked_editions(
        fake_originals, directives=("[별표2] 1. 행위 ‘없는 행위’란을 삭제한다.",))
    with pytest.raises(ValueError, match="개정문과 다른 사건"):
        l1.text_check(editions, records, {})
    pin = {("9001-9", "text_without_event", "없는행위"): "이미 빠진 행"}
    assert [item["kind"] for item in l1.text_check(editions, records, pin)] == ["text_without_event"]


def test_edition_without_amendment_text_fails_the_check(fake_originals):
    first = source("e1", "9001-1", "20191220", "20200101", 1)
    register(fake_originals, first, [row("자658", "경피적 대동맥판삽입", "80%", "2020-01-01")],
             supplement_lines("20200101"))
    second = source("e2", "9001-9", "20200220", "20200301", 1)
    register(fake_originals, second, [row("자658", "경피적 대동맥판삽입", "80%", "2020-01-01")],
             supplement_lines("20200301"))
    editions = [read_source(Path("."), item) for item in (first, second)]
    with pytest.raises(ValueError, match="개정문과 다른 사건"):
        l1.text_check(editions, assemble(editions)["editions"], {})


def test_own_amendment_edition_without_list_adds_no_events(fake_originals, monkeypatch):
    first = source("e1", "9001-1", "20191220", "20200101", 1)
    register(fake_originals, first, [row("자658", "경피적 대동맥판삽입", "80%", "2020-01-01")],
             supplement_lines("20200101"))
    second = Source("e2", "9001-9", "20200220", "20200301", 0, (Attachment(1, "e21", DIGEST, "notice"),),
                    amendment=(1,), own=OwnAmendment(1))
    fake_originals[1]["fl-e21"] = ("2020년 2월 20일 보건복지부장관",) + supplement_lines("20200301")
    monkeypatch.setattr(l1, "amendment_tables", lambda path, expected, specs: ())
    edition = read_source(Path("."), second)
    assert edition.rows == {} and not edition.tables
    data = assemble([read_source(Path("."), first), edition])
    assert data["editions"][1]["events"] == []
    with pytest.raises(ValueError, match="목록 별표가 없습니다"):
        read_source(Path("."), replace(second, own=None))


def test_board_attachments_point_to_the_mohw_board():
    attachment = Attachment(302, "2", DIGEST, "text", board="1491719")
    assert attachment.filename == "mohw-1491719-2"
    assert attachment.url == "https://www.mohw.go.kr/boardDownload.es?bid=0026&list_no=1491719&seq=2"
    assert Attachment(1, "81739647", DIGEST, "notice").filename == "fl-81739647"
    edition = Source("mohw-1491719", "2026-179", "20260828", "20260901", 411, (attachment,), board="1491719")
    assert edition.url == "https://www.mohw.go.kr/board.es?mid=a10409020000&bid=0026&act=view&list_no=1491719"


HEAD = (("항목", 1), ("분류", 2), ("분류번호", 1), ("분류명", 1), ("본인부담률", 1), ("적용일", 1), ("평가주기", 1),
        ("평가완료차수", 1), ("최초시행일", 1), ("비고", 1))


def grid(*rows):
    cells, column = [], 0
    for text, span in HEAD:
        cells.append(dict(row=0, col=column, rowSpan=1 if span == 2 else 2, colSpan=span, text=text))
        column += span
    cells += [dict(row=1, col=1, rowSpan=1, colSpan=1, text="(장)"), dict(row=1, col=2, rowSpan=1, colSpan=1, text="(절)")]
    for number, texts in enumerate(rows, 2):
        cells += [dict(row=number, col=index, rowSpan=1, colSpan=1, text=text) for index, text in enumerate(texts)]
    return dict(rows=2 + len(rows), cols=11, cells=cells)


def list_row(code, item, note=""):
    return (item, "제2장", "검체검사료", code, item, "50%", "2026-09-01", "5년", "", "2026-09-01", note)


def plain_table():
    return dict(rows=1, cols=1, cells=[dict(row=0, col=0, rowSpan=1, colSpan=1, text="구분")])


def test_row_marked_deleted_in_its_note_is_skipped():
    payload = dict(tableCount=1, tables=[grid(list_row("누490라", "비타민"), list_row("누491", "삭제된 검사", "삭제"))])
    (table,) = list_tables(payload, "annex2_2_2026", "annex")
    assert [item.code for item in table.rows] == ["누490라"]


def test_full_text_layout_reads_only_the_reviewed_window():
    tables = [plain_table() for _ in range(13)] + [grid(list_row("누490라", "비타민"))]
    (table,) = list_tables(dict(tableCount=14, tables=tables), "full_annex2_2_2026", "full")
    assert table.table == "table-14" and [item.code for item in table.rows] == ["누490라"]
    shifted = [grid(list_row("누490라", "비타민"))] + tables[1:]
    with pytest.raises(ValueError, match="고시 전문의 표 구성"):
        list_tables(dict(tableCount=14, tables=shifted), "full_annex2_2_2026", "full")
    with pytest.raises(ValueError, match="고시 전문의 표 구성"):
        list_tables(dict(tableCount=13, tables=tables[1:]), "full_annex2_2_2026", "full")


def test_unquoted_instruction_names_are_checked(fake_originals):
    editions, records = text_checked_editions(fake_originals, directives=("별표2 1. 행위 없는 행위를 삭제한다.",))
    with pytest.raises(ValueError, match="개정문과 다른 사건"):
        l1.text_check(editions, records, {})
    pin = {("9001-9", "text_without_event", "없는행위"): "이미 빠진 행"}
    assert [item["key"] for item in l1.text_check(editions, records, pin)] == ["없는행위"]


def test_instruction_without_a_row_name_needs_a_pinned_reason(fake_originals):
    editions, records = text_checked_editions(fake_originals, directives=("별표2 제1호 가목을 다음과 같이 한다.",))
    with pytest.raises(ValueError, match="개정문과 다른 사건"):
        l1.text_check(editions, records, {})
    pin = {("9001-9", "instruction_unread", "별표2제1호가목을다음과같이한다"): "목 전체를 다시 정함"}
    assert [item["kind"] for item in l1.text_check(editions, records, pin)] == ["instruction_unread"]


CORRECTED = "annex2:selective|경피적대동맥판삽입#자658"


def corrected_editions(originals, corrected="20200301"):
    first = source("e1", "9001-1", "20191220", "20200101", 1)
    register(originals, first, [row("자658", "경피적 대동맥판삽입", "80%", "2020-01-01")], supplement_lines("20200101"))
    second = source("e2", "9001-9", "20200220", "20200301", 1, amendment=(1,),
                    corrections=(FieldCorrection(CORRECTED, "applied_from", "20200101", corrected),))
    register(originals, second, [row("자658", "경피적 대동맥판삽입", "90%", "2020-01-01")], supplement_lines("20200301"))
    stated(originals, second, row("자658", "경피적 대동맥판 삽입", "90%", "2020-03-01", table="amendment-1"))
    third = source("e3", "9001-20", "20200420", "20200501", 1)
    register(originals, third, [row("자658", "경피적 대동맥판삽입", "90%", "2020-01-01")], supplement_lines("20200501"))
    fourth = source("e4", "9001-30", "20200520", "20200601", 1)
    register(originals, fourth, [row("자658", "경피적 대동맥판삽입", "90%", "2020-03-01")], supplement_lines("20200601"))
    return l1.apply_corrections(tuple(read_source(Path("."), item) for item in (first, second, third, fourth)))


def test_amendment_value_corrects_one_field_without_replacing_the_row(fake_originals):
    records, exceptions = l1.derive(corrected_editions(fake_originals))
    operations = [[event["operation"] for event in record["events"]] for record in records]
    assert operations == [["baseline"], ["change"], [], []]
    patch = {field["name"]: field for field in records[1]["events"][0]["patch"]}
    assert (patch["applied_from"]["value"], patch["applied_from"]["evidence"]["table"]) == ("20200301", "amendment-1")
    assert patch["copay_rate"]["value"] == "90"
    assert {("9001-9", "amendment_corrected", CORRECTED), ("9001-20", "annex_value_overridden", CORRECTED)} <= exceptions
    assert not any(notice == "9001-30" for notice, _, _ in exceptions)


def test_correction_must_match_the_amendment_and_the_printed_value(fake_originals):
    with pytest.raises(ValueError, match="개정문의 값이 검토한 값과 다릅니다"):
        corrected_editions(fake_originals, "20200401")
    editions = corrected_editions(fake_originals)
    wrong = replace(editions[1].source, corrections=(FieldCorrection(CORRECTED, "applied_from", "20191201", "20200301"),))
    with pytest.raises(ValueError, match="고칠 행을 확인할 수 없습니다"):
        l1.apply_corrections((editions[0], replace(editions[1], source=wrong)))


def test_values_stated_in_amendment_tables_are_compared(fake_originals):
    fake_originals[0]["stated:fl-e21"] = [ListTable("selective", "1. 선별급여 가. 행위", "amendment-1", 1,
                                                    (row("자700", "신설 행위", "50%", "2020-03-01", 3),))]
    editions, records = text_checked_editions(fake_originals)
    assert l1.text_check(editions, records, {}) == []
    fake_originals[0]["stated:fl-e21"] = [ListTable("selective", "1. 선별급여 가. 행위", "amendment-1", 1,
                                                    (row("자700", "신설 행위", "80%", "2020-03-01", 3),))]
    editions, records = text_checked_editions(fake_originals)
    with pytest.raises(ValueError, match="개정문과 다른 사건"):
        l1.text_check(editions, records, {})
    pin = {("9001-9", "value_differs", "annex2:selective|신설행위#자700@copay=50"): "개정문 표의 오기"}
    assert [item["key"] for item in l1.text_check(editions, records, pin)] == ["annex2:selective|신설행위#자700@copay=50"]
    with pytest.raises(ValueError, match="개정문과 다른 사건"):
        l1.text_check(editions, records, {("9001-9", "value_differs", "annex2:selective|신설행위#자700@copay"): "옛 형식"})


def test_values_stated_in_instruction_prose_are_compared(fake_originals):
    same = "[별표2] 1. 행위 ‘신설 행위’의 적용일란 중 ‘2020-01-01’을 ‘2020-03-01’로 한다."
    editions, records = text_checked_editions(fake_originals, directives=(same,))
    assert l1.text_check(editions, records, {}) == []
    editions, records = text_checked_editions(fake_originals, directives=(same.replace("2020-03-01", "2020-04-01"),))
    with pytest.raises(ValueError, match="개정문과 다른 사건"):
        l1.text_check(editions, records, {})
    pin = {("9001-9", "value_differs", "annex2:selective|신설행위#자700@applied_from=20200301"): "별표가 종전 값을 실음"}
    assert [item["kind"] for item in l1.text_check(editions, records, pin)] == ["value_differs"]


def test_elided_rows_are_skipped_only_in_amendment_tables():
    table = grid(list_row("누490라", "비타민"))
    table["cells"].append(dict(row=3, col=0, rowSpan=1, colSpan=11, text="⦙"))
    table["rows"] = 4
    found = table_rows(table, "selective", "1. 선별급여 가. 행위", "amendment-1", elided=True)
    assert [item.code for item in found.rows] == ["누490라"]
    with pytest.raises(ValueError, match="알 수 없는 분류번호"):
        list_tables(dict(tableCount=1, tables=[table]), "annex2_2_2026", "annex")


def noted_field(data):
    return next((edition, event, field) for edition in data["editions"] for event in edition["events"]
                for field in event.get("patch", []) if field.get("note"))


def test_field_note_is_part_of_the_ledger_contract():
    data = json.loads(LEDGER.read_text(encoding="utf-8"))
    edition, event, field = noted_field(data)
    assert (edition["notice"], event["key"]["value"], field["name"], field["value"]) == (
        "2021-157", "250125", "applied_from", "20190801")
    notices = {item["id"]: item["notice"] for item in data["editions"]}
    cited = [notices[locator["edition_id"]] for locator in field["note"]["evidence"]]
    assert cited[:3] == ["2018-293", "2020-172", "2022-20"] and cited[-1] == "2024-221" and len(cited) == 68
    ledger = ledger_from_json(**data)
    assert selective_benefit_on(ledger, "20220131", "250125")["rows"][0]["remarks"] == [field["note"]["text"]]
    assert selective_benefit_on(ledger, "20220201", "250125")["rows"][0]["remarks"] == []
    original = field["note"]
    field["note"] = dict(original, evidence=[dict(original["evidence"][0], sha256="0" * 64)])
    with pytest.raises(ValueError, match="Unresolved field note evidence"):
        ledger_from_json(**data).replay("20220131")
    field["note"] = dict(original, evidence=[])
    with pytest.raises(ValueError, match="distinct evidence"):
        ledger_from_json(**data)
    del field["note"]
    assert all(not row["remarks"] for row in selective_benefit_on(ledger_from_json(**data), "20220131", "250125")["rows"])


def fielded_row(code, item, number=3, **texts):
    fields = tuple(sorted((name, Cell(text, number, column))
                          for column, (name, text) in enumerate((("item", item), ("code", code), *texts.items()), 1)))
    return ListRow("selective", "1. 선별급여 가. 행위", "amendment-1", number, "procedure", normalized_code(code), code,
                   item.replace(" ", ""), fields)


def stated_rows(originals, *rows):
    originals[0]["stated:fl-e21"] = [ListTable("selective", "1. 선별급여 가. 행위", "amendment-1", 1, rows)]


def new_event(records, code):
    return next(event for event in records[1]["events"] if event["key"]["value"] == code)


def test_changed_value_the_amendment_does_not_state_is_pinned_with_its_value(fake_originals):
    stated_rows(fake_originals, fielded_row("자700", "신설 행위", applied_from="2020-03-01"))
    editions, records = text_checked_editions(fake_originals)
    with pytest.raises(ValueError, match="개정문과 다른 사건"):
        l1.text_check(editions, records, {})
    key = "annex2:selective|신설행위#자700@copay=50"
    pin = {("9001-9", "value_unstated", key): "별표에만 적힌 본인부담률"}
    assert [item["key"] for item in l1.text_check(editions, records, pin)] == [key]
    patch = next(field for field in new_event(records, "자700")["patch"] if field["name"] == "copay_rate")
    patch["value"] = "80"
    with pytest.raises(ValueError, match="개정문과 다른 사건"):
        l1.text_check(editions, records, pin)


def test_a_dropped_note_the_amendment_states_fails_the_check(fake_originals):
    stated_rows(fake_originals, fielded_row("자700", "신설 행위", copay="50%", applied_from="2020-03-01", note="기준"))
    editions, records = text_checked_editions(fake_originals)
    with pytest.raises(ValueError, match="annex2:selective\\|신설행위#자700@note="):
        l1.text_check(editions, records, {})


def test_column_only_amendment_table_states_values_for_the_named_row(fake_originals):
    head = [dict(row=0, col=0, rowSpan=1, colSpan=1, text="본인부담률"), dict(row=0, col=1, rowSpan=1, colSpan=1, text="적용일")]
    body = [dict(row=1, col=0, rowSpan=1, colSpan=1, text="50%"), dict(row=1, col=1, rowSpan=1, colSpan=1, text="2020-03-01")]
    table = column_rows(dict(rows=2, cols=2, cells=head + body), "amendment-1")
    assert [(row.level, dict(row.fields)["applied_from"].text) for row in table.rows] == [("column", "2020-03-01")]
    with pytest.raises(ValueError, match="칸 표"):
        column_rows(dict(rows=3, cols=2, cells=head + body + [dict(row=2, col=0, rowSpan=1, colSpan=2, text="")]), "x")
    directive = "[별표2] 제1호가목의 ‘신설 행위’의 본인부담률란 및 적용일란을 다음과 같이 한다."
    fake_originals[0]["stated:fl-e21"] = [table]
    editions, records = text_checked_editions(fake_originals, directives=(directive,))
    assert l1.text_check(editions, records, {}) == []
    fake_originals[0]["stated:fl-e21"] = [column_rows(dict(rows=2, cols=2, cells=head + [
        dict(body[0], text="80%"), body[1]]), "amendment-1")]
    editions, records = text_checked_editions(fake_originals, directives=(directive,))
    with pytest.raises(ValueError, match="자700@copay=50"):
        l1.text_check(editions, records, {})


HWPX_HEAD = "http://www.hancom.co.kr/hwpml/2011/head"
HWPX_PARAGRAPH = "http://www.hancom.co.kr/hwpml/2011/paragraph"


def hwpx_file(path, rows, borders):
    fills = "".join(
        f'<hh:borderFill id="{index}"><hh:leftBorder type="SOLID"/><hh:rightBorder type="SOLID"/>'
        f'<hh:topBorder type="{top}"/><hh:bottomBorder type="{bottom}"/></hh:borderFill>'
        for index, (top, bottom) in enumerate((("SOLID", "SOLID"), ("SOLID", "NONE"), ("NONE", "SOLID")), 1))
    cells = "".join(
        "<hp:tr>" + "".join(
            f'<hp:tc borderFillIDRef="{borders.get((number, column), 1)}"><hp:subList><hp:p><hp:run><hp:t>{text}</hp:t>'
            f'</hp:run></hp:p></hp:subList><hp:cellAddr colAddr="{column}" rowAddr="{number}"/></hp:tc>'
            for column, text in row if text is not None) + "</hp:tr>"
        for number, row in enumerate(rows))
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr("Contents/header.xml", f'<hh:head xmlns:hh="{HWPX_HEAD}">{fills}</hh:head>')
        archive.writestr("Contents/section0.xml", f'<hs:sec xmlns:hs="x" xmlns:hp="{HWPX_PARAGRAPH}"><hp:p><hp:run>'
                                                  f'<hp:tbl>{cells}</hp:tbl></hp:run></hp:p></hs:sec>')
    return sha256(path.read_bytes()).hexdigest()


def holter_payload():
    header = ["항목", "분류(장,절)", None, "분류번호", "분류명", "본인부담률", "적용일", "평가주기", "평가완료차수", "최초시행일", "비고"]
    first = ["홀터기록", "제2장", "기능 검사료", "나725다(2)나)", "홀터기록-48시간 초과", "80%", "2022-02-01", "3년", "",
             "2022-02-01", "기준"]
    second = ["", "", "", "나725다(2)다)", "홀터기록-7일 초과", "", "", "", "", "", ""]
    rows = [list(enumerate(header)), list(enumerate(first)), list(enumerate(second))]
    cells = [dict(row=number, col=column, rowSpan=1, colSpan=2 if (number, column) == (0, 1) else 1, text=text)
             for number, row in enumerate(rows) for column, text in row if text is not None]
    return rows, dict(tableCount=1, tables=[dict(rows=3, cols=11, cells=cells)])


def test_row_merged_by_hidden_borders_is_read_as_drawn(tmp_path, monkeypatch):
    rows, payload = holter_payload()
    merged = (0, 1, 2, 5, 6, 7, 8, 9, 10)
    borders = {(1, column): 2 for column in merged} | {(2, column): 3 for column in merged}
    digest = hwpx_file(tmp_path / "amendment", rows, borders)
    monkeypatch.setattr(parsing, "_rhwp_json", lambda path, mode: deepcopy(payload))
    (table,), unread = stated_tables(tmp_path / "amendment", digest)
    fields = {row.code: {name: cell.text for name, cell in row.fields} for row in table.rows}
    assert unread == () and fields["나725다(2)다)"]["copay"] == "80%"
    assert {name: fields["나725다(2)다)"][name] for name in ("item", "applied_from", "evaluation_cycle", "note")} == {
        "item": "홀터기록", "applied_from": "2022-02-01", "evaluation_cycle": "3년", "note": "기준"}
    assert fields["나725다(2)다)"]["code_name"] == "홀터기록-7일 초과"
    solid = hwpx_file(tmp_path / "drawn", rows, {})
    (table,), _ = stated_tables(tmp_path / "drawn", solid)
    assert {name: cell.text for name, cell in table.rows[1].fields}["copay"] == ""
    rows[2][4] = (4, "다른 이름")
    changed = hwpx_file(tmp_path / "changed", rows, borders)
    with pytest.raises(ValueError, match="표의 테두리 정보와 표 내용이 맞지 않습니다"):
        stated_tables(tmp_path / "changed", changed)


def test_trailing_footnote_marks_do_not_change_item_or_cycle():
    texts = ("자궁목 페서리 삽입술주8)", "제9장", "처치 및 수술료", "자428-2", "자궁목 페서리 삽입술", "추후결정주8)",
             "2026-02-01", "추후 결정주8)", "1", "2020-08-01", "기준")
    (found,) = table_rows(grid(texts), "selective", "1. 선별급여 가. 행위", "annex").rows
    fields = {name: cell.text for name, cell in found.fields}
    assert (found.item, fields["evaluation_cycle"]) == ("자궁목페서리삽입술", "추후 결정")
    assert table_rows(grid(list_row("나598-1", "패널검사주)")), "selective", "", "annex").rows[0].item == "패널검사주)"


def corrected_cycle_editions(originals, monkeypatch):
    def cycle_row(cycle):
        return fielded_row("자700", "신설 행위", 2, copay="50%", applied_from="2020-01-01", evaluation_cycle=cycle)
    first = source("e1", "9001-1", "20191220", "20200101", 1)
    register(originals, first, [cycle_row("2년")], supplement_lines("20200101"))
    correction = FieldCorrection("annex2:selective|신설행위#자700", "evaluation_cycle", "2년", None,
                                 "신설항목의평가주기(2년)오기삭제")
    second = Source("e2", "9001-9", "20200220", "20200301", 0, (Attachment(1, "e21", DIGEST, "notice"),),
                    amendment=(1,), own=OwnAmendment(1), corrections=(correction,))
    originals[1]["fl-e21"] = (("2020년 2월 20일 보건복지부장관", "정정 후 신설 행위", "신설 항목의 평가주기(2년) 오기 삭제")
                              + supplement_lines("20200301"))
    third = source("e3", "9001-20", "20200420", "20200501", 1)
    register(originals, third, [cycle_row("2년")], supplement_lines("20200501"))
    monkeypatch.setattr(l1, "amendment_tables", lambda path, expected, specs: ())
    return l1.apply_corrections(tuple(read_source(Path("."), item) for item in (first, second, third)))


def test_correction_without_a_stated_row_removes_the_field_and_overrides_later_annexes(fake_originals, monkeypatch):
    editions = corrected_cycle_editions(fake_originals, monkeypatch)
    records, exceptions = l1.derive(editions)
    (event,) = records[1]["events"]
    assert event["operation"] == "change" and [(field["name"], field["value"]) for field in event["patch"]] == [
        ("evaluation_cycle", None)]
    assert (event["evidence"]["attachment"], event["evidence"]["table"], event["evidence"]["row"]) == (1, "text", 3)
    assert records[2]["events"] == []
    assert ("9001-20", "annex_value_overridden", "annex2:selective|신설행위#자700") in exceptions
    ledger = ledger_from_json(**assemble(editions, None))
    found = [field for row in ledger.replay("20200601") for field in row.assignments if field.name == "evaluation_cycle"]
    assert [field.value for field in found] == [None]
    pins = {("9001-9", "instruction_missing", ""): "정정 대비표", ("9001-20", "amendment_missing", ""): "별표만 있음"}
    assert [item["kind"] for item in l1.text_check(editions, records, pins)] == ["amendment_missing", "instruction_missing"]


def test_delete_disposition_cites_the_sentence_that_moves_the_row(fake_originals):
    items = three_editions(fake_originals)
    moved = Delisting(2, "경피적대동맥판삽입은선별급여에서급여로전환되어목록삭제", "비급여 전환", (("procedure", "자658"),),
                      (2, "제3호가목에‘경피적대동맥판삽입’"))
    items[2] = replace(items[2], delistings=(moved,))
    fake_originals[1]["fl-e3r"] = ("나. 경피적 대동맥판삽입은 선별급여에서 급여로 전환되어 목록 삭제",
                                   "[별표2] 제3호가목에 ‘경피적 대동맥판삽입’을 다음과 같이 신설한다.")
    data = assemble([read_source(Path("."), item) for item in items])
    (event,) = [event for event in data["editions"][2]["events"] if event["operation"] == "delete"]
    assert (event["evidence"]["row"], event["disposition"]["value"], event["disposition"]["evidence"]["row"]) == (
        1, "비급여 전환", 2)
    fake_originals[1]["fl-e3r"] = fake_originals[1]["fl-e3r"][:1]
    with pytest.raises(ValueError, match="고시 문서에서 검토한 문구"):
        read_source(Path("."), items[2])


def test_tracked_ledger_rewrite_deletes_and_moved_rows_cite_notice_text():
    data = json.loads(LEDGER.read_text(encoding="utf-8"))
    deletes = {edition["notice"]: [event for event in edition["events"] if event["operation"] == "delete"]
               for edition in data["editions"]}
    assert {event["evidence"]["table"] for event in deletes["2021-157"]} == {"text"}
    assert len(deletes["2021-157"]) == 150
    moved = [(notice, event["key"]["value"]) for notice in ("2024-69", "2024-197", "2026-44", "2026-73")
             for event in deletes[notice]
             if event.get("disposition", {}).get("value") == "비급여 전환"
             and event["disposition"]["evidence"] != event["evidence"]]
    assert sorted(moved) == sorted([("2024-69", "누400나"), ("2024-69", "누400다"), ("2024-69", "누400라"),
                                    ("2024-197", "누000라"), ("2026-44", "누100거"), ("2026-44", "누743가"),
                                    ("2026-73", "자661-1"), ("2026-73", "250188"), ("2026-73", "250185")])


def test_tracked_ledger_scope_and_stale_base_pins_name_their_sources():
    data = json.loads(LEDGER.read_text(encoding="utf-8"))
    assert "MOHW notice board" in data["scope"]
    stale = {key: reason for key, reason in l1.TEXT_DIFFERENCES.items() if key[0] == "2021-187" and "나706" in reason}
    assert len(stale) == 3
    assert all("flSeq=104423083" in reason and "1488062" in reason and "현행" in reason for reason in stale.values())


def holter_editions(originals):
    first = source("e1", "9001-1", "20220107", "20220201", 2)
    register(originals, first, [row("나725다(2)나)", "심전도 검사-심전도 감시-홀터기록", "80%", "2022-02-01"),
                                row("나725다(2)다)", "", "", "", 3)], supplement_lines("20220201"))
    return [read_source(Path("."), first)]


def test_listed_row_without_item_or_rate_fails_unless_pinned(fake_originals):
    ledger = ledger_from_json(**assemble(holter_editions(fake_originals)))
    with pytest.raises(ValueError, match="항목명이나 본인부담률이 빈 등재 행"):
        verify.incomplete_rows(ledger, {})
    key = "annex2:selective|#나725다(2)다)"
    pins = {("9001-1", "item_missing", key): "항목 칸이 위 행과 병합되어 비어 있음.",
            ("9001-1", "rate_missing", key): "본인부담률 칸이 위 행과 병합되어 비어 있음."}
    found = verify.incomplete_rows(ledger, pins)
    segments = [["20220201", ledger.covered_until]]
    assert [(row["kind"], row["segments"]) for row in found] == [("item_missing", segments),
                                                                 ("rate_missing", segments)]
    with pytest.raises(ValueError, match="사유 없음"):
        verify.incomplete_rows(ledger, {**pins, ("9001-1", "rate_missing", key): " "})
    with pytest.raises(ValueError, match="남은 검토"):
        verify.incomplete_rows(ledger, {**pins, ("9001-1", "item_missing", "annex2:selective|#나725다(2)나)"): "사유"})
    assert verify.incomplete_rows(ledger, {**pins, ("9002-1", "item_missing", key): "다른 판"}) == found


def test_tracked_ledger_has_no_blank_listed_rows():
    ledger = ledger_from_json(**json.loads(LEDGER.read_text(encoding="utf-8")))
    assert verify.incomplete_rows(ledger) == []


def test_tracked_rows_split_by_a_page_break_take_the_item_their_amendment_names():
    ledger = ledger_from_json(**json.loads(LEDGER.read_text(encoding="utf-8")))
    item = "경피적 대동맥판삽입-필터형 뇌색전방어기구를 이용한 경우"
    for code in ("250650", "250651"):
        assert selective_benefit_on(ledger, "20250131", code)["state"] == NOT_LISTED
        for day in ("20250201", "20250430", "20250501"):
            assert [(row["item"], row["copay_rates"]) for row in selective_benefit_on(ledger, day, code)["rows"]] == [
                (item, ["80"])]
    data = json.loads(LEDGER.read_text(encoding="utf-8"))
    events = [(edition["notice"], event["operation"], sorted(field["name"] for field in event.get("patch", [])))
              for edition in data["editions"] for event in edition["events"] if event["key"]["value"] == "250650"]
    assert [event[:2] for event in events] == [("2025-22", "new"), ("2025-76", "change")]
    assert events[1][2] == ["chapter", "section"]


def test_correction_notice_takes_effect_on_its_own_supplement_date():
    ledger = ledger_from_json(**json.loads(LEDGER.read_text(encoding="utf-8")))
    notes = {day: [(row["note"], row["notice"]) for row in selective_benefit_on(ledger, day, "누323나")["rows"]]
             for day in ("20230101", "20230118", "20230119")}
    assert notes == {"20230101": [(None, "2022-273")], "20230118": [(None, "2022-273")],
                     "20230119": [("기준", "2023-12")]}


def unsourced_editions(originals):
    first = source("e1", "9001-1", "20191220", "20200101", 1)
    register(originals, first, [row("자658", "경피적 대동맥판삽입", "80%", "2020-01-01")], supplement_lines("20200101"))
    second = source("e2", "9001-9", "20200220", "20200301", 2)
    register(originals, second, [row("자658", "경피적 대동맥판삽입", "80%", "2020-01-01"),
                                 row("자658", "다른 항목", "50%", "2019-12-01", 3)], supplement_lines("20200301"))
    return [read_source(Path("."), item) for item in (first, second)]


def test_row_without_an_amending_notice_is_unknown_before_its_first_listing(fake_originals):
    reviewed = set()
    listings = (UnsourcedListing("annex2:selective|다른항목#자658", "9001-9", "printed_code", (),
                                    "이 행을 신설한 개정 고시를 찾지 못했다."),)
    plain = ledger_from_json(**assemble(unsourced_editions(fake_originals), reviewed, ()))
    assert [row["item"] for row in selective_benefit_on(plain, "20200215", "자658", reviewed, ())["rows"]] == [
        "경피적 대동맥판삽입"]
    ledger = ledger_from_json(**assemble(unsourced_editions(fake_originals), reviewed, listings))
    before = selective_benefit_on(ledger, "20200215", "자658", reviewed, listings)
    assert before["state"] == f"선별급여 · {UNKNOWN_STATE}"
    assert [(row["item"], row["state"], row["copay_rates"], row["remarks"]) for row in before["rows"]] == [
        ("경피적 대동맥판삽입", "선별급여", ["80"], []),
        ("다른 항목", UNKNOWN_STATE, [], ["이 행을 신설한 개정 고시를 찾지 못했다."])]
    after = selective_benefit_on(ledger, "20200301", "자658", reviewed, listings)
    assert after["state"] == "선별급여"
    assert [row["remarks"] for row in after["rows"]] == [[], ["이 행을 신설한 개정 고시를 찾지 못했다."]]
    with pytest.raises(ValueError, match="처음 실리지"):
        assemble(unsourced_editions(fake_originals), reviewed,
                 (UnsourcedListing("annex2:selective|경피적대동맥판삽입#자658", "9001-9", "printed_code", (), "사유"),))


def test_tracked_unsourced_row_is_unknown_before_its_first_listing():
    ledger = ledger_from_json(**json.loads(LEDGER.read_text(encoding="utf-8")))
    before = selective_benefit_on(ledger, "20220228", "250010")
    on = selective_benefit_on(ledger, "20220301", "250010")
    assert [row["state"] for row in before["rows"]] == ["선별급여", UNKNOWN_STATE]
    assert [row["state"] for row in on["rows"]] == ["선별급여", "선별급여"]
    assert all("찾지 못했다" in row["remarks"][0] for row in (before["rows"][1], on["rows"][1]))


def note_correction_editions(originals, monkeypatch):
    key = "annex2:selective|신설행위#자700"

    def note_row(note, table="table-1"):
        return replace(fielded_row("자700", "신설 행위", 2, copay="50%", applied_from="2020-01-01", note=note),
                       table=table)
    first = source("e1", "9001-1", "20191220", "20200101", 1, amendment=(1,),
                   corrections=(FieldCorrection(key, "note", "기준", None),))
    register(originals, first, [note_row("기준")], supplement_lines("20200101"))
    stated(originals, first, note_row("", "amendment-1"))
    second = source("e2", "9001-5", "20200120", "20200201", 1)
    register(originals, second, [note_row("기준")], supplement_lines("20200201"))
    third = Source("e3", "9001-9", "20200215", "20200215", 0, (Attachment(1, "e31", DIGEST, "notice"),),
                   amendment=(1,), own=OwnAmendment(1),
                   corrections=(FieldCorrection(key, "note", None, "기준", "비고란누락에따른정정"),))
    originals[1]["fl-e31"] = (("2020년 2월 15일 보건복지부장관", "정정 후 신설 행위", "비고란 누락에 따른 정정",
                               "부      칙", "이 고시는 발령한 날부터 시행한다."))
    fourth = source("e4", "9001-20", "20200220", "20200301", 1)
    register(originals, fourth, [note_row("기준")], supplement_lines("20200301"))
    monkeypatch.setattr(l1, "amendment_tables", lambda path, expected, specs: ())
    return l1.apply_corrections(tuple(read_source(Path("."), item) for item in (first, second, third, fourth)))


def test_blank_stated_cell_corrects_until_the_correction_notice_date(fake_originals, monkeypatch):
    editions = note_correction_editions(fake_originals, monkeypatch)
    ledger = ledger_from_json(**assemble(editions, None))
    notes = {day: [row["note"] for row in selective_benefit_on(ledger, day, "자700", set(), ())["rows"]]
             for day in ("20200101", "20200201", "20200214", "20200215", "20200301")}
    assert notes == {"20200101": [None], "20200201": [None], "20200214": [None], "20200215": ["기준"],
                     "20200301": ["기준"]}


def blank_item_editions(originals):
    key = "annex2:selective|#자700"
    quote = "‘경피적대동맥판삽입’란의하단에"
    first = source("e1", "9001-1", "20191220", "20200101", 1)
    register(originals, first, [row("자658", "경피적 대동맥판삽입", "80%", "2020-01-01")], supplement_lines("20200101"))
    second = source("e2", "9001-9", "20200220", "20200301", 2, amendment=(1,),
                    corrections=(FieldCorrection(key, "item", "", "신설 행위", quote),))
    register(originals, second, [row("자658", "경피적 대동맥판삽입", "80%", "2020-01-01"),
                                 row("자700", "", "50%", "2020-03-01", 3)],
             ("별표 2 ‘경피적대동맥판삽입’란의 하단에 ‘신설 행위’란을 신설한다.",) + supplement_lines("20200301"))
    third = source("e3", "9001-20", "20200420", "20200501", 2)
    register(originals, third, [row("자658", "경피적 대동맥판삽입", "80%", "2020-01-01"),
                                row("자700", "", "50%", "2020-03-01", 3)], supplement_lines("20200501"))
    fourth = source("e4", "9001-30", "20200520", "20200601", 2)
    register(originals, fourth, [row("자658", "경피적 대동맥판삽입", "80%", "2020-01-01"),
                                 row("자700", "신설 행위", "50%", "2020-03-01", 3)], supplement_lines("20200601"))
    return l1.apply_corrections(tuple(read_source(Path("."), item) for item in (first, second, third, fourth)))


def test_item_correction_rekeys_the_row_and_carries_until_the_annex_prints_it(fake_originals):
    editions = blank_item_editions(fake_originals)
    records, exceptions = l1.derive(editions)
    events = [[(event["operation"], event["key"]["scope"]) for event in record["events"]] for record in records]
    assert events == [[("baseline", "annex2:selective|경피적대동맥판삽입")],
                      [("new", "annex2:selective|신설행위")], [], []]
    assert {("9001-9", "amendment_corrected", "annex2:selective|신설행위#자700"),
            ("9001-20", "annex_value_overridden", "annex2:selective|신설행위#자700")} <= exceptions
    ledger = ledger_from_json(**assemble(editions, None))
    assert [row["item"] for row in selective_benefit_on(ledger, "20200301", "자700")["rows"]] == ["신설 행위"]
    assert verify.incomplete_rows(ledger, {}) == []
