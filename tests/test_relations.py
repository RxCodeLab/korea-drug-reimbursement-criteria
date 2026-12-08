from collections import Counter
import copy
from hashlib import sha256
import json

import pytest

from drug_criteria.contracts.relations import (RelationError, code_node, direct, finish, load_records, reverse,
                                              validate)
from drug_criteria.ontology import relations as extraction
from drug_criteria.verify import relations as checking


DIGEST = "a" * 64


def mohw_evidence(role="subject", quote="자23가 연부조직종양적출술의 소정금액으로 준용 산정함", **extra):
    return {"role": role, "publisher": "보건복지부", "notice_no": "2023-56", "sequence": "2100000221352",
            "attachment": {"ordinal": 1, "sha256": DIGEST},
            "locator": {"table": 3, "rows": [2, 2], "cells": [[2, 1]]}, "side": "new", "quote": quote, **extra}


def revision(identifier="r1", item="item-a", start="20230329", series="mohw_benefit"):
    return {"type": "revision", "series": series, "id": identifier, "item_id": item, "notice_no": "2023-56",
            "valid_from": start, "label": "신경섬유종 수술시 수기료 산정방법"}


def criterion(item, revision_id, start, series="mohw_benefit"):
    return {"type": "criterion", "series": series, "id": item, "revision_id": revision_id, "notice_no": "2023-56",
            "valid_from": start, "label": item}


def record(**changes):
    base = {"kind": "applies_mutatis_mutandis", "subject": revision(),
            "target": code_node("자23가", "unresolved"),
            "evidence": [mohw_evidence()], "interval": {"start": "20230329", "end": None},
            "method": "text_pattern", "review": {"status": "confirmed"}, "attributes": {"branch": ["1."]}}
    base.update(changes)
    return finish(base)


COIL = "Detachable coil은 뇌동맥류 색전술 시 다음의 경우에 요양급여를 인정함"


def succession(**changes):
    base = {"kind": "succeeds", "subject": criterion("item-b", "r2", "20191101"),
            "target": criterion("item-a", "r1", "20190801"),
            "evidence": [mohw_evidence("comparison_old", COIL, side="old", field="text"),
                         mohw_evidence("comparison_new", COIL + " 개정", field="text"),
                         mohw_evidence("target", COIL, field="text")],
            "interval": {"start": "20191101", "end": None}, "method": "comparison_old_cell",
            "review": {"status": "confirmed"}, "attributes": {"anchor": ["mohw_benefit", "r2"]}}
    base.update(changes)
    return finish(base)


def test_valid_record_round_trips_and_reverse_keeps_original_direction():
    row = record()
    assert load_records([row]) == [row]
    view = reverse(row)
    assert view["reversed"] is True
    assert view["original_direction"]["subject"]["id"] == "r1"
    assert view["from"]["id"] == "자23가" and view["editions"] == ["2023-56"]


@pytest.mark.parametrize("mutate, message", [
    (lambda row: row.update(kind="similar_to"), "정의되지 않은"),
    (lambda row: row.update(evidence=[]), "근거가 없습니다"),
    (lambda row: row["evidence"][0].update(quote=" "), "인용문"),
    (lambda row: row["evidence"][0]["attachment"].update(sha256="xyz"), "SHA-256"),
    (lambda row: row.update(interval={"start": "20230329", "end": "20230329"}), "시작은 종료보다"),
    (lambda row: row.update(interval={"start": "20230230", "end": None}), "달력"),
    (lambda row: row.update(interval={"start": None, "end": None}), "시작일 미상"),
    (lambda row: row.update(subject=row["target"], target=row["subject"]), "방향"),
    (lambda row: row.update(method="title_match"), "추출 방법"),
])
def test_invalid_records_fail_on_load(mutate, message):
    row = copy.deepcopy(record())
    mutate(row)
    with pytest.raises(RelationError, match=message):
        validate(row)


def test_tampered_record_fails_identifier_check():
    row = copy.deepcopy(record())
    row["evidence"][0]["quote"] = "자24 연부조직종양적출술의 소정금액으로 준용 산정함"
    with pytest.raises(RelationError, match="식별자"):
        validate(row)


def test_title_only_succession_is_rejected():
    with pytest.raises(RelationError, match="추출 방법"):
        succession(method="title_match")
    with pytest.raises(RelationError, match="제목만 같은 것으로는 부족"):
        succession(evidence=[mohw_evidence("subject", "Detachable coil의 급여기준"),
                             mohw_evidence("target", "Detachable coil의 급여기준")])
    with pytest.raises(RelationError, match="제목만 같은 것으로는 부족"):
        succession(evidence=[mohw_evidence("comparison_old", "Detachable coil의 급여기준", side="old", field="title"),
                             mohw_evidence("comparison_new", "Detachable coil의 급여기준", field="title"),
                             mohw_evidence("target", "Detachable coil의 급여기준", field="title")])
    elsewhere = mohw_evidence("comparison_new", COIL, field="text", locator={"table": 4, "rows": [2, 2],
                                                                              "cells": [[2, 1]]})
    with pytest.raises(RelationError, match="제목만 같은 것으로는 부족"):
        succession(evidence=[mohw_evidence("comparison_old", COIL, side="old", field="text"), elsewhere,
                             mohw_evidence("target", COIL, field="text")])
    decision = {"role": "decision", "decision": "decision.json", "sha256": DIGEST, "reviewed_on": "20261208"}
    with pytest.raises(RelationError, match="이전·이후 개정 쌍"):
        succession(evidence=[mohw_evidence("subject", "제목", field="title"), decision], method="reviewed_decision")
    with pytest.raises(RelationError, match="제목만 같은 것으로는 부족"):
        succession(evidence=[mohw_evidence("subject", "제목", field="title"), dict(decision, pair=["r9", "r2"])],
                   method="reviewed_decision")
    assert succession(evidence=[mohw_evidence("subject", "제목", field="title"), dict(decision, pair=["r1", "r2"])],
                      method="reviewed_decision")["review"]["status"] == "confirmed"


def test_succession_direction_follows_effective_dates():
    with pytest.raises(RelationError, match="승계 방향"):
        succession(subject=criterion("item-b", "r2", "20190701"), interval={"start": "20190701", "end": None})
    with pytest.raises(RelationError, match="승계 시작일"):
        succession(interval={"start": "20191201", "end": None})
    with pytest.raises(RelationError, match="사유"):
        succession(review={"status": "history_conflict"})
    assert succession(review={"status": "history_conflict", "reason": "분류 이동"})["review"]["status"] == \
        "history_conflict"


def test_no_effect_is_inherited_along_parent_of():
    parent = finish({"kind": "parent_of",
                     "subject": {"type": "classification", "series": "mohw_benefit", "id": "행위/제9장",
                                 "label": "행위 › 제9장"},
                     "target": criterion("item-a", "r1", "20230329"),
                     "evidence": [mohw_evidence("instruction", "Ⅰ. 행위 제9장 처치 및 수술료 등",
                                                locator={"instruction": 2})],
                     "interval": {"start": "20230329", "end": None}, "method": "ledger_path",
                     "review": {"status": "confirmed"}, "attributes": {}})
    effect = record()
    forward, backward = direct([parent, effect], criterion("item-a", "r1", "20230329"))
    assert forward == [] and [row["kind"] for row in backward] == ["parent_of"]
    forward, _ = direct([parent, effect], parent["subject"])
    assert [row["kind"] for row in forward] == ["parent_of"]
    inherited = copy.deepcopy(effect)
    inherited["attributes"]["inherited_from"] = parent["id"]
    with pytest.raises(RelationError, match="물려받은"):
        validate(inherited)
    with pytest.raises(RelationError, match="방향"):
        finish(dict(copy.deepcopy(effect), subject=parent["subject"]))


def test_pending_republish_cannot_be_saved():
    posting = {"role": "posting", "publisher": "건강보험심사평가원", "notice_no": "2023-56",
               "attachment": {"sha256": DIGEST}, "locator": {"popup_id": "20230329/0001/32"}, "quote": "제목"}
    row = {"kind": "republishes", "subject": {"type": "hira_posting", "id": "20230329/0001/32"},
           "target": revision(), "evidence": [posting, mohw_evidence("target")],
           "interval": {"start": "20230329", "end": None}, "method": "popup_text_match",
           "review": {"status": "pending"}, "attributes": {}}
    with pytest.raises(RelationError, match="원문 대조 전"):
        finish(row)
    assert finish(dict(row, review={"status": "confirmed"}))["kind"] == "republishes"


def ledger_row(series, item, revision_id, title, text, start, end=None, *, action="변경", path=None, **source):
    base = {"publisher": "보건복지부", "notice_no": "2023-56", "attachment_sha256": DIGEST, "attachment_ordinal": 1,
            "sequence": "2100000221352",
            "locator": {"comparison": {"table": 3, "rows": [2, 2], "cells": [[2, 0], [2, 1], [2, 4]]},
                        "old": {"table": 3, "rows": [2, 2], "cells": [[2, 0], [2, 1]]},
                        "new": {"table": 3, "rows": [2, 2], "cells": [[2, 4]]}}}
    base.update(source)
    return {"series": series, "item_id": item, "revision_id": revision_id, "valid_from": start, "valid_to": end,
            "status": "in_force", "action": action, "title": title, "text": text,
            "path": path or ["I. 행위", "제9장 처치 및 수술료 등"], "source": base, "supersedes": None}


def ledgers(*rows):
    result = {series: [] for series in extraction.SERIES}
    for row in rows:
        result[row["series"]].append(row)
    return result


def test_text_patterns_attach_to_branch_and_resolve_edition():
    target_old = ledger_row("mohw_benefit", "item-t", "t1", "초음파 검사의 급여기준", "가. 기존", "20200101", "20230101")
    target_new = ledger_row("mohw_benefit", "item-t", "t2", "초음파 검사의 급여기준", "가. 개정", "20230101")
    code_item = ledger_row("mohw_benefit", "item-c", "c1", "자23가 연부조직종양적출술의 급여기준", "본문", "20200101")
    text = ("1. 수기료\n 가. 신경섬유종은 자23가 연부조직종양적출술의 소정금액으로 준용 산정함.\n"
            "2. 기타\n 가. 의사소견서를 참조하여 사례별로 인정함.\n 나. 참조혈관 기준으로 산정함.\n"
            " 다. 「초음파 검사의 급여기준」을 우선 적용하되 별도로 정하지 아니한 경우는 다음과 같음.")
    citing = ledger_row("mohw_benefit", "item-s", "s1", "신경섬유종 수술시 수기료 산정방법", text, "20230329")
    index = extraction.Index(ledgers(target_old, target_new, code_item, citing), [])
    counts = Counter()
    found = [row for row in extraction.text_relations(index, counts) if row["subject"]["id"] == "s1"]
    kinds = sorted((row["kind"], row["target"]["id"], tuple(row["attributes"]["branch"])) for row in found)
    assert kinds == [("applies_mutatis_mutandis", "자23가", ("1.", "가.")),
                     ("references", "item-t", ("2.", "다."))]
    mutatis = next(row for row in found if row["kind"] == "applies_mutatis_mutandis")
    assert mutatis["target"]["type"] == "procedure_code" and mutatis["target"]["resolution"] == "external"
    reference = next(row for row in found if row["kind"] == "references")
    assert reference["target"]["revision_id"] == "t2" and reference["target"]["resolution"] == "resolved"
    assert reference["interval"] == {"start": "20230329", "end": None}


FILES = {"ledger": {"path": "data/coverage/ledger_successions.json", "sha256": DIGEST},
         "conflicts": {"path": "data/coverage/history_conflicts.json", "sha256": DIGEST}}


def rename_claim(series="mohw_benefit", old="item-a", new="item-b", start="20190801", end="20191101",
                 treatment="rename"):
    return {"series": series, "treatment": treatment,
            "predecessor": {"item_id": old, "notice_no": "2023-56", "valid_from": start},
            "successor": {"item_id": new}, "end": end, "reviewed_on": "20261208", "finding": "같은 기준"}


def test_successions_come_from_the_tracked_ledger_claims():
    body = "Detachable coil은 뇌동맥류 색전술 시 다음의 경우에 요양급여를 인정하며 그 외에는 비급여로 함."
    holder = ledger_row("mohw_benefit", "item-a", "a1", "Detachable coil의 급여기준", body, "20190801",
                        path=["Ⅰ. 행위"])
    prior = ledger_row("mohw_benefit", "item-b", "b0", "Detachable coil의 급여기준", body, None, "20191101",
                       action="baseline", path=["Ⅲ. 치료재료", "제5장 중재적 시술료"],
                       observation_kind="comparison_prior",
                       locator={"table": 3, "rows": [2, 2], "cells": [[2, 0], [2, 1]]})
    successor = ledger_row("mohw_benefit", "item-b", "b1", "Detachable coil의 급여기준", body + " 개정", "20191101",
                           path=["Ⅲ. 치료재료", "제5장 중재적 시술료"])
    successor["supersedes"] = "b0"
    index = extraction.Index(ledgers(holder, prior, successor), [])
    untracked = extraction.tracked_successions(index, Counter(), [], [], FILES)
    assert [(row["kind"], row["method"]) for row in untracked] == [("candidate", "comparison_not_tracked")]
    opened = extraction.tracked_successions(index, Counter(), [rename_claim()], [], FILES)
    assert [(row["review"]["status"], row["method"], row["review"]["reason"]) for row in opened] == \
        [("history_conflict", "comparison_old_cell", extraction.OPEN_PREDECESSOR)]
    assert checking.interval_findings(opened[0], index.rows) == ([], ["선행 항목이 승계일 뒤에도 열려 있음"])
    holder["valid_to"] = "20191101"
    index = extraction.Index(ledgers(holder, prior, successor), [])
    closed = extraction.tracked_successions(index, Counter(), [rename_claim()], [], FILES)
    assert [(row["review"]["status"], row["method"]) for row in closed] == [("confirmed", "comparison_old_cell")]
    assert closed[0]["evidence"][-1]["claim"] == {"predecessor": "item-a", "successor": "item-b", "end": "20191101"}
    assert closed[0]["evidence"][-1]["decision"] == "data/coverage/ledger_successions.json"
    counts = Counter()
    merged = extraction.tracked_successions(index, counts, [rename_claim(old="item-gone", treatment="merge")], [], FILES)
    assert [row["kind"] for row in merged] == ["candidate"]
    assert counts["succeeds", "mohw_benefit", "merge/one_item"] == 1
    conflict = {"revision_ids": ["a1", "b1"], "start": "20191101", "end": "20261130", "reviewed_on": "20261208"}
    reviewed = extraction.tracked_successions(index, Counter(), [], [conflict], FILES)
    assert [(row["review"]["status"], row["review"]["reason"]) for row in reviewed] == \
        [("history_conflict", extraction.REVIEWED_CONFLICT.format(end="20261130"))]
    assert reviewed[0]["evidence"][-1]["decision"] == "data/coverage/history_conflicts.json"


def test_drug_rename_claim_gives_a_reviewed_succession():
    old = ledger_row("mohw_drug", "[333]edoxabantosilatehydrate경구제", "r1", "Edoxaban tosilate hydrate 경구제",
                     "본문 하나", "20220801", "20261101", locator="2100000221352:1:[333]edoxaban")
    new = ledger_row("mohw_drug", "[333]edoxaban경구제", "r2", "Edoxaban 경구제", "본문 둘", "20261101",
                     locator="2100000221352:1:[333]edoxaban")
    claim = rename_claim("mohw_drug", "[333]edoxabantosilatehydrate경구제", "[333]edoxaban경구제", "20220801",
                         "20261101")
    found = extraction.tracked_successions(extraction.Index(ledgers(old, new), []), Counter(), [claim], [], FILES)
    assert [(row["review"]["status"], row["method"], row["evidence"][-1]["pair"]) for row in found] == \
        [("confirmed", "reviewed_decision", ["r1", "r2"])]
    wrong = copy.deepcopy(found[0])
    wrong["evidence"][-1]["claim"]["successor"] = "[333]other"
    with pytest.raises(RelationError, match="제목만 같은 것으로는 부족"):
        validate(finish({key: wrong[key] for key in wrong if key not in {"id", "schema_version"}}))


def test_equal_titles_only_give_candidates():
    first = ledger_row("mohw_benefit", "item-a", "a1", "자551-1 누점폐쇄술의 급여기준", "본문 하나", "20200101",
                       path=["I. 행위", "제9장 처치 및 수술료 등"])
    second = ledger_row("mohw_benefit", "item-b", "b1", "자551-1 누점 폐쇄술의 급여기준", "본문 둘", "20220101",
                        path=["Ⅲ. 치료재료", "제4장 처치 및 수술료 등"])
    index = extraction.Index(ledgers(first, second), [])
    rows = extraction.title_candidates(index, Counter(), set())
    assert [(row["kind"], row["review"]["status"], row["attributes"]["class_move"]) for row in rows] == \
        [("candidate", "candidate", True)]


class FakeSources(checking.Sources):
    def __init__(self, data, tables):
        super().__init__(data)
        self.fake_tables = tables

    def tables(self, path, expected):
        return self.fake_tables


def attachment_tree(tmp_path, content=b"hwp bytes"):
    folder = tmp_path / "raw_benefit" / "20230329_2023-56"
    folder.mkdir(parents=True)
    (folder / "001_notice.hwp").write_bytes(content)
    digest = sha256(content).hexdigest()
    (folder / "meta.json").write_text(json.dumps({
        "version": {"행정규칙일련번호": "2100000221352", "발령번호": "2023-56"},
        "attachments": [{"ordinal": 1, "stored_name": "001_notice.hwp", "sha256": digest, "format": "hwp"}],
    }), encoding="utf-8")
    return folder, digest


def test_broken_evidence_locator_fails_verification(tmp_path):
    folder, digest = attachment_tree(tmp_path)
    tables = [{"cells": []}] * 3 + [{"cells": [
        {"row": 2, "col": 0, "text": "자23"},
        {"row": 2, "col": 1, "text": "신경섬유종은 자23가 연부조직종양적출술의\n소정금액으로 준용 산정함."}]}]
    sources = FakeSources(tmp_path, tables)
    good = mohw_evidence(attachment={"ordinal": 1, "sha256": digest})
    assert checking.check_evidence(sources, good)["ok"] is True
    moved = dict(good, locator={"table": 3, "rows": [2, 2], "cells": [[2, 0]]})
    assert checking.check_evidence(sources, moved) == {"role": "subject", "level": "cell", "ok": False,
                                                        "reason": "인용문이 위치에 없음", "match": None}
    outside = dict(good, locator={"table": 9, "rows": [2, 2], "cells": [[2, 1]]})
    assert checking.check_evidence(sources, outside)["reason"] == "표 번호 범위 밖"
    (folder / "001_notice.hwp").write_bytes(b"changed")
    rehashed = FakeSources(tmp_path, tables)
    assert checking.check_evidence(rehashed, good)["reason"] == "첨부 파일 해시 불일치"


def test_interval_mismatch_is_reported():
    row = record()
    rows = {("mohw_benefit", "r1"): {"valid_from": "20230329", "valid_to": "20240101"}}
    assert checking.interval_findings(row, rows) == (["유효 구간이 원장 개정 구간과 다름"], [])


def test_reason_line_and_bare_list_item_are_only_mentions():
    text = ("■ 신설 사유: 「연명의료결정법 시행규칙」 개정에 따름\n"
            "2. 본인부담\n 가. 「선별급여 지정 및 실시 등에 관한 기준」에 따라 본인부담률을 80%로 적용함.")
    citing = ledger_row("mohw_benefit", "item-s", "s1", "호스피스전문기관 현황 제출", text, "20230101")
    index = extraction.Index(ledgers(citing), [])
    found = extraction.text_relations(index, Counter())
    kinds = sorted((row["kind"], row["review"]["status"], row["target"]["label"]) for row in found)
    assert kinds == [("mentions", "extracted", "연명의료결정법 시행규칙"),
                     ("references", "confirmed", "선별급여 지정 및 실시 등에 관한 기준")]
    listed = ledger_row("mohw_benefit", "item-l", "l1", "인력 기준", "1. 경력 인정 기관\n 가) ｢대한적십자사 조직법｣\n", "20230101")
    found = extraction.text_relations(extraction.Index(ledgers(listed), []), Counter())
    assert [(row["kind"], row["review"]["status"]) for row in found] == [("mentions", "extracted")]


def test_failed_verification_is_not_left_confirmed():
    good, bad = record(), record(interval={"start": "20230401", "end": None})
    report = [{"id": good["id"], "ok": True, "evidence": [], "interval_problems": []},
              {"id": bad["id"], "ok": False, "evidence": [{"ok": False, "reason": "인용문이 위치에 없음"}],
               "interval_problems": []}]
    records, demoted = checking.demote([good, bad], report)
    assert demoted == 1
    assert [row["review"]["status"] for row in records] == ["confirmed", "verification_failed"]
    assert records[1]["review"]["reason"] == "인용문이 위치에 없음"
    assert records[1]["id"] == bad["id"]


def test_quote_repairs_only_shorten_to_text_from_the_quote():
    repairs = dict(checking.quote_repairs("abiraterone acetate+ prednisolone주3 abiraterone acetate + prednisolone주3"))
    assert repairs["repeated_title"] == "abiraterone acetate+ prednisolone"
    assert dict(checking.quote_repairs("dabrafenib+trametinib 제2020-28호: 2020.2.10.)"))["trailing_notice"] == \
        "dabrafenib+trametinib"
    assert "sentence_prefix" not in dict(checking.quote_repairs("가. 첫 문장임. 둘째 문장에서 「기준」에 따름."))


def test_single_drug_regimen_needs_its_row_number_on_the_page():
    page = "연번 항암요법\n11\ncisplatin + etoposide\n12\ncisplatin\n투여대상"
    assert checking.regimen_line(page, "Ⅰ/40/12", "cisplatin")
    assert not checking.regimen_line(page, "Ⅰ/40/13", "cisplatin")
    assert not checking.regimen_line("cisplatin 단독", "Ⅰ/40/12", "cisplatin")
    assert checking.regimen_line("9\ndaratumumab(IV) <변 경>\n프로테아좀억제제", "Ⅰ/31/2/9", "daratumumab(IV)")
    disease_column = "２ 임파관평활근종증 \n(lymphangioleiomyomatosis) tamoxifen\n３\n복막암 cisplatin"
    assert checking.regimen_line(disease_column, "Ⅰ/39/２", "tamoxifen")
    assert checking.regimen_line("４\n융모상피암\netoposide (IV, PO)\n(제2007-3호)", "Ⅰ/39/４", "etoposide (IV, PO)")
    assert checking.regimen_line("１ 후두유두종 fluorouracil (후두 내 주입)\n２", "Ⅰ/39/１", "fluorouracil (후두 내 주입)")
    assert not checking.regimen_line(disease_column, "Ⅰ/39/２", "cisplatin")
    assert not checking.regimen_line("2 갑암\ncisplatin\n3\netoposide\n2 을암\ncisplatin", "Ⅰ/1/2", "cisplatin")
    assert not checking.regimen_line("11\ncisplatin + etoposide\n12\ndocetaxel", "Ⅰ/1/11", "cisplatin")
    assert not checking.regimen_line("11\ncarboplatin +\ncisplatin\n12", "Ⅰ/1/11", "cisplatin")
    assert not checking.regimen_line("11\ndocetaxel\n투여대상: cisplatin에 실패한 경우\n12", "Ⅰ/1/11", "cisplatin")
    assert checking.regimen_line("11\ncisplatin주1\n투여대상: 진행성\n12", "Ⅰ/1/11", "cisplatin주1")
    assert checking.found_in("daratumumab(IV) + bortezomib", "daratumumab(IV) <변 경> + bortezomib\n") == "loose"


def test_composite_numbers_set_the_branch():
    text = "1. 대상\n 2)-(2) 요양병원 입원 환자 2)-(3) 「노인복지법」에 따른 시설 입소자"
    assert extraction.clause_branch(text, text.index("「")) == ["1.", "2)", "(3)"]


def test_guideline_preamble_reason_lines_and_prior_version_are_not_references():
    text = ("건강보험심사평가원 공고 제2022-189호\n「국민건강보험법」 제41조에 따른 「갑 기준」에 의하여 세부사항을 "
            "다음과 같이 제정·공고합니다.\n1. 「선별급여 지정 및 실시 등에 관한 기준」에 따라 80%로 적용함.\n"
            "◈ 개정 사유\n보건복지부 고시 제2019-175호(2019.8.1. 시행) 반영\n"
            "==========\n■ 변경전 심사지침\n1. 「응급의료에 관한 법률」에 따라 산정함.")
    row = ledger_row("hira_guideline", "g1", "g1r", "갑 세부사항", text, "20220801",
                     publisher="건강보험심사평가원", notice_no="2022-189", locator="20220801/0001/1")
    found = extraction.text_relations(extraction.Index(ledgers(row), []), Counter())
    kinds = sorted((item["kind"], item["target"]["label"]) for item in found)
    assert kinds == [("mentions", "갑 기준"), ("mentions", "고시 제2019-175호"), ("mentions", "국민건강보험법"),
                     ("references", "선별급여 지정 및 실시 등에 관한 기준")]


def test_guideline_header_lines_and_deleted_entries_are_only_mentions():
    header = ("건강보험심사평가원 공고 제2021-333호(2022.1.1. 진료분부터 적용)\n고시 제2021-323호(2022.1.1. 시행)\n"
              "1. 「선별급여 지정 및 실시 등에 관한 기준」에 따라 80%로 적용함.")
    deleted = "☞ 삭제\n----------\n「척추 유합술시 사용하는 고정기기의 인정기준(고시 제2015-139호)」에서 3개월은 수술 전을 의미함."
    rows = [ledger_row("hira_guideline", "g1", "g1r", "갑", header, "20220101", publisher="건강보험심사평가원",
                       notice_no="2021-333", locator="20220101/0001/1"),
            ledger_row("hira_guideline", "g2", "g2r", "을", deleted, "20250101", publisher="건강보험심사평가원",
                       notice_no="2024-235", locator="20250101/0001/1")]
    found = extraction.text_relations(extraction.Index(ledgers(*rows), []), Counter())
    kinds = sorted((item["subject"]["id"], item["kind"], item["target"]["label"]) for item in found)
    assert [kind for name, kind, label in kinds if name == "g2r"] == ["mentions"] * 2
    assert [(kind, label) for name, kind, label in kinds if name == "g1r"] == [
        ("mentions", "고시 제2021-323호"), ("references", "선별급여 지정 및 실시 등에 관한 기준")]


def test_article_style_branch_keeps_article_and_paragraph():
    text = "제4조(분과위원회)\n① 원장은 구성한다.\n② 위원회는 다음 각 호를 심의한다.\n1.「갑 기준」에 따른 승인 여부"
    assert extraction.clause_branch(text, text.index("「")) == ["제4조", "②", "1."]
    plain = "1.코로나19 검사는 다음과 같음\n 가. 급여대상\n  **「응급의료에 관한 법률 시행규칙」"
    assert extraction.clause_branch(plain, plain.index("「")) == ["1.", "가."]
    assert extraction.clause_branch("1.5mg 투여\n「갑」", 10) == []


def test_regimen_size_counts_bracketed_combinations_once():
    assert extraction.regimen_size("(tegafur+gimeracil+oteracil)+ cisplatin") == 2
    assert extraction.regimen_size("tislelizumab주1 + (fluorouracil or capecitabine) + platinum") == 3
    assert extraction.regimen_size("pembrolizumab주1") == 1
    assert extraction.regimen_size("1) vincristine + etoposide (VE/C) 2) cisplatin") == 2


def test_oncology_row_is_read_at_its_table_locator():
    inner = {"index": 0, "cells": [{"row": 1, "col": 0, "text": "21"}, {"row": 1, "col": 1, "text": "cisplatin"},
                                   {"row": 2, "col": 0, "text": "22"}, {"row": 2, "col": 1, "text": "pembrolizumab주1"}]}
    outer = [{"section": 0, "index": 4, "cells": [{"row": 1, "col": 0, "text": "폐암"},
                                                  {"row": 1, "col": 1, "text": "고식적요법", "nested": [inner]}]}]
    locator = {"section": 0, "table": 4, "outer_row": 1, "child": 0,
               "container": [{"cell": 1, "control": 0, "kind": "tableCell", "paragraph": 0}], "row": 2,
               "cells": [[2, 0], [2, 1]]}
    assert [cell["text"] for cell in checking.onc_row(outer, locator)] == ["22", "pembrolizumab주1"]
    assert checking.onc_row(outer, dict(locator, table=5)) is None
    assert checking.onc_row(outer, dict(locator, row=3, cells=[[3, 1]])) is None
    assert checking.onc_row(outer, dict(locator, outer_row=2)) is None
    assert checking.standalone("pembrolizumab주1", "pembrolizumab주1 <변 경>", anchored=True)
    assert not checking.standalone("pembrolizumab", "pembrolizumab + axitinib", anchored=True)


def test_purpose_article_citations_are_only_mentions():
    text = ("제1조(목적)\n이 세부사항은 「국민건강보험 요양급여의 기준에 관한 규칙」 제5조제3항에 따라 정한다.\n"
            "제2조(대상)\n1.「선별급여 지정 및 실시 등에 관한 기준」에 따라 80%로 적용함.")
    row = ledger_row("hira_guideline", "g1", "g1r", "갑", text, "20230101", publisher="건강보험심사평가원",
                     notice_no="2022-316", locator="20230101/0001/1")
    found = extraction.text_relations(extraction.Index(ledgers(row), []), Counter())
    assert sorted((item["kind"], item["target"]["label"]) for item in found) == [
        ("mentions", "국민건강보험 요양급여의 기준에 관한 규칙"), ("references", "선별급여 지정 및 실시 등에 관한 기준")]
    leading = ledger_row("hira_guideline", "g2", "g2r", "을", "==========\n1.「갑 기준」에 따라 산정함.", "20230101",
                         publisher="건강보험심사평가원", notice_no="2022-316", locator="20230101/0001/2")
    assert extraction.current_text(leading) == leading["text"]


def test_reason_section_runs_until_the_next_header():
    text = ("1. 「갑 기준」에 따라 산정함.\n\n◈ 건강보험심사평가원 공고 제2022-314호\n\n◈ 신설 사유: 고시 개정 반영\n\n"
            "※「을 기준(고시 제2018-185호, '18.11.1.)」\n\n☞「병 기준(고시 제2022-26호, '22.2.1.)\n\n보건복지부 고시 제2019-175호(2019.8.1. 시행) 개정에 따름")
    row = ledger_row("hira_guideline", "g1", "g1r", "병", text, "20230201", publisher="건강보험심사평가원",
                     notice_no="2022-314", locator="20230201/0001/1")
    found = extraction.text_relations(extraction.Index(ledgers(row), []), Counter())
    assert [item["target"]["label"] for item in found if item["kind"] == "references"] == ["갑 기준"]


def test_drug_titles_keep_substance_commas_and_list_every_ingredient():
    groups = lambda title: [(head, names and extraction.drug_target(names)) for head, names in
                            extraction.drug_groups(title)]
    assert [target["id"] for _, target in groups("Antithrombin III, human 주사제(품명:안티트롬빈III 주 등)")] == \
        ["antithrombin iii human"]
    listed = groups("Imipenem + Cilastatin 제제 (품명: 티에남주 등), Meropenem 제제 (품명 : 유한메로펜주 등), "
                    "Doripenem 제제")
    assert [(head, target["type"], target["id"]) for head, target in listed] == [
        ("Imipenem + Cilastatin 제제", "ingredient_combination", "imipenem + cilastatin"),
        ("Meropenem 제제", "ingredient", "meropenem"), ("Doripenem 제제", "ingredient", "doripenem")]
    assert listed[0][1]["parts"] == ["imipenem", "cilastatin"]
    pair = groups("dutasteride 0.5mg, tamsulosin hydrochloride 0.4mg 복합경구제 (품명: 듀오다트캡슐)")
    assert pair[0][1]["parts"] == ["dutasteride", "tamsulosin hydrochloride"]
    assert [target["id"] for _, target in groups("Fluvoxamine maleate (품명: 듀미록스정), Imipramine HCl (품명: 이미프라민정 등)")] \
        == ["fluvoxamine maleate", "imipramine hcl"]
    assert extraction.ingredient_key("Agalsidase β 37mg") == extraction.ingredient_key("agalsidase  beta") == \
        "agalsidase beta"
    assert extraction.ingredient_key("Lutropin alpha") == extraction.ingredient_key("Lutropin α") == "lutropin alfa"
    assert groups("Potassium citrate, Citric acid 경구제 (품명: 유로시트라씨산 등)")[0][1]["parts"] == \
        ["potassium citrate", "citric acid"]


def test_code_links_name_the_level_the_text_names():
    row = ledger_row("mohw_benefit", "item-n", "n1", "자49가 척추수핵성형술의 급여기준",
                     "1. 자49가 척추수핵성형술은 다음의 경우에 인정함.\n2. 자23가 연부조직종양적출술에 준용함.", "20230101")
    row["source"]["item"] = "자49 척추 수술\n- 자49가"
    found = extraction.applies_to_relations(extraction.Index(ledgers(row), []), Counter())
    assert [(item["target"]["id"], item["target"]["level"], item["method"]) for item in found] == [
        ("자49가", "주·세부 행위", "title_code")]
    assert "filing_class" not in found[0]["attributes"]
    assert code_node("자49")["level"] == "분류번호" and code_node("누584마")["level"] == "주·세부 행위"
    broken = copy.deepcopy(record())
    broken["target"]["level"] = "분류번호"
    with pytest.raises(RelationError, match="코드 키"):
        validate(broken)
    scoring = ledger_row("mohw_benefit", "item-m", "m1", "유방 표본 촬영술", "다222나 확대유방촬영의 소정점수를 산정함.\n"
                         "누700마 일반면역검사, 누700바 간이검사의 급여대상은 다음과 같음.", "20230101")
    assert [(item["kind"], item["target"]["id"]) for item in extraction.applies_to_relations(
        extraction.Index(ledgers(scoring), []), Counter())] == [("applies_to", "누700마"), ("applies_to", "누700바"),
                                                                ("mentions", "다222나")]
    condition = ledger_row("mohw_benefit", "item-d", "d1", "누786 항DNA 항체검사의 급여기준",
                           "1. 누784 항핵항체 검사 결과가 양성인 경우\n2. 누786가 정밀검사는 인정함.", "20230101")
    assert [item["target"]["id"] for item in extraction.applies_to_relations(
        extraction.Index(ledgers(condition), []), Counter())] == ["누786", "누786가"]
    cited = "자485가 무탐침정위기법-기본의 소정점수를 산정하며, 자485 무탐침정위기법의 급여기준을 따름."
    assert [match["code"] for match in extraction.CODE_REFERENCE.finditer(cited)] == ["자485"]
    text = "신생아 검사로 누323가 갑상선호르몬-싸이록신, 누325가 갑상선자극호르몬 검사로 각각 준용함."
    assert [code for code, *_ in extraction.mutatis_codes(text)] == ["누323가", "누325가"]


def test_loose_matching_keeps_meaning_bearing_symbols():
    assert checking.found_in("Agalsidase β 투여", "Agalsidase β 투여 시") == "exact"
    assert checking.found_in("Agalsidase β 투여", "Agalsidase 투여 시") is None
    assert checking.found_in("eGFR ≥ 30 인 경우", "eGFR < 30 인 경우") is None
    assert checking.found_in("± bevacizumab 병용", "+ bevacizumab 병용") is None
    assert checking.found_in("1.5mg 투여", "15mg 투여") is None
    assert checking.found_in("IU/kg 투여", "IUkg 투여") is None
    assert checking.found_in("- 아 래 - 가. 투여대상", "-아래- 가 투여대상") == "loose"


def test_succession_needs_the_holder_body_in_the_comparison_row():
    long_title = "Detachable coil 뇌동맥류 색전술 시 사용하는 치료재료의 급여기준"
    subject = dict(criterion("item-b", "r2", "20191101"), label=long_title)
    target = dict(criterion("item-a", "r1", "20190801"), label=long_title)
    with pytest.raises(RelationError, match="제목만 같은 것으로는 부족"):
        succession(subject=subject, target=target,
                   evidence=[mohw_evidence("comparison_old", long_title, side="old", field="text"),
                             mohw_evidence("comparison_new", long_title, field="text"),
                             mohw_evidence("target", long_title, field="text")])
    with pytest.raises(RelationError, match="제목만 같은 것으로는 부족"):
        succession(evidence=[mohw_evidence("comparison_old", COIL, side="old", field="text"),
                             mohw_evidence("comparison_new", COIL, field="text"),
                             mohw_evidence("target", "전혀 다른 기준의 본문으로 서른 글자를 넘기는 문장입니다", field="text")])


def test_decision_and_instruction_evidence_are_opened_at_their_locator(tmp_path):
    root = tmp_path / "repo"
    root.mkdir()
    decision = root / "decision.json"
    decision.write_text(json.dumps([{"from": "r1", "to": "r2", "reviewed_on": "20261208"},
                                    {"from": "r3", "to": "r4", "reviewed_on": "20261208", "excluded": "중복"}]),
                        encoding="utf-8")
    digest = sha256(decision.read_bytes()).hexdigest()
    sources = checking.Sources(tmp_path, root=root)
    entry = {"role": "decision", "decision": "decision.json", "sha256": digest, "reviewed_on": "20261208",
             "pair": ["r1", "r2"]}
    assert checking.check_evidence(sources, entry)["ok"] is True
    assert checking.check_evidence(sources, dict(entry, pair=["r3", "r4"]))["reason"] == "결정 문서에 이 쌍이 없음"
    assert checking.check_evidence(sources, dict(entry, pair=["r9", "r2"]))["reason"] == "결정 문서에 이 쌍이 없음"
    assert checking.check_evidence(sources, dict(entry, sha256=DIGEST))["reason"] == "결정 문서 해시 불일치"
    ledger = root / "ledger.json"
    ledger.write_text(json.dumps([dict(rename_claim(), treatment="rename"), rename_claim(old="m", treatment="merge"),
                                  {"revision_ids": ["c1", "c2"], "start": "20191101", "end": "20261130"}]),
                      encoding="utf-8")
    claim = {"role": "decision", "decision": "ledger.json", "sha256": sha256(ledger.read_bytes()).hexdigest(),
             "reviewed_on": "20261208", "pair": ["a1", "b1"],
             "claim": {"predecessor": "item-a", "successor": "item-b", "end": "20191101"}}
    rows = {("mohw_benefit", "a1"): ledger_row("mohw_benefit", "item-a", "a1", "갑", "본문", "20190801"),
            ("mohw_benefit", "b1"): ledger_row("mohw_benefit", "item-b", "b1", "갑", "본문", "20191101"),
            ("mohw_benefit", "a0"): ledger_row("mohw_benefit", "item-a", "a0", "갑", "본문", "20180101")}
    assert checking.check_evidence(sources, claim, rows)["ok"] is True
    assert checking.check_evidence(sources, claim)["reason"] == "원장 없이 결정 문서의 쌍을 확인할 수 없음"
    for wrong in (["a0", "b1"], ["b1", "a1"], ["a1", "zz"]):
        assert checking.check_evidence(sources, dict(claim, pair=wrong), rows)["reason"] == \
            "결정 문서의 주장과 이 쌍이 맞지 않음"
    assert checking.check_evidence(sources, dict(claim, claim=dict(claim["claim"], predecessor="m")), rows)["reason"] == \
        "결정 문서에 이 쌍이 없음"
    assert checking.check_evidence(sources, dict(claim, pair=["c1", "c2"], claim=None))["ok"] is True
    folder, attachment = attachment_tree(tmp_path)
    (tmp_path / "normalized_benefit").mkdir()
    (tmp_path / "normalized_benefit" / "2100000221352.json").write_text(json.dumps({
        "version": {"행정규칙일련번호": "2100000221352"},
        "instructions": [{"ordinal": 2, "attachment_ordinal": 1, "text": "Ⅰ. 행위 제9장 처치 및 수술료 등을 다음과 같이 한다."}]}),
        encoding="utf-8")

    class Document(checking.Sources):
        def document_text(self, path, form):
            return "고시\nⅠ. 행위 제9장 처치 및 수술료 등을 다음과 같이 한다.\n제1장 기본진료료"

    sources = Document(tmp_path, root=root)
    instruction = mohw_evidence("instruction", "제9장 처치 및 수술료 등", attachment={"ordinal": 1, "sha256": attachment},
                                locator={"instruction": 2})
    assert checking.check_evidence(sources, instruction)["ok"] is True
    assert checking.check_evidence(sources, dict(instruction, quote="제1장 기본진료료"))["ok"] is False
    assert checking.check_evidence(sources, dict(instruction, locator={"instruction": 999}))["reason"] == \
        "개정 지시문 번호 없음"


def test_drug_block_is_found_in_the_hashed_attachment_only():
    entry = {"title": "Meropenem 제제 (품명: 메로펜주 등)", "source_body": "허가사항 범위 내에서 투여 시 요양급여를 인정함."}
    document = "[일반원칙]\n[111] 항생제\nMeropenem 제제\n(품명: 메로펜주 등)\n허가사항 범위 내에서 투여 시 요양급여를 인정함.\n[112]"
    assert checking.found_in("Meropenem 제제", checking.block_span(document, entry)) == "exact"
    assert checking.block_span("[111] 항생제\nImipenem 제제\n허가사항", entry) is None
    parts = checking.block_parts(document.replace("인정함.", "인정함.\n[표]"), entry)
    assert checking.best_match([parts[1]], "■ 전체 내용 허가사항 범위 내에서 투여 시 요양급여를 인정함. 고시 개정", 0.9) == \
        ("contained", 1.0)
    assert checking.found_in("[111] 항생제", checking.block_header(document, entry, "[111] 항생제"))
    shifted = "[111] 항생제\nA 제제\n[112] 기타\n[111]\nMeropenem 제제 (품명: 메로펜주 등) 허가사항 범위 내에서 투여 시 요양급여를 인정함."
    assert not checking.found_in("[111] 항생제", checking.block_header(shifted, entry, "[111] 항생제"))


def test_same_title_instruction_cannot_carry_a_succession():
    title = "Detachable coil 뇌동맥류 색전술 시 사용하는 치료재료의 급여기준"
    subject = dict(criterion("item-b", "r2", "20191101"), label=title)
    target = dict(criterion("item-a", "r1", "20190801"), label=title)
    with pytest.raises(RelationError, match="제목만 같은 것으로는 부족"):
        succession(subject=subject, target=target, method="amendment_instruction",
                   evidence=[mohw_evidence("instruction", f"「{title}」을 다음과 같이 한다.")])


def test_scoring_line_is_skipped_only_when_the_title_names_no_code():
    own = ledger_row("mohw_benefit", "item-s", "s1", "자44-2 인공 확장형 금속 늑골을 이용한 흉곽 확장 성형술",
                     "자44-2가 삽입술 시행 후 6개월 간격으로 시행하며, 자44-2나 교체술의 소정점수를 산정함.", "20230101")
    borrowed = ledger_row("mohw_benefit", "item-t", "t1", "콜라겐을 이용한 관절강내 주사",
                          "마9 관절강내주사의 소정점수를 산정함.", "20230101")
    counts = Counter()
    found = extraction.applies_to_relations(extraction.Index(ledgers(own, borrowed), []), counts)
    assert [(item["kind"], item["target"]["id"]) for item in found] == [
        ("applies_to", "자44-2"), ("applies_to", "자44-2가"), ("mentions", "마9")]
    assert counts["applies_to", "mohw_benefit", "scoring_code_line"] == 1


def test_publication_follows_the_source_type():
    from drug_criteria.contracts.relations import publication
    hira = {"publisher": "건강보험심사평가원"}
    assert publication(dict(hira, locator={"popup_id": "p1", "field": "text"}))["licence"].startswith("공공누리 표시 없음")
    assert publication(dict(hira, locator={"artifact": "onc/45649-1.bin"}))["licence"] == "공공누리 제4유형"
    assert publication(dict(hira, locator={"artifact": "guideline/20230927-5-0001.html"}))["licence"] == "이용조건 미확인"
    assert publication(dict(hira, locator={"artifact": "booklet.pdf", "page": 3}))["mode"] == "쪽 링크만"


def test_class_header_is_found_when_only_the_loose_text_has_the_block():
    entry = {"title": "Satralizumab 주사제 (품명: 엔스프링프리필드 시린지주)", "source_body": "허가사항 범위 내에서 투여 시 요양급여를 인정함."}
    document = "[119] 기타의 중추신경용약\nSatralizumab 주사-제 (품명: 엔스프링프리필드 시린지주)\n허가사항 범위 내에서 투여 시 요양급여를 인정함."
    assert checking.block_start(checking.folded(document), entry) is None
    assert checking.found_in("[119] 기타의 중추신경용약", checking.block_header(document, entry, "[119] 기타의 중추신경용약"))


def test_total_sample_is_spread_evenly_across_confirmed_kinds():
    groups = {"a": list(range(20)), "b": list(range(3)), "c": list(range(20))}
    assert checking.quotas(groups, 50, 10) == {"a": 4, "b": 3, "c": 3}
    assert checking.quotas(groups, 5, None) == {"a": 5, "b": 5, "c": 5}


def test_method_strata_split_one_kind_evenly():
    records = [{"id": f"{method}{index:02d}", "kind": "applies_to", "method": method, "review": {"status": "confirmed"}}
               for method, size in (("text_code", 9), ("title_code", 30), ("title_ingredient", 30)) for index in range(size)]
    chosen = checking.sample(records, "20261214", 50, 40, by="method")
    assert {group: len(members) for group, members in chosen.items()} == {
        "applies_to/text_code": 9, "applies_to/title_code": 16, "applies_to/title_ingredient": 15}
    assert chosen == checking.sample(records, "20261214", 50, 40, by="method")
    for record in records:
        record["target"] = {"type": "ingredient" if record["method"] == "title_ingredient" else "procedure_code"}
    chosen = checking.sample(records, "20261215", 50, 30, by="target")
    assert {group: len(members) for group, members in chosen.items()} == {
        "applies_to/ingredient": 15, "applies_to/procedure_code": 15}


def test_spaced_and_quoted_note_codes_keep_the_note_level():
    row = ledger_row("mohw_benefit", "item-q", "q1", "나727 주2 24시간혈압측정검사[1일당]-24시간 지속적 침상감시의 급여기준",
                     "1. 나727 주2 24시간 혈압측정검사는 다음의 경우 인정함.", "20230101")
    found = extraction.applies_to_relations(extraction.Index(ledgers(row), []), Counter())
    assert [(item["target"]["id"], item["target"]["level"]) for item in found] == [("나727주2", "주·세부 행위")]
    assert [extraction.code_value(match["code"]) for match in extraction.CODE_ONLY.finditer(
        "사124 ‘주2’ 휠체어 조작기술, 자23 주사, 누843나(2)주2")] == ["사124주2", "자23", "누843나(2)주2"]


@pytest.mark.parametrize(("title", "names"), [
    ("5-fluorouracil 주사제", ["5-fluorouracil"]),
    ("Methotrexate 프리필드시린지", ["Methotrexate"]),
    ("Venlafaxine HCl 서방 경구제", ["Venlafaxine HCl"]),
    ("Iloprost 흡입액", ["Iloprost"]),
    ("Paracetamol, Ibuprofen, Codeine phosphate 복합 제제", ["Paracetamol", "Ibuprofen", "Codeine phosphate"]),
    ("L-methionine 외 복막투석액", None),
    ("N(2)-L-alanyl-L-glutamine주사제 (품명: 디펩티벤주 등)", ["N(2)-L-alanyl-L-glutamine"]),
    ("α-lipoic acid(또는 Thioctic acid) 경구제", ["α-lipoic acid"]),
    ("Vasopressin 20U 주사제(품명: 한림 바소프레신 주사액)", ["Vasopressin"]),
])
def test_drug_titles_drop_a_trailing_form_word_and_keep_a_locant(title, names):
    assert extraction.drug_groups(title)[0][1] == names


def test_deletion_only_drug_item_ends_at_its_deletion_and_verifies_against_that_row():
    row = ledger_row("mohw_drug", "[395]urokinase주사제", "u1", "Urokinase 주사제", "삭제", "20230801",
                     locator="2100000221352:1:[395]urokinase주사제") | {"status": "deleted"}
    counts = Counter()
    [record] = extraction.applies_to_relations(extraction.Index(ledgers(row), []), counts)
    assert record["target"]["id"] == "urokinase"
    assert record["interval"] == {"start": None, "start_unknown": True, "end": "20230801"}
    assert record["attributes"]["ended_by"] == "deletion"
    rows = {("mohw_drug", "u1"): row}
    assert checking.interval_findings(record, rows) == ([], [])
    moved = copy.deepcopy(record)
    moved["interval"]["end"] = "20230901"
    assert checking.interval_findings(moved, rows)[0] == ["삭제 개정 이전 구간이 삭제일과 다름"]


def test_drug_class_titles_are_not_ingredients():
    assert extraction.drug_groups("GnRH agonist 주사제") == [("GnRH agonist 주사제", "class")]
    assert extraction.drug_groups("Lung surfactant 주사제 (품명: 서팩텐)") == [("Lung surfactant 주사제", "class")]
    assert extraction.drug_groups("Anti-inhibitor coagulant complex 주사제")[0][1] == ["Anti-inhibitor coagulant complex"]
    row = ledger_row("mohw_drug", "[245]gnrh", "g1", "GnRH agonist 주사제", "대상약제성분: goserelin", "20240601",
                     locator="2100000221352:1:[245]gnrh")
    counts = Counter()
    assert extraction.applies_to_relations(extraction.Index(ledgers(row), []), counts) == []
    assert counts["applies_to", "mohw_drug", "drug_class_not_ingredient"] == 1


def test_fee_lines_split_the_governed_code_from_the_absorbing_code():
    row = ledger_row("mohw_benefit", "item-f", "f1", "소주골 점수를 이용한 골다공증성 골절 위험도 예측 검사",
                     "다334가. 골밀도검사 [재료대 포함]-양방사선(광자) 골밀도검사의 소정점수에 포함됨.\n"
                     "누700마 일반면역검사는 다음과 같이 인정함.", "20230101")
    found = extraction.applies_to_relations(extraction.Index(ledgers(row), []), Counter())
    assert [(item["kind"], item["target"]["id"]) for item in found] == [("applies_to", "누700마"),
                                                                         ("mentions", "다334가")]
    assert found[1]["attributes"]["fee_line"] == extraction.FEE_ROLES["absorber"]
    absorbers = ledger_row("mohw_benefit", "item-a", "a1", "상기도 근기능 운동",
                           "가1 외래환자 진찰료 또는 가2 입원료의 소정점수에 포함됨", "20230101")
    found = extraction.applies_to_relations(extraction.Index(ledgers(absorbers), []), Counter())
    assert [(item["kind"], item["target"]["id"], item["attributes"]["fee_line"]) for item in found] == [
        ("mentions", "가1", extraction.FEE_ROLES["absorber"]), ("mentions", "가2", extraction.FEE_ROLES["absorber"])]
    governed = ledger_row("mohw_benefit", "item-h", "h1", "국가 건강검진 실시 당일 이상소견이 있어 검사나 처치 등을 추가로 실시",
                          "1) 나560 조직병리검사, 나854 내시경하 생검, 생검용 FORCEP은 건강검진 항목에 포함되므로 "
                          "요양급여로 산정하지 아니함.", "20230101")
    found = extraction.applies_to_relations(extraction.Index(ledgers(governed), []), Counter())
    assert [(item["kind"], item["target"]["id"], item["attributes"]["effect"]) for item in found] == [
        ("applies_to", "나560", extraction.EFFECTS["separate"]), ("applies_to", "나854", extraction.EFFECTS["separate"])]
    partner = ledger_row("mohw_benefit", "item-e", "e1", "나725-1 임상전기생리학적검사 중 마. 계획된 전기 자극에 의한 부정맥의 유발검사",
                         "나725-1마 유발검사로 부정맥이 유발되지 않아 나725-1바 계획적 조율자극을 연속하여 실시한 경우 "
                         "나725-1마 유발검사는 나725-1바 정맥주사 약물투입 후에 시행하는 계획적 조율자극의 일련의 과정으로 "
                         "별도 산정하지 아니함.", "20230101")
    found = extraction.applies_to_relations(extraction.Index(ledgers(partner), []), Counter())
    assert [(item["kind"], item["target"]["id"]) for item in found] == [
        ("applies_to", "나725-1"), ("applies_to", "나725-1마"), ("mentions", "나725-1바")]
    assert found[1]["attributes"] == {"named_at": "fee_line_subject", "effect": extraction.EFFECTS["separate"]}
    assert extraction.fee_roles("다409나 전신조사의 소정점수를 산정함. 치료계획의 경우 다420가(2) 치료계획의 소정점수를 산정함. "
                                "단, 선량측정 등은 소정점수에 포함됨.", "fee") == [("다409나", "scoring"), ("다420가(2)", "scoring")]
    assert extraction.fee_roles("3. 자-182-1 좌심실류절제술, 자-200-1 부정맥수술 등 수술 시 혈전 제거가 해당 행위 일련의 과정으로 "
                                "시행되는 경우에는 별도 산정하지 아니함.", "fee") == [("자182-1", "fee"), ("자200-1", "fee")]
    assert list(extraction.CODE_ONLY.finditer("나. 요-1 의료최고도 내지 요-3 의료중도")) == []
    titled = ledger_row("mohw_benefit", "item-g", "g1", "차41 발치술과 동시에 실시된 차19 치관수복물 제거",
                        "차41 발치술과 동시에 실시된 차19 치관수복물의 제거는 별도로 인정하지 아니함.", "20230101")
    found = extraction.applies_to_relations(extraction.Index(ledgers(titled), []), Counter())
    assert [(item["kind"], item["method"], item["target"]["id"]) for item in found] == [
        ("applies_to", "title_code", "차41"), ("applies_to", "title_code", "차19")]
    assert "effect" not in found[0]["attributes"]
    assert found[1]["attributes"]["effect"] == extraction.EFFECTS["separate"]
    assert [item["field"] for item in found[1]["evidence"]] == ["title", "text"]


def test_spaced_punctuated_and_parenthesized_sub_items_normalize():
    text = ("누591나 (07) B군, 누442 가 (1) 유리경쇄, 나600가(3)(가) 검사, 자412-1가.주, 누840라. ‘주’항, "
            "나703‘주’ 식도, 누641나(1) 주. 항체, 자14-1-가 티눈, 자-466 두개강, 바-3-가), 자23 주사, 나944가(1) (가)일반, "
            "누604나 핵산증폭-정성그룹3 (03) 결핵균, 누785 항체 (7)")
    assert [extraction.code_value(match["code"]) for match in extraction.CODE_ONLY.finditer(text)] == [
        "누591나(07)", "누442가(1)", "나600가(3)(가)", "자412-1가주", "누840라주", "나703주", "누641나(1)주", "자14-1가",
        "자466", "바3가", "자23", "나944가(1)", "누604나(03)", "누785"]
    assert extraction.code_node("나703주")["level"] == "주·세부 행위"
    assert extraction.code_node("자466")["level"] == "분류번호"


def test_review_code_forms_keep_the_written_sub_item():
    text = ("누680가 다종그룹1-(05) 호흡기, 누-591 나 핵산증폭-정성그룹2-(01) 검사, 자200나.(1)(가) 경정맥, "
            "누680주3.(01) 검사, 자200나(1)(가)3) 심박기, 누052나(주) 검사, 누100거 검사, 자23가 거즈, 차4가와 차4나를")
    assert [extraction.code_value(match["code"]) for match in extraction.CODE_ONLY.finditer(text)] == [
        "누680가(05)", "누591나(01)", "자200나(1)(가)", "누680주3(01)", "자200나(1)(가)3)", "누052나주", "누100거", "자23가",
        "차4가", "차4나"]


def test_case_clause_between_subject_and_negation_drops_the_effect():
    line = ("차13다 광중합형 복합레진 충전은 접착전 처치 비용이 포함되어 있어 1개월 이내에 동일 치아에 "
            "충전 비용에 포함된 행위를 실시한 경우 별도 인정하지 아니함")
    assert extraction.fee_roles(line, "fee") == [("차13다", "subject")]
    assert extraction.fee_roles("자99가(1) 갑 시술은 을 부위의 경우 결손이 없어 일련의 과정이므로 별도 산정하지 아니함.",
                                "fee") == [("자99가(1)", "separate")]
    row = ledger_row("mohw_benefit", "item-c", "c1", "광중합형 복합레진 충전 전후 1개월 이내 타 처치 인정 여부", line, "20230101")
    found = extraction.applies_to_relations(extraction.Index(ledgers(row), []), Counter())
    assert [(item["kind"], item["target"]["id"], item["attributes"]) for item in found] == [
        ("applies_to", "차13다", {"named_at": "fee_line_subject"})]


@pytest.mark.parametrize("title, ids, route", [
    ("Sacubitril· Valsartan 경구제 (품명: 엔트레스토필름코팅정 등)", ["sacubitril + valsartan"], "경구제"),
    ("Pregabalin 일반형 경구제", ["pregabalin"], "일반형 경구제"),
    ("Methylphenidate HCl 서방형 경구제", ["methylphenidate hcl"], "서방형 경구제"),
    ("Choline Alfoscerate 경구ㆍ시럽ㆍ주사제", ["choline alfoscerate"], "경구ㆍ시럽ㆍ주사제"),
    ("Sirolimus 시럽제", ["sirolimus"], "시럽제"),
    ("Dexamethasone 700㎍ 이식제", ["dexamethasone"], "이식제"),
    ("Ramosetron HCl 2.5㎍, 5㎍ 경구제", ["ramosetron hcl"], "경구제"),
    ("Cyclosporine0.05%", ["cyclosporine"], ""),
    ("프로톤 펌프 억제 경구제 Omeprazole (품명: 로섹캡슐 등)", ["omeprazole"], "경구제"),
    ("Leukotriene 조절제 Montelukast 경구제", ["montelukast"], "경구제"),
    ("Recombinant blood coagulation factor Ⅷ, Rurioctocog α pegol 주사제 (품명:애디노베이트주 250 IU 등)",
     ["rurioctocog alfa pegol"], "주사제"),
    ("Recombinant blood coagulation factor VIII- Fc fusion protein Efmoroctocog α 주사제", ["efmoroctocog alfa"], "주사제"),
    ("Efmoroctocog alfa 주사제", ["efmoroctocog alfa"], "주사제"),
    ("dutasteride 0.5mg, tamsulosin hydrochloride 0.4mg 복합경구제", ["dutasteride + tamsulosin hydrochloride"],
     "복합경구제"),
    ("Celecoxib + 당귀·목과 25% ethanol soft ext.", [], ""),
])
def test_drug_title_forms_give_ingredient_ids(title, ids, route):
    groups = [(head, names) for head, names in extraction.drug_groups(title) if isinstance(names, list)]
    assert [extraction.drug_target(names)["id"] for _, names in groups] == ids
    if groups:
        assert extraction.drug_route(groups[0][0]) == route


def test_title_sub_item_lists_and_code_families():
    title = ("누680가 다종그룹1-(05) 호흡기병원체 (바이러스, 폐렴원인균), (06) 호흡기 바이러스, "
             "누680나 다종그룹2-(05) 호흡기병원체 및 누680라 다종그룹4-(01) 호흡기병원체")
    assert [code for code, _ in extraction.title_codes(title)] == ["누680가(05)", "누680가(06)", "누680나(05)", "누680라(01)"]
    assert extraction.same_family("자200나(1)(가)", ["자200나(1)(가)3)"])
    assert extraction.same_family("나725-1마", ["나725-1"])
    assert not extraction.same_family("나725", ["나725-1"])
    assert not extraction.same_family("나725-10", ["나725-1"])
