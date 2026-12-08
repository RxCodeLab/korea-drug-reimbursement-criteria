import argparse
import json
from pathlib import Path

from drug_criteria.contracts.research_paths import HIRA_RAW
from drug_criteria.infra.checked_files import write_manifest
from drug_criteria.infra.common import today_kst
from drug_criteria.parsing.hira_guideline_pdf import GUIDELINE_BOOK, GUIDELINE_DIGEST, GUIDELINE_URL
from drug_criteria.parsing.hira_onc_history import COMPILATION, COMPILATION_URL, ONC_DIGEST, compilation_history
from drug_criteria.sources.hira.boards import (
    ONC,
    ONC_MENU,
    blocked,
    checked_board,
    enrich,
    save_attachment,
    url,
)
from drug_criteria.sources.hira.cache import Cache
from drug_criteria.sources.hira.guideline import collect_guideline_list, guideline_address
from drug_criteria.sources.hira.onc import apply_history, attachment_dates, ledger_renditions


REVIEWED_NOTICE_WITHDRAWALS = {"onc": frozenset(), "guideline": frozenset(), "guideline_amendment": frozenset()}


def previous_notices(cache, folder):
    if not cache.publication:
        return {}
    try:
        rows = json.loads((cache.root / f"{folder}.json").read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    if (not isinstance(rows, list) or any(not isinstance(row, dict) or not isinstance(row.get("id"), str)
                                           for row in rows)):
        raise ValueError(f"이전 심평원 수집 목록 형식을 확인할 수 없습니다 ({folder})")
    return {row["id"]: row for row in rows if not row.get("error")}


def previous_board_check(cache):
    try:
        return json.loads((cache.root / "listings.json").read_text(encoding="utf-8")).get("onc_board_checked_on")
    except FileNotFoundError:
        return None


def collect(cache):
    cache.get(COMPILATION_URL, COMPILATION, revision=ONC_DIGEST,
              pinned_sha256=ONC_DIGEST if cache.publication else None, attachment_date="20260105")
    history = compilation_history(cache.root / COMPILATION)
    manifests = {"onc": [], "guideline": [], "guideline_amendment": []}
    previous = {folder: previous_notices(cache, folder) for folder in manifests}
    required = {folder: rows.keys() - REVIEWED_NOTICE_WITHDRAWALS[folder] for folder, rows in previous.items()}
    started = today_kst()
    _, onc_rows = checked_board(cache, "onc", lambda page: url(
        ONC, pgmid=ONC_MENU, pageUnit=30, pageIndex=page, pageIndex2=page
    ), required_ids=required["onc"])
    pages = [served for name, served in cache.served.items() if name.startswith("onc/list-")]
    board_checked = (started if pages and all(served in {"network", "revalidated"} for served in pages)
                     else previous_board_check(cache))
    guide_rows = collect_guideline_list(cache, required_ids=required["guideline"])
    _, amendment_rows = checked_board(cache, "guideline_amendment", lambda page: guideline_address(
        tabGbn="99", pageUnit=30, pageIndex=page, pageIndex2=page,
        searchCondition="TXT12", searchKeyword="심사지침", searchWord="심사지침"
    ), guideline=True, required_ids=required["guideline_amendment"])
    baseline_candidates = [row for row in onc_rows[1:] if row["notice_no"] == "2025-210"
                           or "전부개정" in row["title"]]
    candidate_ids = {row["id"] for row in baseline_candidates}
    recent = [row for row in onc_rows[1:] if row["posted"] and row["posted"] >= "20250925"
              and row["id"] not in candidate_ids]
    priority_ids = candidate_ids | {row["id"] for row in recent}
    rest = [row for row in onc_rows[1:] if row["id"] not in priority_ids]
    for folder, rows in (("onc", onc_rows[:1] + baseline_candidates + recent),
                         ("guideline", guide_rows), ("onc", rest), ("guideline_amendment", amendment_rows)):
        for row in rows:
            prior = previous[folder].get(row["id"])
            prior_detail = prior.get("detail_sha256") if prior else None
            prior_files = prior.get("attachments", []) if prior else []
            required_files = {item["url"] for item in prior_files if item.get("file")}
            try:
                entry = enrich(cache, row, folder, min_attachments=len(prior_files))
            except RuntimeError as exc:
                if cache.publication or blocked(exc):
                    raise
                entry = {**row, "error": str(exc)}
            if "attachments" in entry:
                detail_hash = entry.get("detail_sha256")
                download_full = (folder != "onc" or row["id"] == onc_rows[0]["id"]
                                 or row["id"] in priority_ids or (
                                     not entry["effective_dates"] and entry["notice_no"] not in history
                                 ) or (prior_detail is not None and prior_detail != detail_hash)
                                 or (cache.publication and (prior is None or prior.get("full_attachments_required"))))
                if cache.publication and folder == "onc" and download_full:
                    entry["full_attachments_required"] = True
                notice_text = set(ledger_renditions(entry["attachments"])) if folder == "onc" else set()
                entry["attachments"] = [
                    save_attachment(cache, folder, row, attachment, detail_hash)
                    if (download_full or attachment["role"] == "amendment" or attachment["url"] in required_files
                        or attachment["url"] in notice_text
                        or (cache.root / folder / "attachments" / f"{row['id']}-{attachment['ordinal']}.bin").is_file())
                    else attachment for attachment in entry["attachments"]
                ]
                if cache.publication and (
                    any(a.get("error") for a in entry["attachments"])
                    or (any(a.get("missing") for a in entry["attachments"])
                        and not any(a.get("format") for a in entry["attachments"]))
                ):
                    raise ValueError(f"심평원 필수 첨부 수집 실패 ({folder}/{row['id']})")
            if folder == "onc":
                entry = apply_history(entry, history)
                if entry.get("attachments") and not entry.get("effective_dates"):
                    entry = attachment_dates(entry, cache.root)
            manifests[folder].append(entry)
            print(f"심평원 수집: {folder} {entry['id']}", flush=True)

    if cache.publication and not cache.offline:
        cache.attachments.check_limit("심평원")
    for folder, entries in manifests.items():
        write_manifest(cache.root / f"{folder}.json", entries)
    listings = {"onc": onc_rows, "guideline": guide_rows, "guideline_search": amendment_rows,
                "onc_compilation_history": history}
    if board_checked:
        listings["onc_board_checked_on"] = board_checked
    write_manifest(cache.root / "listings.json", listings)


def main():
    parser = argparse.ArgumentParser(prog="python -m drug_criteria.cli.fetch_hira", description="HIRA 항암 공고 및 심사지침 수집")
    parser.add_argument("--raw-dir", type=Path, default=HIRA_RAW, help="HIRA 원본 캐시 경로")
    parser.add_argument("--offline", action="store_true", help="캐시에서만 읽습니다")
    parser.add_argument("--publication", action="store_true", help="게시 허용 심사지침 책자도 수집")
    args = parser.parse_args()
    cache = Cache(args.raw_dir, offline=args.offline, publication=args.publication)
    try:
        if args.publication:
            cache.get(GUIDELINE_URL, GUIDELINE_BOOK, revision=GUIDELINE_DIGEST,
                      pinned_sha256=GUIDELINE_DIGEST, attachment_date="20260811")
        collect(cache)
    except (OSError, RuntimeError, ValueError) as exc:
        raise SystemExit(str(exc)) from None
    finally:
        if args.publication and not args.offline:
            cache.attachments.report("심평원")


if __name__ == "__main__":
    main()
