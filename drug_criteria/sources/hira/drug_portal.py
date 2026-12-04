import re
import time
from urllib.parse import urlencode

from drug_criteria.infra.common import BASE, RULE_NAME, api_json, http_get, require_oc
from drug_criteria.infra.common import validate_credential_fields
from drug_criteria.infra.checked_files import source_allowed, write_bytes, write_checked_json
from drug_criteria.parsing.hira_drug import LIST_NOTICE as NOTICE, ROOT, parse_list
from drug_criteria.sources.law.drug import LIST_URL, version_metadata


PORTAL = BASE / "data/hira_portal"


LIST = ROOT + "InsuAdtCrtrList.do?pgmid=HIRAA030069000400"


PAGE_SIZE = 30


NOTICE_CACHE = PORTAL / "law_notice_dates.json"


class CachedPortal:
    def __init__(self, portal_dir=PORTAL, *, offline=False):
        self.last_request = 0.0
        self.portal_dir = portal_dir
        self.offline = offline

    def get(self, name, url):
        if not source_allowed(url):
            raise ValueError("안전한 포털 URL이 필요합니다")
        path = self.portal_dir / "raw" / name
        if path.exists():
            return path.read_bytes()
        if self.offline:
            raise FileNotFoundError(f"HIRA 약제 캐시가 없습니다 ({name})")
        time.sleep(max(0, self.last_request + 1 - time.monotonic()))
        self.last_request = time.monotonic()
        payload = http_get(url, retries=1)
        validate_credential_fields(payload.decode("utf-8"))
        write_bytes(path, payload)
        return payload


def collect_list(portal):
    collected = []
    page, pages = 1, 1
    while page <= pages:
        params = urlencode({"pageIndex": page, "recordCountPerPage": PAGE_SIZE,
                            "tabGbn": "01", "decIteTpCd": "01", "searchYn": "Y"})
        payload = portal.get(f"list-{page:03}.html", f"{LIST}&{params}")
        total, current, pages, rows = parse_list(payload)
        if current != page or (collected and expected_total != total):
            raise ValueError(f"목록 페이지가 변경되었습니다 ({page})")
        expected_total = total
        collected.extend(rows)
        page += 1
    if (len(collected) != total or {row["row"] for row in collected} != set(range(1, total + 1))
            or len({row["id"] for row in collected}) != total):
        raise ValueError(f"목록 행 또는 ID 불일치 ({len(collected)}/{total})")
    return collected


def collect_notice_metadata(notice_cache=NOTICE_CACHE):
    from drug_criteria.contracts.law_fields import EFFECTIVE, ISSUED, NUMBER, SEQUENCE
    from drug_criteria.parsing.hira_drug import date_ok

    page, records = 1, []
    while True:
        result = api_json(LIST_URL, {
            "OC": require_oc(), "target": "admrul", "type": "JSON", "nw": 2,
            "query": RULE_NAME.removesuffix("(약제)"), "display": 100, "page": page, "sort": "efdes",
        })["AdmRulSearch"]
        entries = result.get("admrul", [])
        if isinstance(entries, dict):
            entries = [entries]
        for entry in entries:
            if (entry.get("행정규칙ID") == "37382" and entry.get("소관부처명") == "보건복지부"
                    and re.fullmatch(r"[0-9]+", entry.get(SEQUENCE, ""))
                    and NOTICE.fullmatch(entry.get(NUMBER, "")) and date_ok(entry.get(ISSUED))
                    and date_ok(entry.get(EFFECTIVE))):
                records.append(version_metadata(entry))
        if page * 100 >= int(result["totalCnt"]):
            break
        page += 1
    if not records:
        raise ValueError("국가법령정보센터 고시 연혁이 비어 있습니다")
    write_checked_json(notice_cache, records)
    return records
