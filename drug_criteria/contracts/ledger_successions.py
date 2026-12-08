import re
from datetime import date


CLAIM_FIELDS = {"series", "treatment", "predecessor", "successor", "end", "evidence", "reviewed_on", "finding"}
TREATMENTS = {"rename", "merge"}
EVIDENCE_FIELDS = {"notice_no", "sequence", "attachment_ordinal", "attachment_sha256", "locator", "role"}
ROLES = {"instruction", "comparison"}


def checked_day(value):
    if not isinstance(value, str) or not re.fullmatch(r"[0-9]{8}", value):
        raise ValueError("승계 검토 날짜 형식이 올바르지 않습니다.")
    date(int(value[:4]), int(value[4:6]), int(value[6:]))
    return value


def checked_successions(claims, series):
    if not isinstance(claims, (list, tuple)):
        raise ValueError("승계 검토 목록 형식이 올바르지 않습니다.")
    selected, predecessors = [], set()
    for claim in claims:
        if not isinstance(claim, dict) or not CLAIM_FIELDS <= set(claim) <= CLAIM_FIELDS | {"unverified_from"}:
            raise ValueError("승계 검토 항목의 필드가 올바르지 않습니다.")
        predecessor, successor, evidence = claim["predecessor"], claim["successor"], claim["evidence"]
        if (claim["series"] not in ("mohw_drug", "mohw_benefit") or claim["treatment"] not in TREATMENTS
                or set(predecessor) != {"item_id", "notice_no", "valid_from"} or set(successor) != {"item_id"}
                or set(evidence) != EVIDENCE_FIELDS or evidence["role"] not in ROLES
                or not re.fullmatch(r"[0-9]{4}-[0-9]+", evidence["notice_no"])
                or not re.fullmatch(r"[0-9]{4}-[0-9]+", predecessor["notice_no"])
                or not re.fullmatch(r"[0-9]+", evidence["sequence"])
                or not isinstance(evidence["attachment_ordinal"], int) or evidence["attachment_ordinal"] < 1
                or not re.fullmatch(r"[0-9a-f]{64}", evidence["attachment_sha256"])
                or predecessor["item_id"] == successor["item_id"]
                or not isinstance(claim["finding"], str) or not claim["finding"].strip()):
            raise ValueError("승계 검토 항목의 근거가 올바르지 않습니다.")
        end = checked_day(claim["end"])
        start = checked_day(claim.get("unverified_from", end))
        if (checked_day(predecessor["valid_from"]) >= start or start > end
                or end > checked_day(claim["reviewed_on"])
                or ("unverified_from" in claim and (start == end or claim["series"] != "mohw_drug"
                                                     or claim["treatment"] != "merge"))):
            raise ValueError("승계 검토 항목의 날짜 순서가 올바르지 않습니다.")
        key = claim["series"], predecessor["item_id"]
        if key in predecessors:
            raise ValueError("같은 항목의 승계 검토가 중복됩니다.")
        predecessors.add(key)
        if claim["series"] == series:
            selected.append(claim)
    return selected


def successor_source(claim, revision_id, url=None):
    evidence = claim["evidence"]
    source = {"item_id": claim["successor"]["item_id"], "revision_id": revision_id, "effective": claim["end"],
              "reviewed_on": claim["reviewed_on"], **{key: evidence[key] for key in sorted(EVIDENCE_FIELDS)}}
    if url:
        source["url"] = url
    return source
