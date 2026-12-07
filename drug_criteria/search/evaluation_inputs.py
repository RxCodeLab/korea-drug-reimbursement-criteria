from hashlib import sha256
import json
from pathlib import Path
import re

from drug_criteria.search.evaluation_records import (
    MATCH_TIERS, DependencyClaim, EvaluationCodeKey, Evidence, ExactHit, MatchClaim,
    Member, ReleaseManifest, ScopeStatus, stable_match_key,
)


RELEASE_SCHEMA_DIGEST = "4428026a2272e8f27f271bb01c66c4da59fed914ef1f1ec16591f225b4e97591"
RELEASE_SCHEMA = Path(__file__).resolve().parents[2] / "eval/queries_v1.schema.json"


def read_manifest(path, digest):
    data = path.read_bytes()
    if sha256(data).hexdigest() != digest:
        raise ValueError("출시 매니페스트 해시가 일치하지 않습니다.")
    manifest = json.loads(data)
    members = {}
    for row in manifest["members"]:
        values = {**row, "memberships": tuple(map(tuple, row.get("memberships", ()))),
                  "billing": tuple(map(tuple, row.get("billing", ())))}
        for name in ("aliases", "proof_keys", "projections", "source_links"):
            if name in row:
                values[name] = tuple(row[name])
        values["evidence"] = tuple(Evidence(**{**source, "physical_pages": tuple(source.get("physical_pages", ()))})
                                   for source in row.get("evidence", ()))
        member = Member(**values)
        if (member.member_id in members or not member.proof_keys
                or len(member.source_links) != len(set(member.source_links))
                or len(dict(member.billing)) != len(member.billing)):
            raise ValueError("출시 매니페스트 멤버 식별자 또는 근거 키를 확인할 수 없습니다.")
        members[member.member_id] = member
    dependencies = []
    for row in manifest.get("dependencies", ()):
        status = ScopeStatus(row["dependency"], row["state"], tuple(row["proof_keys"]))
        if not status.proof_keys:
            raise ValueError("출시 매니페스트 의존 자료의 근거 키를 확인할 수 없습니다.")
        dependencies.append(DependencyClaim(status, row["regime"], row["projection"], row["series"],
                                            row["valid_from"], row["valid_to"]))
    exact = set()
    for row in manifest.get("exact_codes", ()):
        values = row["code"]
        code = EvaluationCodeKey(**{**values, "target": tuple(values["target"])})
        member = members.get(row["member_id"])
        if member is None or member.target != code.target:
            raise ValueError("출시 매니페스트의 정확 코드 대상이 일치하지 않습니다.")
        exact.add(ExactHit(code, member.member_id))
    joins = frozenset(frozenset(map(tuple, pair)) for pair in manifest.get("approved_joins", ()))
    targets = {member.target for member in members.values()}
    if any(len(pair) != 2 or not pair <= targets for pair in joins):
        raise ValueError("출시 매니페스트의 승인 병합 대상이 일치하지 않습니다.")
    def checked_ids(name):
        result = {}
        for key, ids in manifest.get(name, {}).items():
            if not re.fullmatch(r"[0-9a-f]{64}", key) or len(ids) != len(set(ids)) or not set(ids) <= members.keys():
                raise ValueError("출시 매니페스트의 질의 멤버가 일치하지 않습니다.")
            result[key] = frozenset(ids)
        return result

    matches = checked_ids("query_matches")
    exploration = checked_ids("exploration_members")
    claims = {}
    for key, entries in manifest.get("match_claims", {}).items():
        if set(entries) != matches.get(key):
            raise ValueError("출시 매니페스트의 일치 근거 멤버가 일치하지 않습니다.")
        claims[key] = {}
        for member_id, row in entries.items():
            claim = MatchClaim(row["tier"], tuple(row["path"]), tuple(row["tie_key"]), row["score"])
            if (type(row["path"]) is not list or type(row["tie_key"]) is not list
                    or claim.tier not in MATCH_TIERS or not claim.path
                    or any(type(part) is not str or not part for part in claim.path)
                    or type(claim.score) is not int
                    or claim.tie_key != stable_match_key(members[member_id])):
                raise ValueError("출시 매니페스트의 일치 등급·경로·동순위 키가 잘못되었습니다.")
            claims[key][member_id] = claim
    ties = {}
    for key, groups in manifest.get("rank_ties", {}).items():
        ids = [member_id for group in groups for member_id in group]
        if (any(len(group) < 2 for group in groups) or len(ids) != len(set(ids))
                or not set(ids) <= matches.get(key, ())):
            raise ValueError("출시 매니페스트의 동순위 멤버가 일치하지 않습니다.")
        ties[key] = tuple(map(tuple, groups))
    exact_support = manifest.get("supports_exact_lookup", True)
    if type(exact_support) is not bool or (exact and not exact_support):
        raise ValueError("출시 매니페스트의 정확 조회 지원 선언이 잘못되었습니다.")
    return ReleaseManifest(manifest["build_id"], members, tuple(dependencies), frozenset(exact), joins,
               exploration, digest, matches, ties, exact_support, claims)


def check_label_schema(labels):
    schema_valid = False
    invalid_rows = []
    try:
        from jsonschema import Draft202012Validator

        schema_data = RELEASE_SCHEMA.read_bytes()
        if sha256(schema_data).hexdigest() == RELEASE_SCHEMA_DIGEST:
            validator = Draft202012Validator(json.loads(schema_data), format_checker=Draft202012Validator.FORMAT_CHECKER)
            invalid_rows = [position for position, label in enumerate(labels, 1) if not validator.is_valid(label)]
            schema_valid = not invalid_rows
    except (ImportError, OSError):
        pass
    return schema_valid, invalid_rows


def read_labels(path):
    with path.open(encoding="utf-8") as source:
        return [json.loads(line) for line in source if line.strip()]
