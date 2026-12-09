import gzip
import json
import re
from collections import Counter, defaultdict
from datetime import timedelta
from hashlib import sha256
from itertools import chain
from urllib.parse import parse_qsl, quote, unquote, urlsplit

from drug_criteria.contracts.hira_products import PRODUCT_INDEX_FILE
from drug_criteria.contracts.coverage_dates import parse_date, serialize_date, today_kst
from drug_criteria.contracts.coverage_display import BENEFIT_SERIES, benefit_path, title_display
from drug_criteria.contracts.paths import DATA
from drug_criteria.contracts.onc_titles import public_title_unknown
from drug_criteria.contracts.site_series import SERIES_FIELDS
from drug_criteria.infra.common import file_sha256, validate_credential_fields
from drug_criteria.l1.benefit_succession import CriterionFact, SourceLocator, compare_succession, succession_acceptance
from drug_criteria.contracts.criterion_codes import criterion_citations, published_citations
from drug_criteria.contracts.ledger_successions import checked_successions
from drug_criteria.verify.series import (
    COMPILATION_URL, GUIDELINE_DIGEST, GUIDELINE_URL, ONC_DIGEST, ONC_SECTION_ALIASES, GUIDELINE_EDITION, ONC_EDITION,
)


LOOKUP_GZIP_LIMIT = 400_000
REGISTRY = DATA / "coverage" / "registry.json"
DRUG_REFERENCE_GAPS = REGISTRY.with_name("drug_reference_gaps.json")
HISTORY_CONFLICTS = REGISTRY.with_name("history_conflicts.json")
BENEFIT_SUCCESSIONS = REGISTRY.with_name("benefit_successions.json")
LEDGER_SUCCESSIONS = REGISTRY.with_name("ledger_successions.json")
SUCCESSION_FIELDS = {"applicability", "decision", "effective", "from", "observation", "reviewed_on", "source", "to"}
REVIEWED_CROSS_DOMAIN_PAIRS = {frozenset(("cc6b80bb09bea8ed", "15004de20c70c07f"))}
REGISTRY_FIELDS = {
    "id", "label", "publisher", "official_url", "phase", "regime", "domains", "document_types",
    "collect_mode", "publish_mode", "status", "reuse_basis", "reference_history", "dependencies", "feeds",
}
MODES = {"published": "full", "link": "link", "audit": "audit", "not_collected": "uncollected"}
BOOKS = {
    "hira_onc": ("hira-oncology", COMPILATION_URL, ONC_DIGEST, 33, ONC_EDITION),
    "hira_guideline": ("hira-guideline", GUIDELINE_URL, GUIDELINE_DIGEST, 8, GUIDELINE_EDITION),
}
PUBLIC_SOURCES = {
    "37382": "published", "2105208": "published", "hira-criteria": "published",
    "hira-oncology": "link", "hira-guideline": "link", "hira-material-file": "link",
}
OFFICIAL_PATHS = {
    "www.law.go.kr": {"/LSW/", "/admRulInfoP.do"},
    "www.hira.or.kr": {"/ebooksc/", "/rc/", "/bbsDummy.do", "/bbsDummyKR.do"},
    "repository.hira.or.kr": {"/handle/"},
    "www.data.go.kr": {"/data/"},
    "www.nhis.or.kr": {"/announce/"},
}
QUERY_FIELDS = {"admRulId", "admRulSeq", "brdBltNo", "brdScnBltNo", "decIteTpCd", "efYd", "lsiSeq",
                "pgmid", "searchYn", "tabGbn", "isPopupYn"}


def canonical_json(value) -> bytes:
    return (json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")) + "\n").encode()


def official_endpoint(url: str) -> None:
    parsed = urlsplit(url)
    fields = parse_qsl(parsed.query, keep_blank_values=True, strict_parsing=True)
    if (not re.fullmatch(r"https://[A-Za-z0-9./_?=&#%-]+", url)
            or not any(parsed.path.startswith(path) for path in OFFICIAL_PATHS.get(parsed.netloc, ()))
            or any(name not in QUERY_FIELDS or not re.fullmatch(r"[A-Za-z0-9]+", value) for name, value in fields)
            or parsed.fragment and not re.fullmatch(r"page=[1-9][0-9]*", parsed.fragment)):
        raise ValueError("수록 범위의 공식 주소를 확인할 수 없습니다.")


def load_registry(path=REGISTRY) -> list[dict]:
    sources = validate_credential_fields(json.loads(path.read_bytes()))
    if not isinstance(sources, list) or len(sources) != 77:
        raise ValueError("수록 범위 등록부의 자료 수가 올바르지 않습니다.")
    ids, feed_ids = set(), set()
    for source in sources:
        if not REGISTRY_FIELDS <= source.keys() <= REGISTRY_FIELDS | {"scope_label"}:
            raise ValueError("수록 범위 등록부의 필드를 확인할 수 없습니다.")
        identifier = source["id"]
        if (identifier in ids or not re.fullmatch(r"[a-z0-9-]+", identifier)
                or source["phase"] not in ("A", "B", "C")
                or source["regime"] != ("의료급여" if source["phase"] == "C" else "건강보험")
                or source["collect_mode"] not in ("checked", "audit", "uncollected")
                or MODES.get(source["status"]) != source["publish_mode"]
                or PUBLIC_SOURCES.get(identifier) != (source["status"] if source["status"] in ("published", "link") else None)):
            raise ValueError("수록 범위 등록부의 단계 또는 게시 방식이 올바르지 않습니다.")
        ids.add(identifier)
        official_endpoint(source["official_url"])
        endpoints = set()
        for feed in source["feeds"]:
            if (feed.keys() != {"id", "label", "official_url", "role"}
                    or not re.fullmatch(re.escape(identifier) + r"-[1-9][0-9]*", feed["id"])
                    or feed["id"] in feed_ids or feed["role"] not in ("official", "link", "verification")):
                raise ValueError("수록 범위 등록부의 조회 원천을 확인할 수 없습니다.")
            official_endpoint(feed["official_url"])
            feed_ids.add(feed["id"])
            endpoints.add(feed["official_url"])
        if source["official_url"] not in endpoints:
            raise ValueError("등록부 대표 주소에 해당하는 조회 원천이 없습니다.")
    if any(source["id"] in source["dependencies"] or not ids.issuperset(source["dependencies"])
           for source in sources):
        raise ValueError("수록 범위 등록부의 선행 자료를 확인할 수 없습니다.")
    return sources


def benefit_member(document: dict, entry: dict, page: str, horizon: str | None) -> dict:
    version = document["version"]
    sequence, sep, revision = version["행정규칙일련번호"].rpartition(":")
    identifier = entry["block_identity"]
    if (not sep or not re.fullmatch(r"[0-9a-f]{16}", revision)
            or not re.fullmatch(r"mohw_benefit:[0-9a-f]{24}", identifier)
            or entry["source_url"] != f"https://www.law.go.kr/admRulInfoP.do?admRulSeq={sequence}"):
        raise ValueError("보험급여 개정과 공식 원문을 연결할 수 없습니다.")
    official_endpoint(entry["source_url"])
    start, end, unverified = (version["시행일자"] or None, entry["valid_to"] or None,
                              entry.get("unverified_from") or None)
    for value in (start, end, unverified):
        if value is not None:
            parse_date(value)
    status = entry["status"]
    if status not in ("deleted", "in_force") or start and end and start > end:
        raise ValueError("보험급여 개정의 시행 구간을 확인할 수 없습니다.")
    kind = ("deletion" if status == "deleted" else
            "observation" if not start or entry.get("partial") else "operative")
    domain, path = benefit_path(entry["series"], tuple(entry["class_header"].split(" › ")))
    proof = []
    attachment, = document["attachments"]
    locator = entry.get("source_locator")
    if kind == "operative" and entry.get("end_unknown") and not unverified and not end:
        unverified = start
    if (kind in ("operative", "deletion") and horizon and start and start <= horizon and locator
            and re.fullmatch(r"[0-9a-f]{64}", attachment["sha256"])
            and (not unverified or start < unverified) and (not end or start < end)):
        proof.append({"checked_through": horizon, "attachment_ordinal": attachment["ordinal"],
                      "attachment_sha256": attachment["sha256"], "locator": locator})
    return {"item_id": identifier, "revision_id": revision, "page_path": page,
            "title_display": title_display(entry["title"]), "domain": domain, "path_display": path,
            "official_url": entry["source_url"], "kind": kind, "valid_from": start,
            "valid_to": end, "unverified_from": unverified, "proof": proof}


def benefit_conflict_source(document, entry) -> dict:
    version = document["version"]
    attachment, = document["attachments"]
    return {
        "notice_number": version["발령번호"],
        "version_id": version["행정규칙일련번호"].split(":")[0],
        "attachment_ordinal": attachment["ordinal"],
        "attachment_sha256": attachment["sha256"],
        "locator": entry.get("source_locator"),
    }


def mark_benefit_conflicts(members, revision_sources, horizon, reviewed) -> None:
    by_revision = {row["revision_id"]: row for row in members.values()}
    seen = set()
    message = "검토한 보험급여 이력 상충 근거가 게시 개정과 일치하지 않습니다."
    for conflict in reviewed:
        left, right = conflict["revision_ids"]
        pair = frozenset((left, right))
        start, end = conflict["start"], conflict["end"]
        reviewed_on = conflict["reviewed_on"]
        if (len(pair) != 2 or pair in seen or not pair <= by_revision.keys()
                or parse_date(start) > parse_date(end) or parse_date(end) > parse_date(reviewed_on)
                or end == "99991231"):
            raise ValueError(message)
        seen.add(pair)
        rows = [by_revision[revision] for revision in (left, right)]
        evidence = conflict["source"]
        sources = [benefit_conflict_source(*revision_sources[revision]) for revision in (left, right)]
        right_document, _ = revision_sources[right]
        instruction_locator = canonical_json(evidence.get("instruction"))
        if (len({row["item_id"] for row in rows}) != 2
                or any(row["kind"] != "operative" or start < row["valid_from"] for row in rows)
                or canonical_json(evidence.get("revisions")) != canonical_json(sources)
                or not any(instruction_locator == canonical_json(instruction)
                           for instruction in right_document.get("checked_instructions", ()))):
            raise ValueError(message)
        if not horizon or horizon < start:
            continue
        through = min(end, horizon)
        exclusive = serialize_date(parse_date(through) + timedelta(days=1))
        bounds = [exclusive, *(value for row in rows
                               for value in (row["valid_to"], row["unverified_from"]) if value)]
        exclusive = min(bounds)
        if start < exclusive:
            for row in rows:
                row.setdefault("conflicts", []).append([start, exclusive])
        unresolved_from = serialize_date(parse_date(end) + timedelta(days=1))
        for row in rows:
            row["unverified_from"] = min(row["unverified_from"] or unresolved_from, unresolved_from)
            for proof in row["proof"]:
                proof["checked_through"] = min(proof["checked_through"], end)


def succession_fact(document, entry, side, date):
    version_id = document["version"]["행정규칙일련번호"].split(":")[0]
    attachment, = document["attachments"]
    locator = entry.get("source_locator") or {}
    span = locator.get(side, locator)
    title = title_display(entry["title"])
    domain, _ = benefit_path(entry["series"], tuple(entry["class_header"].split(" › ")))
    return CriterionFact(title, title, domain, sha256(entry["body"].encode()).hexdigest(), date,
                         SourceLocator(version_id, attachment["ordinal"], attachment["sha256"], span["table"],
                                       tuple(span["rows"]), tuple(map(tuple, span["cells"])), side))


def succession_paths(members, revision_sources, revisions):
    paths = {}
    for revision in revisions:
        item = revision_sources[revision][1]["block_identity"]
        ordered = sorted(((document["version"]["시행일자"], document["version"]["행정규칙일련번호"])
                          for document, entry in revision_sources.values() if entry["block_identity"] == item),
                         reverse=True)
        sequence = revision_sources[revision][0]["version"]["행정규칙일련번호"]
        number = next(index for index, (_, value) in enumerate(ordered, 1) if value == sequence)
        paths[revision] = f'{members[item, revision]["page_path"]}#revision-{number}'
    return paths


def succession_link(member, path, effective):
    return {"item_id": member["item_id"], "revision_id": member["revision_id"],
            "page_path": path.split("#", 1)[0] + "#revision-" + member["revision_id"],
            "domain": member["domain"], "title_display": member["title_display"], "effective": effective}


def drug_link(member, path, title, effective):
    return {"item_id": member["item_id"], "revision_id": member["ledger_revision_id"],
            "page_path": f'{path}#revision-{member["ledger_revision_id"]}', "domain": "약제",
            "title_display": title, "effective": effective}


def link_renamed_criteria(members, date_members, paths, titles, claims, covered=()) -> None:
    message = "검토한 항목 이름 변경이 게시 개정과 일치하지 않습니다."
    benefit = defaultdict(list)
    for member in members.values():
        benefit[member["item_id"]].append(member)
    drug = defaultdict(list)
    for member in date_members:
        if member.get("ledger_revision_id"):
            drug[member["item_id"]].append(member)
    for series, rows in (("mohw_benefit", benefit), ("mohw_drug", drug)):
        for claim in checked_successions(claims, series):
            if claim["treatment"] != "rename":
                continue
            before, after = rows.get(claim["predecessor"]["item_id"]), rows.get(claim["successor"]["item_id"])
            if (not before and not after or claim["predecessor"]["item_id"] in covered
                    or any(member.get("conflicts") for member in (*(before or ()), *(after or ())))):
                continue
            end = claim["end"]
            old = [member for member in before or () if member["valid_to"] == end and member["kind"] == "operative"]
            new = sorted(after or (), key=lambda member: (member["valid_from"] != end, member["valid_from"] or ""))
            if len(old) != 1 or not new:
                raise ValueError(message)
            old, new = old[0], new[0]
            if series == "mohw_benefit":
                forward = succession_link(new, new["page_path"], end)
                backward = succession_link(old, old["page_path"], end)
            else:
                forward = drug_link(new, paths[new["item_id"]], titles[new["item_id"]], end)
                backward = drug_link(old, paths[old["item_id"]], titles[old["item_id"]], end)
            if "successor" in old or "predecessor" in new:
                raise ValueError(message)
            old["successor"], new["predecessor"] = forward, backward


def adopt_benefit_successions(members, revision_sources, reviewed, conflicts) -> None:
    message = "검토한 보험급여 승계 근거가 게시 개정과 일치하지 않습니다."
    conflict_pairs = {frozenset(conflict["revision_ids"]) for conflict in conflicts}
    adopted = set()
    covered = conflict_pairs | {frozenset((claim.get("from", ("", ""))[1], claim.get("to", ("", ""))[1]))
                                for claim in reviewed}
    if any(pair <= revision_sources.keys() and pair not in covered for pair in REVIEWED_CROSS_DOMAIN_PAIRS):
        raise ValueError("검토한 영역 간 승계 쌍이 승계나 이력 상충 어느 쪽에도 기록되지 않았습니다.")
    for claim in reviewed:
        if set(claim) != SUCCESSION_FIELDS or set(claim["source"]) != {"instruction", "revisions"}:
            raise ValueError(message)
        keys = [tuple(claim[field]) for field in ("from", "to", "observation")]
        revisions = prior_id, revised_id, _ = [revision for _, revision in keys]
        effective = claim["effective"]
        if (len(set(revisions)) != 3 or adopted & set(revisions) or not set(revisions) <= revision_sources.keys()
                or frozenset((prior_id, revised_id)) in conflict_pairs
                or any(key not in members or revision_sources[key[1]][1]["block_identity"] != key[0] for key in keys)
                or parse_date(effective) > parse_date(claim["reviewed_on"])):
            raise ValueError(message)
        prior, revised, observed = (revision_sources[revision] for revision in revisions)
        if (prior[1]["valid_to"] or effective) != effective or (prior[1].get("unverified_from") or effective) < effective:
            raise ValueError(message)
        evidence = claim["source"]
        instruction = canonical_json(evidence.get("instruction"))
        if (canonical_json(evidence.get("revisions")) != canonical_json(
                [benefit_conflict_source(*prior), benefit_conflict_source(*revised)])
                or not any(instruction == canonical_json(row) for row in revised[0].get("checked_instructions", ()))
                or evidence["instruction"]["attachment_sha256"] != revised[0]["attachments"][0]["sha256"]
                or observed[0]["version"]["시행일자"] or revised[0]["version"]["시행일자"] != effective):
            raise ValueError(message)
        decision = compare_succession(
            succession_fact(*prior, "new", prior[0]["version"]["시행일자"]),
            succession_fact(*observed, "old", effective),
            succession_fact(*revised, "new", effective),
            reviewed_scope="same", instruction_checked=True)
        if decision != claim["decision"] or decision != "succession":
            raise ValueError(message)
        rows = [{"revision_id": revision, "status": entry["status"],
                 "valid_from": document["version"]["시행일자"] or None, "valid_to": entry["valid_to"] or None}
                for revision, (document, entry) in zip(revisions, (prior, revised, observed))]
        paths = succession_paths(members, revision_sources, revisions)
        if canonical_json(succession_acceptance(effective, *rows, paths)) != canonical_json(claim["applicability"]):
            raise ValueError(message)
        adopted.update(revisions)
        old, new = members[keys[0]], members[keys[1]]
        if (old.get("conflicts") or new.get("conflicts") or "successor" in old or "predecessor" in new
                or (old.get("valid_to") or effective) != effective):
            raise ValueError(message)
        old["valid_to"] = effective
        old["successor"] = succession_link(new, paths[revised_id], effective)
        new["predecessor"] = succession_link(old, paths[prior_id], effective)


NOTICE_ONLY_FIELDS = {
    "title", "body", "action", "class_no", "class_header", "block_identity", "attachment_ordinal",
    "series", "series_label", "source_url", "notice_label", "valid_to", "status", "end_unknown", "link_only",
    "hira_url", "notice_url", "notice_history",
}


def approved_notice_record(document: dict, entry: dict, page: str, product_codes=()) -> dict:
    version = document["version"]
    attachment, = document["attachments"]
    optional = {"notice_checked_through", "notice_earlier_unknown", "notice_deleted", "notice_intervals"}
    if (entry["series"] != "hira_onc" or not NOTICE_ONLY_FIELDS <= entry.keys() <= NOTICE_ONLY_FIELDS | optional
            or entry["body"] != "" or entry["link_only"] is not True or entry["status"] != "snapshot"
            or not version["발령번호"] or not (version["시행일자"] or entry.get("notice_deleted"))
            or any(entry["notice_url"] != value for value in (entry["source_url"], entry["hira_url"], attachment["hira_url"]))):
        raise ValueError("심평원 항암요법 공고 링크의 게시 허용 범위를 확인할 수 없습니다.")
    for url in [entry["notice_url"], *(step["url"] for step in entry["notice_history"])]:
        official_endpoint(url)
    codes = published_citations(criterion_citations(entry["title"], "", version["발령번호"]), product_codes)
    return {
        "key": entry["block_identity"], "title": entry["title"], "body": "", "action": entry["action"],
        "class_no": entry["class_no"], "class_header": entry["class_header"], "effective_date": version["시행일자"],
        "notice_number": version["발령번호"], "sequence": version["행정규칙일련번호"],
        "source_name": attachment["original_name"], "hira_url": entry["notice_url"], "page_path": page,
        **{key: entry[key] for key in SERIES_FIELDS if key in entry},
        **({"cited_codes": codes} if codes else {}),
    }


def approved_book_record(document: dict, entry: dict, page: str, product_codes=()) -> dict:
    series = entry["series"]
    if series == "hira_onc" and regimen_record(entry["block_identity"]) and public_title_unknown(entry["title"]):
        raise ValueError(f"심평원 항암요법 제목에 약제명 밖의 문구가 있습니다 ({public_title_unknown(entry['title'])}).")
    if series == "hira_onc" and "book_pages" not in entry:
        return approved_notice_record(document, entry, page, product_codes)
    _, book_url, digest, offset, _ = BOOKS[series]
    version = document["version"]
    attachment, = document["attachments"]
    if "book_pages" not in entry:
        url = entry["source_url"]
        allowed = {"title", "body", "action", "class_no", "class_header", "block_identity", "attachment_ordinal",
                   "series", "series_label", "source_url", "notice_label", "valid_to", "status", "link_only", "hira_url"}
        if (series != "hira_guideline" or entry.keys() != allowed or entry["body"] != "" or entry["link_only"] is not True
                or not re.fullmatch(r"[0-9a-f]{64}", attachment["sha256"])
                or not re.fullmatch(r"\d{4}-\d+:[0-9a-f]{16}", version["행정규칙일련번호"])
                or version["행정규칙일련번호"].split(":", 1)[0] != version["발령번호"]
                or entry["action"] not in ("수록 기준", "변경")
                or entry["status"] != ("deleted" if entry["action"] == "삭제" else "in_force")
                or urlsplit(url).path != "/rc/drug/insuadtcrtr/bbsView.do"
                or any(url != value for value in (entry["hira_url"], attachment["hira_url"]))):
            raise ValueError("심평원 공고의 링크 게시 허용 범위를 확인할 수 없습니다.")
        official_endpoint(url)
        codes = published_citations(criterion_citations(entry["title"], "", version["발령번호"]), product_codes)
        return {
            "key": entry["block_identity"], "title": entry["title"], "body": "", "action": entry["action"],
            "class_no": entry["class_no"], "class_header": entry["class_header"], "effective_date": version["시행일자"],
            "notice_number": version["발령번호"], "sequence": version["행정규칙일련번호"],
            "source_name": attachment["original_name"], "hira_url": url, "page_path": page,
            **{key: entry[key] for key in SERIES_FIELDS if key in entry},
            **({"cited_codes": codes} if codes else {}),
        }
    start, last = entry["book_pages"]
    expected_url = f"{book_url}#page={start + offset}"
    expected_fields = {
        "title", "body", "action", "class_no", "class_header", "block_identity", "attachment_ordinal",
        "series", "series_label", "source_url", "notice_label", "valid_to", "status",
        "end_unknown", "baseline_date", "link_only", "book_pages", "hira_url",
    }
    notice_fields = {"notice_url", "notice_history"}
    optional_notice = {"notice_checked_through", "notice_earlier_unknown", "notice_deleted", "date_note",
                       "notice_intervals"}
    if series == "hira_onc":
        for url in [entry.get("notice_url"), *(step["url"] for step in entry.get("notice_history", ()))]:
            if url is not None:
                official_endpoint(url)
        if ((notice_fields & entry.keys() and (not notice_fields <= entry.keys() or "date_note" in entry
                                               or not (version["시행일자"] or entry.get("notice_deleted"))
                                               or not version["발령번호"]))
                or ("notice_checked_through" in entry and "notice_url" not in entry)):
            raise ValueError("심평원 항암요법 공고 시행 근거를 확인할 수 없습니다.")
    if (not expected_fields <= entry.keys() <= expected_fields | {"partial", "aliases"}
            | (notice_fields | optional_notice if series == "hira_onc" else set())
            or entry["body"] != "" or entry["link_only"] is not True or entry["status"] != "snapshot"
            or entry.get("aliases", "") != (ONC_SECTION_ALIASES.get(entry["title"], "") if series == "hira_onc" else "")
            or version["행정규칙일련번호"].rsplit(":", 1)[-1] != digest[:16]
            or attachment["sha256"] != digest or last < start or start + offset < 1
            or any(expected_url != value for value in (entry["source_url"], entry["hira_url"], attachment["hira_url"]))):
        raise ValueError("심평원 책자의 링크 게시 허용 범위를 확인할 수 없습니다.")
    official_endpoint(expected_url)
    codes = published_citations(criterion_citations(entry["title"], "", version["발령번호"]), product_codes)
    return {
        "key": entry["block_identity"], "title": entry["title"], "body": "", "action": entry["action"],
        "class_no": entry["class_no"], "class_header": entry["class_header"],
        "effective_date": version["시행일자"],
        "notice_number": version["발령번호"], "sequence": version["행정규칙일련번호"],
        "source_name": attachment["original_name"], "hira_url": expected_url, "page_path": page,
        **{key: entry[key] for key in SERIES_FIELDS if key in entry},
        **({"aliases": entry["aliases"]} if entry.get("aliases") else {}),
        **({"cited_codes": codes} if codes else {}),
    }


def count_criteria(documents) -> int:
    return sum(bool(entry["class_no"]) for doc in documents for entry in doc["entries"])


def note_source(source: dict, published: int, ledger_count: int | None, history: str,
                unit: str, edition: str | None = None) -> None:
    source.update(published_count=published, ledger_count=ledger_count, history=history, edition=edition,
                  published_unit=unit, ledger_unit=unit)


def drug_date_members(rows, horizon):
    gaps = {}
    for claim in json.loads(DRUG_REFERENCE_GAPS.read_bytes()):
        parse_date(claim["cutoff"])
        key = claim["locator"], claim["attachment_sha256"]
        gaps[key] = min(gaps.get(key, claim["cutoff"]), claim["cutoff"])
    first = {}
    for row in rows:
        if row["valid_from"]:
            first.setdefault(row["item_id"], row)
    for row in rows:
        source = row["source"]
        start, end = row["valid_from"], row["valid_to"]
        locator = source.get("locator")
        if not (start and isinstance(locator, str) and re.fullmatch(r"\d+:\d+:.+", locator)):
            continue
        sequence, ordinal, item = locator.split(":", 2)
        if not re.fullmatch(r"[0-9a-f]{64}", source["attachment_sha256"]):
            continue
        kind = ("deletion" if row["status"] == "deleted" else
                "observation" if source.get("partial") else "operative")
        unverified = min((successor.get("effective") or start for successor in
                          source.get("unverified_successors", ())), default=None)
        reviewed = gaps.get((locator, source["attachment_sha256"]))
        if reviewed and start < reviewed and (not end or reviewed < end):
            unverified = min(unverified or reviewed, reviewed)
        if source.get("end_unknown") and not end and not unverified:
            unverified = start
        initial = first[row["item_id"]]
        unknown = initial["action"] != "신설" or initial["source"].get("baseline_missing")
        yield {
            **({"known_from": initial["valid_from"]} if unknown else {}),
            "item_id": item, "revision_id": sequence, "attachment_ordinal": int(ordinal),
            "attachment_sha256": source["attachment_sha256"], "kind": kind, "valid_from": start,
            "ledger_revision_id": row["revision_id"], "supersedes": row.get("supersedes"),
            "valid_to": end, "unverified_from": unverified,
            **({"partial": True} if source.get("partial") else {}),
            "proof": [{"checked_through": horizon}] if kind in ("operative", "deletion") and start <= horizon else [],
            "official_url": f"https://www.law.go.kr/LSW/admRulLsInfoP.do?admRulSeq={sequence}",
            "notice_number": source["notice_no"], "action": row["action"],
        }


def snapshot_date_member(item, revision, day):
    parse_date(day)
    return {"item_id": item, "revision_id": revision, "kind": "snapshot", "valid_from": day,
            "valid_to": None, "unverified_from": None, "proof": [{"checked_through": day}]}


def ended_baseline_member(entry, version):
    start, end = version["시행일자"], entry["valid_to"]
    if parse_date(start) > parse_date(end):
        raise ValueError("HIRA 기준의 시행일과 종료일 순서가 올바르지 않습니다.")
    return {"item_id": entry["block_identity"], "revision_id": version["행정규칙일련번호"], "kind": "operative",
            "valid_from": start, "valid_to": end, "earlier_unknown": True, "unverified_from": None, "proof": []}


def assemble_coverage(publication, series_documents, notes, page_slugs, *, mfds_count=0, as_of=None,
                      drug_rows=(), collected_through=None, hira_reviewed_through=None,
                      reviewed_conflicts=None, reviewed_successions=None, reviewed_renames=None, product_codes=()):
    sources = load_registry()
    as_of = as_of or today_kst()
    parse_date(as_of)
    identifiers = {entry["block_identity"] for doc in chain(publication.documents, publication.hira_documents,
                                                           series_documents) for entry in doc["entries"] if entry["class_no"]}
    paths = {identifier: f"criteria/{quote(slug)}.html" for identifier, slug in page_slugs(list(identifiers)).items()}
    members, books, revision_sources = {}, {}, {}
    drug_sources = defaultdict(list)
    for doc in publication.documents:
        for entry in doc["entries"]:
            if entry["class_no"]:
                key = entry["block_identity"], doc["version"]["행정규칙일련번호"]
                drug_sources[key].append((entry["attachment_ordinal"], entry.get("attachment_sha256")))
    if collected_through:
        parse_date(collected_through)
    drug_horizon = min(as_of, collected_through) if collected_through else max(
        (str(doc["version"].get("발령일자") or "") for doc in publication.documents), default="")
    date_members = [member for member in drug_date_members(drug_rows, drug_horizon)
                    if drug_sources.get((member["item_id"], member["revision_id"]), [])
                    .count((member["attachment_ordinal"], member["attachment_sha256"])) == 1]
    for member in date_members:
        del member["attachment_sha256"]
    if hira_reviewed_through and hira_reviewed_through <= as_of:
        for document in publication.hira_documents:
            version = document["version"]
            if not version["시행일자"] or version["시행일자"] > hira_reviewed_through:
                continue
            for entry in document["entries"]:
                if entry.get("valid_to"):
                    date_members.append(ended_baseline_member(entry, version))
                    continue
                date_members.append(snapshot_date_member(entry["block_identity"], version["행정규칙일련번호"],
                                                         hira_reviewed_through))
    benefit_note = notes.get(BENEFIT_SERIES, {})
    horizon = None
    if benefit_note:
        first = benefit_note["first_issued"]
        checked_through = benefit_note["checked_through"]
        if parse_date(first) > parse_date(checked_through):
            raise ValueError("보험급여 고시의 수록 범위를 확인할 수 없습니다.")
        horizon = min(as_of, max(checked_through, collected_through or checked_through))
    by_series = {series: [] for series in BOOKS}
    for document in series_documents:
        for entry in document["entries"]:
            series, item = entry["series"], entry["block_identity"]
            if series == BENEFIT_SERIES:
                member = benefit_member(document, entry, paths[item], horizon)
                key = (item, member["revision_id"])
                if key in members or member["revision_id"] in revision_sources:
                    raise ValueError("보험급여 게시 개정 ID가 중복됩니다.")
                members[key] = member
                revision_sources[member["revision_id"]] = (document, entry)
            else:
                record = approved_book_record(document, entry, paths[item], product_codes)
                key = (series, item, record["sequence"])
                if key in books:
                    raise ValueError("심평원 책자 게시 항목이 중복됩니다.")
                books[key] = (record, str(document["version"].get("발령일자") or ""))
                by_series[series].append(record)
                if series == "hira_onc":
                    continue
                baseline = record.get("baseline_date")
                if baseline and baseline <= as_of and not record.get("partial"):
                    member = snapshot_date_member(item, record["sequence"], baseline)
                    effective = notes[series].get("dated_book", {}).get(item)
                    if effective and effective <= as_of and effective != baseline:
                        parse_date(effective)
                        member["proof"].append({"checked_through": effective})
                    date_members.append(member)
                elif not baseline:
                    start = record["effective_date"]
                    end = record["valid_to"] or None
                    parse_date(start)
                    checked = min(as_of, serialize_date(parse_date(end) - timedelta(days=1))) if end else start
                    if start <= as_of:
                        date_members.append({
                            "item_id": item, "revision_id": record["sequence"], "valid_from": start, "valid_to": end,
                            "kind": "deletion" if record["status"] == "deleted" else "operative",
                            "known_from": start, "unverified_from": None, "proof": [{"checked_through": checked}],
                            "official_url": record["source_url"], "notice_number": record["notice_number"],
                        })
    for rows in (by_series["hira_guideline"],):
        approved_groups = {(row["key"], row["title"], row["class_header"])
                           for row in rows if row.get("book_pages")}
        if any((row["key"], row["title"], row["class_header"]) not in approved_groups for row in rows):
            raise ValueError("심평원 공고가 검증한 책자 항목에 연결되지 않습니다.")
    if benefit_note or members:
        if reviewed_conflicts is None:
            reviewed_conflicts = json.loads(HISTORY_CONFLICTS.read_bytes())
        mark_benefit_conflicts(members, revision_sources, horizon, reviewed_conflicts)
        if reviewed_successions is None:
            reviewed_successions = json.loads(BENEFIT_SUCCESSIONS.read_bytes())
        adopt_benefit_successions(members, revision_sources, validate_credential_fields(reviewed_successions),
                                  reviewed_conflicts)
    if reviewed_renames is None:
        reviewed_renames = json.loads(LEDGER_SUCCESSIONS.read_bytes())
    titles = {}
    for document in sorted(publication.documents, key=lambda doc: doc["version"]["시행일자"]):
        for entry in document["entries"]:
            if entry["class_no"]:
                titles[entry["block_identity"]] = entry["title"]
    link_renamed_criteria(members, date_members, paths, titles, reviewed_renames,
                          {claim["from"][0] for claim in reviewed_successions or ()})
    by_item = defaultdict(list)
    for member in members.values():
        by_item[member["item_id"]].append(member)
    for versions in by_item.values():
        earliest = min(versions, key=lambda row: row["valid_from"] or "")
        _, entry = revision_sources[earliest["revision_id"]]
        established_creation = any("predecessor" in member for member in versions)
        if not established_creation and (entry["action"] != "신설" or not earliest["proof"]):
            for member in versions:
                member["known_from"] = earliest["valid_from"] or member["valid_from"]
    by_id = {source["id"]: source for source in sources}
    for source in sources:
        note_source(source, 0, 0 if source["collect_mode"] == "uncollected" else None,
                    "수록 이력 없음", "건")
    drug_count = count_criteria(publication.documents)
    note_source(by_id["37382"], drug_count, drug_count, "검증한 고시 변경 이력", "개정")
    hira_count = count_criteria(publication.hira_documents)
    note_source(by_id["hira-criteria"], hira_count, None, "검토한 약제 기준 일부", "기준")
    if benefit_note:
        history = (f'확인한 고시 발령 {benefit_note["first_issued"]}–{horizon} · '
                   f'미배치 {benefit_note["unplaced"]:,}건 · 연속 이력 일부 미확인')
        note_source(by_id["2105208"], len(members), benefit_note["ledger_rows"], history, "개정")
    for series, (family, url, digest, _, edition) in BOOKS.items():
        if not by_series[series]:
            continue
        source = by_id[family]
        date = max(row["baseline_date"] for row in by_series[series] if row.get("baseline_date"))
        rows = by_series[series]
        dated = sum(bool(row.get("notice_url")) or not row.get("book_pages") for row in rows)
        history = (f"확인한 책자 1판 · 공고 연결 {dated:,}건 · 나머지 해당일 확인 불가" if dated
                   else "확인한 책자 1판 · 이전 및 이후 이력 미수록")
        note_source(source, len(rows), notes[series]["ledger_rows"], history, "공고·책자 링크" if dated else "책자 링크",
                    edition)
        source.update(ledger_unit="감사 원장 개정", edition_url=url, edition_sha256=digest, baseline_date=date)
    material = by_id["hira-material-file"]
    material.update(official_url=next(feed["official_url"] for feed in material["feeds"] if feed["role"] == "link"),
                    history="질병군 별도보상 공식 링크 · 재료대 파일은 미수록")
    for source in sources:
        if not source["published_count"] and source["id"] in PUBLIC_SOURCES and source is not material:
            source.update(status="not_collected", publish_mode="uncollected")
    qa_count = sum(not entry["class_no"] and "qa_source" in
                   next(attachment for attachment in doc["attachments"] if attachment["ordinal"] == entry["attachment_ordinal"])
                   for doc in publication.documents for entry in doc["entries"])
    for identifier, label, scope, count, unit in (
        ("reviewed-qa", "검토된 보충 질의응답", "질의응답 일부", qa_count, "첨부 항목"),
        ("mfds-permits", "식품의약품안전처 의약품 허가사항", "식약처 허가사항", mfds_count, "품목"),
    ):
        supplemental = dict(id=identifier, label=label, scope_label=scope, status="published", publish_mode="full",
                            phase="A", regime="건강보험 관련 참고자료", reference_history="", feeds=[])
        note_source(supplemental, count, None, "검토된 게시 자료", unit)
        if count:
            sources.append(supplemental)
    view = {"schema_version": 1, "as_of": as_of, "sources": sources,
            "benefit_members": [members[key] for key in sorted(members)], "date_members": date_members}
    view["build_id"] = sha256(canonical_json([view, [books[key] for key in sorted(books)]])).hexdigest()
    validate_credential_fields(view)
    return canonical_json(view), books


def regimen_record(identity):
    return identity.startswith("hira_onc:Ⅰ/")


def book_metadata_texts(books):
    pages = Counter(row["page_path"] for row, _ in books.values())
    for row, _ in books.values():
        if row.get("series") == "hira_onc" and regimen_record(row["key"]) and public_title_unknown(row["title"]):
            raise ValueError(f"심평원 항암요법 제목에 약제명 밖의 문구가 있습니다 ({public_title_unknown(row['title'])}).")
        yield row["title"]
        yield row["class_header"]
        if row.get("aliases"):
            yield row["aliases"]
        yield f'{row["series_label"]} · {row["title"]} · 수록 이력 {pages[row["page_path"]]}건'


def lookup_gzip_size(data: bytes) -> int:
    return len(gzip.compress(data, compresslevel=9, mtime=0))


def check_lookup_size(data: bytes) -> None:
    size = lookup_gzip_size(data)
    if size > LOOKUP_GZIP_LIMIT:
        raise ValueError(f"유사 기준 조회 자료가 압축 후 {size:,}바이트로 한도 {LOOKUP_GZIP_LIMIT:,}바이트를 넘습니다.")


def validate_staged(staged, coverage: bytes, books: dict, approved: dict[str, str], *, restricted,
                    tolerated=frozenset()) -> set:
    actual = set()
    for path in staged.rglob("*"):
        if path.is_symlink() or not (path.is_file() or path.is_dir()):
            raise ValueError("게시 파일 목록에 허용되지 않은 경로가 있습니다.")
        if path.is_file():
            actual.add(path.relative_to(staged).as_posix())
    if actual != approved.keys():
        raise ValueError("게시 파일 목록이 허용된 경로와 일치하지 않습니다.")
    found = restricted.validate(staged, actual, tolerated)
    if found:
        return found
    for path, digest in approved.items():
        if file_sha256(staged / path) != digest:
            raise ValueError(f"게시 파일 내용이 검증한 입력과 일치하지 않습니다 ({path}).")
    digest = sha256(coverage).hexdigest()
    pin = f'<meta name="coverage-phase1" content="coverage/phase1.json" data-sha256="{digest}">'
    home = (staged / "index.html").read_text(encoding="utf-8")
    if pin not in home:
        raise ValueError("홈의 수록 범위 지문이 일치하지 않습니다.")
    lookup = approved.get("search-lookup.json")
    if lookup and f'<meta name="search-lookup" content="search-lookup.json" data-sha256="{lookup}">' not in home:
        raise ValueError("홈의 유사 기준 조회 지문이 일치하지 않습니다.")
    if lookup:
        check_lookup_size((staged / "search-lookup.json").read_bytes())
    product_digest = approved.get(PRODUCT_INDEX_FILE)
    if product_digest and (f'<meta name="search-products" content="{PRODUCT_INDEX_FILE}" '
                           f'data-sha256="{product_digest}">') not in home:
        raise ValueError("홈의 약가기준 품목 지문이 일치하지 않습니다.")
    view = json.loads(coverage)
    rows = json.loads((staged / "search-index.json").read_bytes())
    projected_books = [row for row in rows if row.get("series") in BOOKS]
    actual_books = {(row["series"], row["key"], row["sequence"]): row for row in projected_books}
    if len(actual_books) != len(projected_books) or actual_books != {key: row for key, (row, _) in books.items()}:
        raise ValueError("심평원 책자 검색 색인이 허용된 링크 투영과 다릅니다.")
    benefit_rows = [row for row in rows if row.get("series") == BENEFIT_SERIES]
    index = {(row["key"], row["sequence"].rsplit(":", 1)[-1]): row for row in benefit_rows}
    if len(index) != len(benefit_rows) or len(index) != len(view["benefit_members"]):
        raise ValueError("보험급여 개정과 검색 색인의 수가 다릅니다.")
    for member in view["benefit_members"]:
        row = index.get((member["item_id"], member["revision_id"]))
        if (not row or row["page_path"] != member["page_path"] or row["source_url"] != member["official_url"]
                or title_display(row["title"]) != member["title_display"]):
            raise ValueError("보험급여 개정의 검색 색인 연결이 일치하지 않습니다.")
    if any(unquote(row["page_path"]) not in approved for row in chain(benefit_rows, projected_books)):
        raise ValueError("게시할 급여기준 이력 페이지가 없습니다.")
    drug_sources = Counter(
        (row["key"], row["sequence"], row["coverage_ordinal"]) for row in rows if "coverage_ordinal" in row
    )
    bound = set()
    for member in view.get("date_members", ()):
        if "attachment_ordinal" not in member:
            continue
        key = member["item_id"], member["revision_id"], member["attachment_ordinal"]
        if drug_sources[key] != 1 or key in bound:
            raise ValueError("약제 개정과 첨부 출처의 연결이 일치하지 않습니다.")
        bound.add(key)
    documents = json.loads((staged / "documents-index.json").read_bytes())
    drug_rows = [row for row in rows if not row.get("series")]
    counts = {"37382": sum(not row.get("hira_url") for row in drug_rows),
              "hira-criteria": sum(bool(row.get("hira_url")) for row in drug_rows),
              "2105208": len(benefit_rows), "reviewed-qa": sum(bool(row.get("publisher")) for row in documents)}
    counts.update({family: sum(row["series"] == series for row in projected_books)
                   for series, (family, _, _, _, _) in BOOKS.items()})
    if any(source["published_count"] != counts[source["id"]] for source in view["sources"] if source["id"] in counts):
        raise ValueError("수록 범위 등록부의 게시 집계와 검색 색인의 수가 다릅니다.")
    return found
