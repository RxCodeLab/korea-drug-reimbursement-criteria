import json

import pytest

from drug_criteria.contracts.criteria_constants import norm_title

from drug_criteria.l1.mohw_drug import consolidate_notices, link_revisions, validate


ITEM = "[219]예시"
DIGEST = "a" * 64


def notice(seq, number, issued, date):
    return {"행정규칙일련번호": seq, "발령번호": number, "발령일자": issued, "시행일자": date}


def save_notice(directory, version, action, body, title="예시", class_no="219"):
    path = directory / f"{version['행정규칙일련번호']}.json"
    path.write_text(json.dumps({
        "version": version,
        "complete": True,
        "attachments": [{"ordinal": 1, "sha256": DIGEST, "source_url": "https://law.go.kr/attachment"}],
        "entries": [{"action": action, "title": title, "class_no": class_no,
                     "class_header": f"[{class_no}]", "block_identity": norm_title(class_no, title), "body": body,
                     "attachment_ordinal": 1, "attachment_sha256": DIGEST}],
    }), encoding="utf-8")


def test_same_effective_date_uses_issue_date_then_numeric_notice_number(tmp_path):
    original = notice("1", "2024-100", "20240101", "20240201")
    next_notice = notice("2", "2024-9", "20240102", "20240201")
    last = notice("3", "2024-10", "20240102", "20240201")
    for version, body in ((original, "원문"), (next_notice, "개정문"), (last, "최종문")):
        save_notice(tmp_path, version, "변경", body)
    history, unplaced = consolidate_notices([last, original, next_notice], tmp_path)
    records = link_revisions(history)
    validate(records)
    assert [row["text"] for row in records] == ["최종문"]
    assert [row["source"]["notice_no"] for row in unplaced] == ["2024-100", "2024-9"]


def test_deletion_closes_previous_revision_and_can_be_superseded(tmp_path):
    first = notice("1", "2024-10", "20240101", "20240201")
    removal = notice("2", "2024-11", "20240201", "20240301")
    restored = notice("3", "2024-12", "20240301", "20240401")
    for version, action, text in ((first, "신설", "기준"), (removal, "삭제", "<삭 제>"),
                                  (restored, "신설", "새 기준")):
        save_notice(tmp_path, version, action, text)
    history, unplaced = consolidate_notices([first, removal, restored], tmp_path)
    records = link_revisions(history)
    validate(records)
    assert not unplaced
    assert [row["valid_to"] for row in records] == ["20240301", "20240401", None]
    assert [row["status"] for row in records] == ["in_force", "deleted", "in_force"]
    assert records[1]["text"] == ""
    assert records[2]["supersedes"] == records[1]["revision_id"]


def test_validation_rejects_an_overlapping_history(tmp_path):
    first = notice("1", "2024-10", "20240101", "20240201")
    later = notice("2", "2024-11", "20240201", "20240301")
    save_notice(tmp_path, first, "신설", "기준")
    save_notice(tmp_path, later, "변경", "개정 기준")
    history, _ = consolidate_notices([first, later], tmp_path)
    records = link_revisions(history)
    records[0]["valid_to"] = "20240302"
    with pytest.raises(ValueError, match="유효기간"):
        validate(records)


def portal_item(item_id, number, effective, body="포털 전문", **fields):
    return {"id": "20261201/0005/1", "item_id": item_id, "match": "matched",
            "notice_no": number, "effective": effective, "current_references": [],
            "superseded": None, "text": body, "mtgHmeDd": "20261201", "history": [],
            "url": "https://www.hira.or.kr/popup", "html_sha256": DIGEST, **fields}


@pytest.mark.parametrize(("name", "predecessor"), [
    ("Golimumab", "2026-176"), ("Guselkumab", "2026-117"),
])
def test_2026_242_replaces_prior_clause_on_december_first(tmp_path, name, predecessor):
    from drug_criteria.l1.drug_evidence import audit_current_references, compare_current
    from drug_criteria.l1.mohw_drug import flag_reference_gaps, validate_sources

    first = notice("1", predecessor, "20260831", "20260901")
    amended = notice("2", "2026-242", "20261127", "20261201")
    item_id = f"[142]{name.lower()}주사제"
    for version, text in [(first, "가. 기존 조건"), (amended, "가. 개정 조건")]:
        save_notice(tmp_path, version, "변경", text, name + " 주사제", "142")
    portal = portal_item(item_id, "2026-242", "20261201", "가. 개정 조건")
    old, old_unplaced = consolidate_notices([first], tmp_path)
    issues = audit_current_references(old, [portal], [first])
    assert [(issue["notice_no"], issue["absent"], issue["newer"]) for issue in issues] == [
        ("2026-242", True, True),
    ]
    flag_reference_gaps(old, issues, old_unplaced)
    assert old[item_id][-1]["source"]["end_unknown"]
    mismatch = compare_current(link_revisions(old), [portal], "20261203")["sample"][0]
    assert mismatch["verdict"] == "not_comparable"
    assert mismatch["similarity"] is None
    assert set(mismatch["causes"]) == {"notice_mismatch", "effective_mismatch", "unverified_successor"}

    notices = [first, amended]
    history, unplaced = consolidate_notices(notices, tmp_path)
    assert audit_current_references(history, [portal], notices) == []
    before, after = link_revisions(history)
    assert before["valid_to"] == after["valid_from"] == "20261201"
    assert (after["action"], after["text"], after["source"]["notice_no"]) == (
        "변경", "가. 개정 조건", "2026-242",
    )
    assert compare_current([before, after], [portal], "20261203")["sample"][0]["verdict"] == "exact"
    validate_sources([before, after], notices, tmp_path, [], unplaced)
    after["text"] = "가. 기존 조건"
    with pytest.raises(ValueError, match="원문|본문"):
        validate_sources([before, after], notices, tmp_path, [], unplaced)


@pytest.mark.parametrize(("name", "omission"), [
    ("Baricitinib", "（생  략）"), ("Tofacitinib", "【 현 행 과 같 음 】"),
    ("Upadacitinib", "〈이 하 생 략〉"), ("Upadacitinib", "…"),
])
def test_2022_211_retains_amendment_with_unresolved_omission(tmp_path, name, omission):
    from drug_criteria.l1.mohw_drug import validate_sources

    may = notice("1", "2022-111", "20220428", "20220501")
    september = notice("2", "2022-211", "20220901", "20220901")
    save_notice(tmp_path, may, "변경", "1. (현행과 같음)\n2. 피부염 대상 신설", name + " 경구제", "142")
    save_notice(tmp_path, september, "변경", f"1. 투여대상\n{omission}\n- 다만, 새 제한",
                name + " 경구제", "142")
    history, unplaced = consolidate_notices([may, september], tmp_path)
    records = link_revisions(history)
    validate(records)
    validate_sources(records, [may, september], tmp_path, [], unplaced)
    assert not unplaced
    assert records[0]["valid_to"] == "20220901"
    assert records[0]["source"]["baseline_missing"]
    assert records[0]["source"]["partial"]
    assert (records[1]["valid_from"], records[1]["action"]) == ("20220901", "변경")
    assert records[1]["source"]["partial"]
    assert records[1]["source"]["unresolved"] == ["생략 범위 확인 필요 (원문 2행)"]
    assert "다만, 새 제한" in records[1]["text"]


def test_restores_only_scoped_clause_and_preserves_changed_clause(tmp_path):
    from drug_criteria.l1.mohw_drug import validate_sources

    first = notice("1", "2021-100", "20210429", "20210501")
    second = notice("2", "2022-111", "20220428", "20220501")
    save_notice(tmp_path, first, "신설", "가. 이전 대상\n 1) 하위 요건\n나. 이전 제한")
    save_notice(tmp_path, second, "변경", "가. [현 행 과 같 음]\n나. 새 제한")
    history, unplaced = consolidate_notices([first, second], tmp_path)
    records = link_revisions(history)
    validate(records)
    validate_sources(records, [first, second], tmp_path, [], unplaced)
    assert records[-1]["text"] == "가. 이전 대상\n 1) 하위 요건\n나. 새 제한"
    assert records[-1]["source"]["restored_lines"] == [1]
    assert records[-1]["source"]["restored_from"]["notice_no"] == "2021-100"
    assert not records[-1]["source"].get("partial")


def test_first_amendment_records_hira_predecessor(tmp_path):
    from drug_criteria.l1.mohw_drug import attach_predecessors

    version = notice("1", "2022-184", "20220729", "20220801")
    save_notice(tmp_path, version, "변경", "가. 개정 기준", "Etomidate 주사제", "111")
    history, _ = consolidate_notices([version], tmp_path)
    item_id = "[111]etomidate주사제"
    portal = portal_item(item_id, "2022-184", "20220801")
    portal["history"] = [{"notice_no": "2013-127", "effective": "20130901"}]
    attach_predecessors(history, [portal])
    source = history[item_id][0]["source"]
    assert source["baseline_missing"]
    assert source["predecessor_references"][0]["notice_no"] == "2013-127"
    assert source["predecessor_references"][0]["effective"] == "20130901"


@pytest.mark.parametrize(("title", "code"), [("Atosiban 주사제", "259"), ("Odevixibat 경구제", "391")])
def test_2025_177_repeated_annex_does_not_recreate_criterion(tmp_path, title, code):
    first = notice("1", "2025-169", "20250926", "20251001")
    repeated = notice("2", "2025-177", "20251029", "20251101")
    for version in (first, repeated):
        save_notice(tmp_path, version, "신설", "가. 동일 기준", title, code)
    history, unplaced = consolidate_notices([first, repeated], tmp_path)
    records = link_revisions(history)
    validate(records)
    assert [(r["valid_from"], r["valid_to"], r["action"]) for r in records] == [
        ("20251001", None, "신설"),
    ]
    assert unplaced[0]["source"]["notice_no"] == "2025-177"
    assert unplaced[0]["prior_source"]["notice_no"] == "2025-169"


def test_verapamil_different_products_have_separate_creations(tmp_path):
    first = notice("1", "2022-207", "20220831", "20220901")
    second = notice("2", "2026-92", "20260422", "20260501")
    save_notice(tmp_path, first, "신설", "가. 관상동맥주입", "Verapamil HCl 주사제(품명: 일성이솦틴주)", "217")
    save_notice(tmp_path, second, "신설", "가. 협심증, 부정맥", "Verapamil HCl 주사제(품명: 비아트리스이솝틴주)", "217")
    history, unplaced = consolidate_notices([first, second], tmp_path)
    records = link_revisions(history)
    validate(records)
    assert not unplaced
    assert len(history) == 2
    assert [(row["valid_from"], row["action"], row["text"]) for row in records] == [
        ("20220901", "신설", "가. 관상동맥주입"), ("20260501", "신설", "가. 협심증, 부정맥"),
    ]


def test_decoded_query_check_covers_nested_logs_and_invalid_baseline():
    from drug_criteria.l1.mohw_drug import add_portal_baselines
    from drug_criteria.infra.checked_files import source_allowed, validate_credential_fields

    url = "https://www.hira.or.kr/popup?x=1&amp;%73erviceKey=fixture"
    assert not source_allowed(url)
    with pytest.raises(ValueError, match="인증정보"):
        validate_credential_fields({"source": {"predecessors": [{"url": url}]}})
    item = portal_item(ITEM, "2013-127", None, issued=None, published="20130901",
                       title="예시", path=["Ⅱ. 약제"], effective_source=None)
    item.update(match="hira_only", url=url)
    history, unplaced = {}, []
    add_portal_baselines(history, unplaced, [item], "20261203")
    assert not history
    assert unplaced[0]["source"]["url"] is None
    validate_credential_fields(unplaced)
    item["url"] = "https://www.hira.or.kr/popup"
    add_portal_baselines(history, unplaced, [item], "20261203")
    records = link_revisions(history)
    validate(records)
    assert records[0]["valid_from"] is None
    assert records[0]["source"]["start_unknown"]
    assert records[0]["source"]["issued"] is None
    assert records[0]["source"]["posted"] == "20130901"


def test_2022_211_restores_known_atopy_clause_before_new_proviso(tmp_path):
    from drug_criteria.l1.mohw_drug import validate_sources

    may = notice("1", "2022-111", "20220428", "20220501")
    september = notice("2", "2022-211", "20220901", "20220901")
    title = "Baricitinib 경구제"
    save_notice(tmp_path, may, "변경",
                "1. 관절염\n 가. (현행과 같음)\n2. 피부염\n 가. 투여대상\n  1) 알려진 요건\n 나. 평가방법",
                title, "142")
    save_notice(tmp_path, september, "변경",
                "1. 관절염\n 가. [생 략]\n2. 피부염\n 가. 투여대상\n  (생  략)\n - 다만, 새 제외 요건\n(생 략)",
                title, "142")
    history, unplaced = consolidate_notices([may, september], tmp_path)
    records = link_revisions(history)
    validate(records)
    validate_sources(records, [may, september], tmp_path, [], unplaced)
    assert records[1]["source"]["restored_lines"] == [5]
    assert records[1]["source"]["partial"]
    assert "1) 알려진 요건\n - 다만, 새 제외 요건" in records[1]["text"]
    assert "[생 략]" in records[1]["text"]


def test_drug_ledger_after_offline_inventory_refresh(tmp_path, monkeypatch):
    import sys

    from drug_criteria.cli import audit_hira_drug, consolidate_drug

    version = notice("1", "2024-37", "20240229", "20240301")
    title = "예시 흡입제"
    normalized = tmp_path / "normalized"
    normalized.mkdir()
    versions = tmp_path / "versions.json"
    versions.write_text("[]")
    portal = tmp_path / "hira_portal"
    raw = portal / "raw"
    raw.mkdir(parents=True)
    (raw / "list-001.html").write_text(
        '<span class="fcO">1</span>건 [1/1페이지]'
        '<tr><td class="col-tit"><a href="javascript:viewInsuAdtCrtr(1,\'20240301\',\'1\',\'0005\',\'1\')">'
        f'{title}</a></td><td class="col-num2">고시 제2024-37호(약제)</td></tr>',
    )
    (raw / "popup-20240301-0005-1.html").write_text(
        f'<div class="title">{title}</div><ul class="writer"><li>게시일 2024.03.01</li></ul>'
        '<div class="view">급여   기준\n■ 고시 개정 고시번호\n고시 제2024-37호 (2024.03.01)</div>',
    )
    stale = portal / "drug_items.json"
    refreshed = portal / "refreshed.json"
    audit_args = ["audit_hira_drug", "--offline", "--data-dir", str(tmp_path), "--portal-dir", str(portal),
                  "--inventory", str(stale), "--as-of", "20261203"]
    monkeypatch.setattr(sys, "argv", audit_args)
    audit_hira_drug.main()
    before, = json.loads(stale.read_text())["items"]
    assert (before["match"], before["item_id"]) == ("hira_only", "[미상]예시흡입제")

    save_notice(normalized, version, "변경", "급여 기준", title, "229")
    versions.write_text(json.dumps([version]))
    monkeypatch.setattr(sys, "argv", [*audit_args, "--output", str(refreshed)])
    audit_hira_drug.main()
    after, = json.loads(refreshed.read_text())["items"]
    assert (after["match"], after["item_id"], after["effective"]) == ("matched", "[229]예시흡입제", "20240301")

    for inventory in (stale, refreshed):
        output = tmp_path / inventory.stem
        monkeypatch.setattr(sys, "argv", ["consolidate_drug", "--data-dir", str(tmp_path), "--portal", str(inventory),
                                          "--output-dir", str(output), "--as-of", "20261203"])
        consolidate_drug.main()
        row, = (json.loads(line) for line in (output / "mohw_drug.jsonl").read_text().splitlines())
        assert (row["item_id"], row["source"]["publisher"], row["valid_to"]) == ("[229]예시흡입제", "MOHW", None)
        unplaced = (output / "mohw_drug.unplaced.jsonl").read_text().splitlines()
        if inventory == stale:
            removed, = map(json.loads, unplaced)
            assert removed["source"]["locator"] == "20240301/0005/1#.view"
            assert removed["source"]["superseded_by"]["revision_id"] == row["revision_id"]
            assert removed["source"]["superseded_by"]["attachment_sha256"] == DIGEST
        else:
            assert unplaced == []


@pytest.mark.parametrize(("official_body", "portal_changes", "later_action", "second_candidate"), [
    ("시험점수 10²점", {"text": "시험점수 102점"}, None, False),
    ("시험점수（10）", {"text": "시험점수(10)"}, None, False),
    ("시험점수 10점", {"path": ["항암제 급여"]}, None, False),
    ("시험점수 10점", {"match": "ambiguous"}, None, False),
    ("시험점수 10점", {"html_sha256": None}, None, False),
    ("시험점수 10점", {}, "삭제", False),
    ("시험점수 10점", {}, "변경", False),
    ("시험점수 10점", {}, None, True),
])
def test_unclassified_hira_keeps_near_matches(tmp_path, official_body, portal_changes, later_action, second_candidate):
    from drug_criteria.l1.mohw_drug import add_portal_baselines

    version = notice("1", "2024-37", "20240229", "20240301")
    save_notice(tmp_path, version, "신설", official_body)
    if second_candidate:
        path = tmp_path / "1.json"
        document = json.loads(path.read_text())
        document["entries"].append({
            **document["entries"][0],
            "class_no": "229", "class_header": "[229]", "block_identity": "[229]예시",
        })
        path.write_text(json.dumps(document))
    notices = [version]
    if later_action:
        later = notice("2", "2025-1", "20250101", "20250101")
        save_notice(tmp_path, later, later_action, "개정문")
        notices.append(later)

    source_bodies = {}
    history, unplaced = consolidate_notices(notices, tmp_path, source_bodies=source_bodies)
    item = portal_item("[미상]예시", "2024-37", "20240301", "시험점수 10점", match="hira_only",
                       issued="20240229", published="20240301", effective_source="본문 시행일",
                       path=["Ⅱ. 약제"], title="예시")
    item.update(portal_changes)
    add_portal_baselines(history, unplaced, [item], "20261203", source_bodies=source_bodies)

    if item["html_sha256"]:
        assert history[item["item_id"]][0]["source"]["publisher"] == "HIRA"
        assert not unplaced
    else:
        assert item["item_id"] not in history
        assert [(row["item_id"], row["reason"]) for row in unplaced] == [(item["item_id"], "HIRA 출처 확인 필요")]
        assert unplaced[0]["source"]["locator"] == item["id"] + "#.view"


@pytest.mark.parametrize("case", ["matching-first", "matching-last", "end_unknown", "unverified_successors",
                                  "(중략)", "(생략)", "official-omission"])
def test_unclassified_hira_keeps_ties_and_incomplete_mohw_copies(case):
    from drug_criteria.l1.mohw_drug import add_portal_baselines, revision

    official_id, hira_id = "[229]예시", "[미상]예시"
    day, notice_no, locator = "20240301", "2024-37", "1:3:example"
    body = "가. 이전 세부 기준\n나. 투여 기준"
    source = {"publisher": "MOHW", "notice_no": notice_no, "locator": locator, "attachment_sha256": DIGEST}
    if case == "end_unknown":
        source[case] = True
    elif case == "unverified_successors":
        source[case] = [{"notice_no": "2025-1", "effective": "20250101"}]
    original = f"가. {case}\n나. 투여 기준" if case.startswith("(") else body
    official_body = "가. (중략)\n나. 투여 기준" if case == "official-omission" else body
    official = revision(official_id, day, "변경", "예시", ["Ⅱ. 약제", "[229] 기타"], official_body, source)
    item = portal_item(hira_id, notice_no, day, original, match="hira_only", issued="20240229",
                       published=day, effective_source="본문 시행일", path=["Ⅱ. 약제"], title="예시")
    items = [item]
    if case in {"matching-first", "matching-last"}:
        alternate = {**item, "id": f"{day}/0001/2", "text": "다른 적응증"}
        items.insert(int(case == "matching-first"), alternate)

    history = {official_id: [official]}
    unplaced = []
    add_portal_baselines(history, unplaced, items, "20261203", source_bodies={locator: original})

    baseline, = history[hira_id]
    assert baseline["source"]["publisher"] == "HIRA"
    assert baseline["source"]["locator"] == item["id"] + "#.view"
    assert not any(row["source"].get("superseded_by") for row in unplaced)
    if len(items) == 2:
        assert baseline["source"]["partial"]
        assert [row["source"]["locator"] for row in unplaced] == [alternate["id"] + "#.view"]


@pytest.mark.parametrize("marker", ["중략", "후략", "생략", "이하 생략", "앞부분 생략", "이하 같음"])
@pytest.mark.parametrize("wrapper", ["{}", "({})", "[{}]"])
@pytest.mark.parametrize("both_bodies", [False, True])
def test_unclassified_hira_keeps_excerpt_with_omission_marker(marker, wrapper, both_bodies):
    from drug_criteria.l1.mohw_drug import add_portal_baselines, incomplete_copy, revision

    official_id, hira_id = "[229]예시", "[미상]예시"
    day, notice_no, locator = "20240301", "2024-37", "1:3:example"
    body = f"가. {wrapper.format(marker)}\n나. 투여"
    source = {"publisher": "MOHW", "notice_no": notice_no, "locator": locator, "attachment_sha256": DIGEST}
    official = revision(official_id, day, "변경", "예시", ["Ⅱ. 약제", "[229] 기타"],
                        body if both_bodies else "가. 다른 기준\n나. 투여", source)
    item = portal_item(hira_id, notice_no, day, body, match="hira_only", issued="20240229",
                       published=day, effective_source="본문 시행일", path=["Ⅱ. 약제"], title="예시")
    history = {official_id: [official]}
    unplaced = []
    add_portal_baselines(history, unplaced, [item], "20261203", source_bodies={locator: body})

    assert incomplete_copy(body)
    assert history[hira_id][0]["source"]["publisher"] == "HIRA"
    assert not unplaced


@pytest.mark.parametrize(("body", "expected"), [
    ("가. 중략 나. 투여", True),
    ("가. 생략 나. 투여", True),
    ("가. 투여 (검사 결과 생략 가능)", False),
])
def test_inline_omission_markers(body, expected):
    from drug_criteria.l1.mohw_drug import incomplete_copy

    assert incomplete_copy(body) is expected


@pytest.mark.parametrize("superseded_first", [True, False])
def test_superseded_hira_popup_cannot_win_same_date_selection(superseded_first):
    from drug_criteria.l1.mohw_drug import add_portal_baselines

    day, notice_no, item_id = "20240301", "2024-37", "[미상]예시"
    current = portal_item(item_id, notice_no, day, "현행 기준", match="hira_only", issued="20240229",
                          published=day, effective_source="본문 시행일", path=["Ⅱ. 약제"], title="예시")
    current["id"] = f"{day}/0001/1"
    previous = {**current, "id": f"{day}/0001/2", "text": "이전 기준",
                "superseded": {"notice_no": notice_no, "effective": day}}
    items = [previous, current] if superseded_first else [current, previous]
    history, unplaced = {}, []
    add_portal_baselines(history, unplaced, items, "20261203")

    assert history[item_id][0]["source"]["locator"] == current["id"] + "#.view"
    assert [(row["source"]["locator"], row["reason"]) for row in unplaced] == [
        (previous["id"] + "#.view", "HIRA가 표시한 삭제·변경 이전 게시물"),
    ]
