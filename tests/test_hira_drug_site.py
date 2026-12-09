import hashlib
import json
import shutil
import subprocess
import sys
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import pytest

from drug_criteria.l1 import drug_evidence
from drug_criteria.cli import build_site
from drug_criteria.cli.build_site import publish
from drug_criteria.storage.normalized import load_normalized
from drug_criteria.verify import hira_snapshot, runner as verify
from drug_criteria.infra.common import atomic_json, file_sha256, today_kst
from drug_criteria.cli.audit_hira_drug import main as audit_hira_drug, check_snapshot
from drug_criteria.cli.ingest import prepare_hira
from drug_criteria.cli.hira_drug import refresh_snapshot
from drug_criteria.contracts.paths import DATA
from drug_criteria.l1.drug_evidence import predecessor_links, successor_chain
from drug_criteria.parsing.hira_drug import popup_url
from drug_criteria.sources.hira.cache import CLASS_REFERENCE_2017, PORTAL, cached_list_rows, cached_popup_history
from drug_criteria.verify.hira_snapshot import ingest_site_baselines, select_baselines
from drug_criteria.storage.hira_snapshot import MANIFEST, SNAPSHOT, digest, read_snapshot
from drug_criteria.contracts.publication import HiraPublicationError, PublicationInputError
from drug_criteria.site.inputs import load_site_inputs
from drug_criteria.storage.criteria_db import with_ingested_wraps
from drug_criteria.storage.fingerprints import normalized_set_sha256
from drug_criteria.verify.hira_audit import validate_audit_sources
from drug_criteria.verify.hira_snapshot import membership_claims


def check_cached_sources(data):
    rows, manifest = read_snapshot(data, required=True)
    validate_audit_sources(rows, manifest, data, {}, drug_evidence.mohw_index([]))


def write_list(raw, entries):
    rows = []
    for index, (popup_id, title, notice) in enumerate(entries, 1):
        date, register, sequence = popup_id.split("/")
        rows.append(
            f'<tr><td class="col-tit"><a href="javascript:viewInsuAdtCrtr(1,'
            f"'{date}','{sequence}','{register}','{index}')\">{title}</a></td>"
            f'<td class="col-num2">고시 제{notice}호(약제)</td></tr>'
        )
    (raw / "list-001.html").write_text(
        f'<span class="fcO">{len(rows)}</span>건 [1/1페이지]' + "".join(rows), encoding="utf-8",
    )


def write_other_criterion(popup, row, popup_id):
    title = "다른 기준"
    payload = popup.read_bytes().replace(row["title"].encode(), title.encode())
    (popup.parent / f"popup-{popup_id.replace('/', '-')}.html").write_bytes(payload)
    return {**row, "popup_id": popup_id, "popup_url": popup_url(popup_id), "title": title,
            "popup_sha256": hashlib.sha256(payload).hexdigest(), "item_id": "[114]다른기준"}


@pytest.fixture
def hira_input(tmp_path, monkeypatch, site_class_names):
    popup_id = "20171201/0007/1"
    title = "Celecoxib 경구제(품명: 쎄레브렉스캡슐)"
    body = "첫 줄\n둘째 줄"
    payload = (
        f'<div class="title">{title}</div><ul class="writer"><li><span>분류</span>고시</li>'
        f'<li><span>관련근거</span>고시 제2017-215호(약제)</li><li>게시일 2017.12.01</li></ul>'
        f'<div class="view">{body}\n■ 고시 개정 고시번호\n고시 제2017-215호 (2017.12.01)</div>'
    ).encode()
    evidence = {"notice_no": "2017-215", "effective": "20171201"}
    row = {
        "popup_id": popup_id, "popup_url": popup_url(popup_id), "popup_sha256": hashlib.sha256(payload).hexdigest(),
        "item_id": "[114]celecoxib경구제", "class_no": "114", "title": title, "text": body,
        **evidence, "issued": "20171127", "valid_to": None,
        "date_evidence": {"kind": "popup", "reference": evidence, "sha256": digest(evidence)},
    }
    data = tmp_path / "data"
    popup = data / PORTAL / "raw" / "popup-20171201-0007-1.html"
    popup.parent.mkdir(parents=True)
    shutil.copyfile(site_class_names, data / site_class_names.name)
    popup.write_bytes(payload)
    write_list(popup.parent, [(popup_id, f"[114] {title}", row["notice_no"])])
    exclusion = {"popup_id": "20020308/0018/2", "item_id": "[미상]fluoxetine", "notice_no": "2002-17",
                 "reason_code": "unknown_effective", "reason": "시행일 미확인"}

    def save(rows=None, excluded=None, *, review=True):
        rows = [row] if rows is None else sorted(rows, key=lambda item: item["popup_id"])
        excluded = [exclusion] if excluded is None else excluded
        included_ids = [item["popup_id"] for item in rows]
        manifest = {
            "schema_version": 2, "as_of": "20261203", "record_count": len(rows), "included_ids": included_ids,
            "candidate_ids": sorted(included_ids + [item["popup_id"] for item in excluded]), "excluded": excluded,
            "records_sha256": digest(rows),
        }
        atomic_json(data / SNAPSHOT, rows)
        atomic_json(data / MANIFEST, manifest)
        if review:
            monkeypatch.setattr(hira_snapshot, "REVIEWED_AS_OF", manifest["as_of"])
            monkeypatch.setattr(hira_snapshot, "REVIEWED_MEMBERSHIP", membership_claims(rows, manifest))

    save()
    return data, popup, row, save


def test_default_ingest_build_and_gate_use_same_hira_input_without_local_cache(hira_input, tmp_path, monkeypatch):
    data, popup, row, _ = hira_input
    shutil.rmtree(popup.parent)
    assert verify.validate_hira_baselines([], data) == []
    (document,) = ingest_site_baselines([], data)
    (entry,) = document["entries"]
    assert entry["body"] == row["text"]
    assert entry["attachment_sha256"] == row["popup_sha256"]

    public = tmp_path / "default"
    publish(data, public)
    (result,) = json.loads((public / "search-index.json").read_text(encoding="utf-8"))
    assert result["hira_url"] == row["popup_url"]
    assert result["effective_date"] == "20171201"
    assert result["notice_number"] == "2017-215"
    assert result["body"] == row["text"]
    assert json.loads((public / "documents-index.json").read_text()) == []
    (page,) = (public / "criteria").glob("*.html")
    html = page.read_text(encoding="utf-8")
    assert "건강보험심사평가원 보험인정기준 · 관련근거 보건복지부 고시 제2017-215호(약제)" in html
    assert "공공누리" not in html
    assert row["popup_url"].replace("&", "&amp;") in html
    assert "2017-12-01 시행" in html
    assert "기준 1건 수록" in html
    assert "수록 기준" not in html
    assert row["text"] in html


@pytest.mark.parametrize("effective,notice,suppressed", [
    ("20200101", "2019-310", True),
    ("20171201", "2017-216", True),
    ("20171201", "2017-215", False),
    ("20160101", "2015-239", False),
    ("20270101", "2026-100", False),
])
def test_only_effective_newer_mohw_revision_suppresses_snapshot(hira_input, capsys, effective, notice, suppressed):
    data, _, row, _ = hira_input
    document = {"version": {"발령번호": notice, "시행일자": effective},
                "entries": [{"class_no": "114", "block_identity": row["item_id"], "body": "복지부 기준"}]}
    selected, excluded = select_baselines([document], data, as_of="20261203")
    assert selected == ([] if suppressed else [row])
    assert len(excluded) == int(suppressed)
    if suppressed and effective != "20171201":
        assert ingest_site_baselines([document], data) == []
        assert notice in capsys.readouterr().out


def test_same_notice_mohw_copy_requires_identity_and_text_match(hira_input):
    data, _, row, _ = hira_input
    document = {"version": {"발령번호": "2017-215", "시행일자": "20171201"},
                "entries": [{"class_no": "114", "block_identity": row["item_id"], "body": row["text"]}]}
    selected, excluded = select_baselines([document], data)
    assert selected == []
    assert excluded == [(row, "동일 보건복지부 고시 2017-215")]


@pytest.mark.parametrize("original,changed", [
    ("1.5 이상", "15 이상"),
    ("0.3이하", "03이하"),
    (".5 이상", "5 이상"),
    ("5–10mg", "510mg"),
    ("≥5mg", "≤5mg"),
    ("5%", "5"),
    ("5", "5%"),
    ("1:2", "12"),
    ("5/10mg", "510mg"),
    ("-5", "5"),
])
def test_mohw_copy_distinguishes_quantities(hira_input, original, changed):
    data, popup, row, save = hira_input
    shutil.rmtree(popup.parent)
    row["text"] = f"급여 기준 수치 {original}"
    save(excluded=[])
    version = {"발령번호": row["notice_no"], "시행일자": row["effective"]}
    entry = {"class_no": row["class_no"], "block_identity": row["item_id"], "body": row["text"]}
    documents = [{"version": version, "entries": [entry]}]
    assert select_baselines(documents, data)[0] == []
    evidence = drug_evidence.mohw_copy_evidence(version, entry)
    entry["body"] = f"급여 기준 수치 {changed}"
    assert select_baselines(documents, data) == ([row], [])
    excluded = [{"popup_id": row["popup_id"], "reason_code": "mohw_copy", "mohw_copy": evidence}]
    with pytest.raises(ValueError, match="동일 보건복지부 고시 근거"):
        hira_snapshot.validate_mohw_copies(excluded, drug_evidence.mohw_index(documents)[0])


@pytest.mark.parametrize("hira_text,mohw_text", [
    ("1〜2회", "12회"),
    ("1⁄2정", "12정"),
    ("용량 1,\t5mg", "용량 1,5mg"),
    ("기준값 1.\n5회", "기준값 1.5회"),
    ("기준값 1.\t5회", "기준값 1.5회"),
    ("기준값 1 .5회", "기준값 1.5회"),
    ("횟수 1 5회", "횟수 15회"),
    ("1.5", "1 5"),
    ("12", "1 2"),
    ("≧0.3", "≦0.3"),
    ("≦0.3", "≧0.3"),
    ("≥0.3", ">=0.3"),
    ("≤0.3", "<=0.3"),
    ("1~2회", "1∼2회"),
    ("용량 5mg", "용량 5MG"),
    ("용량 5mg", "용량 5mg."),
    ("용량 5mg", "용량 5mg 및 추가 기준"),
    ("1.투여 기준", "1. 투여 기준\n2. 경과규정"),
])
def test_same_notice_mohw_copy_allows_only_whitespace_differences(hira_input, hira_text, mohw_text):
    data, popup, row, save = hira_input
    shutil.rmtree(popup.parent)
    row["text"] = hira_text
    save(excluded=[])
    version = {"발령번호": row["notice_no"], "시행일자": row["effective"]}
    entry = {"class_no": row["class_no"], "block_identity": row["item_id"], "body": mohw_text}
    documents = [{"version": version, "entries": [entry]}]
    assert select_baselines(documents, data) == ([row], [])
    different = drug_evidence.mohw_copy_evidence(version, entry)
    entry["body"] = hira_text
    matching = drug_evidence.mohw_copy_evidence(version, entry)
    assert matching != different
    entry["body"] = "\r\n " + "\t\u00a0".join(hira_text.split()) + " \n"
    assert select_baselines(documents, data) == ([], [(row, f"동일 보건복지부 고시 {row['notice_no']}")])
    assert drug_evidence.mohw_copy_evidence(version, entry) == matching


@pytest.mark.parametrize("hira_text,mohw_text", [
    ("투 여", "투여"),
    ("투여 소견서", "투여소견서"),
    ("2.중간", "2. 중간"),
    ("(2)비정신자극제", "(2) 비정신자극제"),
    ("가.눈물대치제", "가. 눈물대치제"),
])
def test_same_notice_mohw_copy_ignores_spacing_outside_numeric_boundaries(hira_input, hira_text, mohw_text):
    data, popup, row, save = hira_input
    shutil.rmtree(popup.parent)
    row["text"] = hira_text
    save(excluded=[])
    version = {"발령번호": row["notice_no"], "시행일자": row["effective"]}
    entry = {"class_no": row["class_no"], "block_identity": row["item_id"], "body": mohw_text}
    documents = [{"version": version, "entries": [entry]}]
    assert select_baselines(documents, data) == ([], [(row, f"동일 보건복지부 고시 {row['notice_no']}")])
    assert drug_evidence.mohw_copy_evidence(version, entry) == drug_evidence.mohw_copy_evidence(
        version, {**entry, "body": hira_text}
    )


@pytest.mark.parametrize("body,complete", [
    ("1. 급여 기준", True),
    ("1. (현행과 같음)", False),
    ("가. 일부 생략", False),
    ("1. 아래 표는 첨부 파일 참조", False),
])
def test_refresh_snapshot_works_without_external_audit_module(hira_input, monkeypatch, body, complete):
    data, popup, row, _ = hira_input
    monkeypatch.setitem(sys.modules, "consolidate_drug", None)
    payload = popup.read_text(encoding="utf-8").replace(row["text"], body).encode()
    popup.write_bytes(payload)
    atomic_json(data / "versions.json", [])
    atomic_json(data / PORTAL / "drug_items.json", {
        "items": [{"id": row["popup_id"], "item_id": row["item_id"], "match": "hira_only",
                   "effective": row["effective"], "notice_no": row["notice_no"], "superseded": False,
                   "basis": row["notice_no"]}],
        "current_reference_issues": [],
    })
    ledger = data / "items" / "mohw_drug.jsonl"
    ledger.parent.mkdir()
    ledger.write_text(json.dumps({
        "item_id": row["item_id"], "title": row["title"], "text": body,
        "valid_from": row["effective"], "valid_to": None, "action": "baseline", "status": "in_force",
        "source": {"publisher": "HIRA", "locator": row["popup_id"] + "#.view",
                   "notice_no": row["notice_no"], "url": row["popup_url"], "posted": row["effective"],
                   "issued": row["issued"], "attachment_sha256": hashlib.sha256(payload).hexdigest()},
    }) + "\n", encoding="utf-8")
    if complete:
        refresh_snapshot([], "20261203", data)
        (record,) = json.loads((data / SNAPSHOT).read_text(encoding="utf-8"))
        assert record["text"] == body
        assert json.loads((data / MANIFEST).read_text(encoding="utf-8"))["included_ids"] == [row["popup_id"]]
    else:
        with pytest.raises(ValueError, match="HIRA 팝업 원문·고시번호"):
            refresh_snapshot([], "20261203", data)


def test_predecessor_history_joins_amlodipine_atorvastatin_across_class_buckets():
    title = "Amlodipine + Atorvastatin 경구제(품명: 카듀엣정 등)"
    older = {"popup_id": "20140701/0008/1", "class_no": "미상", "notice_no": "2014-102",
             "effective": "20140701", "title": title, "history": []}
    newer = {"popup_id": "20170701/0013/1", "class_no": "219", "notice_no": "2017-109",
             "effective": "20170701", "title": title,
             "history": [{"notice_no": "2014-102", "effective": "20140701"}]}
    other = {**older, "popup_id": "20140701/0008/2", "title": title.replace("카듀엣정", "다른제품")}
    assert predecessor_links([older, newer, other]) == {older["popup_id"]: newer["popup_id"]}


def test_cached_history_retires_predecessor_through_deleted_successor(hira_input):
    data, popup, row, save = hira_input
    successor = "20181201/0019/1"
    later = "20191201/0019/1"
    keeper = write_other_criterion(popup, row, "20171201/0007/2")
    write_list(popup.parent, [
        (row["popup_id"], f"[114] {row['title']}", row["notice_no"]),
        (successor, f"[114] {row['title']}", "2018-223"),
        (later, f"[119] {row['title']}", "2019-153"),
        (keeper["popup_id"], f"[114] {keeper['title']}", keeper["notice_no"]),
    ])
    for popup_id, notice, previous, posted in [
        (successor, "2018-223", "2017-215 (2017.12.01)", "2018.12.01"),
        (later, "2019-153", "2018-223 (2018.12.01)", "2019.12.01"),
    ]:
        ending = "※ 동 고시는 고시 제2020-100호(2020.07.01.)로 삭제되었으며\n" if popup_id == later else ""
        (popup.parent / f"popup-{popup_id.replace('/', '-')}.html").write_text(
            f'<div class="title">{row["title"]}</div><ul class="writer"><li>게시일 {posted}</li></ul>'
            f'<div class="view">급여 기준\n{ending}■ 고시 개정 고시번호\n고시 제{notice}호 ({posted})\n'
            f'■ 변경 전 고시번호(시행일자)\n고시 제{previous}</div>', encoding="utf-8",
        )
    as_of = "20261203"
    history = cached_popup_history(popup.parent, cached_list_rows(popup.parent), {}, as_of)
    links = predecessor_links(history.values())
    chain = successor_chain(row["popup_id"], history, links, as_of)
    assert chain == [
        {"popup_id": successor, "notice_no": "2018-223", "effective": "20181201"},
        {"popup_id": later, "notice_no": "2019-153", "effective": "20191201"},
        {"notice_no": "2020-100", "effective": "20200701", "action": "삭제"},
    ]
    previous = {"popup_id": row["popup_id"], "item_id": row["item_id"], "notice_no": row["notice_no"],
                "reason_code": "hira_successor", "successor_chain": chain,
                "reason": f"후속 HIRA 팝업 {successor}의 변경 전 고시"}
    save([keeper], [previous])
    assert verify.validate_hira_baselines([], data) == []
    save([keeper, row], [], review=False)
    with pytest.raises(ValueError, match="팝업 후속 고시 이력"):
        check_cached_sources(data)
    shutil.rmtree(popup.parent)
    assert "검토 기록" in verify.validate_hira_baselines([], data)[0]


def test_audit_rejects_eligible_candidate_moved_to_typed_exclusions(hira_input):
    data, popup, row, save = hira_input
    keeper = write_other_criterion(popup, row, "20171201/0007/2")
    write_list(popup.parent, [(item["popup_id"], f"[114] {item['title']}", item["notice_no"])
                              for item in (row, keeper)])
    ledger = [{"item_id": item["item_id"], "action": "baseline", "status": "in_force", "text": item["text"],
               "valid_from": item["effective"], "valid_to": None,
               "source": {"publisher": "HIRA", "locator": item["popup_id"] + "#.view",
                          "notice_no": item["notice_no"]}} for item in (row, keeper)]
    ledger_path = data / "items/mohw_drug.jsonl"
    ledger_path.parent.mkdir()
    ledger_path.write_text("".join(json.dumps(item) + "\n" for item in ledger))
    inventory = {"items": [{"id": item["popup_id"], "item_id": item["item_id"], "match": "hira_only",
                            "effective": item["effective"], "notice_no": item["notice_no"],
                            "superseded": None} for item in (row, keeper)],
                 "current_reference_issues": []}
    atomic_json(data / PORTAL / "drug_items.json", inventory)
    save([keeper, row], [])
    assert verify.validate_hira_baselines([], data) == []
    save([keeper], [], review=False)
    with pytest.raises(ValueError, match="후보 목록이 약제 원장"):
        check_cached_sources(data)
    exclusion = {key: row[key] for key in ("popup_id", "item_id", "notice_no")}
    exclusion.update(reason_code="unknown_effective", reason="시행일 미확인")
    save([keeper], [exclusion], review=False)
    with pytest.raises(ValueError, match="시행일 근거가 감사 인벤토리"):
        check_cached_sources(data)
    exclusion.update(reason_code="incomplete_text", reason="전문 미확인")
    save([keeper], [exclusion], review=False)
    with pytest.raises(ValueError, match="제외 사유가 약제 원장"):
        check_cached_sources(data)
    shutil.rmtree(data / PORTAL)
    shutil.rmtree(ledger_path.parent)
    assert "검토 기록" in verify.validate_hira_baselines([], data)[0]


def test_build_rejects_missing_ledger_notice_and_changed_popup_hash(hira_input):
    data, popup, row, _ = hira_input
    expected = build_site.prepare_publication(data, [], paired=False, include_hira=True)
    ledger = data / "items/mohw_drug.jsonl"
    ledger.parent.mkdir()
    source = {"publisher": "HIRA", "locator": row["popup_id"], "notice_no": "2017-216"}
    ledger.write_text(json.dumps({"source": source}) + "\n")
    with pytest.raises(HiraPublicationError, match="약제 원장과 다릅니다"):
        build_site.prepare_publication(data, [], paired=False, include_hira=True)
    source["notice_no"] = row["notice_no"]
    ledger.write_text(json.dumps({"source": source}) + "\n")
    assert build_site.prepare_publication(data, [], paired=False, include_hira=True) == expected
    popup.write_bytes(popup.read_bytes() + b"\n")
    with pytest.raises(HiraPublicationError, match="팝업 SHA-256"):
        build_site.prepare_publication(data, [], paired=False, include_hira=True)


def test_cache_free_gate_rejects_coordinated_source_claim_changes(hira_input):
    data, popup, row, save = hira_input
    shutil.rmtree(popup.parent)
    reference = {"notice_no": row["notice_no"], "effective": "20161201"}
    row.update(text="변조 본문", effective=reference["effective"], class_no="999", item_id="[999]celecoxib경구제",
               date_evidence={"kind": "popup", "reference": reference, "sha256": digest(reference)})
    save(review=False)
    assert "원문·근거 SHA-256" in verify.validate_hira_baselines([], data)[0]


def test_reviewed_voretigene_copy_rejects_decimal_removal():
    manifest = json.loads((DATA / MANIFEST).read_text(encoding="utf-8"))
    item = next(item for item in manifest["excluded"] if item["popup_id"] == "20240201/0001/4")
    documents = load_normalized()
    index = drug_evidence.mohw_index(documents)[0]
    hira_snapshot.validate_mohw_copies([item], index)
    candidates = index[item["mohw_copy"]["item_id"]]
    entry = next(entry for version, entry in candidates if version["행정규칙일련번호"] == "2100000235970")
    assert "0.3이하" in entry["body"]
    entry["body"] = entry["body"].replace("0.3이하", "03이하", 1)
    with pytest.raises(ValueError, match="동일 보건복지부 고시 근거"):
        hira_snapshot.validate_mohw_copies([item], index)


@pytest.mark.parametrize("change", ["missing", "body", "notice", "effective"])
def test_cache_free_gate_rejects_missing_or_changed_mohw_steroid_copy(tmp_path, change):
    for filename in (SNAPSHOT, MANIFEST, "versions.json"):
        shutil.copyfile(DATA / filename, tmp_path / filename)
    documents = load_normalized()
    assert verify.validate_hira_baselines(documents, tmp_path) == []

    notice = next(doc for doc in documents if doc["version"]["행정규칙일련번호"] == "2100000185826")
    steroid = next(entry for entry in notice["entries"] if entry["block_identity"] == "[245]스테로이드주사제")
    if change == "missing":
        notice["entries"].remove(steroid)
    elif change == "body":
        steroid["body"] += "\n본문 변경"
    elif change == "notice":
        notice["version"]["발령번호"] = "2019-314"
    else:
        notice["version"]["시행일자"] = "20200102"
    (error,) = verify.validate_hira_baselines(documents, tmp_path)
    assert "동일 보건복지부 고시 근거" in error and "20200101/0002/6" in error


@pytest.mark.parametrize("product,explicit,suppressed,warning", [
    ("쎄레브렉스캡슐", True, True, False),
    ("쎄레브렉스캡슐", False, False, True),
    ("다른제품", True, False, False),
    (None, True, False, True),
])
def test_cross_class_mohw_supersession_requires_evidence_and_matching_products(
        hira_input, capsys, product, explicit, suppressed, warning):
    data, _, row, _ = hira_input
    body = "복지부 기준"
    if explicit:
        body += "\n변경 전 고시번호(시행일자)\n고시 제2017-215호 (2017.12.01)"
    title = f"Celecoxib 경구제(품명: {product})" if product else "Celecoxib 경구제"
    document = {"version": {"발령번호": "2020-10", "시행일자": "20200101"},
                "entries": [{"class_no": "119", "block_identity": "[119]celecoxib경구제",
                             "title": title, "body": body}]}
    assert len(ingest_site_baselines([document], data)) == int(not suppressed)
    output = capsys.readouterr().err
    assert ("분류 변경 확인 필요" in output) == warning
    assert verify.validate_hira_baselines([document], data) == []
    diagnostic = capsys.readouterr().err
    assert ("[경고]" in diagnostic and "2020-10" in diagnostic) == warning


@pytest.mark.parametrize("product,date,suppressed,warning", [
    ("세레브렉스캡슐 등", "2017.12.01", True, False),
    ("쎄레브렉스캡슐 200밀리그람 등", "2017.12.01", True, False),
    ("쎄레브릭스캡슐 등", "2017.12.01", False, True),
    ("다른제품", "2017.12.01", False, False),
    ("세레브렉스캡슐 등", "2017.12.02", False, False),
    ("세레브렉스캡슐 등", "2017.13.01", False, True),
])
def test_mohw_predecessor_index_finds_renamed_criterion_with_product_evidence(
        hira_input, capsys, product, date, suppressed, warning):
    data, popup, row, save = hira_input
    shutil.rmtree(popup.parent)
    row["title"] = "Celecoxib 경구제(품명: 쎄레브렉스캡슐 200밀리그람 등)"
    save()
    document = {"version": {"발령번호": "2020-10", "시행일자": "20200101"},
                "entries": [{"class_no": "119", "block_identity": "[119]celecoxib캡슐제",
                             "title": f"Celecoxib 캡슐제(품명: {product})",
                             "body": f"복지부 기준\n변경 전 고시\n고시 제2017-215호 ({date})"}]}
    assert len(ingest_site_baselines([document], data)) == int(not suppressed)
    assert ("2020-10" in capsys.readouterr().err) == warning
    assert verify.validate_hira_baselines([document], data) == []


@pytest.mark.parametrize("suffix,suppressed,warning", [
    ("", True, False),
    (" (약제)", True, False),
    (" (2017.12 .01)", True, False),
    (" (2017 . 12 . 01.)", True, False),
    (" (2017.12 .02)", False, False),
    (" (2017 . 12 . 02.)", False, False),
    (" 시행일: (2017 / 12 / 01)", True, False),
    (" (2017.12 .XX)", False, True),
    (" (2017 . 12)", False, True),
    (" (시행일 미상)", False, True),
    (" 시행일: 2017.12 .XX", False, True),
])
def test_mohw_predecessor_date_spacing_and_unreadable_dates(hira_input, capsys, suffix, suppressed, warning):
    data, popup, row, _ = hira_input
    shutil.rmtree(popup.parent)
    document = {"version": {"발령번호": "2020-10", "시행일자": "20200101"},
                "entries": [{"class_no": "119", "block_identity": "[119]celecoxib캡슐제",
                             "title": "Celecoxib 캡슐제(품명: 세레브렉스캡슐 등)",
                             "body": f"복지부 기준\n변경 전 고시번호 고시 제2017-215호{suffix}"}]}
    selected, excluded = select_baselines([document], data, as_of="20261203")
    assert selected == ([] if suppressed else [row])
    assert len(excluded) == int(suppressed)
    diagnostic = capsys.readouterr().err
    assert ("변경 전 고시 시행일 확인 필요" in diagnostic) == warning
    if warning:
        assert all(value in diagnostic for value in (row["popup_id"], "2017-215", "2020-10"))


@pytest.mark.parametrize("field,diagnostic", [
    ("title", "제목·본문"), ("text", "제목·본문"), ("class_no", "분류"),
    ("notice_no", "고시번호"), ("effective", "시행일"),
])
def test_cached_sources_reject_coordinated_snapshot_edits(hira_input, field, diagnostic):
    data, _, row, save = hira_input
    field_values = {"title": row["title"].replace("쎄레브렉스캡슐", "다른제품"), "text": "본문 변경",
                    "class_no": "999", "notice_no": "2017-216", "effective": "20000101"}
    row[field] = field_values[field]
    row["item_id"] = f"[{row['class_no']}]celecoxib경구제"
    reference = {key: row[key] for key in ("notice_no", "effective")}
    row["date_evidence"].update(reference=reference, sha256=digest(reference))
    save()
    with pytest.raises(ValueError, match=diagnostic):
        check_cached_sources(data)


@pytest.mark.parametrize(("old", "new"), [
    ("</span>고시</li>", "</span>심사지침</li>"),
    ("고시 제2017-215호(약제)", "공고 제2017-215호(약제)"),
    ("고시 제2017-215호(약제)", "제2017-216호(약제)"),
])
def test_build_rejects_popup_notice_mismatch(hira_input, tmp_path, old, new):
    data, popup, _, _ = hira_input
    popup.write_text(popup.read_text().replace(old, new))
    output = tmp_path / "preview"
    with pytest.raises(HiraPublicationError, match="분류·관련근거"):
        publish(data, output, replace_output=False)
    assert not output.exists()


@pytest.mark.parametrize("damage", ["missing_snapshot", "missing_manifest", "both_missing", "empty", "truncated"])
def test_hira_publication_requires_complete_snapshot(hira_input, damage):
    data, _, row, _ = hira_input
    if damage in {"missing_snapshot", "both_missing"}:
        (data / SNAPSHOT).unlink()
    if damage in {"missing_manifest", "both_missing"}:
        (data / MANIFEST).unlink()
    if damage == "empty":
        atomic_json(data / SNAPSHOT, [])
    if damage == "truncated":
        manifest = json.loads((data / MANIFEST).read_text(encoding="utf-8"))
        manifest["record_count"] = 2
        manifest["included_ids"].append("20190101/0002/1")
        manifest["candidate_ids"].append("20190101/0002/1")
        atomic_json(data / MANIFEST, manifest)
        assert json.loads((data / SNAPSHOT).read_text(encoding="utf-8")) == [row]
    assert verify.validate_hira_baselines([], data, required=True)
    if damage != "both_missing":
        assert verify.validate_hira_baselines([], data)
    else:
        assert verify.validate_hira_baselines([], data) == []


@pytest.mark.parametrize("corruption,diagnostic", [
    ("url", "인증정보"), ("embedded_url", "인증정보"),
    ("notice", "시행일"), ("date", "시행일"), ("end", "시행일"), ("identity", "식별자"),
    ("body", "원문·근거"),
])
def test_gate_rejects_corrupt_hira_snapshot(hira_input, corruption, diagnostic):
    data, popup, row, save = hira_input
    if corruption == "url":
        row["popup_url"] += "&%61pi_key=example"
    elif corruption == "embedded_url":
        row["text"] += "\nhttps://example.com/details?%61pi_key=example"
    elif corruption == "notice":
        row["notice_no"] = "2017-216"
    elif corruption == "date":
        row["effective"] = "20171202"
    elif corruption == "end":
        row["valid_to"] = "20200101"
    elif corruption == "identity":
        row["item_id"] = "[000]unrelated"
    else:
        atomic_json(data / SNAPSHOT, [{**row, "text": "본문 변경"}])
        shutil.rmtree(popup.parent)
    if corruption != "body":
        save()
    (error,) = verify.validate_hira_baselines([], data)
    assert diagnostic in error
    with pytest.raises(ValueError, match=diagnostic):
        ingest_site_baselines([], data)


def test_handbook_fallback_uses_cited_date_and_pinned_digest(hira_input):
    data, popup, row, save = hira_input
    shutil.rmtree(popup.parent)
    reference = {
        "url": "https://repository.hira.or.kr/bitstream/2019.oak/1277/2/handbook.pdf#page=20",
        "pdf_sha256": "a" * 64, "citation": "Celecoxib 경구제 고시 제2017-215호 17.12.1. 92",
    }
    row["date_evidence"] = {"kind": "handbook", "reference": reference, "sha256": digest(reference)}
    save()
    assert verify.validate_hira_baselines([], data) == []
    row["effective"] = "20000101"
    save()
    assert "시행일" in verify.validate_hira_baselines([], data)[0]
    row["effective"] = "20171201"
    reference["citation"] += " 위조"
    save()
    assert "시행일" in verify.validate_hira_baselines([], data)[0]


def test_cached_handbook_binds_citation_page_digest_and_inferred_class(hira_input, monkeypatch):
    import pypdf

    data, popup, row, save = hira_input
    write_list(popup.parent, [(row["popup_id"], row["title"], row["notice_no"])])
    payload = popup.read_bytes().split("■".encode())[0] + b"</div>"
    popup.write_bytes(payload)
    row["popup_sha256"] = hashlib.sha256(payload).hexdigest()
    pdf = popup.parent / "drug-criteria-2017.pdf"
    pdf.write_bytes(b"reference fixture")
    line = "Celecoxib 경구제 고시 제2017-215호 17.12.1. 92"
    empty = SimpleNamespace(extract_text=lambda: "")
    index_page = SimpleNamespace(extract_text=lambda: f"✤ 114 해열진통소염제\n{line}")
    monkeypatch.setattr(pypdf, "PdfReader", lambda path: SimpleNamespace(pages=[empty] * 19 + [index_page]))
    reference = {"url": f"{CLASS_REFERENCE_2017}#page=20", "citation": line,
                 "pdf_sha256": hashlib.sha256(pdf.read_bytes()).hexdigest()}
    row["date_evidence"] = {"kind": "handbook", "reference": reference, "sha256": digest(reference)}
    save()
    assert verify.validate_hira_baselines([], data) == []
    for field, value in [("citation", line + " 변경"), ("pdf_sha256", "a" * 64),
                         ("url", f"{CLASS_REFERENCE_2017}#page=19")]:
        original = reference[field]
        reference[field] = value
        row["date_evidence"]["sha256"] = digest(reference)
        save()
        with pytest.raises(ValueError, match="PDF 인용 또는 SHA-256"):
            check_cached_sources(data)
        reference[field] = original
    row["date_evidence"]["sha256"] = digest(reference)
    row.update(class_no="999", item_id="[999]celecoxib경구제")
    save()
    with pytest.raises(ValueError, match="분류"):
        check_cached_sources(data)


@pytest.fixture
def paired_hira_publication(hira_input, monkeypatch):
    from zipfile import ZipFile

    from drug_criteria.ingest import drug as ingest
    from tests.site_test_support import search_db_document

    data, _, row, _ = hira_input
    raw = data / "raw"
    source = raw / "20260401_2026-92" / "별지.hwpx"
    source.parent.mkdir(parents=True)
    with ZipFile(source, "w") as archive:
        archive.writestr(
            "Contents/section0.xml",
            "<sec><p><run><t>환자 군의 5%였습니다.</t></run></p>"
            "<p><run><t>이러한 NICE의 언급을 검토했습니다.</t></run></p></sec>",
        )
    document = search_db_document()
    attachment = document["attachments"][0]
    attachment.update(size=source.stat().st_size, sha256=hashlib.sha256(source.read_bytes()).hexdigest())
    document["entries"][0].update(
        body="환자\n군의 5%였습니다.\n이러한 NICE의 언급을 검토했습니다.",
        line_cells=[None, None, None], attachment_sha256=attachment["sha256"],
    )
    document.update(complete=True, schema_version=1)

    def parse_notices():
        ingest._write_version(document)
        return [document]

    monkeypatch.setattr(ingest, "DATA", data)
    monkeypatch.setattr(ingest, "RAW", raw)
    monkeypatch.setattr(ingest, "NORMALIZED", data / "normalized")
    monkeypatch.setattr(ingest, "DB_PATH", data / "criteria.db")
    monkeypatch.setattr(ingest, "parse_notices", parse_notices)
    ingest.ingest(prepare_hira=prepare_hira)
    return data, row


def publication_files(root):
    return {path.relative_to(root): path.read_bytes() for path in root.rglob("*") if path.is_file()}


@pytest.fixture
def legacy_publication(paired_hira_publication):
    data, _ = paired_hira_publication
    normalized = data / "normalized"
    documents = load_normalized(normalized)
    database = data / "criteria.db"
    prepared = with_ingested_wraps(documents, database)
    return {
        "schema_version": 1,
        "normalized_sha256": normalized_set_sha256(normalized, normalized.glob("*.json")),
        "hira_inputs": {name: file_sha256(data / name) for name in (SNAPSHOT, MANIFEST)},
        "hira_as_of": today_kst(),
        "db_sha256": file_sha256(database),
        "criterion_wraps": {
            doc["version"]["행정규칙일련번호"]: [list(entry["criterion_wraps"].items())
                                          for entry in doc["entries"]]
            for doc in prepared
        },
        "hira_documents": ingest_site_baselines(documents, data),
    }


def test_supplied_inputs_render_without_raw_cache_or_db(paired_hira_publication, tmp_path):
    data, row = paired_hira_publication
    normal = tmp_path / "normal"
    publish(data, normal, include_hira=True)
    assert not (data / "publication-inputs.json").exists()
    documents = load_normalized(data / "normalized")
    publication = build_site.prepare_publication(data, documents, paired=True, include_hira=True)

    isolated = tmp_path / "isolated"
    isolated.mkdir()
    for name in (SNAPSHOT, MANIFEST, "drug_class_names.json"):
        shutil.copyfile(data / name, isolated / name)
    assert not (isolated / "raw").exists()
    assert not (isolated / PORTAL).exists()
    assert not (isolated / "criteria.db").exists()

    output = tmp_path / "rendered"
    supplied = (publication.documents, publication.hira_documents, tuple(publication.hira_excluded_ids))
    subprocess.run([sys.executable, "-c", """
import sys
from ast import literal_eval
from pathlib import Path

from drug_criteria.contracts.publication import PublicationRecords
from drug_criteria.site.build import build_output
from drug_criteria.site.inputs import load_site_inputs

data, public = map(Path, sys.argv[1:3])
documents, hira, excluded = literal_eval(sys.argv[3])
records = PublicationRecords(documents, hira, frozenset(excluded))
build_output(public, load_site_inputs(data, publication=records, include_hira=True))
forbidden = ("parsing", "sources", "ingest", "l1", "verify")
assert not any(name.split(".")[1] in forbidden
               for name in sys.modules if name.startswith("drug_criteria."))
assert {"pypdf", "rhwp", "sqlite3"}.isdisjoint(sys.modules)
""", str(isolated), str(output), repr(supplied)], cwd=Path(__file__).resolve().parents[1], check=True)
    assert publication_files(normal) == publication_files(output)
    rows = json.loads((output / "search-index.json").read_bytes())
    assert any("환자 군의 5%" in item["body"] for item in rows)
    assert any(item.get("hira_url") == row["popup_url"] for item in rows)


def test_rehashed_empty_hira_cache_cannot_remove_reviewed_documents(
    paired_hira_publication, legacy_publication, tmp_path
):
    data, row = paired_hira_publication
    shutil.rmtree(data / "raw")
    normal = tmp_path / "normal"
    publish(data, normal, include_hira=True)
    payload = {**legacy_publication, "schema_version": 2, "hira_documents": []}
    atomic_json(data / "publication-inputs.json", {**payload, "payload_sha256": digest(payload)})

    with pytest.raises(PublicationInputError, match="python ingest.py"):
        load_site_inputs(data, include_hira=True)
    publication = build_site.prepare_publication(
        data, load_normalized(data / "normalized"), paired=True, include_hira=True
    )
    with pytest.raises(HiraPublicationError, match="스냅샷의 수록 목록과 다릅니다"):
        load_site_inputs(data, publication=replace(publication, hira_documents=[]), include_hira=True)

    output = tmp_path / "recovered"
    publish(data, output, include_hira=True)
    assert publication_files(output) == publication_files(normal)
    rows = json.loads((output / "search-index.json").read_bytes())
    assert [item["hira_url"] for item in rows if item.get("hira_url")] == [row["popup_url"]]


def test_rehashed_empty_joins_require_paired_database_or_verified_raw(
    paired_hira_publication, legacy_publication, tmp_path, monkeypatch
):
    data, _ = paired_hira_publication
    normal = tmp_path / "normal"
    publish(data, normal, include_hira=True)
    wraps, = legacy_publication["criterion_wraps"].values()
    assert wraps == [[(1, " ")]]
    payload = {**legacy_publication, "schema_version": 2}
    wraps[0].clear()
    atomic_json(data / "publication-inputs.json", {**payload, "payload_sha256": digest(payload)})
    (data / "criteria.db").unlink()

    raw_output = tmp_path / "from-raw"
    publish(data, raw_output, include_hira=True)
    assert publication_files(raw_output) == publication_files(normal)

    shutil.rmtree(data / "raw")
    output = tmp_path / "public"
    monkeypatch.setattr(build_site, "DATA", data)
    monkeypatch.setattr(sys, "argv", ["build_site", "--include-hira", "--output", str(output)])
    with pytest.raises(SystemExit, match=r"첨부 문단을 확인할 수 없습니다.*python ingest.py"):
        build_site.main()
    with pytest.raises(PublicationInputError, match="python ingest.py"):
        load_site_inputs(data, include_hira=True)
    assert not output.exists()


@pytest.mark.parametrize("cache", ["schema-1", "invalid-json", "unreadable", "mismatched", "missing"])
@pytest.mark.parametrize("evidence", ["database", "raw"])
def test_legacy_cache_does_not_block_publication_recovery(
    paired_hira_publication, legacy_publication, tmp_path, cache, evidence
):
    data, _ = paired_hira_publication
    normal = tmp_path / "normal"
    publish(data, normal, include_hira=True)
    path = data / "publication-inputs.json"
    if cache == "schema-1":
        atomic_json(path, legacy_publication)
    elif cache == "invalid-json":
        path.write_text("{", encoding="utf-8")
    elif cache == "unreadable":
        path.mkdir()
    elif cache == "mismatched":
        payload = {**legacy_publication, "schema_version": 2, "normalized_sha256": "stale"}
        atomic_json(path, {**payload, "payload_sha256": digest(payload)})
    if evidence == "database":
        shutil.rmtree(data / "raw")
    else:
        (data / "criteria.db").unlink()
    output = tmp_path / "recovered"
    publish(data, output, include_hira=True)
    assert publication_files(output) == publication_files(normal)


def test_include_hira_ignores_incomplete_cache_after_ingest(paired_hira_publication, tmp_path, monkeypatch):
    data, _ = paired_hira_publication
    raw = data / PORTAL / "raw"
    shutil.rmtree(raw)
    raw.mkdir()
    public = tmp_path / "public"
    monkeypatch.setattr(build_site, "DATA", data)
    monkeypatch.setattr(sys, "argv", ["build_site", "--include-hira", "--output", str(public)])
    build_site.main()
    assert (public / "index.html").exists()
