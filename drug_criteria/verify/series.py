import json
import re
from collections import Counter, defaultdict
from datetime import date
from hashlib import sha256
from urllib.parse import urlsplit

import pdfplumber

from drug_criteria.contracts.onc_titles import (
    disambiguate, dropped_words, item_parts, regimen_field, regimen_head, regimen_title, title_unknown,
)
from drug_criteria.contracts.paths import LEDGER_SUCCESSIONS
from drug_criteria.contracts.site_series import SERIES_LABELS, hira_attribution, printed_pages
from drug_criteria.infra.common import file_sha256, today_kst, validate_credential_fields
from drug_criteria.l1.benefit_inputs import parse_notice
from drug_criteria.l1.mohw_benefit import consolidate
from drug_criteria.parsing.hira_dates import dates, notice_no
from drug_criteria.parsing.hira_guideline import GuidelineBody, guideline_date
from drug_criteria.parsing.hira_guideline_pdf import (
    GUIDELINE_BOOK, GUIDELINE_DIGEST, GUIDELINE_TITLE, GUIDELINE_URL, guideline_book_items,
)
from drug_criteria.parsing.hira_onc import regimen_name, row_key, row_text
from drug_criteria.parsing.hira_onc_history import COMPILATION, COMPILATION_URL, ONC_DIGEST
from drug_criteria.parsing.hira_onc_pdf import (
    ONC_LINK_SECTIONS, ONC_SECTION_ALIASES, ONC_SECTION_PARENTS, onc_book_sections, onc_tumor_contents, pdf_baseline,
)
from drug_criteria.sources.hira.boards import detail_attachments, notice_detail_hash, validate_detail
from drug_criteria.sources.hira.cache import decode_cache_text, format_of, missing_attachment
from drug_criteria.sources.law.benefit import version_dir
from drug_criteria.verify.onc_notices import UNPROVED_NOTE, notice_additions, notice_history


def read_jsonl(path):
    with path.open(encoding="utf-8") as stream:
        for line in stream:
            yield validate_credential_fields(json.loads(line))


def checked_date(value):
    if not isinstance(value, str) or not re.fullmatch(r"[0-9]{8}", value):
        raise ValueError("시행일 형식이 올바르지 않습니다")
    date.fromisoformat(value)


def load_benefit(data):
    versions = json.loads((data / "versions_benefit.json").read_text(encoding="utf-8"))
    normalized, attachments, instructions = [], {}, {}
    sequences = set()
    raw = data / "raw_benefit"
    for version in versions:
        seq = version["행정규칙일련번호"]
        if seq in sequences:
            raise ValueError("보험급여 고시 연혁에 중복 일련번호가 있습니다")
        sequences.add(seq)
        notice = parse_notice(version, raw, require_verified=True)
        normalized.append(notice)
        meta = (version_dir(version, raw) / "meta.json").read_bytes()
        if sha256(meta).hexdigest() != notice["manifest_sha256"]:
            raise ValueError(f"보험급여 고시 파싱 중 첨부 목록이 바뀌었습니다 ({seq})")
        entries = validate_credential_fields(json.loads(meta))["attachments"]
        attachments.update({(seq, a["ordinal"]): a for a in entries})
        for instruction in notice["instructions"]:
            ordinal = instruction["attachment_ordinal"]
            for index in instruction["target_entries"]:
                target = notice["entries"][index]["source"]
                key = seq, target["attachment_ordinal"], json.dumps(target["locator"], sort_keys=True)
                instructions.setdefault(key, []).append({
                    "attachment_ordinal": ordinal, "attachment_sha256": attachments[seq, ordinal]["sha256"],
                    "locator": {"instruction": instruction["ordinal"]},
                })
    rows, issues = consolidate(normalized, successions=json.loads(LEDGER_SUCCESSIONS.read_bytes()))
    if not rows:
        raise ValueError("보험급여 고시에서 확인된 기준이 없습니다")
    documents = []
    for row in rows:
        source = row["source"]
        attachment = attachments[(source["sequence"], source["attachment_ordinal"])]
        document = series_document(row, "mohw_benefit", attachment_name=attachment["original_name"])
        key = source["sequence"], source["attachment_ordinal"], json.dumps(source["locator"], sort_keys=True)
        if key in instructions:
            document["checked_instructions"] = instructions[key]
        documents.append(document)
    counts = dict(series_counts(rows))
    counts.update(revisions=len(rows), ledger_rows=len(rows), unplaced=len(issues),
                  first_issued=min(version["발령일자"] for version in versions),
                  checked_through=max(version["발령일자"] for version in versions),
                  published_end_unknown=counts["end_unknown"],
                  title_unplaced=sum(row["reason"] == "제목 열 또는 셀을 판별할 수 없음" for row in issues),
                  instruction_unplaced=sum(row["reason"] == "개정 지시문을 대비표 항목과 연결할 수 없음" for row in issues))
    return documents, counts


def series_counts(rows):
    counts = Counter(dict.fromkeys(("start_unknown", "end_unknown", "unclassified", "partial"), 0))
    for row in rows:
        source = row["source"]
        counts["start_unknown"] += row["valid_from"] is None
        counts["end_unknown"] += bool(source.get("end_unknown"))
        counts["unclassified"] += not row["path"] or any("미분류" in part or part == "미상" for part in row["path"])
        counts["partial"] += bool(source.get("partial"))
    return counts


def raw_hira_file(root, name):
    path = root / name
    if not path.resolve().is_relative_to(root.resolve()) or path.is_symlink() or not path.is_file():
        raise ValueError("심평원 원본 파일 경로를 확인할 수 없습니다")
    return path


def hira_origins(data, series):
    root = data / "raw_hira"
    listing = validate_credential_fields(json.loads((root / "listings.json").read_text(encoding="utf-8")))
    folders = ("onc",) if series == "hira_onc" else ("guideline", "guideline_amendment")
    origins = set()
    for folder in folders:
        rows = validate_credential_fields(json.loads((root / f"{folder}.json").read_text(encoding="utf-8")))
        listed = listing["guideline_search" if folder == "guideline_amendment" else folder]
        if not listed or sorted((r["id"], r["url"]) for r in rows) != sorted((r["id"], r["url"]) for r in listed):
            raise ValueError(f"심평원 수집 목록 불일치 ({folder})")
        listed_by_id = {row["id"]: row for row in listed}
        for row in rows:
            if row.get("error"):
                raise ValueError(f"심평원 상세 수집 실패 ({folder}/{row['id']})")
            detail = raw_hira_file(root, row["html"])
            charset_path = detail.with_suffix(detail.suffix + ".charset.json")
            charset = json.loads(charset_path.read_text(encoding="utf-8")) if charset_path.is_file() else None
            body = detail.read_bytes()
            html = decode_cache_text(body, charset)
            validate_detail(html, listed_by_id[row["id"]], folder)
            if "detail_sha256" in row and notice_detail_hash(html, folder) != row["detail_sha256"]:
                raise ValueError(f"심평원 상세 내용이 수집 목록과 일치하지 않습니다 ({folder}/{row['id']})")
            origins.add((row["url"], sha256(body).hexdigest(), None))
            if "detail_sha256" in row:
                detail_files = {item["url"] for item in detail_attachments(html, folder)}
                if detail_files != {item["url"] for item in row.get("attachments", [])}:
                    raise ValueError(f"심평원 상세 첨부 목록이 수집 자료와 일치하지 않습니다 ({folder}/{row['id']})")
            for attachment in row.get("attachments", []):
                if "file" not in attachment:
                    if (folder == "onc" and attachment["role"] == "full"
                            and not (attachment.get("error") or row.get("full_attachments_required"))):
                        continue
                    raise ValueError(f"심평원 첨부 수집 실패 ({folder}/{row['id']})")
                path = raw_hira_file(root, attachment["file"])
                payload = path.read_bytes()
                if len(payload) != attachment["bytes"] or sha256(payload).hexdigest() != attachment["sha256"]:
                    raise ValueError(f"심평원 첨부 해시 불일치 ({folder}/{row['id']})")
                if attachment.get("missing") or attachment.get("error"):
                    if (folder == "guideline_amendment" and any(
                            a.get("format") and not (a.get("missing") or a.get("error")) for a in row["attachments"])
                            and missing_attachment(decode_cache_text(payload))):
                        continue
                    raise ValueError(f"심평원 첨부 응답 오류 ({folder}/{row['id']})")
                if not attachment.get("format") or format_of(payload) != attachment["format"]:
                    raise ValueError(f"심평원 첨부 파일 형식을 확인할 수 없습니다 ({folder}/{row['id']})")
                origins.add((row["url"], attachment["sha256"], None))
    if series == "hira_onc":
        origins.add((COMPILATION_URL, file_sha256(raw_hira_file(root, COMPILATION)), None))
    return origins


ONC_EDITION = "2025년 12월판"
GUIDELINE_EDITION = "2026년 7월판"
ONC_TITLE = "암환자에게 처방·투여하는 약제에 대한 요양급여의 적용기준 및 방법에 관한 세부사항"


def verified_book(root, filename, digest):
    path = raw_hira_file(root, filename)
    if file_sha256(path) != digest:
        raise ValueError("게시 허용 심평원 책자의 해시가 일치하지 않습니다")
    return path


def book_page_texts(data, series):
    filename, digest = (COMPILATION, ONC_DIGEST) if series == "hira_onc" else (GUIDELINE_BOOK, GUIDELINE_DIGEST)
    path = verified_book(data / "raw_hira", filename, digest)
    with pdfplumber.open(path) as book:
        for page in book.pages:
            yield page.extract_text()
            page.close()


def onc_book(root, *, links=False):
    path = verified_book(root, COMPILATION, ONC_DIGEST)
    drafts, unplaced, source, coverage_date = pdf_baseline(path, verbatim=True)
    tumor_contents = onc_tumor_contents(path)
    credit = hira_attribution("2025", f"{ONC_TITLE} ({ONC_EDITION})", COMPILATION_URL)
    rows = []
    for draft in drafts:
        body = [row_text(draft["headers"], row["fields"]) for row in (draft, *draft.get("continuations", []))]
        body.extend(note["text"] for note in draft["notes"])
        key = row_key(draft["tumor"], draft["path"], draft["serial"])
        classification = draft["path"].copy()
        tumor_title = tumor_contents.get(draft["tumor"], "")
        if tumor_title and tumor_title not in classification[2]:
            classification[2] += f" (목차: {tumor_title})"
        text = "\n".join(body)
        parts = item_parts(key, text) or [(key, regimen_head(regimen_field(text)), None)]
        for part, head, _ in parts:
            rows.append({
                "item_id": part, "revision_id": ONC_DIGEST[:16],
                "title": checked_title(head), "path": classification,
                "text": text, "action": "baseline", "status": "snapshot",
                "valid_from": None, "valid_to": None,
                "source": {**source, "notice_no": None, "locator": draft["locator"], "start_unknown": True,
                           "end_unknown": True, "baseline_date": coverage_date,
                           "partial": bool(draft["unresolved"]),
                           "attribution": credit, **({"part_of": key} if part != key or len(parts) > 1 else {})},
            })
    sections = list(onc_book_sections(path))
    if links:
        sections.extend((section, title, "", first, last) for section, title, first, last in ONC_LINK_SECTIONS)
    for section, title, body, first, last in sections:
        key = sha256(f"{section}|{title}".encode()).hexdigest()[:24]
        rows.append({
            "item_id": key, "revision_id": ONC_DIGEST[:16],
            "title": title, "path": [*ONC_SECTION_PARENTS.get(section, ()), section], "text": body,
            "aliases": ONC_SECTION_ALIASES.get(title, ""),
            "action": "baseline", "status": "snapshot", "valid_from": None, "valid_to": None,
            "source": {**source, "notice_no": None, "locator": {"page": first, "last_page": last},
                       "start_unknown": True, "end_unknown": True, "baseline_date": coverage_date,
                       "attribution": credit},
        })
    supplemental_pages = {number for row in rows if "last_page" in row["source"]["locator"]
                          for number in range(row["source"]["locator"]["page"],
                                              row["source"]["locator"]["last_page"] + 1)}
    outside = [entry["locator"]["pages"] for entry in unplaced if "pages" in entry["locator"]]
    uncovered = sum(number not in supplemental_pages for first, last in outside for number in range(first, last + 1))
    return rows, len(unplaced) - len(outside), uncovered


def guideline_book(root):
    path = verified_book(root, GUIDELINE_BOOK, GUIDELINE_DIGEST)
    entries, unplaced = guideline_book_items(path)
    credit = hira_attribution("2026", f"{GUIDELINE_TITLE} ({GUIDELINE_EDITION})", GUIDELINE_URL)
    rows = []
    identities = set()
    for entry in entries:
        key = sha256("".join((entry["section"] + entry["title"]).split()).encode()).hexdigest()[:24]
        if key in identities:
            raise ValueError("심사지침 책자의 항목 식별자가 중복됩니다")
        identities.add(key)
        citations = re.findall(r"\(공고\s+[^()]+?진료분\s*부터\s*적용\s*\)", entry["body"])
        effective = sorted({value for line in citations for value in dates(line)})
        rows.append({
            "item_id": key, "revision_id": GUIDELINE_DIGEST[:16],
            "title": entry["title"], "path": [entry["section"]],
            "text": entry["body"], "action": "baseline", "status": "snapshot",
            "valid_from": effective[0] if len(effective) == 1 else None, "valid_to": None,
            "source": {
                "url": GUIDELINE_URL, "attachment_sha256": GUIDELINE_DIGEST,
                "locator": {"page": entry["page"], "last_page": entry["last_page"], "row": entry["row"]},
                "notice_no": notice_no(citations[-1]) if len(citations) == 1 else None,
                "start_unknown": len(effective) != 1, "end_unknown": True, "baseline_date": "20260701",
                "attribution": credit,
            },
        })
    return rows, len(unplaced)


def series_document(row, series, *, hira_book_mode="links", attachment_name=None):
    source = row["source"]
    hira = series != "mohw_benefit"
    url = source["url"]
    locator = source["locator"]
    link_only = hira and hira_book_mode == "links"
    ordinal = source.get("attachment_ordinal") if not hira else 1
    evidence = {field: source[field] for field in ("end_unknown", "unverified_from", "partial", "baseline_date",
                                                   "notice_url", "notice_history", "notice_checked_through",
                                                   "notice_earlier_unknown", "notice_deleted", "date_note",
                                                   "notice_intervals")
                if field in source}
    if hira and "page" not in locator:
        evidence["link_only"] = True
    elif hira:
        page = locator["page"]
        last_page = max([locator.get("last_page", page), *(step["page"] for step in locator.get("continuations", []))])
        url += f"#page={page}"
        evidence["book_pages"] = printed_pages(series, page, last_page)
        if link_only:
            evidence["link_only"] = True
        else:
            evidence["attribution"] = source["attribution"]
    else:
        evidence.update(attachment_name=attachment_name, attachment_ordinal=ordinal, source_locator=locator)
    item = str(row["item_id"])
    key = item if item.startswith(series + ":") else f"{series}:{item}"
    label = SERIES_LABELS[series]
    path = " › ".join(row["path"])
    notice_label = "고시" if series == "mohw_benefit" else "공고"
    return {
        "version": {
            "행정규칙일련번호": (source.get("sequence") or source.get("notice_no") or "") + ":" + row["revision_id"],
            "시행일자": row["valid_from"] or "",
            "발령번호": source["notice_no"] or "",
            "발령일자": source.get("issued") or source.get("posted") or "",
        },
        "attachments": [{"ordinal": ordinal, "original_name": attachment_name or label, "sha256": source["attachment_sha256"],
                         **({"hira_url": url} if hira else {})}],
        "entries": [{
            "title": row["title"], "body": "" if link_only else row["text"], "action": "수록 기준" if row["action"] == "baseline" else row["action"],
            "class_no": label, "class_header": path, "block_identity": key, "attachment_ordinal": ordinal,
            "series": series, "series_label": label, "source_url": url, "notice_label": notice_label,
            "valid_to": row["valid_to"] or "", "status": row["status"], **evidence,
            **({"aliases": row["aliases"]} if row.get("aliases") else {}),
            **({"hira_url": url} if hira else {}),
        }],
    }


def apply_notice_dates(row, notice):
    source = row["source"]
    if notice is None:
        source["date_note"] = UNPROVED_NOTE
        return
    row["valid_from"], row["valid_to"] = notice["valid_from"], notice["valid_to"]
    if notice["valid_from"]:
        source.pop("start_unknown", None)
    else:
        source["notice_deleted"] = notice["valid_to"]
    source.update(notice_no=notice["notice"], notice_url=notice["url"], notice_history=notice["history"])
    if notice["valid_to"]:
        source["end_unknown"] = False
    if notice["checked_through"]:
        source["notice_checked_through"] = notice["checked_through"]
    if notice["earlier_unknown"]:
        source["notice_earlier_unknown"] = True
    if notice.get("intervals"):
        source["notice_intervals"] = notice["intervals"]


def checked_title(head):
    title = regimen_title(head)
    unknown, dropped = title_unknown(title), dropped_words(head, title)
    if not title or unknown or dropped:
        raise ValueError(f"심평원 항암요법 제목을 약제명으로 확정하지 못했습니다 ({unknown or dropped or head[:40]})")
    return title


def notice_name(title):
    return checked_title(regimen_name(title))


def unbooked_names(latest, booked):
    named = []
    for item, row in sorted(latest.items()):
        if item in booked or not item.startswith("Ⅰ/") or row["action"] == "삭제":
            continue
        try:
            named.append({"item_id": item, "path": row["path"], "title": notice_name(row["title"])})
        except ValueError:
            continue
    return named


def notice_rows(latest, booked, dated):
    candidates = {item: row for item, row in latest.items() if item not in booked and item in dated}
    rows, unreadable = [], {}
    for item, row in sorted(candidates.items()):
        name = notice_name(row["title"])
        notice = dated[item]
        source = {"notice_no": None, "url": notice["url"], "attachment_sha256": notice["sha256"],
                  "locator": {"notice_attachment": notice["attachment"]}, "end_unknown": not notice["valid_to"]}
        new = {"item_id": item, "revision_id": notice["sha256"][:16], "title": name, "path": row["path"], "text": "",
               "action": "baseline", "status": "snapshot", "valid_from": None, "valid_to": None, "source": source}
        apply_notice_dates(new, notice)
        if new["valid_from"] is None and not source.get("notice_deleted"):
            unreadable[item] = "시행 공고를 확정하지 못함"
            continue
        rows.append(new)
    return rows, unreadable
def guideline_predecessor(body):
    match = re.search(r"(?m)^\s*[■□○]?\s*(?:변경|개정)\s*전\s*공고(?:번호)?"
                      r"(?:\s*\(시행일(?:자)?\))?\s*[:：]?[^\S\n]*(?:\n[^\S\n]*)?([^\n]+)", body)
    if not match:
        return None
    reference = match[1]
    number, day = notice_no(reference), guideline_date(reference)
    return (number, day) if number and day else None


def guideline_date_evidence(documents, revisions, predecessors, notice_urls):
    by_title = defaultdict(list)
    for row in revisions:
        source = row["source"]
        if (row["status"] == "in_force" and row["valid_from"] and source["notice_no"]
                and not source.get("partial")
                and source["locator"].get("date_basis") in (
                    "본문 단독 시행일자", "관련근거와 일치하는 본문 시행일자")):
            by_title[re.sub(r"\W+", "", row["title"])].append(row)
    checkpoints, notices = {}, []
    for doc in documents:
        entry, = doc["entries"]
        version = doc["version"]
        rows = by_title[re.sub(r"\W+", "", entry["title"])]
        matched = [row for row in rows if row["valid_from"] == version["시행일자"]
                   and row["source"]["notice_no"] == version["발령번호"]]
        if len(matched) != 1:
            continue
        anchor, = matched
        item = entry["block_identity"]
        checkpoints[item] = anchor["valid_from"]
        eligible = {row["revision_id"]: row for row in rows
                    if (row["source"]["notice_no"], row["source"].get("announcement_url")) in notice_urls}
        if anchor["revision_id"] not in eligible:
            continue
        following, previous = {}, {}
        for new_id, row in eligible.items():
            candidates = [prior for prior in eligible.values() if prior["valid_from"] < row["valid_from"]
                          and ((prior["revision_id"] == row["supersedes"] and prior["valid_to"] == row["valid_from"])
                               or predecessors.get(new_id) == (prior["source"]["notice_no"], prior["valid_from"]))]
            if len(candidates) == 1:
                old_id = candidates[0]["revision_id"]
                following.setdefault(old_id, []).append(new_id)
                previous[new_id] = old_id
        anchor_id = anchor["revision_id"]
        chain = [anchor_id]
        while current := previous.get(chain[0]):
            if following[current] != [chain[0]]:
                break
            chain.insert(0, current)
        while len(following.get(chain[-1], ())) == 1:
            chain.append(following[chain[-1]][0])
        if len(chain) == 1:
            continue
        del checkpoints[item]
        for index, revision in enumerate(chain):
            row = eligible[revision]
            source = row["source"]
            successor = eligible[chain[index + 1]] if index + 1 < len(chain) else None
            end = successor["valid_from"] if successor else None
            if row["valid_to"] and end and row["valid_to"] < end:
                end = row["valid_to"]
            number, url = source["notice_no"], source["announcement_url"]
            notices.append({
                "version": {"행정규칙일련번호": f"{number}:{revision}", "시행일자": row["valid_from"],
                            "발령번호": number, "발령일자": source.get("issued") or source.get("posted") or ""},
                "attachments": [{"ordinal": 1, "original_name": SERIES_LABELS["hira_guideline"],
                                 "sha256": source["attachment_sha256"], "hira_url": url}],
                "entries": [{key: entry[key] for key in ("title", "class_no", "class_header",
                                                         "block_identity", "series", "series_label", "notice_label")}
                            | {"body": "", "action": "변경" if revision in previous else "수록 기준",
                               "attachment_ordinal": 1, "source_url": url, "hira_url": url,
                               "valid_to": end or "", "status": "in_force", "link_only": True}],
            })
    return checkpoints, notices


def load_series(data, series, *, hira_book_mode="links", record_book_text=None):
    if hira_book_mode not in ("links", "body"):
        raise ValueError("심평원 책자 게시 방식이 올바르지 않습니다")
    if series == "mohw_benefit":
        return load_benefit(data)
    items = data / "items"
    ledger = items / f"{series}.jsonl"
    origins = hira_origins(data, series)
    revisions = set()
    checked = []
    counts = Counter()
    latest = {}
    for row in read_jsonl(ledger):
        latest[row["item_id"]] = row
        source = row["source"]
        digest = source["attachment_sha256"]
        url = source["url"]
        parsed = urlsplit(url)
        hosts = {"www.hira.or.kr", "repository.hira.or.kr"}
        if (row["series"] != series or not row["title"].strip() or not row["item_id"]
                or not re.fullmatch(r"[0-9a-f]{16}", row["revision_id"])
                or parsed.scheme != "https" or parsed.netloc not in hosts
                or (url, digest, source.get("attachment_ordinal")) not in origins
                or not isinstance(source["locator"], dict) or not source["locator"]
                or row["action"] not in ("baseline", "변경", "신설", "삭제")
                or row["status"] != ("deleted" if row["action"] == "삭제" else "in_force")
                or (not row["text"].strip() and row["action"] != "삭제")):
            raise ValueError(f"{series} 개정 출처 또는 본문 오류 ({row['revision_id']})")
        key = (row["item_id"], row["revision_id"])
        if key in revisions:
            raise ValueError(f"{series} 개정 ID 중복 ({row['revision_id']})")
        revisions.add(key)
        checked.append(row)
        start, end = row["valid_from"], row["valid_to"]
        for value in (start, end, source.get("unverified_from")):
            if value is not None:
                checked_date(value)
        if (start is None and not source.get("start_unknown")) or (start and end and start > end):
            raise ValueError(f"{series} 시행기간 오류 ({row['revision_id']})")
        counts["start_unknown"] += start is None
        counts["end_unknown"] += bool(source.get("end_unknown")) or (series == "hira_guideline" and not end)
        counts["unclassified"] += not bool(row["path"]) or any("미분류" in part or part == "미상" for part in row["path"])
        counts["partial"] += bool(source.get("partial"))
        if series == "hira_guideline" or url != COMPILATION_URL:
            counts["review_only"] += 1
    regimen_titles = {}
    if series == "hira_onc":
        book_rows, counts["book_unplaced"], counts["book_outside_pages"] = onc_book(data / "raw_hira", links=hira_book_mode == "links")
        dated = notice_history(data, origins, today_kst())
        if dated is not None:
            for row in book_rows:
                apply_notice_dates(row, dated.get(row["item_id"]))
            counts["notice_dated"] = sum(row["valid_from"] is not None for row in book_rows)
            counts["notice_deleted"] = sum(bool(row["source"].get("notice_deleted")) for row in book_rows)
            counts["notice_unproved"] = sum(bool(row["source"].get("date_note")) for row in book_rows)
            added, unreadable = notice_rows({**latest, **notice_additions(data, latest)},
                                            {row["item_id"] for row in book_rows}, dated)
            book_rows.extend(added)
            counts["notice_only"] = len(added)
            counts["notice_only_unproved"] = len(unreadable)
        named = [] if dated is not None else unbooked_names(latest, {row["item_id"] for row in book_rows})
        disambiguate([row for row in book_rows if row["item_id"].startswith("Ⅰ/")] + named)
        regimen_titles = {f'{series}:{row["item_id"]}': row["title"] for row in named}
        titles = {row["item_id"]: row["title"] for row in book_rows}
        for row in book_rows:
            for step in row["source"].get("notice_history") or ():
                if step.get("successor"):
                    step["successor_title"] = titles[step["successor"]]
                    step["successor"] = f'{series}:{step["successor"]}'
    else:
        book_rows, counts["book_unplaced"] = guideline_book(data / "raw_hira")
    if record_book_text is not None:
        for row in book_rows:
            record_book_text(row["text"])
    documents = [series_document(row, series, hira_book_mode=hira_book_mode) for row in book_rows]
    if hira_book_mode == "links" and series == "hira_guideline":
        root = data / "raw_hira"
        predecessors = {}
        for row in checked:
            source = row["source"]
            artifact = raw_hira_file(root, source["locator"]["artifact"])
            raw = artifact.read_bytes()
            if sha256(raw).hexdigest() == source["attachment_sha256"]:
                predecessors[row["revision_id"]] = guideline_predecessor(GuidelineBody(raw.decode("utf-8", errors="replace")).body())
        notice_urls = {(entry.get("notice_no"), entry["url"]) for entry in
                       json.loads((root / "guideline_amendment.json").read_bytes())}
        counts["dated_book"], notices = guideline_date_evidence(documents, checked, predecessors, notice_urls)
        documents.extend(notices)
        counts["review_only"] -= len(notices)
    counts["link_only"] = hira_book_mode == "links"
    if not documents:
        raise ValueError(f"{series} 원장이 비어 있습니다")
    counts["revisions"] = len(documents)
    counts["ledger_rows"] = len(revisions)
    counts["published_end_unknown"] = sum(bool(doc["entries"][0].get("end_unknown")) for doc in documents)
    counts["unplaced"] = sum(1 for _ in read_jsonl(items / f"{series}.unplaced.jsonl"))
    return documents, {**counts, **({"regimen_titles": regimen_titles} if regimen_titles else {})}
