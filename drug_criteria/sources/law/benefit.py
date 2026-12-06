import json
import os
import re
import time
from collections import Counter, defaultdict
from datetime import datetime
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from drug_criteria.contracts.research_paths import BENEFIT_RAW
from drug_criteria.infra.attachment_refresh import AttachmentRefresh
from drug_criteria.infra.attachment_urls import validate_attachment_file
from drug_criteria.infra.checked_files import write_bytes, write_checked_json
from drug_criteria.infra.common import (
    DATA, TransportError, api_json, credential_free_url, has_credential_query, http_get, require_oc,
    validate_credential_fields,
)
from drug_criteria.sources.law.drug import (
    LIST_URL,
    SVC_URL,
    attachment_pairs,
    completed_meta_valid,
    completed_attachment_valid,
    download_attachment,
    list_search_items,
    validate_detail_version,
    version_metadata,
)


STEM = "요양급여의 적용기준 및 방법에 관한 세부사항"


RULE_NAME = STEM + "(보험급여)"


RULE_ID = "2105208"


PAUSE = 0.35
EXTRA_FORMATS = frozenset({"xlsx"})
REVIEWED_LINEAGE_REMOVALS = {}
REVIEWED_ATTACHMENT_WITHDRAWALS = frozenset()


PORTAL_CACHE = DATA / "hira_portal" / "raw_benefit"


def portal_category(row):
    tags = re.findall(r"\(([^()]+)\)", row["basis"])
    if tags:
        return tags[-1]
    if re.match(r"^\[\s*일반\s*사항\s*]", row["list_title"]):
        return "일반사항"
    return "미분류"


def portal_inventory():
    from drug_criteria.sources.hira.drug_portal import PORTAL, collect_list
    from drug_criteria.parsing.hira_drug import list_drugs

    class LocalList:
        def get(self, name, url):
            validate_credential_fields({"url": url})
            return (PORTAL / "raw" / name).read_bytes()

    rows = collect_list(LocalList())
    drug_ids = {row["id"] for row in list_drugs(rows)}
    inventory = [dict(row, category=portal_category(row))
                 for row in rows if row["id"] not in drug_ids]
    PORTAL_CACHE.mkdir(parents=True, exist_ok=True)
    write_checked_json(PORTAL_CACHE / "inventory.json", inventory)
    return inventory


def portal_path(row, cache_dir=None):
    identity = row["id"]
    if not re.fullmatch(r"\d{8}/\d+/\d+", identity):
        raise ValueError("팝업 ID 형식이 올바르지 않습니다")
    return (PORTAL_CACHE if cache_dir is None else cache_dir) / ("popup-" + identity.replace("/", "-") + ".html")


def fetch_portal(*, offline=False):
    from drug_criteria.parsing.hira_drug import Popup

    rows = portal_inventory()
    failures = []
    last_request = 0.0
    for index, row in enumerate(rows, 1):
        path = portal_path(row)
        if not path.exists():
            if offline:
                failures.append({"id": row["id"], "reason": "오프라인 팝업 캐시 없음"})
                continue
            validate_credential_fields(row)
            for _ in range(2):
                try:
                    time.sleep(max(0, last_request + 1.05 - time.monotonic()))
                    last_request = time.monotonic()
                    payload = http_get(row["url"], retries=1)
                    html = payload.decode("utf-8")
                    validate_credential_fields(html)
                    popup = Popup()
                    popup.feed(html)
                    title, writer = popup.text("title"), popup.text("writer")
                    if not title or not (popup.text("view") or popup.fields["files"] or "관련근거" in writer):
                        raise ValueError("팝업 응답에 제목 또는 내용이 없습니다")
                    write_bytes(path, payload)
                    break
                except RuntimeError:
                    reason = "팝업 요청 실패"
                except (OSError, ValueError):
                    reason = "팝업 응답 또는 캐시 검증 실패"
            else:
                failures.append({"id": row["id"], "reason": reason})
        if index % 100 == 0 or index == len(rows):
            write_checked_json(PORTAL_CACHE / "failures.json", failures)
            print(f"팝업 {index}/{len(rows)}건 처리, 실패 {len(failures)}건", flush=True)
    if failures:
        raise SystemExit(f"팝업 수집 실패 {len(failures)}건")


def notice_order(item):
    number = re.split(r"(\d+)", item["발령번호"])
    return (item["시행일자"], item["발령일자"],
            tuple(int(part) if index % 2 else part for index, part in enumerate(number)),
            item["행정규칙일련번호"])


def version_dir(item, raw_dir=None):
    for key in ("시행일자", "발령일자"):
        if not re.fullmatch(r"[0-9]{8}", item[key]):
            raise ValueError(f"{key} 형식이 올바르지 않습니다")
        datetime.strptime(item[key], "%Y%m%d")
    number = item["발령번호"].replace("/", "-")
    if not re.fullmatch(r"[\w .()\-]+", number):
        raise ValueError("발령번호 형식이 올바르지 않습니다")
    if not re.fullmatch(r"[0-9]+", item["행정규칙일련번호"]):
        raise ValueError("행정규칙일련번호 형식이 올바르지 않습니다")
    return (BENEFIT_RAW if raw_dir is None else raw_dir) / f"{item['시행일자']}_{number}"


def paused_json(address, params):
    payload = api_json(address, params)
    time.sleep(PAUSE)
    return payload


def list_versions():
    by_seq = {}
    related = {}
    for item in list_search_items(STEM, paused_json, LIST_URL):
        name, rule_id = item["행정규칙명"], str(item["행정규칙ID"])
        record = version_metadata(item)
        seq = record["행정규칙일련번호"]
        if rule_id == RULE_ID and name == RULE_NAME:
            version_dir(record)
            if by_seq.setdefault(seq, record) != record:
                raise ValueError(f"일련번호 {seq}의 메타데이터가 일치하지 않습니다")
        elif seq in REVIEWED_LINEAGE_REMOVALS or rule_id == RULE_ID or name in (STEM, RULE_NAME):
            related[(rule_id, name, seq)] = dict(record, 행정규칙ID=rule_id)
    versions = sorted(by_seq.values(), key=notice_order)
    if not versions:
        raise ValueError("보험급여 고시가 검색되지 않았습니다")
    paths = Counter(map(version_dir, versions))
    if any(count > 1 for count in paths.values()):
        raise ValueError("시행일과 발령번호가 모두 같은 고시가 있습니다")
    return versions, sorted(related.values(), key=notice_order)


def completed_benefit_meta_valid(meta_path, item):
    return completed_meta_valid(meta_path, item, extra_formats=EXTRA_FORMATS)


def cached_attachments(meta_path, item):
    if meta_path.is_symlink() or not completed_benefit_meta_valid(meta_path, item):
        return None
    try:
        cached = json.loads(meta_path.read_text(encoding="utf-8"))["attachments"]
        if any(a["stored_name"].startswith(".") or a["stored_name"] == meta_path.name
               or clean_attachment_url(a["source_url"]) != a["source_url"] for a in cached):
            return None
        validate_credential_fields(cached)
        return cached
    except (OSError, ValueError, TypeError):
        return None


def benefit_publication_paths(versions, raw_dir):
    if raw_dir.is_symlink() or not versions:
        raise ValueError("보험급여 원본 경로나 연혁이 올바르지 않습니다")
    for item in versions:
        directory = version_dir(item, raw_dir)
        meta_path = directory / "meta.json"
        attachments = None if directory.is_symlink() else cached_attachments(meta_path, item)
        if attachments is None:
            raise ValueError("게시할 보험급여 고시 첨부 검증에 실패했습니다")
        yield meta_path
        for attachment in attachments:
            yield directory / attachment["stored_name"]


def benefit_withdrawal_paths(versions, related, raw_dir, published, tracked):
    removed = set()
    current_ids = {item["행정규칙일련번호"] for item in versions}
    names_by_seq = {}
    for seq, name in REVIEWED_ATTACHMENT_WITHDRAWALS:
        names_by_seq.setdefault(seq, set()).add(name)
    for item in versions:
        directory = version_dir(item, raw_dir)
        removed.update(directory / name for name in names_by_seq.get(item["행정규칙일련번호"], ())
                       if re.fullmatch(r"[0-9]{3,}_[^/]+", name) and (directory / name).name == name)
    if REVIEWED_LINEAGE_REMOVALS.keys() - current_ids:
        for meta_path in sorted(path for path in tracked if path.name == "meta.json"):
            item = json.loads(meta_path.read_text(encoding="utf-8"))["version"]
            seq = item["행정규칙일련번호"]
            if seq in REVIEWED_LINEAGE_REMOVALS and seq not in current_ids:
                if version_dir(item, raw_dir) != meta_path.parent:
                    raise ValueError("철회 검토 고시의 원본 경로가 일치하지 않습니다")
                verify_lineage([item], versions, related)
                removed.update(path for path in tracked if path.parent == meta_path.parent)
    return sorted((removed & tracked) - published)


def checked_detail_attachments(item, previous):
    seq = item["행정규칙일련번호"]
    rejected = None
    for attempt in range(2):
        try:
            pairs = detail_attachments(item)
            by_url = defaultdict(list)
            names = Counter()
            for _, url, name in pairs:
                by_url[clean_attachment_url(url)].append(name)
                names[name] += 1
            remaining = []
            for entry in previous:
                matching = by_url[entry["source_url"]]
                if matching:
                    names[matching.pop()] -= 1
                else:
                    remaining.append(entry)
            for entry in remaining:
                name = entry["original_name"]
                if names[name] > 0:
                    names[name] -= 1
                elif (seq, entry["stored_name"]) not in REVIEWED_ATTACHMENT_WITHDRAWALS:
                    raise ValueError(f"검토된 철회 근거 없이 보험급여 첨부가 누락되었습니다 ({seq})")
            return pairs
        except TransportError:
            if attempt:
                if rejected is not None:
                    raise rejected from None
                raise
        except (ValueError, RuntimeError) as exc:
            if attempt:
                raise
            rejected = exc


def fetch_version(item, *, offline=False, refresh=None):
    directory = version_dir(item)
    meta_path = directory / "meta.json"
    if directory.is_symlink() or directory.parent.is_symlink():
        raise ValueError("보험급여 원본에는 심볼릭 링크를 사용할 수 없습니다")
    if offline:
        cached = cached_attachments(meta_path, item)
        if cached is None:
            raise ValueError("보험급여 고시 첨부 캐시가 없거나 검증에 실패했습니다")
        return cached
    refresh = AttachmentRefresh() if refresh is None else refresh
    cached, previous, manifest_current = reusable_attachments(meta_path, item)
    seq = item["행정규칙일련번호"]
    refresh.details += bool(manifest_current)
    try:
        pairs = checked_detail_attachments(item, previous)
    except TransportError as exc:
        if not manifest_current:
            raise
        refresh.transport_failed(f"보험급여 상세 {seq}", exc, fallback=True)
        return list(cached.values())
    list_changed = bool(previous) and (
        [(entry.get("ordinal"), entry["original_name"], entry["source_url"]) for entry in previous]
        != [(ordinal, name, clean_attachment_url(url)) for ordinal, url, name in pairs]
    )
    directory.mkdir(parents=True, exist_ok=True)
    staged = []
    metadata = []
    try:
        for ordinal, url, name in pairs:
            existing = cached.get(ordinal)
            source_url = clean_attachment_url(url)
            if existing and attachment_identity(existing) != (ordinal, name, source_url):
                existing = None
            validators = existing.get("validators", {}) if existing and not list_changed else {}
            reason = None
            if existing:
                reason = ("changed" if list_changed else
                          refresh.reason(f"benefit/{seq}/{ordinal}/{source_url}", item["발령일자"], validators))
            if existing and not reason:
                metadata.append(existing)
                continue
            try:
                result = download_attachment(directory, ordinal, url, name, extra_formats=EXTRA_FORMATS,
                                             refresh=refresh, reason=reason, conditional=validators)
            except TransportError as exc:
                fallback = reason in ("conditional", "recent", "rotation") and manifest_current
                if reason:
                    refresh.transport_failed(f"보험급여 첨부 {seq}/{ordinal}", exc, fallback=fallback)
                if not fallback:
                    raise
                result = None
            finally:
                time.sleep(PAUSE)
            if result is None:
                metadata.append(existing)
                continue
            attachment, temporary = result
            staged.append((attachment, temporary))
            validate_attachment_file(temporary)
            attachment["source_url"] = source_url
            metadata.append(attachment)
        if manifest_current and metadata == list(cached.values()):
            return metadata
        manifest = {"schema_version": 1, "complete": True, "version": version_metadata(item), "attachments": metadata}
        validate_credential_fields(manifest)
        for attachment, temporary in staged:
            existing = cached.get(attachment["ordinal"])
            if existing and existing["stored_name"] == attachment["stored_name"]:
                if existing["sha256"] == attachment["sha256"]:
                    continue
                print(f"보험급여 첨부 원본 변경 ({seq}/{attachment['ordinal']})", flush=True)
            os.replace(temporary, directory / attachment["stored_name"])
        write_checked_json(meta_path, manifest)
        return metadata
    finally:
        for _, temporary in staged:
            temporary.unlink(missing_ok=True)


def verify_lineage(previous, versions, related):
    current_ids = {item["행정규칙일련번호"] for item in versions}
    related_classes = {(item["행정규칙일련번호"], item["행정규칙ID"], item["행정규칙명"]) for item in related}
    for item in previous:
        seq = item["행정규칙일련번호"]
        if seq in current_ids:
            continue
        if seq in REVIEWED_LINEAGE_REMOVALS:
            classification = REVIEWED_LINEAGE_REMOVALS[seq]
            if classification is None or (seq, *classification) in related_classes:
                continue
        raise ValueError(f"기존 보험급여 고시가 새 연혁에서 확인되지 않습니다 ({seq})")


def previous_benefit_versions(path):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return [json.loads(meta.read_text(encoding="utf-8"))["version"]
                for meta in sorted(BENEFIT_RAW.glob("*/meta.json"))]


def detail_attachments(item):
    payload = paused_json(SVC_URL, {
        "OC": require_oc(), "target": "admrul", "ID": item["행정규칙일련번호"], "type": "JSON",
    })
    service = payload.get("AdmRulService")
    if not isinstance(service, dict):
        raise ValueError("법제처 상세 응답에 AdmRulService가 없습니다")
    validate_detail_version(service, RULE_ID, item)
    attachments = service.get("첨부파일") or {}
    if not isinstance(attachments, dict):
        raise ValueError("법제처 상세 응답의 첨부파일 목록 형식이 올바르지 않습니다")
    pairs = attachment_pairs(attachments.get("첨부파일링크"), attachments.get("첨부파일명"))
    if not pairs:
        raise ValueError("보험급여 고시에 첨부파일이 없습니다")
    return pairs


def attachment_identity(attachment):
    return attachment["ordinal"], attachment["original_name"], attachment["source_url"]


def reusable_attachments(meta_path, item):
    if meta_path.is_symlink():
        return {}, (), False
    try:
        manifest = json.loads(meta_path.read_text(encoding="utf-8"))
        if (manifest["schema_version"] != 1 or manifest["complete"] is not True
                or manifest["version"]["행정규칙일련번호"] != item["행정규칙일련번호"]
                or not isinstance(manifest["attachments"], list)):
            return {}, (), False
        validate_credential_fields(manifest)
    except (OSError, KeyError, ValueError, TypeError):
        return {}, (), False
    usable, seen, duplicates = {}, set(), set()
    for entry in manifest["attachments"]:
        if not completed_attachment_valid(meta_path, entry, extra_formats=EXTRA_FORMATS):
            continue
        ordinal = entry["ordinal"]
        if ordinal in seen:
            duplicates.add(ordinal)
        seen.add(ordinal)
        if (not entry["stored_name"].startswith(".") and entry["stored_name"] != meta_path.name
                and clean_attachment_url(entry["source_url"]) == entry["source_url"]):
            usable[ordinal] = entry
    usable = {ordinal: entry for ordinal, entry in usable.items() if ordinal not in duplicates}
    previous = tuple(entry for entry in manifest["attachments"]
                     if isinstance(entry, dict) and entry.get("status") == "complete"
                     and all(isinstance(entry.get(key), str) for key in
                             ("source_url", "original_name", "stored_name")))
    current = (bool(usable) and manifest["version"] == version_metadata(item)
               and len(usable) == len(manifest["attachments"]))
    return usable, previous, current


def clean_attachment_url(url):
    parts = urlsplit(credential_free_url(url))
    query = [(key, value) for key, value in parse_qsl(parts.query, keep_blank_values=True)
             if key.casefold() != "data_go_key"]
    safe = urlunsplit(parts._replace(query=urlencode(query)))
    if has_credential_query(safe):
        raise ValueError("저장 URL에 인증정보가 있습니다")
    return safe
