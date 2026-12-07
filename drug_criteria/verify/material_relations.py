from collections import Counter, defaultdict
from functools import lru_cache
from hashlib import sha256
import json
import re
from urllib.parse import parse_qs, urlsplit

from drug_criteria.contracts.ledger import ledger_from_json
from drug_criteria.infra.common import is_official_https_url
from drug_criteria.l1.benefit_inputs import parse_notice
from drug_criteria.l1.benefit_records import key_text, revision_id
from drug_criteria.l1.benefit_succession import CriterionFact, SourceLocator, compare_succession, succession_acceptance
from drug_criteria.l1.ledger_schedule import window_snapshots
from drug_criteria.l1.material_history import WINDOWS
from drug_criteria.l1.material_ledger import UNKNOWN_STATE
from drug_criteria.parsing.documents import checked_hwp_tables as source_tables
from drug_criteria.verify.material_history import validate_window
from drug_criteria.verify.material_snapshot import build_checked_ledger


GRANT_DIGEST = "af96932a5b21857911b2750589db94275ac7cf652da938b6b6964bc7238410cc"
LINEAGE_DIGEST = "db221f6c4d1480b70b0ff50b8dfcec3a39616f4625dd4ed5e741130087b46b76"
COIL_KEYS = (
    ("mohw_benefit:581fa3f5d53ade2d68e7b0a5", "cc6b80bb09bea8ed"),
    ("mohw_benefit:aebc706a0beb11d804f2c1dc", "15004de20c70c07f"),
    ("mohw_benefit:aebc706a0beb11d804f2c1dc", "97093d97f8627b0f"),
)
COIL_DATE = "20191101"
COIL_SCOPE = "detachable coil vascular embolization"
MATERIAL_SECTION = "Ⅲ. 치료재료"
CODE_TOKEN = re.compile(r"(?<![A-Za-z0-9])(?=[A-Z0-9]{8,9}(?![A-Za-z0-9]))[A-Z][A-Z0-9]*[0-9][A-Z0-9]*")
NUMBERED_PREFIX = re.compile(r"^\s*(?:[가-힣0-9]+[.)]|[-○])\s*")


def normalized_name(text):
    return " ".join(text.casefold().split())


def confirmed_products(snapshots, codes=None):
    products = defaultdict(list)
    seen = set()
    for rows in snapshots.values():
        for segment in rows.values():
            code = segment.key.identity.value
            if codes is not None and code not in codes:
                continue
            signature = (code, segment.event_id)
            if signature in seen:
                continue
            assignment = next((a for a in segment.assignments if a.name == "name"), None)
            if assignment and assignment.value not in {None, "", UNKNOWN_STATE}:
                seen.add(signature)
                products[code].append((segment, assignment))
    return products


@lru_cache(maxsize=64)
def checked_attachment(raw, notice, sequence, ordinal, digest, manifest_hash):
    if not re.fullmatch(r"[0-9]{4}-[0-9]+", notice) or not sequence.isdecimal() or type(ordinal) is not int:
        return None
    for directory in sorted(raw.glob(f"*_{notice}")):
        if directory.is_symlink():
            continue
        manifest = (directory / "meta.json").read_bytes()
        if sha256(manifest).hexdigest() != manifest_hash:
            continue
        metadata = json.loads(manifest)
        version = metadata["version"]
        if version["행정규칙일련번호"] != sequence or version["발령번호"] != notice:
            continue
        for entry in metadata["attachments"]:
            if entry["ordinal"] != ordinal or entry["sha256"] != digest:
                continue
            filename = entry["stored_name"]
            path = directory / filename
            if (path.name == filename and not path.is_symlink() and path.suffix.lower() in {".hwp", ".hwpx"}
                    and sha256(path.read_bytes()).hexdigest() == digest):
                return path, version
    return None


def criterion_grant(item, grants, raw):
    source = item.get("source", {})
    if (item.get("series") != "mohw_benefit" or source.get("publisher") != "보건복지부"
            or not is_official_https_url(source.get("url"), "law.go.kr")):
        return None
    authority = urlsplit(source["url"])
    sequence = source.get("sequence")
    if (authority.path not in {"/admRulInfoP.do", "/LSW/admRulLsInfoP.do"}
            or parse_qs(authority.query) != {"admRulSeq": [sequence]} or authority.fragment):
        return None
    approved = grants.get(sequence)
    if not approved or [source.get("attachment_ordinal"), source.get("attachment_sha256")] not in approved["sources"]:
        return None
    original = checked_attachment(raw, source["notice_no"], sequence, source["attachment_ordinal"],
                                  source["attachment_sha256"], approved["source_manifest"])
    if not original or revision_id(item["item_id"], item["valid_from"], item["text"]) != item["revision_id"]:
        return None
    return original


def title_identity(text):
    return "".join(normalized_name(text).replace("ㆍ", "·").split())


def verified_cells(item, mention, attachment):
    source = item["source"]
    locators = source["locator"]
    if not isinstance(locators, dict):
        return None
    tables = source_tables(attachment, source["attachment_sha256"])
    if not tables:
        return None
    side = "new" if item["valid_from"] else "old"
    span = locators.get(side, {})
    match = re.compile(rf"(?<![A-Za-z0-9]){re.escape(mention)}(?![A-Za-z0-9])").search
    if span and 0 <= span["table"] < len(tables):
        coordinates = {tuple(cell) for cell in span["cells"]}
        found = [[cell["row"], cell["col"]] for cell in tables[span["table"]]["cells"]
                 if (cell["row"], cell["col"]) in coordinates and match(cell["text"])]
        if found:
            return {"table": span["table"], "cells": found, "basis": "comparison"}
    if side == "old":
        return None
    identity = title_identity(item["title"])
    alternatives = []
    for table_index, table in enumerate(tables):
        header = {title_identity(cell["text"]) for cell in table["cells"] if cell["row"] == 0}
        if table_index == span.get("table") or "세부인정사항" not in header:
            continue
        rows = {cell["row"] for cell in table["cells"] if title_identity(cell["text"]) == identity}
        for row in rows:
            matching = [[row, cell["col"]] for cell in table["cells"]
                        if cell["row"] == row and match(cell["text"])]
            if matching:
                alternatives.append({"table": table_index, "cells": matching, "basis": "annex_title"})
    return alternatives[0] if len(alternatives) == 1 else None


def locator_projection(locator):
    return {name: locator[name] for name in ("table", "rows", "cells") if name in locator}


def source_projection(item, locator):
    return {field: item["source"][field] for field in
            ("notice_no", "attachment_ordinal", "attachment_sha256", "url")} | {"locator": locator}


def material_projection(segment, assignment):
    return {"code_key": vars(segment.key.identity), "valid_from": segment.key.valid_from,
            "valid_to": segment.key.valid_to, "state": segment.status, "name": assignment.value,
            "source": {name: value for name, value in vars(assignment.evidence).items() if value is not None},
            "state_source": {name: value for name, value in vars(segment.evidence).items() if value is not None}}


def overlap_dates(item, key):
    if not item["valid_from"]:
        return None
    start = max(item["valid_from"], key.valid_from)
    end = min(item["valid_to"] or key.valid_to, key.valid_to, item["source"].get("unverified_from") or key.valid_to)
    return [start, end] if start < end else None


def proof(item, entries, source_cells, method):
    intervals = []
    for segment, assignment in entries:
        overlap = overlap_dates(item, segment.key)
        if overlap:
            intervals.append(dict(valid_from=overlap[0], valid_to=overlap[1], state=segment.status,
                                  material=material_projection(segment, assignment)))
    representative, assignment = entries[-1]
    return {
        "relation": "mentions_material",
        "criterion": {"series": item["series"], "item_id": item["item_id"], "revision_id": item["revision_id"],
                      "valid_from": item["valid_from"], "valid_to": item["valid_to"],
                      "source": source_projection(item, locator_projection(source_cells))},
        "material": material_projection(representative, assignment),
        "method": method, "verified_cells": source_cells, "intervals": intervals,
        "date_state": "기간 교차 확인" if intervals else UNKNOWN_STATE,
    }


def link_materials(items, products, tracked, raw, grants, triage):
    by_name = defaultdict(set)
    for code, entries in products.items():
        for _, assignment in entries:
            name = normalized_name(assignment.value)
            if len(name) >= 8 and len(name.split()) >= 2:
                by_name[name].add(code)
    links = []
    for item in items:
        if (item.get("path", [])[:1] != [MATERIAL_SECTION] or item.get("status") != "in_force"
                or item.get("item_id") in tracked):
            continue
        if not (original := criterion_grant(item, grants, raw)):
            triage.append({"revision_id": item.get("revision_id"), "reason": "공개 원문 근거 미확인"})
            continue
        attachment, _ = original
        explicit = {}
        names = {}
        for line_number, text in enumerate(item["text"].splitlines(), 1):
            for match in CODE_TOKEN.finditer(text):
                code = match[0]
                explicit.setdefault(code, {"line": line_number, "column": match.start() + 1, "text": code})
            name = normalized_name(NUMBERED_PREFIX.sub("", text))
            if name in by_name:
                names.setdefault(name, {"line": line_number, "text": NUMBERED_PREFIX.sub("", text).strip()})
        for code, mention in sorted(explicit.items()):
            entries = products.get(code)
            if not entries:
                triage.append({"revision_id": item["revision_id"], "candidate": code,
                               "mention": mention, "reason": "공식 원장의 확인 구간에서 코드 미확인"})
                continue
            source_cells = verified_cells(item, code, attachment)
            if source_cells is None:
                triage.append({"revision_id": item["revision_id"], "candidate": code,
                               "mention": mention, "reason": "개정 원문에서 인용 셀을 확인할 수 없음"})
                continue
            links.append(proof(item, entries, source_cells, "explicit_code"))
        named_title = re.fullmatch(
            r"희소[·ㆍ]필수\s+치료재료\s*\((.+)\)(?:의)?\s*급여기준", normalized_name(item["title"])
        )
        if named_title and named_title[1] in by_name:
            name = named_title[1]
            names[name] = {"text": name, "role": "title"}
        for name, mention in sorted(names.items()):
            codes = sorted(by_name[name] - explicit.keys())
            if codes:
                triage.append({"revision_id": item["revision_id"], "candidate": mention["text"],
                               "mention": mention, "candidate_codes": codes,
                               "reason": "품명 일치와 제품 범위의 원문 검토 필요"})
    return links


def revision_key(item):
    return item["item_id"], item["revision_id"]


def checked_coil(item_rows, claim, grants, raw, history_paths):
    if (claim.get("decision") != "succession" or claim.get("reviewed_on") != "20261206"
            or claim.get("effective") != COIL_DATE
            or tuple(tuple(claim[key]) for key in ("from", "to", "observation")) != COIL_KEYS):
        raise ValueError("코일 승계 검토 키 또는 경계가 다릅니다.")
    rows = [item_rows[key] for key in COIL_KEYS]
    prior, revised, observation = rows
    originals = [criterion_grant(row, grants, raw) for row in rows]
    if (not all(originals) or prior["valid_from"] != "20190801" or prior["valid_to"] not in {None, COIL_DATE}
            or revised["valid_from"] != COIL_DATE or observation["valid_from"] is not None
            or observation["valid_to"] != COIL_DATE or not observation["source"].get("observed_prior_text")
            or prior["path"] != ["Ⅰ. 행위"] or revised["path"] != [MATERIAL_SECTION, "제5장 중재적 시술료"]
            or observation["path"] != revised["path"] or any(row["status"] != "in_force" for row in rows)):
        raise ValueError("코일 승계의 진료일·범위를 확인할 수 없습니다.")
    expected_cells = [(4, [[23, 3], [23, 5]]), (8, [[9, 2], [9, 4]]), (8, [[9, 0], [9, 1]])]
    facts = []
    for row, (attachment, _), (table, cells), side in zip(rows, originals, expected_cells, ("new", "new", "old"), strict=True):
        source = row["source"]
        locator = source["locator"].get(side, source["locator"])
        tables = source_tables(attachment, source["attachment_sha256"])
        real = {(cell["row"], cell["col"]): cell["text"] for cell in tables[table]["cells"]}
        if (locator["table"] != table or locator["cells"] != cells
                or not all(tuple(cell) in real for cell in cells)
                or not any("detachable coil" in normalized_name(real[tuple(cell)]) for cell in cells)):
            raise ValueError("코일 승계의 개정 셀을 확인할 수 없습니다.")
        facts.append(CriterionFact(key_text(row["title"]), COIL_SCOPE, row["path"][0],
                                   sha256(row["text"].encode()).hexdigest(), row["valid_from"] or COIL_DATE,
                                   SourceLocator(source["sequence"], source["attachment_ordinal"],
                                                 source["attachment_sha256"], table, tuple(locator["rows"]),
                                                 tuple(map(tuple, cells)), side)))
    _, version = originals[1]
    document = parse_notice(version, raw, require_verified=True)
    instruction = dict(attachment_ordinal=revised["source"]["attachment_ordinal"],
                       attachment_sha256=revised["source"]["attachment_sha256"], locator={"instruction": 6})
    checked = any(row["ordinal"] == 6 and row["attachment_ordinal"] == instruction["attachment_ordinal"]
                  and "치료재료" in row["text"] and "detachable coil" in normalized_name(row["text"])
                  and any(json.dumps(document["entries"][target]["locator"], sort_keys=True)
                          == json.dumps(revised["source"]["locator"], sort_keys=True)
                          for target in row["target_entries"])
                  for row in document["instructions"])
    if compare_succession(facts[0], facts[2], facts[1], reviewed_scope="same", instruction_checked=checked) != "succession":
        raise ValueError("코일 승계의 양쪽 원문과 개정 지시를 확인할 수 없습니다.")
    sources = [dict(notice_number=row["source"]["notice_no"], version_id=row["source"]["sequence"],
                    attachment_ordinal=row["source"]["attachment_ordinal"],
                    attachment_sha256=row["source"]["attachment_sha256"], locator=row["source"]["locator"])
               for row in (prior, revised)]
    if claim["source"]["revisions"] != sources or claim["source"]["instruction"] != instruction:
        raise ValueError("코일 승계 검토본의 해시 또는 좌표가 다릅니다.")
    paths = {revision: history_paths[revision] for _, revision in COIL_KEYS}
    acceptance = succession_acceptance(COIL_DATE, prior, revised, observation, paths)
    if any(acceptance[key] != claim["applicability"][key] for key in acceptance):
        raise ValueError("코일 승계의 적용 경계 또는 이력 URL이 다릅니다.")
    for row in sources:
        row["locator"] = {side: locator_projection(locator) for side, locator in row["locator"].items()
                          if side in {"old", "new", "comparison"}}
    return {"decision": "succession", "from": list(COIL_KEYS[0]), "to": list(COIL_KEYS[1]),
            "observation": list(COIL_KEYS[2]), "effective": COIL_DATE, "reviewed_on": "20261206",
            "source": {"revisions": sources, "instruction": instruction}, "applicability": acceptance}


def checked_json(path, digest):
    data = path.read_bytes()
    if sha256(data).hexdigest() != digest:
        raise ValueError("검토 자료의 해시가 다릅니다.")
    return json.loads(data)


def relation_report(items, originals, lineage, grants, raw, triage, *, history_for, window_summary=None):
    succession, = lineage["succession"]
    indexed = {revision_key(row): row for row in items if row.get("series") == "mohw_benefit"}
    coil = checked_coil(indexed, succession, grants, raw, history_for(indexed.values()))
    endpoint = COIL_KEYS[0][0]
    tracked = sorted(row["item_id"] for row in lineage["section_reviews"] if row["item_id"] != endpoint
                     and all(criterion_grant(indexed[(row["item_id"], rev)], grants, raw) for rev in row["revisions"]))
    stage = build_checked_ledger(originals)
    ledger = ledger_from_json(**stage[0])
    snapshots = window_snapshots(ledger, "20201008", "20201031")
    links = link_materials(items, confirmed_products(snapshots), set(tracked), raw, grants, triage)
    if window_summary is not None:
        window_summary.update(audit_windows(originals, indexed, links, stage, snapshots))
    return dict(links=links, coil_succession=coil, tracked_section_attribution=tracked)


def audit_windows(originals, indexed, links, stage, stage_snapshots):
    observations = defaultdict(set)
    counts = Counter()
    by_code = defaultdict(list)
    for link in links:
        by_code[link["material"]["code_key"]["value"]].append(link["criterion"])
    for source, covered_until, excluded in WINDOWS:
        _, _, snapshots, _ = validate_window(originals, source, covered_until, excluded,
                                              october=stage, stage_snapshots=stage_snapshots)
        for code, entries in confirmed_products(snapshots, by_code).items():
            for criterion in by_code[code]:
                key = revision_key(criterion)
                spans = [(*overlap, segment.status) for segment, _ in entries
                         if (overlap := overlap_dates(indexed[key], segment.key))]
                counts[source[3]] += len(spans)
                observations[code, key].update(spans)
    return dict(pairs=len(links), proved_pairs=sum(bool(spans) for spans in observations.values()),
                proved_intervals=sum(map(len, observations.values())), intervals_by_window=dict(sorted(counts.items())))


def build(items_file, originals, lineage_file, raw, triage, *, history_for, window_summary=None):
    lineage = checked_json(lineage_file, LINEAGE_DIGEST)
    manifest = checked_json(lineage_file.with_name("manifest.json"), GRANT_DIGEST)
    archive = items_file.read_bytes()
    if sha256(archive).hexdigest() != manifest["archive_sha256"]:
        raise ValueError("검토한 보험급여 원장의 해시와 일치하지 않습니다.")
    items = [json.loads(line) for line in archive.splitlines() if line.strip()]
    return relation_report(items, originals, lineage, manifest["notices"], raw, triage, history_for=history_for, window_summary=window_summary)
