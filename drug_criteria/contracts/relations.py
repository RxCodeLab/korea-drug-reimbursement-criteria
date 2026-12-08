from datetime import date
import hashlib
import json
import re
import unicodedata


SCHEMA_VERSION = 2
NODE_TYPES = {
    "criterion", "revision", "classification", "regimen", "ingredient", "ingredient_group", "ingredient_combination",
    "procedure_code", "notice", "document", "hira_posting",
}
ANY = frozenset(NODE_TYPES)
KINDS = {
    "parent_of": (frozenset({"classification", "regimen"}),
                  frozenset({"classification", "criterion", "ingredient", "ingredient_group"})),
    "succeeds": (frozenset({"criterion"}), frozenset({"criterion"})),
    "applies_to": (frozenset({"revision"}), frozenset({"procedure_code", "ingredient", "ingredient_combination"})),
    "applies_mutatis_mutandis": (frozenset({"revision"}),
                                 frozenset({"procedure_code", "criterion", "notice", "document"})),
    "references": (frozenset({"revision"}), frozenset({"criterion", "notice", "document", "procedure_code"})),
    "republishes": (frozenset({"hira_posting"}), frozenset({"revision"})),
    "mentions": (frozenset({"revision"}), ANY),
    "candidate": (ANY, ANY),
}
METHODS = {
    "parent_of": {"ledger_path", "regimen_title"},
    "succeeds": {"comparison_old_cell", "amendment_instruction", "reviewed_decision"},
    "applies_to": {"title_code", "text_code", "title_ingredient"},
    "applies_mutatis_mutandis": {"text_pattern"},
    "references": {"text_pattern"},
    "republishes": {"popup_text_match"},
    "mentions": {"text_pattern"},
    "candidate": {"title_match", "popup_title_category", "popup_text_mismatch", "regimen_title",
                  "comparison_not_tracked"},
}
STATUSES = {
    "parent_of": {"confirmed", "verification_failed"},
    "succeeds": {"confirmed", "history_conflict", "verification_failed"},
    "applies_to": {"confirmed", "verification_failed"},
    "applies_mutatis_mutandis": {"confirmed", "verification_failed"},
    "references": {"confirmed", "verification_failed"},
    "republishes": {"confirmed", "pending", "verification_failed"},
    "mentions": {"extracted"},
    "candidate": {"candidate"},
}
STATUS_LABELS = {"confirmed": "확정", "history_conflict": "이력 상충", "candidate": "후보", "extracted": "추출",
                 "pending": "대조 전", "verification_failed": "검증 실패"}
RESOLUTIONS = {"resolved", "item_only", "external", "unresolved"}
ROLES = {"subject", "target", "comparison_old", "comparison_new", "instruction", "decision", "posting"}
SIDES = {"old", "new"}
DIGEST = re.compile(r"[0-9a-f]{64}")
DAY = re.compile(r"[0-9]{8}")
NOTICE = re.compile(r"[0-9]{4}-[0-9]+")
FIELDS = {"schema_version", "id", "kind", "subject", "target", "evidence", "interval", "method", "review",
          "attributes"}
FORBIDDEN_ATTRIBUTES = {"inherited_from", "inherited", "via_parent_of"}
CODE_SCHEME = "건강보험 행위 급여·비급여 목록표 분류번호"
CODE_LEVELS = {"분류번호", "주·세부 행위"}
CODE_PUBLISHER = "보건복지부"
PUBLICATION = {
    "mohw": {"publisher": "보건복지부", "licence": "저작권법 제7조 제2호(국가 고시)", "mode": "본문 게시 가능"},
    "hira_popup": {"publisher": "건강보험심사평가원", "licence": "공공누리 표시 없음(복지부 고시 재게시)",
                   "mode": "약제 182건만 고시 출처로 본문, 그 밖은 대조·링크만"},
    "hira_onc_board": {"publisher": "건강보험심사평가원", "licence": "공공누리 제4유형", "mode": "번호·날짜·링크만"},
    "hira_guideline_board": {"publisher": "건강보험심사평가원", "licence": "이용조건 미확인", "mode": "번호·날짜·링크만"},
    "hira_booklet": {"publisher": "건강보험심사평가원", "licence": "공공누리 제4유형(전자자료 목록)", "mode": "쪽 링크만"},
    "decision": {"publisher": "내부 검토 기록", "licence": "내부 기록", "mode": "게시 안 함"},
}
CODE_BASE = re.compile(r"[가-힣]\d{1,4}(?:-\d+)?")


class RelationError(ValueError):
    pass


def canonical(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


def checked_day(value, label):
    if not isinstance(value, str) or not DAY.fullmatch(value):
        raise RelationError(f"{label} 날짜는 YYYYMMDD여야 합니다.")
    try:
        date(int(value[:4]), int(value[4:6]), int(value[6:]))
    except ValueError as error:
        raise RelationError(f"{label} 날짜가 달력에 없습니다.") from error
    return value


def code_level(code):
    return "분류번호" if CODE_BASE.fullmatch(code) else "주·세부 행위"


def code_node(code, resolution="external"):
    return {"type": "procedure_code", "id": code, "label": code, "publisher": CODE_PUBLISHER, "scheme": CODE_SCHEME,
            "level": code_level(code), "value": code, "resolution": resolution,
            "assignment": {"start_unknown": True, "end_unknown": True, "reason": "코드 할당 이력 미연결(2단계 코드표)"}}


def publication(item):
    if item.get("decision"):
        return dict(PUBLICATION["decision"])
    if item.get("publisher") == "보건복지부":
        return dict(PUBLICATION["mohw"])
    locator = item.get("locator") or {}
    artifact = str((item.get("attachment") or {}).get("artifact") or locator.get("artifact") or "")
    if "popup_id" in locator:
        return dict(PUBLICATION["hira_popup"])
    if artifact.endswith(".pdf"):
        return dict(PUBLICATION["hira_booklet"])
    if artifact.endswith(".bin"):
        return dict(PUBLICATION["hira_onc_board"])
    return dict(PUBLICATION["hira_guideline_board"])


def check_node(node, label):
    if not isinstance(node, dict) or node.get("type") not in NODE_TYPES or not isinstance(node.get("id"), str) \
            or not node["id"]:
        raise RelationError(f"{label} 노드 종류나 식별자가 올바르지 않습니다.")
    if node["type"] in {"criterion", "revision"} and not node.get("series"):
        raise RelationError(f"{label} 기준 노드에 계열이 필요합니다.")
    if node["type"] == "revision":
        for name in ("item_id", "notice_no"):
            if not isinstance(node.get(name), str) or not node[name]:
                raise RelationError(f"{label} 개정 노드에 {name}이 필요합니다.")
    if node.get("valid_from") is not None:
        checked_day(node["valid_from"], label)
    if node["type"] == "procedure_code":
        if (node.get("publisher") != CODE_PUBLISHER or node.get("scheme") != CODE_SCHEME
                or node.get("level") not in CODE_LEVELS or node.get("value") != node["id"]
                or node["level"] != code_level(node["id"]) or not isinstance(node.get("assignment"), dict)):
            raise RelationError(f"{label} 코드 키(발행기관·코드체계·수준·값·유효 구간)가 올바르지 않습니다.")
    if node["type"] == "ingredient_combination":
        parts = node.get("parts")
        if not isinstance(parts, list) or len(parts) < 2 or not all(isinstance(part, str) and part for part in parts):
            raise RelationError(f"{label} 복합 성분에는 두 개 이상의 구성 성분이 필요합니다.")
    resolution = node.get("resolution", "resolved")
    if resolution not in RESOLUTIONS:
        raise RelationError(f"{label} 대상 확인 상태가 올바르지 않습니다.")


def check_evidence(evidence):
    if not isinstance(evidence, list) or not evidence:
        raise RelationError("관계 근거가 없습니다.")
    for item in evidence:
        if not isinstance(item, dict) or item.get("role") not in ROLES:
            raise RelationError("근거의 역할이 올바르지 않습니다.")
        if item.get("publication") != publication(item):
            raise RelationError("근거의 게시 조건(발행기관·이용 조건)이 올바르지 않습니다.")
        if item.get("decision"):
            if not isinstance(item["decision"], str) or not isinstance(item.get("reviewed_on"), str):
                raise RelationError("검토 결정 근거에 결정 문서와 검토일이 필요합니다.")
            checked_day(item["reviewed_on"], "검토일")
            pair = item.get("pair")
            if not isinstance(pair, list) or len(pair) != 2 or not all(isinstance(value, str) and value
                                                                        for value in pair):
                raise RelationError("검토 결정 근거에는 결정 문서 안의 이전·이후 개정 쌍이 필요합니다.")
            if not isinstance(item.get("sha256"), str) or not DIGEST.fullmatch(item["sha256"]):
                raise RelationError("검토 결정 문서의 SHA-256이 필요합니다.")
            continue
        publisher = item.get("publisher")
        if publisher not in {"보건복지부", "건강보험심사평가원"}:
            raise RelationError("근거의 발행기관이 올바르지 않습니다.")
        notice = item.get("notice_no")
        if notice is not None and (not isinstance(notice, str) or not NOTICE.fullmatch(notice)):
            raise RelationError("근거의 고시·공고 번호가 올바르지 않습니다.")
        if publisher == "보건복지부" and notice is None:
            raise RelationError("복지부 근거에는 고시 판이 필요합니다.")
        attachment = item.get("attachment")
        if (not isinstance(attachment, dict) or not isinstance(attachment.get("sha256"), str)
                or not DIGEST.fullmatch(attachment["sha256"])):
            raise RelationError("근거 첨부의 SHA-256이 필요합니다.")
        ordinal = attachment.get("ordinal")
        if ordinal is not None and (type(ordinal) is not int or ordinal < 1):
            raise RelationError("근거 첨부 순번이 올바르지 않습니다.")
        if publisher == "보건복지부" and ordinal is None:
            raise RelationError("복지부 근거에는 첨부 순번이 필요합니다.")
        locator = item.get("locator")
        if not isinstance(locator, dict) or not locator:
            raise RelationError("근거 위치가 없습니다.")
        if "cells" in locator and (not isinstance(locator["cells"], list) or not locator["cells"]
                                   or not all(isinstance(cell, list) and len(cell) == 2
                                              and all(type(value) is int and value >= 0 for value in cell)
                                              for cell in locator["cells"])):
            raise RelationError("근거 표 셀 위치가 올바르지 않습니다.")
        if "side" in item and item["side"] not in SIDES:
            raise RelationError("신구 대비 쪽 표시가 올바르지 않습니다.")
        quote = item.get("quote")
        if not isinstance(quote, str) or not quote.strip() or len(quote) > 600:
            raise RelationError("근거 인용문이 비었거나 너무 깁니다.")


def check_interval(interval):
    if not isinstance(interval, dict) or set(interval) - {"start", "end", "start_unknown", "end_unknown"}:
        raise RelationError("유효 구간 필드가 올바르지 않습니다.")
    start, end = interval.get("start"), interval.get("end")
    if start is None and interval.get("start_unknown") is not True:
        raise RelationError("시작일이 없으면 시작일 미상을 표시해야 합니다.")
    if start is not None:
        checked_day(start, "시작")
    if end is not None:
        checked_day(end, "종료")
    if start is not None and end is not None and not start < end:
        raise RelationError("유효 구간의 시작은 종료보다 앞서야 합니다.")


def check_direction(record):
    kind = record["kind"]
    subjects, targets = KINDS[kind]
    subject, target = record["subject"], record["target"]
    if subject["type"] not in subjects or target["type"] not in targets:
        raise RelationError("관계 방향과 노드 종류가 맞지 않습니다.")
    if subject == target:
        raise RelationError("자기 자신을 가리키는 관계입니다.")
    if kind == "succeeds":
        later, earlier = subject.get("valid_from"), target.get("valid_from")
        start = record["interval"].get("start")
        if later and earlier and not earlier < later:
            raise RelationError("승계 방향이 시행일 순서와 맞지 않습니다.")
        if later and start and later != start:
            raise RelationError("승계 시작일이 후속 개정 시행일과 다릅니다.")
        if not succession_content(record):
            raise RelationError("승계에는 두 항목을 함께 가리키는 개정 지시문, 같은 신구 대비 행의 본문 또는 검토 결정이 "
                                "필요합니다. 제목만 같은 것으로는 부족합니다.")
    if kind == "republishes" and not any(item["role"] == "posting" and item["publisher"] == "건강보험심사평가원"
                                         for item in record["evidence"]):
        raise RelationError("재게시는 심평원 게시 근거가 있어야 합니다.")


def squeezed(text):
    return re.sub(r"[\s·ㆍ‧∙・‘’“”'\"`]+", "", unicodedata.normalize("NFKC", text or "")).casefold()


def same_row(left, right):
    one, two = left.get("locator") or {}, right.get("locator") or {}
    return (left.get("notice_no") == right.get("notice_no") and one.get("table") is not None
            and one.get("table") == two.get("table") and bool(one.get("rows")) and bool(two.get("rows"))
            and one["rows"][0] == two["rows"][0])


def succession_content(record):
    evidence = record["evidence"]
    pair = [record["target"].get("revision_id"), record["subject"].get("revision_id")]
    for item in evidence:
        if not item.get("decision") or item.get("pair") != pair:
            continue
        claim = item.get("claim")
        if claim is None or (claim.get("predecessor") == record["target"]["id"]
                             and claim.get("successor") == record["subject"]["id"]):
            return True
    labels = {squeezed(record["subject"].get("label")), squeezed(record["target"].get("label"))}
    if len(labels) == 2 and any(item["role"] == "instruction" and all(label and label in squeezed(item["quote"])
                                                                      for label in labels) for item in evidence):
        return True
    old = [item for item in evidence if item["role"] == "comparison_old"]
    new = [item for item in evidence if item["role"] == "comparison_new"]
    holder = [item for item in evidence if item["role"] == "target"]
    for left in old:
        body = squeezed(left["quote"])
        if len(body) < 30 or body in labels or any(label and body.startswith(label) and len(body) - len(label) < 10
                                                   for label in labels):
            continue
        if not any(squeezed(item["quote"])[:len(body)] == body[:len(squeezed(item["quote"]))] for item in holder):
            continue
        if any(same_row(left, right) for right in new):
            return True
    return False


def relation_id(record):
    body = {key: record[key] for key in ("kind", "subject", "target", "interval", "method")}
    body["evidence"] = [{key: item.get(key) for key in ("role", "notice_no", "attachment", "locator", "side", "quote")}
                        for item in record["evidence"]]
    return hashlib.sha256(canonical(body).encode()).hexdigest()[:20]


def finish(record):
    evidence = [dict(item, publication=publication(item)) if isinstance(item, dict) else item
                for item in record.get("evidence") or ()]
    record = dict(record, evidence=evidence, schema_version=SCHEMA_VERSION,
                  attributes=dict(record.get("attributes") or {}))
    record["id"] = relation_id(record)
    validate(record)
    return record


def validate(record, *, final=True):
    if not isinstance(record, dict) or set(record) != FIELDS:
        raise RelationError("관계 레코드 필드가 올바르지 않습니다.")
    if record["schema_version"] != SCHEMA_VERSION:
        raise RelationError("관계 스키마 판이 다릅니다.")
    kind = record["kind"]
    if kind not in KINDS:
        raise RelationError(f"정의되지 않은 관계 종류입니다: {kind}")
    check_node(record["subject"], "출발")
    check_node(record["target"], "도착")
    check_evidence(record["evidence"])
    check_interval(record["interval"])
    if record["method"] not in METHODS[kind]:
        raise RelationError(f"{kind} 관계에 허용되지 않은 추출 방법입니다: {record['method']}")
    review = record["review"]
    if not isinstance(review, dict) or review.get("status") not in STATUSES[kind]:
        raise RelationError("검토 상태가 관계 종류와 맞지 않습니다.")
    if final and review["status"] == "pending":
        raise RelationError("원문 대조 전 관계는 저장할 수 없습니다.")
    if review["status"] in {"history_conflict", "verification_failed"} and not review.get("reason"):
        raise RelationError("이력 상충과 검증 실패에는 사유가 필요합니다.")
    attributes = record["attributes"]
    if not isinstance(attributes, dict) or FORBIDDEN_ATTRIBUTES & set(attributes):
        raise RelationError("상위 관계에서 물려받은 효과는 기록할 수 없습니다.")
    check_direction(record)
    if record["id"] != relation_id(record):
        raise RelationError("관계 식별자가 내용과 맞지 않습니다.")
    return record


def load_records(rows, *, final=True):
    seen = {}
    for row in rows:
        validate(row, final=final)
        if row["id"] in seen:
            raise RelationError(f"관계 식별자가 중복됩니다: {row['id']}")
        seen[row["id"]] = row
    return list(seen.values())


def node_key(node):
    return (node["type"], node.get("series", ""), node["id"])


def reverse(record):
    return {"id": record["id"], "kind": record["kind"], "from": record["target"], "to": record["subject"],
            "reversed": True, "original_direction": {"subject": record["subject"], "target": record["target"]},
            "editions": sorted({item["notice_no"] for item in record["evidence"] if item.get("notice_no")}),
            "interval": record["interval"], "review": record["review"]}


def direct(records, node):
    key = node_key(node)
    forward = [record for record in records if node_key(record["subject"]) == key]
    backward = [reverse(record) for record in records if node_key(record["target"]) == key]
    return forward, backward


def in_force(record, day):
    interval = record["interval"]
    start, end = interval.get("start"), interval.get("end")
    if start is None:
        return None
    return start <= day and (end is None or day < end)
