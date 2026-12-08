import json
import re
from hashlib import sha256
from pathlib import Path
from urllib.parse import quote

from drug_criteria.contracts.paths import DATA
from drug_criteria.contracts.relations import load_records
from drug_criteria.parsing.hira_guideline_pdf import GUIDELINE_BOOK, GUIDELINE_URL
from drug_criteria.parsing.hira_onc_history import COMPILATION, COMPILATION_URL
from drug_criteria.sources.hira.boards import ONC, ONC_MENU, url as board_url


PINNED_FAILURES = DATA / "coverage" / "relation_failures.json"
LEDGER_FILES = ("mohw_benefit.jsonl", "hira_onc.jsonl", "hira_guideline.jsonl")
MANIFEST = "publication.json"
REBUILD = "python -m drug_criteria.cli.relations build --publication 으로 data/relations를 다시 만드세요."
TITLE_TARGETS = "hira_title_targets.json"
CANDIDATE_REPORT = "candidate_verification.jsonl"
CANDIDATE = "candidate"
SCHEMA_VERSION = 2
BODY_MODE = "본문 게시 가능"
HIDDEN_MODE = "게시 안 함"
ATTRIBUTES = ("route", "effect", "regimen_components", "schedule", "edition", "predecessor_valid_to")
LAW_URL = "https://www.law.go.kr/LSW/admRulLsInfoP.do?admRulSeq="
BOOK_URLS = {COMPILATION: COMPILATION_URL, GUIDELINE_BOOK: GUIDELINE_URL}
ONC_POST = re.compile(r"onc/attachments/(\d+)-\d+\.bin")


class RelationPublicationError(ValueError):
    pass


def canonical_digest(value) -> str:
    text = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return sha256(text.encode()).hexdigest()


def pinned_failures(path: Path = PINNED_FAILURES) -> frozenset[str]:
    ids = json.loads(path.read_text(encoding="utf-8"))["ids"]
    if not isinstance(ids, list) or not all(isinstance(value, str) and len(value) == 20 for value in ids):
        raise RelationPublicationError("고정한 관계 검증 실패 목록 형식이 올바르지 않습니다.")
    return frozenset(ids)


def input_digests(data_root: Path, drug_rows, pinned_path: Path = PINNED_FAILURES) -> dict[str, str]:
    digests = {"mohw_drug": canonical_digest(list(drug_rows)),
               "pinned_failures": sha256(pinned_path.read_bytes()).hexdigest()}
    for name in LEDGER_FILES:
        path = data_root / "items" / name
        digests[name] = sha256(path.read_bytes()).hexdigest() if path.is_file() else ""
    return digests


def gate(report: list[dict], pinned: frozenset[str]) -> list[str]:
    failed = sorted(row["id"] for row in report if not row["ok"])
    new = [identifier for identifier in failed if identifier not in pinned]
    if new:
        raise RelationPublicationError(
            f"고정 목록에 없는 관계 검증 실패가 {len(new)}건 있습니다: {', '.join(new[:10])}")
    return failed


def evidence_view(item: dict) -> dict | None:
    publication = item["publication"]
    if publication["mode"] == HIDDEN_MODE:
        return None
    view = {key: item[key] for key in ("role", "publisher", "notice_no", "series", "revision_id", "field")
            if item.get(key)}
    view.update(licence=publication["licence"], mode=publication["mode"])
    if publication["mode"] == BODY_MODE:
        view["quote"] = item["quote"]
    if item.get("publisher") == "보건복지부" and item.get("sequence"):
        view["url"] = LAW_URL + quote(str(item["sequence"]))
    locator = item.get("locator") or {}
    if post := ONC_POST.fullmatch(str(locator.get("artifact") or "")):
        view["url"] = board_url(ONC, pgmid=ONC_MENU, brdScnBltNo=4, brdBltNo=post[1])
    if locator.get("page"):
        view["page"] = locator["page"]
        if book := BOOK_URLS.get(locator.get("artifact")):
            view["url"] = f"{book}#page={locator['page']}"
    return view


def project(record: dict) -> dict:
    evidence = [view for view in map(evidence_view, record["evidence"]) if view is not None]
    return {"id": record["id"], "kind": record["kind"], "method": record["method"], "subject": record["subject"],
            "target": record["target"], "interval": record["interval"],
            "attributes": {key: record["attributes"][key] for key in ATTRIBUTES if key in record["attributes"]},
            "status": record["review"]["status"], "evidence": evidence}


def publishable(relations: list[dict], report: list[dict], candidate_report: list[dict] = ()) -> list[dict]:
    verified = {row["id"] for row in report if row["ok"]}
    located = {row["id"] for row in candidate_report if row["evidence"] and all(check["ok"] for check in row["evidence"])}
    return [project(record) for record in relations
            if (record["review"]["status"] == "confirmed" and record["id"] in verified)
            or (record["kind"] == CANDIDATE and record["review"]["status"] == CANDIDATE and record["id"] in located)]


def read_jsonl(path: Path) -> list[dict]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def publication_manifest(digests: dict, report: list[dict], relations: list[dict], title_targets: dict,
                         candidate_report: list[dict] = ()) -> dict:
    return {"schema_version": SCHEMA_VERSION, "inputs": digests,
            "relations_sha256": canonical_digest(relations), "report_sha256": canonical_digest(report),
            "candidate_report_sha256": canonical_digest(list(candidate_report)),
            "title_targets_sha256": canonical_digest(title_targets),
            "failed": sorted(row["id"] for row in report if not row["ok"])}


def load_publication(folder: Path, digests: dict, pinned: frozenset[str]) -> tuple[list[dict], dict]:
    try:
        manifest = json.loads((folder / MANIFEST).read_text(encoding="utf-8"))
        raw = read_jsonl(folder / "relations.jsonl")
        relations = load_records(raw)
        report = read_jsonl(folder / "verification.jsonl")
        candidate_report = read_jsonl(folder / CANDIDATE_REPORT)
        title_targets = json.loads((folder / TITLE_TARGETS).read_text(encoding="utf-8"))
    except (OSError, ValueError, KeyError, TypeError) as error:
        raise RelationPublicationError(f"관계 계층 게시 입력을 읽을 수 없습니다. {REBUILD} {error}") from error
    if manifest.get("schema_version") != SCHEMA_VERSION or manifest.get("inputs") != digests:
        raise RelationPublicationError(f"관계 계층이 현재 원장으로 만든 것이 아닙니다. {REBUILD}")
    if (manifest.get("relations_sha256") != canonical_digest(raw)
            or manifest.get("report_sha256") != canonical_digest(report)
            or manifest.get("candidate_report_sha256") != canonical_digest(candidate_report)
            or manifest.get("title_targets_sha256") != canonical_digest(title_targets)):
        raise RelationPublicationError("관계 계층 파일이 매니페스트와 다릅니다.")
    reported = {row["id"] for row in report}
    if any(record["review"]["status"] == "confirmed" and record["id"] not in reported for record in relations):
        raise RelationPublicationError("검증 기록이 없는 확정 관계가 있습니다.")
    gate(report, pinned)
    return publishable(relations, report, candidate_report), title_targets
