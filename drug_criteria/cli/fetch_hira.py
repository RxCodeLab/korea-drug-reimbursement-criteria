import argparse
import json
from pathlib import Path

from drug_criteria.contracts.research_paths import HIRA_RAW
from drug_criteria.infra.checked_files import write_manifest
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
from drug_criteria.sources.hira.onc import apply_history, attachment_dates


def collect(cache):
    cache.get(COMPILATION_URL, COMPILATION, revision=ONC_DIGEST)
    history = compilation_history(cache.root / COMPILATION)
    total, onc_rows = checked_board(cache, "onc", lambda page: url(
        ONC, pgmid=ONC_MENU, pageUnit=30, pageIndex=page, pageIndex2=page
    ))
    if len(onc_rows) != total:
        raise ValueError(f"항암 게시판 표시 건수와 고유 번호 수 불일치 ({total}, {len(onc_rows)})")
    guide_rows = collect_guideline_list(cache)
    amendment_total, amendment_rows = checked_board(cache, "guideline_amendment", lambda page: guideline_address(
        tabGbn="99", pageUnit=30, pageIndex=page, pageIndex2=page,
        searchCondition="TXT12", searchKeyword="심사지침", searchWord="심사지침"
    ), guideline=True)
    if len(amendment_rows) != amendment_total:
        raise ValueError("심사지침 검색 표시 건수와 고유 게시물 수 불일치")
    write_manifest(cache.root / "listings.json", {"onc": onc_rows, "guideline": guide_rows,
                   "guideline_search": amendment_rows, "onc_compilation_history": history})
    manifests = {"onc": [], "guideline": [], "guideline_amendment": []}
    baseline_candidates = [row for row in onc_rows[1:] if row["notice_no"] == "2025-210"
                           or "전부개정" in row["title"]]
    candidate_ids = {row["id"] for row in baseline_candidates}
    recent = [row for row in onc_rows[1:] if row["posted"] and row["posted"] >= "20250925"
              and row["id"] not in candidate_ids]
    priority_ids = candidate_ids | {row["id"] for row in recent}
    rest = [row for row in onc_rows[1:] if row["id"] not in priority_ids]
    previous_details = {}
    if cache.publication:
        for folder in manifests:
            try:
                prior = json.loads((cache.root / f"{folder}.json").read_text(encoding="utf-8"))
                previous_details[folder] = {row["id"]: row["detail_sha256"] for row in prior
                                            if isinstance(row.get("detail_sha256"), str)}
            except (OSError, ValueError, TypeError, KeyError, AttributeError):
                previous_details[folder] = {}
    for folder, rows in (("onc", onc_rows[:1] + baseline_candidates + recent),
                         ("guideline", guide_rows), ("onc", rest), ("guideline_amendment", amendment_rows)):
        for row in rows:
            previous = previous_details.get(folder, {}).get(row["id"])
            try:
                entry = enrich(cache, row, folder)
            except RuntimeError as exc:
                if cache.publication or blocked(exc):
                    raise
                entry = {**row, "error": str(exc)}
            if "attachments" in entry:
                detail_hash = entry.get("detail_sha256")
                download_full = (folder != "onc" or row["id"] == onc_rows[0]["id"]
                                 or row["id"] in priority_ids or (
                                     not entry["effective_dates"] and entry["notice_no"] not in history
                                 ) or (previous is not None and previous != detail_hash))
                entry["attachments"] = [
                    save_attachment(cache, folder, row, attachment, detail_hash)
                    if (download_full or attachment["role"] == "amendment"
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

    for folder, entries in manifests.items():
        write_manifest(cache.root / f"{folder}.json", entries)


def main():
    parser = argparse.ArgumentParser(prog="python -m drug_criteria.cli.fetch_hira", description="HIRA 항암 공고 및 심사지침 수집")
    parser.add_argument("--raw-dir", type=Path, default=HIRA_RAW, help="HIRA 원본 캐시 경로")
    parser.add_argument("--offline", action="store_true", help="캐시에서만 읽습니다")
    parser.add_argument("--publication", action="store_true", help="게시 허용 심사지침 책자도 수집")
    args = parser.parse_args()
    try:
        cache = Cache(args.raw_dir, offline=args.offline, publication=args.publication)
        if args.publication:
            cache.get(GUIDELINE_URL, GUIDELINE_BOOK, revision=GUIDELINE_DIGEST)
        collect(cache)
    except (OSError, RuntimeError, ValueError) as exc:
        raise SystemExit(str(exc)) from exc


if __name__ == "__main__":
    main()
