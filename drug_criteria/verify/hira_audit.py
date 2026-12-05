import hashlib
import json
from collections import defaultdict

from drug_criteria.contracts.criteria_constants import norm_title
from drug_criteria.contracts.text_normalization import normalize_punctuation
from drug_criteria.l1.drug_evidence import (
    candidate_exclusion,
    matching_mohw_copies,
    mohw_exclusion,
    notice_order,
    predecessor_links,
    successor_chain,
)
from drug_criteria.parsing.hira_drug import HANDBOOK_CITATION, LIST_NOTICE, date_ok, parse_popup, popup_dates, popup_notice
from drug_criteria.sources.hira.cache import (
    PORTAL,
    cached_handbooks,
    cached_inventory,
    cached_list_rows,
    cached_popup_history,
    candidate_ledger,
    popup_path,
)
from drug_criteria.verify.hira_snapshot import HANDBOOK_URLS


def validate_publication_notices(rows, data):
    if not rows:
        return
    raw = data / PORTAL / "raw"
    ledger_notices = None
    if (data / "items/mohw_drug.jsonl").exists():
        ledger_notices = {popup_id: ledger["source"]["notice_no"] for popup_id, ledger in candidate_ledger(data)}
    for row in rows:
        popup_id = row["popup_id"]
        notice = row["notice_no"]
        if ledger_notices is not None and ledger_notices.get(popup_id) != notice:
            raise ValueError(f"HIRA 팝업 고시번호가 약제 원장과 다릅니다 [{popup_id}]")
        path = popup_path(raw, popup_id)
        if path.exists():
            payload = path.read_bytes()
            if popup_notice(payload) != notice:
                raise ValueError(f"HIRA 팝업 분류·관련근거가 약제 고시와 일치하지 않습니다 [{popup_id}]")
            if hashlib.sha256(payload).hexdigest() != row["popup_sha256"]:
                raise ValueError(f"HIRA 팝업 SHA-256이 일치하지 않습니다 [{popup_id}]")


def validate_audit_sources(rows, manifest, data, notices, index):
    raw = data / PORTAL / "raw"
    listed = cached_list_rows(raw)
    if raw.is_dir():
        handbook = cached_handbooks(raw)
        issued_dates = defaultdict(set)
        law_cache = raw.parent / "law_notice_dates.json"
        cached_notices = json.loads(law_cache.read_text(encoding="utf-8")) if law_cache.exists() else []
        for notice in [*notices.values(), *cached_notices]:
            issued_dates[notice["발령번호"]].add(notice["발령일자"])
        for row in rows:
            popup_id = row["popup_id"]
            payload = popup_path(raw, popup_id).read_bytes()
            if hashlib.sha256(payload).hexdigest() != row["popup_sha256"]:
                raise ValueError(f"HIRA 팝업 SHA-256이 일치하지 않습니다 [{popup_id}]")
            validate_cached_row(row, payload, listed.get(popup_id), handbook, issued_dates)
    validate_cached_membership(data, listed, rows, manifest, index)


def validate_cached_row(row, payload, metadata, handbook, issued_dates):
    popup_id = row["popup_id"]
    listed_notice = LIST_NOTICE.search(metadata["basis"]) if metadata else None
    if not listed_notice or listed_notice[1] != row["notice_no"]:
        raise ValueError(f"HIRA 팝업 목록의 고시번호가 일치하지 않습니다 [{popup_id}]")
    popup = parse_popup(payload, metadata)
    if (popup["title"] != row["title"] or normalize_punctuation(popup["text"]).strip() != row["text"]
            or popup["superseded"]):
        raise ValueError(f"HIRA 팝업 제목·본문 또는 시행 상태가 일치하지 않습니다 [{popup_id}]")
    kind = row["date_evidence"]["kind"]
    expected_dates = {row["effective"]} if kind == "popup" else set()
    known_issued = issued_dates.get(row["notice_no"], set())
    if (popup_dates(popup, row["notice_no"]) != expected_dates
            or any((ref["effective"] and ref["effective"] > row["effective"])
                   or notice_order(ref["notice_no"], "") > notice_order(row["notice_no"], "")
                   for ref in popup["current_references"])
            or (len(known_issued) == 1 and row["issued"] not in known_issued)):
        raise ValueError(f"HIRA 팝업 시행일·발령일 근거가 일치하지 않습니다 [{popup_id}]")
    citations, digests = handbook
    matches = citations.get((row["notice_no"], norm_title("", popup["head"])), set())
    classes = {class_no for class_no, _, _ in matches}
    expected_class = popup["class_no"] or (next(iter(classes)) if len(classes) == 1 else "미상")
    class_checkable = popup["class_no"] or len(digests) == len(HANDBOOK_URLS) or len(classes) == 1
    if class_checkable and row["class_no"] != expected_class:
        raise ValueError(f"HIRA 팝업·기준집 분류가 일치하지 않습니다 [{popup_id}]")
    if kind == "handbook":
        reference = row["date_evidence"]["reference"]
        url = reference["url"]
        pdf_url = url.split("#", 1)[0]
        if pdf_url in digests and (digests[pdf_url] != reference["pdf_sha256"]
                                  or not any((cited_url, line) == (url, reference["citation"])
                                             for _, cited_url, line in matches)):
            raise ValueError(f"HIRA 기준집 PDF 인용 또는 SHA-256이 일치하지 않습니다 [{popup_id}]")
        if pdf_url not in digests and any(url.startswith(prefix) and any(
                cached.startswith(prefix) for cached in digests) for prefix in HANDBOOK_URLS):
            raise ValueError(f"HIRA 기준집 PDF URL이 일치하지 않습니다 [{popup_id}]")


def validate_cached_membership(data, listed, rows, manifest, index):
    as_of = manifest["as_of"]
    by_popup, by_key, unresolved = cached_inventory(data)
    history = cached_popup_history(data / PORTAL / "raw", listed, by_popup, as_of)
    links = predecessor_links(history.values())
    decisions = {row["popup_id"]: row for row in [*rows, *manifest["excluded"]]}
    for popup_id, decision in decisions.items():
        if by_popup:
            item = by_popup.get(popup_id, {})
            if (item.get("match") != "hira_only" or item.get("item_id") != decision["item_id"]
                    or item.get("notice_no") != decision["notice_no"]
                    or ("effective" in decision and item.get("effective") != decision["effective"])
                    or (decision.get("reason_code") == "unknown_effective" and date_ok(item.get("effective")))):
                raise ValueError(f"HIRA 후보·시행일 근거가 감사 인벤토리와 다릅니다 [{popup_id}]")
        if popup_id in history or popup_id in links:
            chain = successor_chain(popup_id, history, links, as_of)
            if (bool(chain) != (decision.get("reason_code") == "hira_successor")
                    or chain != decision.get("successor_chain", [])):
                raise ValueError(f"HIRA 수록·제외 상태가 팝업 후속 고시 이력과 다릅니다 [{popup_id}]")
    if not (data / "items/mohw_drug.jsonl").exists():
        return
    ledger_rows = list(candidate_ledger(data))
    if len(ledger_rows) != len(decisions) or {popup_id for popup_id, _ in ledger_rows} != decisions.keys():
        raise ValueError("HIRA 후보 목록이 약제 원장과 다릅니다")
    for popup_id, ledger in ledger_rows:
        decision = decisions[popup_id]
        source = ledger["source"]
        if decision["item_id"] != ledger["item_id"] or decision["notice_no"] != source["notice_no"]:
            raise ValueError(f"HIRA 후보 식별자·고시번호가 약제 원장과 다릅니다 [{popup_id}]")
        code = decision.get("reason_code")
        if code == "hira_successor":
            continue
        expected = candidate_exclusion(
            ledger, by_popup.get(popup_id), by_key.get(ledger["item_id"], []), unresolved, as_of,
        )
        if expected is None and code in {"mohw_copy", "mohw_successor"}:
            claim = {**decision, "effective": ledger["valid_from"], "title": ledger["title"], "text": ledger["text"]}
            if code == "mohw_copy":
                if decision["mohw_copy"] in matching_mohw_copies(claim, index[0]):
                    expected = code
            else:
                evidence = mohw_exclusion(claim, index, decision["successor_effective"], warn=lambda _: None)
                if evidence and all(decision.get(key) == value for key, value in evidence.items()):
                    expected = evidence["reason_code"]
        if expected != code and (by_popup or code not in {"unverified_history", "unverified_successor"}):
            raise ValueError(f"HIRA 수록·제외 사유가 약제 원장 및 고시 근거와 다릅니다 [{popup_id}]")
