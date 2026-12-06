import argparse
import json
from collections import Counter, defaultdict
from datetime import date, timedelta
from graphlib import TopologicalSorter
from hashlib import sha256
from pathlib import Path

from drug_criteria.infra.checked_files import write_checked_json
from drug_criteria.infra.common import file_sha256
from drug_criteria.l1.benefit_inputs import parse_notice
from drug_criteria.l1.benefit_records import key_text
from drug_criteria.l1.benefit_succession import CriterionFact, SourceLocator, compare_succession
from drug_criteria.l1.mohw_benefit import consolidate
from drug_criteria.parsing.benefit import PARSER_VERSION, SHADOW_PARSER_VERSION, compact, comparison_with_layout, instruction_targets
from drug_criteria.parsing.documents import RHWP_VERSION, _rhwp_executable, _rhwp_json
from drug_criteria.site.build import build_output
from drug_criteria.site.criterion import criterion_catalog
from drug_criteria.site.data import criteria_groups
from drug_criteria.site.inputs import SiteInputs
from drug_criteria.sources.law.benefit import version_dir
from drug_criteria.verify.series import read_jsonl, series_document


TITLE_FAILURE = "제목 열 또는 셀을 판별할 수 없음"
SIDES = {"현행": "old", "개정": "new"}


def read_json(path):
    return json.loads(path.read_bytes())


def encode(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()


def unique_index(rows, key):
    index = {}
    for row in rows:
        identifier = key(row)
        if identifier in index:
            raise ValueError("중복 재현 키")
        index[identifier] = row
    return index


def source_key(record):
    source = record["source"]
    return source["sequence"], source["attachment_ordinal"], source["attachment_sha256"]


def failure_key(record):
    loc = record["locator"]
    return (*source_key(record), loc["table"], loc["rows"][0], record["side"])


def title_issues(notices):
    return unique_index((issue for notice in notices for issue in notice["unplaced"]
                         if issue["reason"] == TITLE_FAILURE), failure_key)


def ownership(entry):
    prefix = source_key(entry)
    return {(prefix, side, span["table"], *cell)
            for side in SIDES.values() if (span := entry["locator"][side])
            for cell in span["cells"]}


def entry_key(entry):
    return source_key(entry), encode(entry["locator"])


def review_title_rows(archived, baseline, strict, reviewed, inserted):
    before, current, after = map(title_issues, (archived, baseline, strict))
    entries = {side: defaultdict(list) for side in SIDES}
    pairing_issues = defaultdict(list)
    for notice in strict:
        for issue in notice["unplaced"]:
            span = issue["locator"] if "locator" in issue else issue["source"]["locator"]
            if issue["reason"] != TITLE_FAILURE and "table" in span and "rows" in span:
                for row in range(span["rows"][0], span["rows"][1] + 1):
                    pairing_issues[(*source_key(issue), span["table"], row)].append(
                        {"reason": issue["reason"], "locator": span})
        for entry in notice["entries"]:
            prefix = source_key(entry)
            for side, field in SIDES.items():
                span = entry["locator"][field]
                for row in {cell[0] for cell in span["cells"]}:
                    entries[side][(*prefix, span["table"], row, side)].append(entry)
    rows = []
    for key in sorted(before.keys() | current.keys() | after.keys()):
        issue = before.get(key) or current.get(key) or after[key]
        candidates = entries[key[-1]].get(key, []) if key not in after else []
        verified = [entry for entry in candidates if entry_key(entry) in reviewed]
        status = ("unplaced" if key in after else
                  "reviewed_pair" if any(entry_key(entry) in inserted for entry in verified) else
                  "overlapping_reviewed_pair" if verified else
                  "pair_pending" if candidates else "ownership_or_pair_pending")
        rows.append({"source": key[:3], "table": key[3], "row": key[4], "side": key[5],
                     "cells": issue["locator"]["cells"], "archived_failure": key in before,
                     "baseline_failure": key in current, "strict_failure": key in after,
                     "disposition": status, "pairing_issues": pairing_issues[key[:-1]],
                     "proposals": [{"locator": e["locator"], "path": e["path"], "title": e["제목"]}
                                   for e in candidates]})
    return rows


def keep_existing(baseline, strict, reviewed):
    occupied = set().union(*(ownership(entry) for entry in baseline["entries"]))
    entries = baseline["entries"].copy()
    added = set()
    for entry in strict["entries"]:
        key = entry_key(entry)
        if key not in reviewed:
            continue
        cells = ownership(entry)
        if cells & occupied:
            continue
        occupied.update(cells)
        entries.append(entry)
        added.add(key)
    if not added:
        return baseline, added
    instructions = [dict(row, target_entries=instruction_targets(row, entries))
                    for row in baseline["instructions"]]
    return {**baseline, "entries": entries, "instructions": instructions}, added


def revision_key(row):
    return row["item_id"], row["revision_id"]


def revision_evidence(row):
    source = row["source"]
    side = ("old" if source.get("observed_prior_text") or row["status"] == "deleted" else "new")
    return {"source": [source.get(field) for field in ("sequence", "attachment_ordinal", "attachment_sha256")],
            "path": row["path"], "side": side, "locator": source.get("locator"),
            "body_sha256": sha256(row["text"].encode()).hexdigest()}


def revision_scope(row):
    evidence = revision_evidence(row)
    return (tuple(evidence["source"]), tuple(evidence["path"]), evidence["side"], encode(evidence["locator"]))


def coil_succession(rows, notices, conflicts):
    conflict, = conflicts
    left_id, right_id = conflict["revision_ids"]
    by_revision = unique_index(rows, lambda row: row["revision_id"])
    prior, revised = by_revision[left_id], by_revision[right_id]
    observation = by_revision["97093d97f8627b0f"]
    notice = notices[revised["source"]["sequence"]]
    instruction = conflict["source"]["instruction"]
    source_facts = [{"notice_number": row["source"]["notice_no"],
                     "version_id": row["source"]["sequence"],
                     "attachment_ordinal": row["source"]["attachment_ordinal"],
                     "attachment_sha256": row["source"]["attachment_sha256"],
                     "locator": row["source"]["locator"]} for row in (prior, revised)]
    if encode(source_facts) != encode(conflict["source"]["revisions"]):
        raise ValueError("코일 개정 근거가 검토 원장과 일치하지 않습니다")
    checked = any(row["ordinal"] == instruction["locator"]["instruction"]
                  and row["attachment_ordinal"] == instruction["attachment_ordinal"]
                  and revised["source"]["attachment_sha256"] == instruction["attachment_sha256"]
                  and "치료재료" in row["text"] and "Detachable coil" in row["text"]
                  and any(encode(notice["entries"][target]["locator"]) ==
                          encode(revised["source"]["locator"]) for target in row["target_entries"])
                  for row in notice["instructions"])

    def fact(row, side):
        edition, ordinal, digest = source_key(row)
        loc = row["source"]["locator"]
        span = loc.get(side, loc)
        return CriterionFact(key_text(row["title"]), "detachable coil vascular embolization",
                             row["path"][0].split()[-1], sha256(row["text"].encode()).hexdigest(),
                             row["valid_from"] or revised["valid_from"],
                             SourceLocator(edition, ordinal, digest, span["table"], tuple(span["rows"]),
                                           tuple(map(tuple, span["cells"])), side))

    result = compare_succession(fact(prior, "new"), fact(observation, "old"), fact(revised, "new"),
                                reviewed_scope="same", instruction_checked=checked)
    if result != "succession" or revised["valid_from"] != conflict["start"] or observation["valid_from"]:
        raise ValueError("코일의 게시 이력 연결을 확인할 수 없습니다")
    return {"decision": result, "from": revision_key(prior), "to": revision_key(revised),
            "effective": revised["valid_from"], "observation": revision_key(observation),
            "source": conflict["source"], "reviewed_on": conflict["reviewed_on"]}


def check_archived_failures(notice, tables_for):
    expected = defaultdict(list)
    for issue in notice["unplaced"]:
        if issue["reason"] == TITLE_FAILURE:
            expected[issue["source"]["attachment_ordinal"], issue["locator"]["table"]].append(issue)
    for (ordinal, table_number), issues in expected.items():
        table = tables_for(ordinal)[table_number]
        replay = comparison_with_layout(table, extend_body=False)
        cells = {(row["side"], encode(row["locator"])) for row in replay[1] if row["reason"] == TITLE_FAILURE}
        if cells != {(row["side"], encode(row["locator"])) for row in issues}:
            raise ValueError("보관된 제목 실패의 셀 위치를 재현할 수 없습니다")
    return sum(map(len, expected.values()))


def check_section_reviews(sections, archived, notices, raw):
    grouped = defaultdict(list)
    for row in archived:
        grouped[row["item_id"]].append(row)
    review = unique_index(sections, lambda row: row["item_id"])
    dual = {item for item, rows in grouped.items()
            if {"행위", "치료재료"} <= {row["path"][0].split()[-1] for row in rows if row["path"]}}
    if dual != review.keys():
        raise ValueError("두 영역에 걸친 원장 항목의 검토가 누락되었습니다")
    for item, checked in review.items():
        sequence, ordinal, digest = checked["source"]
        document = notices[sequence]
        directory = version_dir(document["version"], raw)
        attachment, = [row for row in read_json(directory / "meta.json")["attachments"]
                       if (row["ordinal"], row["sha256"]) == (ordinal, digest)]
        rows = unique_index(grouped[item], lambda row: row["revision_id"])
        prior, revised = (rows[revision] for revision in checked["revisions"])
        if (source_key(prior) != source_key(revised) or source_key(revised) != (sequence, ordinal, digest)
                or encode(checked["comparison"]) != encode(revised["source"]["locator"])
                or prior["valid_to"] != revised["valid_from"] or revised["valid_from"] != checked["effective"]):
            raise ValueError("영역 검토와 원장 개정의 출처가 일치하지 않습니다")
        annex = checked["annex"]
        tables = _rhwp_json(directory / attachment["stored_name"], "export-tables")["tables"]
        table, = (table for table in tables if table["index"] == annex["table"])
        cells = {(cell["row"], cell["col"]): cell["text"] for cell in table["cells"]}
        title, body = (cells[tuple(cell)] for cell in annex["cells"])
        if compact(title) != compact(revised["title"]) or not body.strip():
            raise ValueError("정문 별지의 제목 또는 본문을 확인할 수 없습니다")


def dressing_continuity(rows, notices):
    index = unique_index(rows, lambda row: row["revision_id"])
    prior, observed, revised = (index[key] for key in ("cb7626eb30a18888", "8639965eff627d3f",
                                                      "76f9ef7413ee257c"))
    notice = notices[revised["source"]["sequence"]]
    instruction, = [item for item in notice["instructions"] if item["ordinal"] == 4
                    and item["attachment_ordinal"] == revised["source"]["attachment_ordinal"]]
    if compact(prior["text"]) != compact(observed["text"]) or "치료재료" not in instruction["text"]:
        raise ValueError("드레싱류의 현행 본문 또는 개정 지시 근거가 일치하지 않습니다")
    return {"decision": "same_material_scope_with_section_attribution_error",
            "from": revision_key(prior), "observation": revision_key(observed),
            "to": revision_key(revised), "effective": revised["valid_from"],
            "prior": revision_evidence(prior), "observed": revision_evidence(observed),
            "revised": revision_evidence(revised), "instruction": 4}


def inventory(rows, attachments):
    documents = [series_document(row, "mohw_benefit", attachment_name=attachments[source_key(row)])
                 for row in rows]
    groups = criteria_groups(documents)
    catalog = criterion_catalog(groups, {})
    pages = {row["identity"]: row["path"] for row in catalog}
    revisions = {item["sequence"].rsplit(":", 1)[-1]: f"{pages[item['identity']]}#revision-{number}"
                 for group in groups for number, item in enumerate(group, 1)}
    return documents, pages, revisions


def url_ledger(before, after, history, resolutions=()):
    rows = unique_index(resolutions, lambda row: row["path"])
    for path, item in before.items():
        if path not in rows and after.get(path) == item:
            rows[path] = {"path": path, "action": "retain", "targets": [path], "history": history[path]}
    if rows.keys() != before.keys():
        raise ValueError("기존 URL의 검토 판정이 누락되었습니다")
    for path, row in rows.items():
        targets = row["targets"]
        action = row["action"]
        if (not targets or len(set(targets)) != len(targets)
                or any(target not in after for target in targets)
                or set(row["history"]) != set(history[path])
                or (action == "retain" and (targets != [path] or before[path] != after[path]))
                or (action == "alias" and (len(targets) != 1 or path in targets))
                or (action == "landing" and (len(targets) < 2 or path in targets))
                or action not in {"retain", "alias", "landing"}
                or any(target in rows and rows[target]["action"] != "retain" for target in targets)):
            raise ValueError("검토한 URL 판정이 유효하지 않습니다")
    return [rows[path] for path in sorted(rows)]


def item_lineage(crosswalk):
    item_targets = defaultdict(set)
    for row in crosswalk:
        item_targets[row["from"][0]].add(row["to"][0])
    transitions = {item: targets - {item} for item, targets in item_targets.items()}
    tuple(TopologicalSorter(transitions).static_order())
    return [{"from": item, "to": sorted(targets), "review": "checked_revision_crosswalk"}
            for item, targets in sorted(item_targets.items())]


def write_ledgers(output, baseline, candidate, archived, attachments, section_reviews, succession, related):
    old = unique_index(baseline, revision_key)
    new = unique_index(candidate, revision_key)
    by_span = defaultdict(list)
    for key, row in new.items():
        by_span[revision_scope(row)].append(key)
    crosswalk = []
    for key, row in sorted(old.items()):
        candidates = by_span[revision_scope(row)]
        if key in candidates:
            candidates = [key]
        if len(candidates) != 1:
            raise ValueError("기존 개정의 출처와 동일한 개정을 단일하게 확인할 수 없습니다")
        target, = candidates
        crosswalk.append({"from": key, "to": target, "source": revision_evidence(row),
                          "match": "retained" if key == target else "source_continuity"})
    item_rows = item_lineage(crosswalk)

    before_docs, before_pages, before_history = inventory(baseline, attachments)
    after_docs, after_pages, after_history = inventory(candidate, attachments)
    if before_pages != {item: after_pages.get(item) for item in before_pages} or any(
            after_history.get(revision) != path for revision, path in before_history.items()):
        raise ValueError("기존 기준 또는 개정 이력 URL이 바뀌었습니다")
    for claim in succession:
        before_revision, after_revision, observation = (claim[key][1] for key in ("from", "to", "observation"))
        paths = {str(revision): before_history[revision]
                 for revision in (before_revision, after_revision, observation)}
        if any(after_history.get(revision) != path for revision, path in paths.items()):
            raise ValueError("승계 검토 중 이력 주소가 바뀌었습니다")
        previous_date = (date.fromisoformat(claim["effective"]) - timedelta(days=1)).strftime("%Y%m%d")
        claim["applicability"] = {"old_end_exclusive": claim["effective"],
                                  "new_start_inclusive": claim["effective"],
                                  "corroborating_observation": observation,
                                  "checks": {previous_date: before_revision, claim["effective"]: after_revision},
                                  "historical_paths": paths}
    history = defaultdict(list)
    for revision, path in sorted(before_history.items()):
        history[path.split("#", 1)[0]].append({"revision": revision, "path": path})
    routes = url_ledger({v: k for k, v in before_pages.items()}, {v: k for k, v in after_pages.items()},
                        {path: tuple(row["path"] for row in revisions) for path, revisions in history.items()})
    for row in routes:
        row["history"] = history[row["path"]]
    write_checked_json(output / "item_lineage.json",
                       {"items": item_rows, "section_reviews": section_reviews, "succession": succession,
                        "related_candidates": related})
    write_checked_json(output / "revision_crosswalk.json", {
        "revisions": crosswalk,
        "new": [{"to": key, "source": revision_evidence(new[key])}
                for key in sorted(new.keys() - old.keys())],
        "archive_only": [{"from": revision_key(row), "source": revision_evidence(row),
                          "candidates": by_span[revision_scope(row)], "match": "archive_only_held"}
                         for row in sorted(archived, key=revision_key) if revision_key(row) not in old],
    })
    write_checked_json(output / "public_url_resolution.json",
                       {"paths": routes, "new_paths": sorted(set(after_pages.values()) - set(before_pages.values()))})
    return before_docs, after_docs


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--data", required=True, type=Path)
    parser.add_argument("--conflicts", required=True, type=Path)
    parser.add_argument("--review", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    data = args.data.resolve()
    output = args.output.resolve()
    if any(output.is_relative_to(root) for root in (data, data.parent / "public")) or any(
            part in {"data", "public"} or part.startswith("normalized") for part in output.parts):
        parser.error("재현 출력은 원본과 게시 경로 밖이어야 합니다")
    output.mkdir()
    conflicts, review = read_json(args.conflicts), read_json(args.review)
    raw = data / "raw_benefit"
    versions = data / "versions_benefit.json"
    archive = data / "items/mohw_benefit.jsonl"
    archived = list(read_jsonl(archive))
    expected = unique_index(review["paired"], lambda row: (tuple(row["source"]), encode(row["locator"])))
    discovered, added = set(), set()
    baseline, strict, overlay, cached = {}, {}, {}, {}
    attachments = {}
    manifest = {"extractor": {"version": RHWP_VERSION, "sha256": file_sha256(Path(_rhwp_executable()))},
                "baseline_parser": PARSER_VERSION, "strict_parser": SHADOW_PARSER_VERSION,
                "versions_sha256": file_sha256(versions), "archive_sha256": file_sha256(archive),
                "review_sha256": file_sha256(args.review), "conflicts_sha256": file_sha256(args.conflicts),
                "notices": {}}
    for version in read_json(versions):
        seq = version["행정규칙일련번호"]
        if seq in baseline:
            raise ValueError("중복 고시 일련번호")
        cached_path = data / "normalized_benefit" / f"{seq}.json"
        cached[seq] = read_json(cached_path)
        manifest_path = version_dir(version, raw) / "meta.json"
        manifest_hash = file_sha256(manifest_path)
        baseline[seq] = parse_notice(version, raw, require_verified=True)
        strict[seq] = parse_notice(version, raw, require_verified=True, shadow=True)
        if any(doc[seq]["manifest_sha256"] != manifest_hash for doc in (cached, baseline, strict)):
            raise ValueError(f"첨부 목록 해시 불일치 ({seq})")
        source_attachments = read_json(manifest_path)["attachments"]

        def tables_for(ordinal):
            attachment, = [row for row in source_attachments if row["ordinal"] == ordinal]
            path = manifest_path.parent / attachment["stored_name"]
            return {table["index"]: table for table in _rhwp_json(path, "export-tables")["tables"]}

        checked_failures = check_archived_failures(cached[seq], tables_for)
        for record in source_attachments:
            attachments[seq, record["ordinal"], record["sha256"]] = record["original_name"]
        reviewed = set()
        for entry in strict[seq]["entries"]:
            key = entry_key(entry)
            if key in expected:
                if entry["제목"] != expected[key]["title"]:
                    raise ValueError(f"검토한 제목 불일치 ({seq})")
                reviewed.add(key)
        discovered.update(reviewed)
        overlay[seq], inserted = keep_existing(baseline[seq], strict[seq], reviewed)
        added.update(inserted)
        parse_modes = (("baseline", baseline), ("strict", strict), ("overlay", overlay))
        output_hashes = {}
        for mode, documents in parse_modes:
            destination = output / "parses" / mode / f"{seq}.json"
            write_checked_json(destination, documents[seq])
            output_hashes[mode] = file_sha256(destination)
        manifest["notices"][seq] = {
            "sources": [[item["ordinal"], item["sha256"]] for item in source_attachments],
            "source_manifest": manifest_hash, "cached": file_sha256(cached_path),
            "archived_title_failures_reproduced": checked_failures,
            "outputs": output_hashes,
            "counts": {mode: docs[seq]["counts"] for mode, docs in (("baseline", baseline), ("strict", strict))},
        }
    if expected.keys() != discovered:
        raise ValueError("검토한 대비표 행을 재현할 수 없습니다")
    title_rows = review_title_rows(cached.values(), baseline.values(), strict.values(), discovered, added)
    before, _ = consolidate(baseline.values())
    strict_rows, _ = consolidate(strict.values())
    after, _ = consolidate(overlay.values())
    after_index = unique_index(after, revision_key)
    changed = [revision_key(row) for row in before
               if encode(row) != encode(after_index.get(revision_key(row)))]
    manifest["draft_changed_revisions"] = changed
    if changed:
        after = before
        manifest["overlay_held"] = True
    coil = coil_succession(before, baseline, conflicts)
    check_section_reviews(review["sections"], archived, baseline, raw)
    related = [dressing_continuity(archived, baseline)]
    before_docs, after_docs = write_ledgers(output, before, after, archived, attachments,
                                           review["sections"], [coil], related)
    for mode, docs in (("baseline", before_docs), ("candidate", after_docs)):
        build_output(output / mode, SiteInputs([], [], {}, {}, "", None, series_documents=docs))
    write_checked_json(output / "title_dispositions.json", title_rows)
    manifest["summary"] = {
        "title_failures": {key: sum(row[key] for row in title_rows)
                           for key in ("archived_failure", "baseline_failure", "strict_failure")},
        "dispositions": dict(Counter(row["disposition"] for row in title_rows)),
        "revision_counts": [len(before), len(strict_rows), len(after)],
        "reviewed_nonoverlapping_pairs": len(added),
        "archived_rows_still_strict_failures": sum(row["archived_failure"] and row["strict_failure"]
                                                  for row in title_rows),
        "baseline_rows_still_strict_failures": sum(row["baseline_failure"] and row["strict_failure"]
                                                   for row in title_rows),
        "reviewed_section_ids": len(review["sections"]),
    }
    write_checked_json(output / "manifest.json", manifest)
    print(json.dumps(manifest["summary"], ensure_ascii=False))


if __name__ == "__main__":
    main()
