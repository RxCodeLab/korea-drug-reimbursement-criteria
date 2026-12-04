import hashlib
import json
import re
from collections import defaultdict

from drug_criteria.contracts.criteria_constants import norm_title
from drug_criteria.contracts.text_normalization import normalize_punctuation
from drug_criteria.parsing.hira_drug import (
    LIST_NOTICE,
    date_ok,
    list_drugs,
    parse_list,
    parse_popup,
    popup_dates,
)


PORTAL = "hira_portal"
PUBLISHERS = {"HIRA", "건강보험심사평가원"}
HANDBOOK_CITATION = re.compile(r"고시\s*제\s*(\d{4}-\d+)호\s*(\d{2})\.\s*(\d{1,2})\.\s*(\d{1,2})")
CLASS_REFERENCE_2024 = (
    "https://repository.hira.or.kr/bitstream/2019.oak/3428/2/"
    "%EC%9A%94%EC%96%91%EA%B8%89%EC%97%AC%EC%9D%98%20%EC%A0%81%EC%9A%A9%EA%B8%B0%EC%A4%80"
    "%20%EB%B0%8F%20%EB%B0%A9%EB%B2%95%EC%97%90%20%EA%B4%80%ED%95%9C%20%EC%84%B8%EB%B6%80"
    "%EC%82%AC%ED%95%AD%28%EC%95%BD%EC%A0%9C%29%282024%EB%85%847%EC%9B%94%29.pdf"
)
CLASS_REFERENCE_2017 = (
    "https://repository.hira.or.kr/bitstream/2019.oak/1277/2/"
    "%EC%9A%94%EC%96%91%EA%B8%89%EC%97%AC%EC%9D%98%20%EC%A0%81%EC%9A%A9%EA%B8%B0%EC%A4%80"
    "%20%EB%B0%8F%20%EB%B0%A9%EB%B2%95%EC%97%90%20%EA%B4%80%ED%95%9C%20%EC%84%B8%EB%B6%80"
    "%EC%82%AC%ED%95%AD%28%EC%95%BD%EC%A0%9C%29%EA%B3%BC%20%EC%8B%AC%EC%82%AC%EC%A7%80"
    "%EC%B9%A8%282017%EB%85%84%207%EC%9B%94%ED%8C%90%29.pdf"
)


def popup_path(raw, popup_id):
    return raw / f"popup-{popup_id.replace('/', '-')}.html"


def cached_list_rows(raw):
    return {item["id"]: item for path in sorted(raw.glob("list-[0-9][0-9][0-9].html"))
            for item in list_drugs(parse_list(path.read_bytes())[3])}


def cached_handbooks(raw):
    from pypdf import PdfReader

    citations, digests = defaultdict(set), {}
    for year, url, start, stop in (
        (2017, CLASS_REFERENCE_2017, 19, 36), (2024, CLASS_REFERENCE_2024, 28, 47),
    ):
        path = raw / f"drug-criteria-{year}.pdf"
        if not path.exists():
            continue
        digests[url] = hashlib.sha256(path.read_bytes()).hexdigest()
        class_no = None
        for page_no, page in enumerate(PdfReader(path).pages[start - 1:stop], start=start):
            for line in (page.extract_text() or "").splitlines():
                section = re.match(r"^[✤❖]\s*(일반원칙|[0-9]{3})(?:\s|$)", line.strip())
                if section:
                    class_no = section[1]
                elif class_no and (citation := HANDBOOK_CITATION.search(line)):
                    parts = normalize_punctuation(line[:citation.start()]).split()
                    for end in range(1, len(parts) + 1):
                        head = norm_title("", " ".join(parts[:end]))
                        citations[citation[1], head].add((class_no, f"{url}#page={page_no}", line))
    return citations, digests


def cached_popup_history(raw, listed, inventory, as_of):
    history = {}
    for popup_id, metadata in listed.items():
        path = popup_path(raw, popup_id)
        notice = LIST_NOTICE.search(metadata["basis"])
        if not path.is_file() or not notice:
            continue
        payload = path.read_bytes()
        popup = parse_popup(payload, metadata)
        notice = notice[1]
        dates = popup_dates(popup, notice)
        effective = next(iter(dates)) if len(dates) == 1 else None
        if not dates:
            effective = inventory.get(popup_id, {}).get("effective")
        if not date_ok(effective) or effective > as_of:
            continue
        history[popup_id] = {
            "popup_id": popup_id, "notice_no": notice, "effective": effective, "title": popup["title"],
            "history": popup["history"], "ending": popup["superseded"],
        }
    return history


def cached_inventory(data):
    path = data / PORTAL / "drug_items.json"
    if not path.exists():
        return {}, {}, set()
    inventory = json.loads(path.read_text(encoding="utf-8"))
    by_popup, by_key = {}, defaultdict(list)
    for item in inventory["items"]:
        by_popup[item["id"]] = item
        by_key[item["item_id"]].append(item)
    unresolved = {item["item_id"] for item in inventory["current_reference_issues"]
                  if item["newer"] and not item["superseded"]}
    return by_popup, by_key, unresolved


def candidate_ledger(data):
    with (data / "items/mohw_drug.jsonl").open(encoding="utf-8") as handle:
        for line in handle:
            ledger = json.loads(line)
            source = ledger["source"]
            if source["publisher"] in PUBLISHERS:
                yield source["locator"].removesuffix("#.view"), ledger
