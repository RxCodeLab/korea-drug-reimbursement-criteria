import hashlib
import json
from itertools import groupby

from drug_criteria.contracts.instruction_placements import INSTRUCTION_PLACEMENTS
from drug_criteria.infra.common import has_credential_query
from drug_criteria.parsing.benefit import (
    PARSER_VERSION,
    SHADOW_PARSER_VERSION,
    RANK,
    analyze_attachment,
    compact,
    instruction_targets,
)
from drug_criteria.parsing.documents import ExtractionError
from drug_criteria.sources.law.benefit import clean_attachment_url, completed_benefit_meta_valid, version_dir
from drug_criteria.sources.law.renditions import _normalized_stem


def source_for(version, attachment=None):
    seq = version["행정규칙일련번호"]
    url = f"https://www.law.go.kr/admRulInfoP.do?admRulSeq={seq}"
    return {"publisher": "보건복지부", "notice_no": version["발령번호"],
            "issued": version["발령일자"], "url": url,
            "attachment_sha256": attachment["sha256"] if attachment else None,
            "attachment_ordinal": attachment["ordinal"] if attachment else None,
            "sequence": seq}


def parse_notice(version, raw_dir=None, *, require_verified=False, shadow=False):
    directory = version_dir(version, raw_dir)
    meta_path = directory / "meta.json"
    normalized = {"version": version, "parser_version": SHADOW_PARSER_VERSION if shadow else PARSER_VERSION,
                  "manifest_sha256": manifest_sha256(meta_path),
                  "entries": [], "unplaced": [], "instructions": [],
                  "counts": {"instructions": 0, "table_rows": 0, "parsed_rows": 0, "entries": 0,
                             "comparison_tables": 0}}
    issues = normalized["unplaced"]
    if not completed_benefit_meta_valid(meta_path, version):
        if require_verified:
            raise ValueError(f"보험급여 고시 첨부 검증 실패 ({version['행정규칙일련번호']})")
        issues.append({"reason": "첨부 메타데이터가 없거나 해시 검증에 실패함",
                       "source": dict(source_for(version), locator={})})
        return normalized
    attachments = json.loads(meta_path.read_text(encoding="utf-8"))["attachments"]
    seen_entries, seen_instructions, starts = set(), set(), set()
    normalized["effective_rules"] = []
    for group in attachment_groups(attachments):
        for attachment in group:
            source = source_for(version, attachment)
            path = directory / attachment["stored_name"]
            try:
                url = attachment["source_url"]
                if has_credential_query(url) or clean_attachment_url(url) != url:
                    raise ExtractionError("인증정보가 포함된 첨부 URL")
                instructions, comparisons, num_tables, dates = (
                    analyze_attachment(path, attachment, shadow=True) if shadow
                    else analyze_attachment(path, attachment)
                )
            except (OSError, ExtractionError, KeyError, TypeError, ValueError):
                issues.append({"reason": "첨부 구조를 추출할 수 없음", "source": dict(source, locator={})})
                continue
            break
        else:
            continue
        for rule in dates:
            starts.add(rule["effective"])
            normalized["effective_rules"].append(dict(rule, attachment_ordinal=attachment["ordinal"]))
        for instruction in instructions:
            key = compact(instruction["text"])
            if key not in seen_instructions:
                seen_instructions.add(key)
                normalized["instructions"].append(dict(instruction, attachment_ordinal=attachment["ordinal"]))
        if not comparisons:
            normalized.setdefault("non_comparison_attachments", []).append({
                "ordinal": attachment["ordinal"], "tables": num_tables})
        for entries, failures, rows, parsed in comparisons:
            counts = normalized["counts"]
            counts["comparison_tables"] += 1
            counts["table_rows"] += rows
            counts["parsed_rows"] += parsed
            for failure in failures:
                issues.append(dict(failure, source=dict(source, locator=failure["locator"])))
            for entry in entries:
                key = json.dumps({k: v for k, v in entry.items() if k != "locator"}, ensure_ascii=False)
                if key not in seen_entries:
                    seen_entries.add(key)
                    normalized["entries"].append(dict(entry, source=dict(source, locator=entry["locator"])))
    counts = normalized["counts"]
    counts["entries"] = len(normalized["entries"])
    counts["instructions"] = len(normalized["instructions"])
    normalized["explicit_start_dates"] = sorted(starts)
    if not counts["comparison_tables"]:
        issues.append({"reason": "구조화된 신구조문 대비표를 찾지 못함",
                       "source": dict(source_for(version), locator={})})
    for instruction in normalized["instructions"]:
        candidates = [a for a in attachments if a["ordinal"] == instruction["attachment_ordinal"]]
        instruction["target_entries"] = instruction_targets(instruction, normalized["entries"])
        if not instruction["target_entries"] and candidates:
            placement = INSTRUCTION_PLACEMENTS.get((candidates[0]["sha256"], instruction["ordinal"],
                                                    hashlib.sha256(compact(instruction["text"]).encode()).hexdigest()))
            if placement and placement.get("outside"):
                instruction["reviewed_outside"] = {"part": placement["outside"], "target_title": placement["target_title"]}
                continue
            if placement:
                titled = [index for index, entry in enumerate(normalized["entries"])
                          if compact(entry["제목"]) == placement["target_title"]]
                instruction["target_entries"] = titled if len(titled) == 1 else []
        if not instruction["target_entries"]:
            issues.append({"reason": "개정 지시문을 대비표 항목과 연결할 수 없음",
                           "source": dict(source_for(version, candidates[0]),
                                          locator={"instruction": instruction["ordinal"]})})
    return normalized


def manifest_sha256(path):
    return hashlib.sha256(path.read_bytes()).hexdigest() if path.is_file() else None


def attachment_groups(attachments):
    candidates = [a for a in attachments if a["role"] not in {"reason", "qa", "transition"}]
    def stem(a):
        return _normalized_stem(a["original_name"])
    for _, group in groupby(sorted(candidates, key=stem), key=stem):
        yield sorted(group, key=lambda a: (RANK.get(a["format"], 9), a["ordinal"]))
