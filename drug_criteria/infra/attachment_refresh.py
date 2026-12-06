import hashlib
import os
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

    def report(self, source):
        print(
            f"{source} 첨부 추가 확인 {self.requests.total()}건 "
            f"(조건부 {self.requests['conditional']}건, 최근 {self.requests['recent']}건, "
            f"순환 {self.requests['rotation']}건), 본문 다운로드 "
            f"{self.downloads.total()}건 ({self.bytes.total():,}바이트)",
            flush=True,
        )
