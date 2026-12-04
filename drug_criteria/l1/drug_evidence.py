import hashlib
import hashlib
import re
import sys
from collections import defaultdict
from difflib import SequenceMatcher
from unicodedata import normalize

from drug_criteria.contracts.text_normalization import normalize_punctuation
from drug_criteria.parsing.hira_drug import DATE, POPUP_ID, date_ok, title_head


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


def body_key(text):
    return re.sub(r"(?<=\d)(\s*[.,]\s*|\s+)(?=\d)|\s+",
                  lambda match: re.sub(r"\s+", " ", match[1]) if match[1] else "",
                  text)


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


SOURCE_LABEL = "건강보험심사평가원 보험인정기준"


def baseline_documents(rows, excluded):
    for row, reason in excluded:
        print(f"HIRA 기준 제외 [{row['popup_id']}] {row['title']} · {reason}")
    result = []
    for row in rows:
        class_no = row["class_no"]
        url = row["popup_url"]
        sha256 = row["popup_sha256"]
        revision = hashlib.sha256(f"{row['item_id']}|{row['effective']}|{row['text']}".encode()).hexdigest()[:16]
        result.append({
            "version": {
                "행정규칙일련번호": f"hira-{revision}",
                "시행일자": row["effective"],
                "발령번호": row["notice_no"],
                "발령일자": row["issued"],
            },
            "attachments": [{"ordinal": 1, "original_name": SOURCE_LABEL, "sha256": sha256,
                             "hira_url": url}],
            "entries": [{
                "title": row["title"], "body": row["text"], "action": "기준",
                "class_no": class_no, "class_header": f"[{class_no}]",
                "block_identity": row["item_id"], "attachment_ordinal": 1,
                "attachment_sha256": sha256, "hira_url": url,
            }],
        })
    return result
