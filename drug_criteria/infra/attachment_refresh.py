import hashlib
import os
import sys
from collections import Counter
from datetime import date, timedelta

from drug_criteria.infra.common import today_kst


ROTATION_RUNS = 14


class AttachmentRefresh:
    def __init__(self, today=None):
        today = date.fromisoformat(today_kst()) if today is None else today
        self.cutoff = (today - timedelta(days=90)).strftime("%Y%m%d")
        self.rotation = int(os.environ.get("GITHUB_RUN_NUMBER") or today.toordinal()) % ROTATION_RUNS
        self.requests = Counter()
        self.downloads = Counter()
        self.bytes = Counter()
        self.details = 0
        self.transport_failures = 0
        self.fallbacks = 0

    def reason(self, identity, issued, validators):
        if validators:
            return "conditional"
        if not issued or issued >= self.cutoff:
            return "recent"
        if int.from_bytes(hashlib.sha256(identity.encode()).digest()) % ROTATION_RUNS == self.rotation:
            return "rotation"
        return None

    def requested(self, reason):
        if reason:
            self.requests[reason] += 1

    def received(self, reason, size):
        if reason:
            self.downloads[reason] += 1
            self.bytes[reason] += size

    def transport_failed(self, identity, error, *, fallback):
        self.transport_failures += 1
        if fallback:
            self.fallbacks += 1
            print(f"경고: {identity} 갱신 실패 ({error.reason}), 검증된 캐시 사용",
                  file=sys.stderr, flush=True)

    def check_limit(self, source):
        total = self.details + self.requests.total()
        if self.transport_failures * 5 > total:
            raise ValueError(f"{source} 갱신 요청 전송 실패율이 20%를 초과했습니다 "
                             f"({self.transport_failures}/{total}건)")

    def report(self, source):
        print(
            f"{source} 첨부 추가 확인 {self.requests.total()}건 "
            f"(조건부 {self.requests['conditional']}건, 최근 {self.requests['recent']}건, "
            f"순환 {self.requests['rotation']}건, 변경 {self.requests['changed']}건), 본문 다운로드 "
            f"{self.downloads.total()}건 ({self.bytes.total():,}바이트), 상세 갱신 {self.details}건, "
            f"전송 실패 {self.transport_failures}건, 검증된 캐시 대체 {self.fallbacks}건",
            flush=True,
        )
