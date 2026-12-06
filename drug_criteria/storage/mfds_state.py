import json
import re
from dataclasses import dataclass
from pathlib import Path
from datetime import datetime, timedelta

from drug_criteria.infra.common import DATA, DATE_YYYYMMDD, atomic_json


SYNC_PATH = DATA / "mfds" / "sync.json"
BACKFILL_PATH = DATA / "mfds" / "backfill.json"


@dataclass(frozen=True)
class MfdsState:
    sync_path: Path = SYNC_PATH
    backfill_path: Path = BACKFILL_PATH

    def load_sync(self) -> dict | None:
        """마지막 변경분 동기화 상태를 읽는다. 없거나 손상되었으면 None.

        구버전 파일의 `seen_heads` 필드는 조용히 무시한다(검색어 sweep이 사라지면서 더 이상 쓰이지 않는다).
        """
        try:
            sync = json.loads(self.sync_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        if not isinstance(sync, dict) or not str(sync.get("last_change_date") or "").strip():
            return None
        return sync


    def save_sync(self, last_change_date: str, last_full_run: str | None) -> None:
        """동기화 상태를 쓴다. `last_full_run`은 마지막 전량 열거(--full) 시각(UTC ISO)이다 —
        평일 증분만으로는 CHANGE_DATE가 빈 6,205건을 영원히 놓치므로, 이 값으로 전량 이후 경과시간을
        판단한다.
        """
        atomic_json(self.sync_path, {
            "last_change_date": last_change_date,
            "last_full_run": last_full_run,
        })


    def load_backfill(self, start_date: str) -> dict | None:
        """같은 시작일로 중단된 백필이 있으면 다음 미완료 구간을 돌려준다."""
        try:
            state = json.loads(self.backfill_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        if (
            isinstance(state, dict)
            and state.get("start_date") == start_date
            and DATE_YYYYMMDD.fullmatch(str(state.get("next_date") or ""))
            and DATE_YYYYMMDD.fullmatch(str(state.get("end_date") or ""))
            and state["next_date"] <= state["end_date"]
        ):
            return state
        return None


    def save_backfill(self, start_date: str, next_date: str, end_date: str) -> None:
        atomic_json(self.backfill_path, {
            "start_date": start_date,
            "next_date": next_date,
            "end_date": end_date,
        })


    @property
    def history_path(self) -> Path:
        return self.sync_path.with_name("history-queue.json")

    def load_history_queue(self) -> dict:
        try:
            queue = json.loads(self.history_path.read_text(encoding="utf-8"))
            validate_history_queue(queue)
            return queue
        except (OSError, ValueError):
            return {kind: {"cursor": "", "retry_after": {}} for kind in ("EE", "UD")}

    def save_history_queue(self, queue: dict) -> None:
        atomic_json(self.history_path, queue)


    @staticmethod
    def month_window(start_date: str, end_date: str) -> tuple[str, str]:
        """start_date가 속한 달의 말일까지, 단 전체 종료일을 넘지 않는 구간."""
        start = datetime.strptime(start_date, "%Y%m%d").date()
        first_next_month = (
            start.replace(year=start.year + 1, month=1, day=1)
            if start.month == 12 else start.replace(month=start.month + 1, day=1)
        )
        window_end = min(first_next_month - timedelta(days=1),
                         datetime.strptime(end_date, "%Y%m%d").date())
        return start.strftime("%Y%m%d"), window_end.strftime("%Y%m%d")


    @staticmethod
    def next_date(value: str) -> str:
        return (datetime.strptime(value, "%Y%m%d").date() + timedelta(days=1)).strftime("%Y%m%d")


def validate_history_queue(queue):
    if not isinstance(queue, dict) or set(queue) != {"EE", "UD"}:
        raise ValueError("식약처 이력 대기열 형식이 올바르지 않습니다")
    for lane in queue.values():
        if (not isinstance(lane, dict) or set(lane) != {"cursor", "retry_after"}
                or not isinstance(lane["cursor"], str) or not re.fullmatch(r"[0-9]*", lane["cursor"])
                or not isinstance(lane["retry_after"], dict)):
            raise ValueError("식약처 이력 대기열 형식이 올바르지 않습니다")
        for seq, timestamp in lane["retry_after"].items():
            if not re.fullmatch(r"[0-9]+", seq) or not isinstance(timestamp, str):
                raise ValueError("식약처 이력 재시도 상태가 올바르지 않습니다")
            datetime.strptime(timestamp, "%Y-%m-%dT%H:%M:%SZ")
