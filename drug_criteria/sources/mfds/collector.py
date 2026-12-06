"""공공데이터포털 의약품 제품 허가정보 수집기.

전량 열거(조건 없는 질의를 pageNo로 넘기며 numOfRows=500씩 받는다)로 받은 품목을 전부
data/mfds/items/<ITEM_SEQ>.json에 개정 이력과 함께 병합한다(--full, 최초 구축·주간
재구축). 평일 실행은 변경일자 구간 질의(collect_changed)로 받은 변경분을 마찬가지로
전부 반영한다. 급여기준 고시와 무관해도(급여 대상이 아니어도) 식약처 허가 품목이면
수집·게시 대상이다 — 예전에는 `drug_criteria.search.mfds_match`로 고시 검색어와 로컬 매칭된 품목만 걸렀지만,
슈글렛정(ipragliflozin)처럼 성분명이 고시 제목이 아니라 본문 표에만 등장하는 경우
검색어 자체가 안 만들어져 5,948품목이 누락되는 문제가 있었다. `drug_criteria.search.mfds_match`는 고시
검색어와 품목을 잇는 별도 용도로 남겨 두었을 뿐, 이 수집기는 더 이상 임포트하지 않는다.
DATA_GO_KEY가 없으면 한 줄 안내 후 건너뛴다.
"""

import json
import os
import tempfile
import urllib.parse
from bisect import bisect_right
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from pathlib import Path
from threading import Lock
from time import perf_counter

from drug_criteria.contracts.criteria_constants import EE, UD, DocSpec, term_groups_from_titles
from drug_criteria.infra.common import DATA, today_kst
from drug_criteria.parsing.mfds_text import NORMALIZER_VERSION, content_sha256, normalize_ee
from drug_criteria.sources.mfds.client import (
    API_URL,
    DEFAULT_PAGE_SIZE,
    HISTORY_URL,
    body_items,
    collect_changed,
    collect_universe,
    fetch_history,
    fetch_page,
)
from drug_criteria.sources.mfds.history_html import parse_history
from drug_criteria.sources.mfds.merge import (
    history_pending,
    merge_history,
    merge_item,
    merge_item_docs,
)
from drug_criteria.contracts.mfds_paths import CAUTIONS_PATH, ITEMS_DIR
from drug_criteria.infra.clock import now_utc


NORMALIZED_DIR = DATA / "normalized"
DEFAULT_INCREMENTAL_WORKERS = 8
HISTORY_RETRY_DELAY = timedelta(hours=48)
DEFAULT_HISTORY_BACKFILL_LIMIT = 200
DEFAULT_USAGE_HISTORY_BACKFILL_LIMIT = 200
FULL_HISTORY_SECONDS_PER_TYPE = 600


def load_titles(normalized_dir: Path) -> list[str]:
    titles: list[str] = []
    for path in sorted(normalized_dir.glob("*.json")):
        document = json.loads(path.read_text(encoding="utf-8"))
        for entry in document.get("entries") or []:
            title = entry.get("title") if isinstance(entry, dict) else None
            if title:
                titles.append(str(title))
    return titles


def _print_summary(stats: dict) -> None:
    print(
        f"[MFDS] 수집 항목={stats['fetched']}건, 신규 개정={stats['new']}건, "
        f"과거 허가이력={stats['history']}건, 변동 없음={stats['unchanged']}건, "
        f"이력 미수집={stats['history_skipped']}건, 용법·용량 신규·변경={stats['usage_new']}건, "
        f"용법·용량 과거 이력={stats['usage_history']}건"
    )


def collect(args, state) -> int:
    service_key = os.environ.get("DATA_GO_KEY")
    if not service_key:
        print("DATA_GO_KEY 환경 변수가 설정되지 않아 의약품 허가정보 수집을 건너뜁니다.")
        return 0
    service_key = urllib.parse.unquote(service_key)

    stats = {"fetched": 0, "new": 0, "history": 0, "unchanged": 0,
             "history_skipped": 0, "usage_new": 0, "usage_history": 0}
    cautions = None
    full_sweep = False
    history_queue = state.load_history_queue()
    history_attempts = {"EE": set(), "UD": set()}
    history_clock = now_utc()
    seen: set[str] = set()
    state_lock = Lock()

    def budget_left() -> int | None:
        return None if args.max_items is None else args.max_items - stats["fetched"]

    def budget_exhausted() -> bool:
        left = budget_left()
        return left is not None and left <= 0

    def collect_history(seq: str, observed_at: str, spec: DocSpec = EE, *, advance=False) -> bool:
        kind = spec.doc_type
        lane = history_queue[kind]
        with state_lock:
            if seq in history_attempts[kind] or lane["retry_after"].get(seq, "") > history_clock:
                return False
            history_attempts[kind].add(seq)
        try:
            count = merge_history(seq, fetch_history(seq, observed_at, spec), ITEMS_DIR, observed_at, spec)
        except RuntimeError:
            print(f"허가이력 수집 실패 ({seq}, {kind})", flush=True)
            retry_at = (datetime.strptime(now_utc(), "%Y-%m-%dT%H:%M:%SZ") + HISTORY_RETRY_DELAY)
            with state_lock:
                lane["retry_after"][seq] = retry_at.strftime("%Y-%m-%dT%H:%M:%SZ")
                stats["history_skipped"] += 1
                if advance:
                    lane["cursor"] = seq
                state.save_history_queue(history_queue)
        else:
            with state_lock:
                lane["retry_after"].pop(seq, None)
                stats["history" if spec is EE else "usage_history"] += count
                if advance:
                    lane["cursor"] = seq
                state.save_history_queue(history_queue)
        return True

    def process_row(row: dict) -> None:
        seq = str(row.get("ITEM_SEQ") or "").strip()
        with state_lock:
            if not seq or seq in seen:
                return
            seen.add(seq)
        observed_at = now_utc()
        statuses = merge_item_docs(row, ITEMS_DIR, observed_at)
        result = statuses["EE"]
        with state_lock:
            stats["fetched"] += 1
            stats["unchanged" if result == "unchanged" else "new"] += 1
            stats["usage_new"] += statuses["UD"] in ("new", "changed")
        if cautions is not None:
            cautions.write(json.dumps({
                "item_seq": seq, "text": normalize_ee(row.get("NB_DOC_DATA")),
                "doc_id": str(row.get("NB_DOC_ID") or "").strip(), "observed_at": observed_at,
            }, ensure_ascii=False) + "\n")
        if full_sweep or args.skip_history:
            return
        if result != "unchanged" or history_pending(seq, ITEMS_DIR, require_verified=True):
            collect_history(seq, observed_at)
        if statuses["UD"] == "changed":
            collect_history(seq, observed_at, UD)

    def backfill_pending_history(limit: int, spec: DocSpec = EE) -> None:
        deadline = perf_counter() + FULL_HISTORY_SECONDS_PER_TYPE
        sequences = sorted(path.stem for path in ITEMS_DIR.glob("*.json"))
        cursor = bisect_right(sequences, history_queue[spec.doc_type]["cursor"])
        for seq in sequences[cursor:] + sequences[:cursor]:
            if limit <= 0:
                return
            if perf_counter() >= deadline:
                print(f"허가이력 처리 시간 상한 도달 ({spec.doc_type}). 다음 실행에서 계속합니다.", flush=True)
                return
            if history_pending(seq, ITEMS_DIR, spec, require_verified=True):
                limit -= collect_history(seq, now_utc(), spec, advance=True)

    sync = state.load_sync()
    has_items = ITEMS_DIR.is_dir() and any(ITEMS_DIR.glob("*.json"))
    end_date = today_kst()
    previous_full_run = str((sync or {}).get("last_full_run") or "") or None

    def finish(save_state):
        if budget_exhausted():
            print("--max-items 상한에 도달해 동기화 상태를 갱신하지 않습니다. 다음 실행이 같은 범위를 다시 처리합니다.")
        else:
            save_state()
        if full_sweep:
            backfill_start = perf_counter()
        if not args.skip_history and args.history_backfill_limit:
            backfill_pending_history(args.history_backfill_limit)
        if not args.skip_history and args.usage_history_backfill_limit:
            backfill_pending_history(args.usage_history_backfill_limit, UD)
        if full_sweep:
            print(f"이력 백필 소요 시간 {perf_counter() - backfill_start:.2f}초")
        _print_summary(stats)
        return 0

    if args.full or (not args.changes_since and (sync is None or not has_items)):
        full_sweep = True
        enumeration_start = perf_counter()
        try:
            universe = collect_universe(service_key)
            if not universe:
                raise RuntimeError("MFDS 전량 열거 결과가 비어 있습니다")
        except RuntimeError as exc:
            print(f"전량 열거 실패: {exc}")
            return 1
        print(f"전량 열거 {len(universe)}건", flush=True)
        print(f"전량 열거 소요 시간 {perf_counter() - enumeration_start:.2f}초", flush=True)
        processing_start = perf_counter()
        CAUTIONS_PATH.parent.mkdir(parents=True, exist_ok=True)
        partial = None
        try:
            with tempfile.NamedTemporaryFile(
                "w", encoding="utf-8", dir=CAUTIONS_PATH.parent, suffix=".tmp", delete=False,
            ) as cautions:
                partial = Path(cautions.name)
                for row in universe:
                    if budget_exhausted():
                        break
                    process_row(row)
            if stats["fetched"] == len(universe):
                os.replace(partial, CAUTIONS_PATH)
            elif not budget_exhausted():
                raise RuntimeError("식약처 전량 수집의 품목 수가 일치하지 않습니다")
        finally:
            if partial is not None:
                partial.unlink(missing_ok=True)
        print(f"품목 처리 소요 시간 {perf_counter() - processing_start:.2f}초")
        return finish(lambda: state.save_sync(end_date, now_utc()))

    def process_changed_range(start_date: str, range_end: str) -> bool:
        try:
            changed = collect_changed(
                service_key, start_date, range_end, args.page_size,
            )
        except RuntimeError as exc:
            print(f"변경분 조회 실패({start_date}~{range_end}): {exc}")
            return False
        eligible = []
        for row in changed:
            seq = str(row.get("ITEM_SEQ") or "").strip()
            if not seq:
                continue
            eligible.append(row)
            left = budget_left()
            if left is not None and len(eligible) >= left:
                break
        with ThreadPoolExecutor(max_workers=args.incremental_workers) as executor:
            list(executor.map(process_row, eligible))
        return True

    if args.changes_since:
        checkpoint = state.load_backfill(args.changes_since)
        backfill_end = str(checkpoint["end_date"]) if checkpoint else end_date
        cursor = str(checkpoint["next_date"]) if checkpoint else args.changes_since
        if not checkpoint:
            state.save_backfill(args.changes_since, cursor, backfill_end)
        while cursor <= backfill_end:
            range_start, range_end = state.month_window(cursor, backfill_end)
            if not process_changed_range(range_start, range_end):
                _print_summary(stats)
                return 1
            cursor = state.next_date(range_end)
            if cursor <= backfill_end:
                state.save_backfill(args.changes_since, cursor, backfill_end)
        previous_sync_date = str((sync or {}).get("last_change_date") or "")

        def save_manual_sync():
            state.save_sync(max(previous_sync_date, backfill_end), previous_full_run)
            state.save_backfill(args.changes_since, cursor, backfill_end)

        return finish(save_manual_sync)

    if not process_changed_range(str((sync or {})["last_change_date"]), end_date):
        _print_summary(stats)
        return 1
    return finish(lambda: state.save_sync(end_date, previous_full_run))
