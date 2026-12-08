import json
from collections import Counter, defaultdict

from drug_criteria.infra.checked_files import write_checked_json
from drug_criteria.l1.benefit_inputs import source_for
from drug_criteria.l1.benefit_portal import parse_portal, portal_evidence
from drug_criteria.l1.benefit_records import SERIES, key_text
from drug_criteria.l1.mohw_benefit import consolidate
from drug_criteria.sources.law.benefit import portal_path
from drug_criteria.storage.l1 import write_jsonl


def archived_outcomes(revisions, observations, archive):
    if not archive.exists():
        return None
    old, current, uncertain = defaultdict(list), defaultdict(list), defaultdict(list)
    source_ids = defaultdict(set)

    def source_key(record):
        source = record["source"]
        locator = source["locator"]
        return (source["notice_no"], source.get("attachment_ordinal"),
                key_text(record["title"]), json.dumps(locator.get("old", locator), sort_keys=True))
    for line in archive.read_text(encoding="utf-8").splitlines():
        record = json.loads(line)
        old[record["item_id"]].append(record)
    for revision in revisions:
        current[revision["item_id"]].append(revision)
    for observation in observations:
        uncertain[observation["item_id"]].append(observation)
        if observation["source"].get("observation_kind") == "unresolved_amendment":
            source_ids[source_key(observation)].add(observation["item_id"])
    results = {"internal_gaps": [], "closed_terminals": []}
    for identifier, history in old.items():
        for position, prior in enumerate(history):
            start = prior["valid_to"]
            if not start:
                continue
            end = history[position + 1]["valid_from"] if position + 1 < len(history) else None
            if end and start >= end:
                continue
            linked = source_ids[source_key(prior)]
            replay_id = next(iter(linked)) if not current[identifier] and len(linked) == 1 else identifier
            replay = current[replay_id]
            covering = [r for r in replay if (not end or not r["valid_from"] or r["valid_from"] < end)
                        and (not r["valid_to"] or r["valid_to"] > start)]
            unverified = [r for r in covering if r["source"].get("partial")
                          or r["source"].get("unverified_from", "99999999") < (end or "99999999")]
            unknown_start = not covering or bool(covering[0]["valid_from"] and covering[0]["valid_from"] > start)
            category = ("시작 미확인" if unknown_start else "미확인 관찰 유지" if unverified
                        else "근거 확인된 개정으로 연결")
            results["internal_gaps" if end else "closed_terminals"].append({
                "item_id": identifier, "r1_left": prior["revision_id"], "r1_start": start, "r1_end": end,
                "outcome": category, "r2_item_id": replay_id,
                "r2_revisions": [{"revision_id": r["revision_id"], "valid_from": r["valid_from"],
                                  "valid_to": r["valid_to"], "action": r["action"],
                                  "notice_no": r["source"]["notice_no"],
                                  "unverified_from": r["source"].get("unverified_from")}
                                 for r in covering],
                "r2_observations": [{"revision_id": row["revision_id"], "valid_from": row["valid_from"],
                                     "notice_no": row["source"]["notice_no"],
                                     "unresolved": row["source"]["unresolved"]}
                                    for row in uncertain[replay_id]
                                    if (not row["valid_from"] or
                                        (row["valid_from"] >= start and (not end or row["valid_from"] < end)))],
            })
    return results


def run(versions_path, normalized, portal_cache, archive, output_dir, successions=()):
    versions = json.loads(versions_path.read_text(encoding="utf-8"))
    documents = []
    for version in versions:
        path = normalized / f"{version['행정규칙일련번호']}.json"
        if not path.exists():
            documents.append({"version": version, "entries": [], "unplaced": [{
                "reason": "정규화된 고시 파일이 없음", "source": dict(source_for(version), locator={}),
            }]})
            continue
        document = json.loads(path.read_text(encoding="utf-8"))
        if document["version"] != version:
            raise ValueError(f"정규화 메타데이터가 일치하지 않습니다 ({path.name})")
        documents.append(document)
    by_number = {version["발령번호"]: version for version in versions}
    inventory = portal_cache / "inventory.json"
    rows = json.loads(inventory.read_text(encoding="utf-8")) if inventory.exists() else []
    available = []
    failed = []
    missing = []
    for row in rows:
        path = portal_path(row, portal_cache)
        try:
            available.append(parse_portal(row, path.read_bytes(), by_number))
        except FileNotFoundError:
            missing.append(row["id"])
        except (OSError, ValueError):
            failed.append(row["id"])
    observations, audit, reconciliation = [], [], []
    revisions, unplaced = consolidate(documents, available, observations=observations, audit=audit,
                                      reconciliation=reconciliation, successions=successions)
    index, unmatched = portal_evidence(documents, available)
    upgraded = {event["id"]: event["evidence_grade"] for event in reconciliation
                if event["outcome"] == "applied_portal"}
    assignments = []
    for key, matches in index.items():
        for row in matches:
            source = row["source"]
            assessment = {"id": row["id"], "key": key, "notice_no": source["notice_no"],
                          "effective": row["effective"], "evidence_grade": source["evidence_grade"]}
            if row["id"] in upgraded:
                assessment["initial_evidence_grade"] = assessment["evidence_grade"]
                assessment["evidence_grade"] = upgraded[row["id"]]
            assignments.append(assessment)
    write_checked_json(output_dir / f"{SERIES}.audit.json", {
        "notices": audit,
        "portal_reconciliation": reconciliation,
        "portal_reconciliation_counts": {
            grade: dict(Counter(event["outcome"] for event in reconciliation if event["evidence_grade"] == grade))
            for grade in sorted({event["evidence_grade"] for event in reconciliation})
        },
        "r1_outcomes": archived_outcomes(revisions, observations, archive),
        "portal": {"inventory": len(rows), "cached_parsed": len(available), "failed": failed,
                   "missing": missing,
                   "categories": dict(Counter(row["category"] for row in rows)),
                   "matched_rows": len(assignments), "matched_keys": len(index),
                   "unmatched_rows": len(unmatched),
                   "evidence_grades": dict(Counter(row["evidence_grade"] for row in assignments)),
                   "matches": assignments,
                   "unmatched": [{"id": row["id"], "reason": reason} for row, reason in unmatched],
                   "unmatched_categories": dict(Counter(reason for _, reason in unmatched)),
                   "cached_by_category": dict(Counter(row["category"] for row in available)),
                   "portal_partial_rows": sum(bool(row["source"].get("partial")) for row in available),
                   "unmatched_examples": [{"id": row["id"], "title": row["title"], "reason": reason}
                                          for row, reason in unmatched[:12]]},
    })
    write_jsonl(output_dir / f"{SERIES}.observations.jsonl", observations, escape_line_breaks=True)
    write_jsonl(output_dir / f"{SERIES}.jsonl", revisions, escape_line_breaks=True)
    write_jsonl(output_dir / f"{SERIES}.unplaced.jsonl", unplaced, escape_line_breaks=True)
    print(f"고시 {len(documents)}건, 개정 {len(revisions)}건, 미배치 {len(unplaced)}건")
