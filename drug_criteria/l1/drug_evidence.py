import hashlib
import json
import random
import re
import sys
from collections import defaultdict
from difflib import SequenceMatcher
from unicodedata import normalize

from drug_criteria.contracts.publication import hira_document
from drug_criteria.contracts.criteria_constants import norm_title
from drug_criteria.contracts.drug_l1 import item_key
from drug_criteria.contracts.text_normalization import body_key, normalize_punctuation
from drug_criteria.infra.common import DATA, validate_credential_fields
from drug_criteria.l1.mohw_drug import (consolidate_notices, end_successions, flag_reference_gaps, link_revisions,
                                        omissions)
from drug_criteria.parsing.hira_drug import DATE, HANDBOOK_CITATION, LIST_NOTICE as PORTAL_NOTICE, POPUP_ID, date_ok, parse_popup, title_head, title_parts
from drug_criteria.sources.hira.cache import cached_handbooks, popup_path
from drug_criteria.sources.hira.drug_portal import NOTICE_CACHE



NOTICE = re.compile(r"[0-9]{4}-[0-9]+")
PREVIOUS_NOTICE = re.compile(
    r"(?:변경\s*전|종전|이전)\s*고시(?:\s*번호)?"
    r"(?:\s*\(\s*시행\s*일(?:자)?\s*\))?\s*[:：]?\s*"
    r"(?:고시\s*)?제?\s*(?P<notice>\d{4}-\d+)\s*호",
)
DATE_LABEL = r"시행\s*일(?:자)?\s*[:：]?\s*"
DATE_START = r"(?:\d{2,4}\s*[.\-/년]|\d{8}\b|[?Xx]{2,4}\s*[.\-/]|미상|미확인)"
PREVIOUS_DATE = re.compile(
    rf"\s*[,;]?\s*(?=\(\s*(?:{DATE_LABEL}|{DATE_START}|\d{{4}}\b)|{DATE_LABEL}|{DATE_START})"
    rf"(?:{DATE_LABEL})?(?:(?P<paren>\()\s*(?:{DATE_LABEL})?)?",
)
PREVIOUS_DATE_VALUE = re.compile(DATE.pattern + r"(?!\d|[./-]\s*\d)(?:\s*일|\.)?")
UNREADABLE_DATE = object()
SITE_EQUIVALENTS = {
    "[114]loxoprofensodium60mg경구제": "[114]loxoprofensodiumhydrate60mg경구제",
    "[124]hyoscinebutylbromide주사제": "[421]hyoscinebutylbromide주사제",
    "[245]budesonide(micronized)2.3mg제제": "[245]budesonide(micronized)",
    "[439]onasemnogeneabeparvovec주사제": "[119]onasemnogeneabeparvovec주사제",
    "[미상]cholinealfoscerate경구시럽주사제": "[119]cholinealfoscerate경구ᆞ시럽ᆞ주사제",
    "[미상]clonidinehydrochloride경구제": "[119]clonidinehcl경구제",
    "[미상]vilanteroltrifenatate+fluticasonefuroate+umeclidinium흡입제": (
        "[229]vilanteroltrifenatate+fluticasonefuroate+umeclidinium흡입제"
    ),
    "[일반원칙]경구용서방형제제(정제,캡슐제,과립제)분할처방투여기준": (
        "[일반원칙]경구용서방형제제(정제,캡슐제,과립제)분할처방.투여"
    ),
    "[일반원칙]일회용인공누액제sodiumhyaluronate": "[일반원칙]일회용인공누액제",
}
PRODUCT_ALIASES = {
    "20171201/0007/1": {"쎄레브렉스캡슐", "쎄레브렉스캡슐200밀리그람", "세레브렉스캡슐"},
}
WITHDRAWAL_2017_180 = "https://law.go.kr/flDownload.do?flSeq=31500385"
WITHDRAWAL_2017_180_SHA256 = "30cea43112d460979af84555e638cb3f6156ce1eefcdf066284ac9a4841f4158"
REVIEWED_WITHDRAWALS = {
    "20151201/0005/1": {"notice_no": "2015-205", "effective": "20151201",
                        "url": "https://www.hira.or.kr/cms/inform/01/1343082_27106.html"},
    "20161101/0004/1": {"notice_no": "2017-180", "effective": "20171001", "url": WITHDRAWAL_2017_180,
                        "attachment_sha256": WITHDRAWAL_2017_180_SHA256},
    "20170701/0013/1": {"notice_no": "2017-180", "effective": "20171001", "url": WITHDRAWAL_2017_180,
                        "attachment_sha256": WITHDRAWAL_2017_180_SHA256},
    "20170701/0014/1": {"notice_no": "2017-180", "effective": "20171001", "url": WITHDRAWAL_2017_180,
                        "attachment_sha256": WITHDRAWAL_2017_180_SHA256},
    "20170701/0015/1": {"notice_no": "2017-180", "effective": "20171001", "url": WITHDRAWAL_2017_180,
                        "attachment_sha256": WITHDRAWAL_2017_180_SHA256},
    "20170701/0016/1": {"notice_no": "2017-180", "effective": "20171001", "url": WITHDRAWAL_2017_180,
                        "attachment_sha256": WITHDRAWAL_2017_180_SHA256},
    "20170701/0017/1": {"notice_no": "2017-180", "effective": "20171001", "url": WITHDRAWAL_2017_180,
                        "attachment_sha256": WITHDRAWAL_2017_180_SHA256},
    "20170701/0018/1": {"notice_no": "2017-180", "effective": "20171001", "url": WITHDRAWAL_2017_180,
                        "attachment_sha256": WITHDRAWAL_2017_180_SHA256},
    "20170801/0002/1": {"notice_no": "2017-180", "effective": "20171001", "url": WITHDRAWAL_2017_180,
                        "attachment_sha256": WITHDRAWAL_2017_180_SHA256},
}
EXCLUSION_REASONS = {
    "hira_successor": "후속 HIRA 팝업",
    "unknown_effective": "시행일 미확인",
    "incomplete_text": "전문 미확인",
    "unverified_history": "종료일 또는 후속 고시 미확인",
    "inactive": "기준일에 시행 중인 HIRA 기준이 아님",
    "unverified_successor": "후속 HIRA 게시물 확인 필요",
    "mohw_copy": "동일 보건복지부 고시",
    "mohw_successor": "후속 보건복지부 고시",
}


def label_key(text):
    normalized = normalize_punctuation(text).casefold().translate(
        str.maketrans("．，／％＋－＝＜＞～∼≧≦⩾⩽", ".,/%+-=<>~~≥≤≥≤")
    ).replace(">=", "≥").replace("<=", "≤")
    compact = re.sub(
        r"(?<=[\d.,:/])(\s*[\r\n\u0085\u2028\u2029]\s*)(?=[\d.,:/])"
        r"|((?<=\d)\s+(?=\d|\.\d)|(?<=\.)\s+(?=\d))|\s+",
        lambda space: "\n" if space[1] else " " if space[2] else "",
        normalized,
    )
    return "".join(re.findall(r"[^\W_]+|\.(?= ?\d)|(?<=\d)[,:](?=\d)|[ \n/%+±−–—~≤≥≠=<>×÷-]", compact))


def criterion_label(title):
    head, *product = re.split(r"\(품명\s*:", title_head(title), maxsplit=1)
    return label_key(head), label_key(product[0]) if product else ""


def notice_order(notice, effective):
    return effective, tuple(map(int, notice.split("-")))


def warn_class_change(message):
    print(f"[경고] {message}", file=sys.stderr)


def product_key(product):
    return product.removesuffix("등")


def similar_label(left, right):
    return min(len(left), len(right)) >= 4 and SequenceMatcher(None, left, right, autojunk=False).ratio() >= 0.7


def matching_mohw_copies(row, by_identity):
    identity = SITE_EQUIVALENTS.get(row["item_id"], row["item_id"])
    hira_body = body_key(row["text"])
    if not hira_body:
        return
    for version, entry in by_identity[identity]:
        if (version["발령번호"] == row["notice_no"] and version["시행일자"] == row["effective"]
                and hira_body == body_key(entry.get("source_body", entry["body"]))):
            yield mohw_copy_evidence(version, entry)


def mohw_copy_evidence(version, entry):
    return {
        "item_id": entry["block_identity"],
        "notice_no": version["발령번호"],
        "effective": version["시행일자"],
        "body_sha256": hashlib.sha256(body_key(entry.get("source_body", entry["body"])).encode()).hexdigest(),
    }


def mohw_exclusion(row, index, as_of, *, warn=warn_class_change):
    by_identity, by_stem, by_predecessor = index
    key = row["item_id"]
    alias = SITE_EQUIVALENTS.get(key, key)
    stem, product = criterion_label(row["title"])
    product = product_key(product)
    reviewed_products = PRODUCT_ALIASES.get(row["popup_id"], set())
    products = reviewed_products if product in reviewed_products else {product}
    baseline_order = notice_order(row["notice_no"], row["effective"])
    same_class, ambiguous, unreadable_dates = set(), set(), set()
    cross_class = defaultdict(set)
    explicit = by_predecessor[row["notice_no"], row["effective"]] + by_predecessor[row["notice_no"], None]
    explicit_entries = {id(entry) for _, entry in explicit}
    unreadable = by_predecessor[row["notice_no"], UNREADABLE_DATE]
    unreadable_entries = {id(entry) for _, entry in unreadable}
    candidates = by_stem[stem] + by_identity[key] + by_identity[alias] + explicit + unreadable
    for version, entry in {id(entry): (version, entry) for version, entry in candidates}.values():
        notice, effective = version["발령번호"], version["시행일자"]
        order = notice_order(notice, effective)
        if effective > as_of or order <= baseline_order:
            continue
        newer_stem, newer_product = criterion_label(entry.get("title", ""))
        newer_product = product_key(newer_product)
        referenced = id(entry) in explicit_entries
        matched_product = bool(newer_product and newer_product in products)
        if product and newer_product and not matched_product:
            if referenced and any(similar_label(label, newer_product) for label in products):
                ambiguous.add(order)
            continue
        identity = entry["block_identity"]
        if id(entry) in unreadable_entries:
            if identity in (key, alias) or matched_product or stem == newer_stem or similar_label(stem, newer_stem):
                unreadable_dates.add(order)
            continue
        if identity == key:
            same_class.add(order)
        elif identity == alias or (referenced and matched_product):
            cross_class[order].add((identity, newer_product))
        elif stem == newer_stem or (referenced and similar_label(stem, newer_stem)):
            ambiguous.add(order)
    trusted = same_class | {order for order, identities in cross_class.items() if len(identities) == 1}
    ambiguous.update(cross_class.keys() - trusted)
    for effective, (year, number) in sorted(unreadable_dates):
        warn(f"HIRA 변경 전 고시 시행일 확인 필요 [{row['popup_id']}] 고시 {row['notice_no']} → "
             f"보건복지부 고시 {year}-{number} ({effective}) · {row['title']}")
    for effective, (year, number) in sorted(ambiguous - trusted):
        warn(f"HIRA 분류 변경 확인 필요 [{row['popup_id']}] 고시 {row['notice_no']} → "
             f"보건복지부 고시 {year}-{number} ({effective}) · {row['title']}")
    if trusted:
        effective, (year, number) = max(trusted)
        return {"reason_code": "mohw_successor", "successor_notice": f"{year}-{number}",
                "successor_effective": effective}
    copy = next(matching_mohw_copies(row, by_identity), None)
    if copy:
        return {"reason_code": "mohw_copy", "mohw_copy": copy}
    return None


def previous_notice_date(body, offset):
    suffix = PREVIOUS_DATE.match(body, offset)
    if suffix is None:
        return None
    match = PREVIOUS_DATE_VALUE.match(body, suffix.end())
    if match is None or (suffix["paren"] and not body[match.end():].lstrip().startswith(")")):
        return UNREADABLE_DATE
    year, month, day = map(int, match.groups())
    effective = f"{year:04d}{month:02d}{day:02d}"
    return effective if date_ok(effective) else UNREADABLE_DATE


def mohw_index(documents):
    by_identity, by_stem, by_predecessor = defaultdict(list), defaultdict(list), defaultdict(list)
    for doc in documents:
        for entry in doc["entries"]:
            if entry["class_no"]:
                record = doc["version"], entry
                by_identity[entry["block_identity"]].append(record)
                if entry.get("title"):
                    by_stem[criterion_label(entry["title"])[0]].append(record)
                body = normalize_punctuation(entry.get("source_body", entry["body"]))
                for marker in PREVIOUS_NOTICE.finditer(body):
                    effective = previous_notice_date(body, marker.end())
                    by_predecessor[marker["notice"], effective].append(record)
    return by_identity, by_stem, by_predecessor


def predecessor_links(rows):
    """Join explicit history references by notice, criterion title and product across class buckets."""
    index = defaultdict(list)
    for row in rows:
        index[row["notice_no"], criterion_label(row["title"])].append(row)
    links = {}
    for successor in sorted(rows, key=lambda row: notice_order(row["notice_no"], row["effective"])):
        criterion = criterion_label(successor["title"])
        for ref in successor["history"]:
            matches = [prior for prior in index[ref["notice_no"], criterion]
                       if ref["effective"] in (None, prior["effective"])
                       and notice_order(prior["notice_no"], prior["effective"])
                       < notice_order(successor["notice_no"], successor["effective"])]
            if len(matches) == 1:
                links.setdefault(matches[0]["popup_id"], successor["popup_id"])
    return links


def successor_chain(popup_id, history, links, as_of):
    successors = []
    while popup_id in links:
        popup_id = links[popup_id]
        successors.append({key: history[popup_id][key] for key in ("popup_id", "notice_no", "effective")})
    ending = history[popup_id]["ending"] if successors else None
    if ending and (ending["effective"] is None or ending["effective"] <= as_of):
        successors.append(ending)
    return successors


def withdrawal_evidence(popup_id, as_of):
    evidence = REVIEWED_WITHDRAWALS.get(popup_id)
    return dict(evidence) if evidence and evidence["effective"] <= as_of else None


def exclusion_reason(item):
    code = item["reason_code"]
    label = EXCLUSION_REASONS[code]
    if code == "hira_successor":
        chain = item["successor_chain"]
        if not chain or not POPUP_ID.fullmatch(chain[0]["popup_id"]):
            raise ValueError(f"HIRA 제외의 후속 팝업 근거가 올바르지 않습니다 [{item['popup_id']}]")
        return f"{label} {chain[0]['popup_id']}의 변경 전 고시"
    if code == "mohw_copy":
        return f"{label} {item['notice_no']}"
    if code == "mohw_successor":
        if not NOTICE.fullmatch(item["successor_notice"]) or not date_ok(item["successor_effective"]):
            raise ValueError(f"HIRA 제외의 후속 보건복지부 고시가 올바르지 않습니다 [{item['popup_id']}]")
        return f"{label} {item['successor_notice']} ({item['successor_effective']})"
    return label


def candidate_exclusion(ledger, item, same_item, unresolved, as_of):
    source, effective = ledger["source"], ledger["valid_from"]
    if source.get("start_unknown") or not date_ok(effective):
        return "unknown_effective"
    if source.get("partial") or not ledger["text"].strip():
        return "incomplete_text"
    if (any(source.get(key) for key in ("end_unknown", "unverified_successors", "successor_reference", "unresolved"))
            or ledger["item_id"] in unresolved):
        return "unverified_history"
    if (ledger["action"] != "baseline" or ledger["status"] != "in_force"
            or ledger["valid_to"] is not None or effective > as_of):
        return "inactive"
    if item and (item["superseded"] or any(
        other["id"] != item["id"] and not other["superseded"]
        and effective <= (other["effective"] or other["mtgHmeDd"]) <= as_of
        for other in same_item
    )):
        return "unverified_successor"
    return None


def has_omitted_text(body):
    words = r"(?:이하|중간|일부)?(?:생략|현행과같음)"
    marker = rf"(?:{words}|[.…⋯·]{{2,}})"
    omission = re.compile(
        rf"^{marker}$"
        rf"|[([{{<〈《〔【「『〖〘〚]{marker}[)\]}}>〉》〕】」』〗〙〛]"
        r"|[⋯…]|\.{3,}|(?:이하|중간|일부)생략$"
        r"|(?:아래|관련)표(?:는|의경우).{0,60}첨부.{0,60}(?:참고|참조)"
    )
    for line in body.splitlines():
        content = re.sub(r"^(?:[0-9]+|[가-힣])[.)]|^\((?:[0-9]+|[가-힣])\)", "", line.strip(), count=1)
        if omission.search(re.sub(r"\s+", "", normalize("NFKC", content))):
            return True
    return False


def baseline_documents(rows, excluded):
    for row, reason in excluded:
        print(f"HIRA 기준 제외 [{row['popup_id']}] {row['title']} · {reason}")
    return [hira_document(row) for row in rows]


QA_TITLE = re.compile(r"질의\s*(?:및\s*)?응답|Q\s*&\s*A", re.I)


def tracker_index(data_root=DATA, notice_cache=NOTICE_CACHE):
    from drug_criteria.contracts.law_fields import EFFECTIVE, ISSUED, NUMBER, SEQUENCE
    from drug_criteria.storage.l1 import read_json

    notices = read_json(data_root / "versions.json")
    official = read_json(notice_cache) if notice_cache.exists() else []
    validate_credential_fields(official)
    by_notice = defaultdict(set)
    for version in official + notices:
        by_notice[version[NUMBER]].add((version[ISSUED], version[EFFECTIVE]))
    by_notice = {number: {"issued": issued, "effective": effective}
                 for number, dates in by_notice.items() if len(dates) == 1
                 for issued, effective in dates}
    tracker = defaultdict(set)
    keys = set()
    for notice in notices:
        for entry in read_json(data_root / "normalized" / f"{notice[SEQUENCE]}.json")["entries"]:
            if entry["action"] in {"신설", "변경", "삭제", ""} and entry["class_no"]:
                key = item_key(notice[NUMBER], norm_title(entry["class_no"], entry["title"]), entry["title"])
                tracker[norm_title("", entry["title"])].add(entry["class_no"])
                keys.add(key)
    return tracker, keys, by_notice


def inventory_item(row, popup, tracker, notices, handbook):
    item = dict(row)
    class_no, head = title_parts(row["list_title"])
    basis = PORTAL_NOTICE.search(row["basis"])
    notice_no = basis[1] if basis else None
    metadata = notices.get(notice_no, {})
    item.update({"title": row["list_title"], "history": [], "text": None, "superseded": None,
                 "html_sha256": None, "published": None})
    current = []
    if popup:
        item.update(popup)
        class_no, head = popup["class_no"], popup["head"]
        current = [reference["effective"] for reference in popup["current_references"]
                   if reference["notice_no"] == notice_no and reference["effective"]]
    date_options = set(current)
    local_date = metadata.get("effective")
    effective = next(iter(date_options)) if len(date_options) == 1 else local_date if not date_options else None
    effective_source = "본문 시행일" if len(date_options) == 1 else "수집 고시 시행일" if effective else None
    title_key = norm_title("", head)
    candidates = tracker.get(title_key, set())
    class_source = "HIRA" if class_no else None
    evidence = sorted(handbook.get((notice_no, title_key), set()))
    reference_classes = {code for code, _, _ in evidence}
    reference_dates = {date for _, _, date in evidence}
    if not class_no and len(reference_classes) == 1:
        class_no = next(iter(reference_classes))
        class_source = "HIRA 약제 기준집"
        item["class_reference"] = sorted({url for _, url, _ in evidence})
    if not effective and not date_options and len(reference_dates) == 1:
        effective = next(iter(reference_dates))
        effective_source = "HIRA 약제 기준집 시행일"
    if not class_no and len(candidates) == 1:
        class_no = next(iter(candidates))
        class_source = "트래커 제목에서 추정"
    if class_no:
        match = "matched" if class_no in candidates else "hira_only"
    else:
        match = "ambiguous" if candidates else "hira_only"
    if QA_TITLE.search(item["title"]) or QA_TITLE.search(row["list_title"]):
        match = "out_of_scope"
    item.update({"notice_no": notice_no, "issued": metadata.get("issued"),
                 "effective": effective, "effective_source": effective_source,
                 "class_no": class_no, "class_source": class_source, "match": match,
                 "item_id": item_key(notice_no, norm_title(class_no or "미상", head), item["title"]),
                 "path": ["Ⅱ. 약제", *([f"[{class_no}]"] if class_no else [])]})
    return item


def collect_details(portal, drug_rows, *, data_root=DATA, notice_cache=NOTICE_CACHE):
    tracker, keys, notices = tracker_index(data_root, notice_cache)
    citations, _ = cached_handbooks(portal.portal_dir / "raw")
    handbook = defaultdict(set)
    for key, sources in citations.items():
        for class_no, url, line in sources:
            citation = HANDBOOK_CITATION.search(line)
            date = f"20{citation[2]}{int(citation[3]):02}{int(citation[4]):02}"
            handbook[key].add((class_no, url, date))
    items = []
    errors = []
    for index, row in enumerate(drug_rows, 1):
        if not POPUP_ID.fullmatch(row["id"]):
            raise ValueError("약제 팝업 ID 형식이 올바르지 않습니다")
        name = popup_path(portal.portal_dir / "raw", row["id"]).name
        popup = None
        try:
            popup = parse_popup(portal.get(name, row["url"]), row)
        except (RuntimeError, ValueError, OSError):
            errors.append({"id": row["id"], "reason": "팝업을 가져오거나 읽지 못했습니다"})
        items.append(inventory_item(row, popup, tracker, notices, handbook))
        if index % 50 == 0 or index == len(drug_rows):
            print(f"팝업 {index}/{len(drug_rows)}건 확인, 실패 {len(errors)}건", flush=True)
    matches = {item["item_id"] for item in items if item["match"] == "matched"}
    return {"items": items, "tracker_count": len(keys), "matched_tracker_ids": sorted(matches),
            "tracker_only_ids": sorted(keys - matches), "detail_errors": errors}


def audit_current_references(by_id, items, notices):
    from drug_criteria.contracts.law_fields import EFFECTIVE, NUMBER
    from drug_criteria.l1.mohw_drug import notice_order as drug_notice_order

    known = {notice[NUMBER]: notice for notice in notices}
    issues = []
    for item in items:
        if item["match"] == "out_of_scope":
            continue
        local = by_id.get(item["item_id"], [])
        latest = next((row for row in reversed(local) if row["source"]["publisher"] == "MOHW"), None)
        latest_no = latest["source"]["notice_no"] if latest else None
        references = {(ref["notice_no"], ref["effective"]) for ref in item.get("current_references", [])}
        if item["notice_no"] and not any(number == item["notice_no"] for number, _ in references):
            references.add((item["notice_no"], item["effective"]))
        for number, effective in sorted(references, key=lambda ref: (ref[0], ref[1] or "")):
            date = effective or (known[number][EFFECTIVE] if number in known else None)
            newer = latest is not None and (
                (date_ok(date) and date > latest["valid_from"])
                or (number in known and latest_no in known and
                    drug_notice_order(known[number]) > drug_notice_order(known[latest_no])))
            if number in known and latest and not newer:
                continue
            issues.append({"id": item["id"], "item_id": item["item_id"], "match": item["match"],
                           "notice_no": number, "effective": date, "absent": number not in known,
                           "newer": newer, "local_notice": latest_no,
                           "local_effective": latest["valid_from"] if latest else None,
                           "superseded": bool(item["superseded"]), "url": item["url"],
                           "html_sha256": item["html_sha256"]})
    return issues


def compare_current(records, items, as_of, sample_size=30, seed=20261203):
    current = {row["item_id"]: row for row in records if row["source"]["publisher"] == "MOHW"
               and row["status"] == "in_force" and row["valid_from"] <= as_of
               and (row["valid_to"] is None or as_of < row["valid_to"])}
    pages = defaultdict(list)
    for item in items:
        if (item["match"] == "matched" and item["item_id"] in current and item["text"]
                and not item["superseded"]
                and (item["effective"] or item["mtgHmeDd"]) <= as_of):
            pages[item["item_id"]].append(item)
    eligible = {}
    tied = []
    for item_id, choices in pages.items():
        newest = max(item["effective"] or item["mtgHmeDd"] for item in choices)
        latest = [item for item in choices if (item["effective"] or item["mtgHmeDd"]) == newest]
        if len(latest) == 1:
            eligible[item_id] = latest[0]
        else:
            tied.append(item_id)
    sample = []
    for item_id in random.Random(seed).sample(sorted(eligible), min(sample_size, len(eligible))):
        local, portal = current[item_id], eligible[item_id]
        reasons = []
        if local["source"]["notice_no"] != portal["notice_no"]:
            reasons.append("notice_mismatch")
        if not date_ok(portal["effective"]):
            reasons.append("hira_effective_unknown")
        elif local["valid_from"] != portal["effective"]:
            reasons.append("effective_mismatch")
        if local["source"].get("partial") or omissions(portal["text"]):
            reasons.append("partial_text")
        if local["source"].get("end_unknown"):
            reasons.append("unverified_successor")
        ratio = None
        if reasons:
            verdict = "not_comparable"
        else:
            left, right = (re.sub(r"\s+", "", text) for text in (local["text"], portal["text"]))
            ratio = 1.0 if left == right else SequenceMatcher(None, left, right, autojunk=False).ratio()
            verdict = "exact" if left == right else "minor" if ratio >= 0.98 else "major"
        sample.append({"item_id": item_id, "hira_id": portal["id"],
                       "local_notice": local["source"]["notice_no"], "hira_notice": portal["notice_no"],
                       "local_effective": local["valid_from"], "hira_effective": portal["effective"],
                       "verdict": verdict, "causes": reasons,
                       "similarity": round(ratio, 4) if ratio is not None else None})
    return {"as_of": as_of, "seed": seed, "eligible": len(eligible),
            "tied_ids": sorted(tied), "sample": sample}


def publication_drug_rows(data_root, successions):
    versions = data_root / "versions.json"
    if not versions.is_file():
        return []
    notices = json.loads(versions.read_text(encoding="utf-8"))
    normalized = data_root / "normalized"
    histories, unplaced = consolidate_notices(notices, normalized, raw=data_root / "raw")
    portal = data_root / "hira_portal" / "drug_items.json"
    if portal.is_file():
        items = validate_credential_fields(json.loads(portal.read_text(encoding="utf-8"))["items"])
        flag_reference_gaps(histories, audit_current_references(histories, items, notices), unplaced)
    return end_successions(link_revisions(histories), successions, notices, normalized)
