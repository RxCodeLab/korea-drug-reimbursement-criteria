import argparse
import hashlib
import json
import re

from drug_criteria.contracts.criteria_constants import norm_title
from drug_criteria.contracts.text_normalization import normalize_punctuation
from drug_criteria.infra.common import DATA, parse_changes_since, today_kst, validate_credential_urls
from drug_criteria.l1.drug_evidence import (
    candidate_exclusion,
    exclusion_reason,
    has_omitted_text,
    mohw_exclusion,
    mohw_index,
    predecessor_links,
    successor_chain,
    withdrawal_evidence,
)
from drug_criteria.parsing.hira_drug import DATE, parse_popup, popup_dates, popup_url
from drug_criteria.sources.hira.cache import (
    PORTAL,
    cached_handbooks,
    cached_inventory,
    cached_list_rows,
    cached_popup_history,
    candidate_ledger,
    popup_path,
)
from drug_criteria.storage.normalized import load_normalized
from drug_criteria.storage.hira_snapshot import digest, write_snapshot
from drug_criteria.verify.hira_audit import validate_audit_sources
from drug_criteria.verify.hira_snapshot import handbook_date, validate_snapshot


def verify_withdrawal(evidence, body, data, popup_id):
    notice, effective = evidence["notice_no"], evidence["effective"]
    if "attachment_sha256" not in evidence:
        pattern = rf"제\s*{re.escape(notice)}\s*호\s*\(\s*{DATE.pattern}\s*\.?\s*\)[^\n]{{0,20}}삭제"
        return any(f"{int(year):04d}{int(month):02d}{int(day):02d}" == effective
                   for year, month, day in re.findall(pattern, body))
    for meta_path in sorted((data / "raw_law_pre2018").glob(f"{effective}_{notice}/meta.json")):
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
        for attachment in meta["attachments"]:
            if (attachment["source_url"] == evidence["url"]
                    and attachment["sha256"] == evidence["attachment_sha256"]
                    and meta["version"]["발령번호"] == notice and meta["version"]["시행일자"] == effective):
                payload = (meta_path.parent / attachment["stored_name"]).read_bytes()
                return hashlib.sha256(payload).hexdigest() == evidence["attachment_sha256"]
    raise ValueError(f"HIRA 기준 삭제 고시 원문을 찾을 수 없습니다 [{popup_id}]")


def refresh_snapshot(documents, as_of, data=DATA):
    raw = data / PORTAL / "raw"
    by_popup, by_key, unresolved = cached_inventory(data)
    versions = json.loads((data / "versions.json").read_text(encoding="utf-8"))
    notices = {version["행정규칙일련번호"]: version for version in versions}
    handbook, pdf_digests = cached_handbooks(raw)
    listed = cached_list_rows(raw)
    history = cached_popup_history(raw, listed, by_popup, as_of)
    superseded = predecessor_links(history.values())

    def build_record(ledger, item):
        popup_id = item["id"]
        payload = popup_path(raw, popup_id).read_bytes()
        validate_credential_urls(payload.decode("utf-8"))
        popup = parse_popup(payload, listed[popup_id])
        source = ledger["source"]
        notice = source["notice_no"]
        title, body = popup["title"], normalize_punctuation(popup["text"]).strip()
        if (title != ledger["title"] or body != ledger["text"] or has_omitted_text(body)
                or popup["html_sha256"] != source["attachment_sha256"] or popup["superseded"]
                or popup["published"] != source["posted"] or item["match"] != "hira_only"
                or source["url"] != popup_url(popup_id) or item["notice_no"] != notice
                or not re.search(rf"(?<!\d){re.escape(notice)}(?!\d)", item["basis"])):
            raise ValueError(f"HIRA 팝업 원문·고시번호가 감사 자료와 일치하지 않습니다 [{popup_id}]")

        effective = ledger["valid_from"]
        citations = handbook.get((notice, norm_title("", popup["head"])), set())
        known_classes = {code for code, _, _ in citations}
        class_no = popup["class_no"] or (next(iter(known_classes)) if len(known_classes) == 1 else "미상")
        row = {
            "popup_id": popup_id, "popup_url": source["url"], "popup_sha256": popup["html_sha256"],
            "title": title, "text": body, "notice_no": notice, "issued": source["issued"],
            "item_id": ledger["item_id"], "class_no": class_no, "effective": effective, "valid_to": None,
        }
        current = popup["current_references"]
        dates = popup_dates(popup, notice)
        notice_order = tuple(map(int, notice.split("-")))
        if any(tuple(map(int, ref["notice_no"].split("-"))) > notice_order
               or (ref["effective"] and ref["effective"] > effective) for ref in current):
            raise ValueError(f"HIRA 팝업에서 후속 시행일·고시번호를 확인했습니다 [{popup_id}]")
        if dates == {effective}:
            kind, reference = "popup", {"notice_no": notice, "effective": effective}
        elif not dates and source["effective_source"] == "수집 고시 시행일":
            kind = "notice"
            matches = [version for version in versions
                       if version["발령번호"] == notice and version["시행일자"] == effective]
            if len(matches) != 1:
                raise ValueError(f"시행일을 뒷받침하는 수집 고시가 없습니다 [{popup_id}]")
            reference = matches[0]
        elif not dates and source["effective_source"] == "HIRA 약제 기준집 시행일":
            kind = "handbook"
            reference = None
            for _, url, line in sorted(citations):
                candidate = {"url": url, "citation": line, "pdf_sha256": pdf_digests[url.split("#", 1)[0]]}
                if handbook_date(candidate, row) == effective:
                    reference = candidate
                    break
            if reference is None:
                raise ValueError(f"시행일을 뒷받침하는 기준집 인용이 없습니다 [{popup_id}]")
        else:
            raise ValueError(f"HIRA 팝업 시행일을 확인할 수 없습니다 [{popup_id}]")
        row["date_evidence"] = {"kind": kind, "reference": reference, "sha256": digest(reference)}
        ending = withdrawal_evidence(popup_id, as_of)
        if ending:
            if ending["effective"] < effective or not verify_withdrawal(ending, body, data, popup_id):
                raise ValueError(f"HIRA 기준 삭제 고시 근거가 일치하지 않습니다 [{popup_id}]")
            row["valid_to"] = ending["effective"]
            row["end_evidence"] = ending
        return row

    index = mohw_index(documents)
    candidates, eligible, excluded = [], [], []
    for popup_id, ledger in candidate_ledger(data):
        source = ledger["source"]
        item = by_popup[popup_id]
        candidate = {"popup_id": popup_id, "item_id": ledger["item_id"], "notice_no": source["notice_no"]}
        candidates.append(popup_id)
        chain = successor_chain(popup_id, history, superseded, as_of)
        if chain:
            code = "hira_successor"
            candidate["successor_chain"] = chain
        else:
            code = candidate_exclusion(ledger, item, by_key[ledger["item_id"]], unresolved, as_of)
        if code is None:
            eligible.append(build_record(ledger, item))
            continue
        candidate["reason_code"] = code
        excluded.append({**candidate, "reason": exclusion_reason(candidate)})

    rows = []
    for row in eligible:
        evidence = mohw_exclusion(row, index, as_of)
        if evidence:
            item = {**{key: row[key] for key in ("popup_id", "item_id", "notice_no")}, **evidence}
            excluded.append({**item, "reason": exclusion_reason(item)})
        else:
            rows.append(row)

    rows.sort(key=lambda row: row["popup_id"])
    manifest = {
        "schema_version": 2, "as_of": as_of, "record_count": len(rows),
        "candidate_ids": sorted(candidates), "included_ids": [row["popup_id"] for row in rows],
        "excluded": sorted(excluded, key=lambda item: item["popup_id"]), "records_sha256": digest(rows),
    }
    validate_snapshot(rows, manifest, notices, today_kst(), index)
    validate_audit_sources(rows, manifest, data, notices, index)
    write_snapshot(data, rows, manifest)
    print(f"HIRA 스냅샷 후보={len(candidates)}개 수록={len(rows)}개 제외={len(excluded)}개 ({as_of})")


def main():
    parser = argparse.ArgumentParser(prog="python -m drug_criteria.cli.hira_drug")
    parser.add_argument("--refresh", action="store_true", required=True, help="로컬 감사 자료에서 스냅샷 갱신")
    parser.add_argument("--as-of", type=parse_changes_since, default=today_kst(), help="감사 기준일 (YYYYMMDD)")
    args = parser.parse_args()
    refresh_snapshot(load_normalized(), args.as_of)


if __name__ == "__main__":
    main()
