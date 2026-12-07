from dataclasses import replace
import os
from itertools import permutations
import json
from pathlib import Path

import pytest

from drug_criteria.cli import eval_search
from drug_criteria.search import evaluation as evaluator
from drug_criteria.search.evaluation import evaluate, query_digest, run
from drug_criteria.search.evaluation_inputs import RELEASE_SCHEMA, read_manifest
from drug_criteria.search.evaluation_legacy import LegacyAdapter
from drug_criteria.search.evaluation_records import (
    CandidateResult, EvaluationCodeKey, DependencyClaim, Evidence, EvidenceRef, ExactHit,
    Group, GroupRef, LegacyResult, MatchClaim, Member, MemberRef, ReleaseManifest, ScopeStatus, StatusRef,
)


DAY = "20200902"
TARGET = ("mohw_benefit", "mohw_benefit:a")
CODE = EvaluationCodeKey("mohw", "material", "product", "J0000001", TARGET)
PUBLIC_URL = "https://www.law.go.kr/admRulInfoP.do?admRulSeq=1"
SOURCE = dict(publisher="보건복지부", sha256="a" * 64, location={"ledger_locator": {"table": 1}}, url=PUBLIC_URL)
EVIDENCE = Evidence("mohw", "a" * 64, {"table": 1}, "1", "조건과 금액", "본행위", public_url=PUBLIC_URL)
MEMBER = Member("a", "subject-a", *TARGET, "a" * 16, "in_force", "예시 재료", "20200901", None,
                proof_keys=("proof-a",), evidence=(EVIDENCE,))


class FixtureAdapter:
    build_id = "fixture"
    supports_exact_lookup = True

    def __init__(self, response):
        self.response = response
        self.calls = []

    def search(self, phrase, *, care_date, scope):
        self.calls.append((phrase, care_date, scope))
        return refs(self.response) if type(self.response) is LegacyResult else self.response


def member_ref(member):
    return MemberRef(member.member_id, member.revision_id or member.assignment_id,
                     tuple(evaluator.rendered_evidence(member.member_id, i, evidence)
                           for i, evidence in enumerate(member.evidence)),
                     member.source_links, member.billing)


def match_claim(member):
    return MatchClaim("whole_phrase", ("title",), evaluator.stable_match_key(member))


def group_ref(group):
    return GroupRef(group.representative.member_id, tuple(map(member_ref, evaluator.group_members(group))),
                    match_claim(group.representative))


def refs(response):
    return CandidateResult(tuple(map(group_ref, response.applicable)), tuple(map(group_ref, response.historical)),
                           response.exact, tuple(StatusRef(status.dependency, status.state)
                                                 for status in response.statuses or ()),
                           None if response.exploration is None else tuple(map(group_ref, response.exploration)))


def group(member=MEMBER, *others):
    return Group(member, (member, *others), (member.member_id,))


def subject(member=MEMBER):
    return dict(series=member.series, item_id=member.item_id, title=member.title,
                revision_id=member.revision_id, date_state=member.state,
                valid_from=member.valid_from, valid_to=member.valid_to,
                clauses=[dict(path="1", branch="본행위", expected="조건과 금액", sources=[SOURCE])])


def frozen_label(query_id):
    return next(row for row in map(json.loads, RELEASE_SCHEMA.with_name("queries_v1.jsonl")
                                   .read_text().splitlines()) if row["query_id"] == query_id)


def frozen_member(target):
    identity = target.get("revision_id") or target["assignment_id"]
    bindings = tuple(Evidence(
        evaluator.AUTHORITIES[source["publisher"]], source["sha256"], source["location"]["ledger_locator"],
        clause["path"], clause["expected"], clause.get("branch"), source.get("archive_member_sha256"),
        source["edition"], source["attachment_ordinal"], source["attachment"], source.get("archive_member"),
        tuple(source["location"].get("physical_pages", ())), source["location"].get("clause_or_row"), source["url"])
        for clause in target["clauses"] for source in clause["sources"])
    return Member(identity, identity, target["series"], target["item_id"], target.get("revision_id"),
                  target["date_state"], target["title"], target["valid_from"], target["valid_to"], evidence=bindings,
                  proof_keys=("reviewed-label",), assignment_id=target.get("assignment_id"))


def label(intent, **changes):
    return dict(dict(query_id="A001", area="치료재료", care_date=DAY, verification="verified", query=CODE.value,
                     intent=intent, split="tuning", rank_mode="ordered", unknown="적용일 미확인",
                     expected_top_subjects=[subject()], allowed_related=[], forbidden=[], exact_codes=[vars(CODE)]),
                **changes)


def released(response, joins=(), q=None):
    members = {member.member_id: member
               for panel in (response.applicable, response.historical, response.exploration or ())
               for group in panel for member in (group.representative, *group.members)}
    dependencies = tuple(DependencyClaim(status, "국민건강보험", "citation_targets", TARGET[0], "20200901", None)
                         for status in response.statuses or ())
    digest = query_digest(q or label("name"))
    matching = frozenset(member_id for panel in (response.applicable, response.historical, response.exploration or ())
                         for group in panel for member_id in group.matching_member_ids)
    return ReleaseManifest("fixture", members, dependencies,
                           frozenset(ExactHit(CODE, member.member_id) for member in members.values()
                                     if member.target == CODE.target),
                           frozenset(frozenset(map(tuple, pair)) for pair in joins),
                           query_matches={digest: matching},
                           match_claims={digest: {member_id: match_claim(members[member_id]) for member_id in matching}})


def scored(label, **response):
    response = LegacyResult(**response)
    return evaluate(label, FixtureAdapter(response), manifest=released(response, label.get("allowed_group_members", ()), label))


def record(key=MEMBER.item_id, **changes):
    return dict(dict(series=MEMBER.series, key=key, title=MEMBER.title, body=f"본문 {CODE.value}",
                     effective_date="20200901", sequence="123:" + MEMBER.revision_id, notice_number="2020-1"), **changes)


def test_legacy_ties_use_subject_and_member_keys_for_every_permutation():
    records = [record(), record(title="예시 재료 나"), record("mohw_benefit:b")]
    outputs = [evaluate(label("name"), LegacyAdapter(order)) for order in permutations(records)]
    assert outputs.count(outputs[0]) == len(outputs)
    assert outputs[0]["legacy_lexical_mrr"] == outputs[0]["legacy_lexical_ndcg_at_10"] == 1


def test_exact_lookup_rejects_body_namespace_wrong_target_and_future_member():
    legacy = evaluate(label("exact_code"), LegacyAdapter([record()]))
    assert not legacy["exact_hit"]
    assert legacy["gates"]["code_retrieval"]["status"] == "unevaluable"
    for code in (replace(CODE, scheme="procedure"), replace(CODE, target=("mohw_benefit", "b"))):
        response = scored(label("exact_code"), applicable=(group(),), exact=(ExactHit(code, MEMBER.member_id),))
        assert response["gates"]["code_retrieval"]["failures"] == 1
    future = replace(MEMBER, valid_from="20200903")
    out = scored(label("exact_code"), applicable=(group(future),), exact=(ExactHit(CODE, future.member_id),))
    assert out["gates"]["wrong_revision"]["failures"] == 1
    assert not out["exact_hit"]


def test_exact_priority_measures_found_target_and_misses_separately():
    lexical = replace(MEMBER, member_id="b", subject_id="subject-b", item_id="b", title="다른 표현")
    exact = (ExactHit(CODE, MEMBER.member_id),)
    result = scored(label("exact_code"), applicable=(group(lexical), group()), exact=exact)
    assert result["exact_lookup_retrieved"] and not result["exact_hit"]
    assert result["gates"]["code_priority"]["failures"] == 1
    assert scored(label("exact_code"), applicable=(group(),), exact=exact)["exact_hit"]
    result = scored(label("exact_code"), applicable=(group(),))
    assert result["gates"]["code_priority"] == dict(opportunities=0, failures=None, status="unevaluable")
    assert result["gates"]["code_retrieval"]["failures"] == 1


def test_historical_and_applicable_panels_check_all_members_and_aliases():
    historical = replace(MEMBER, member_id="old", revision_id="b" * 16, state="prior_text_observed",
                         valid_from=None, valid_to="20200901")
    collision = replace(MEMBER, member_id="b", item_id="b", title="다른 이름", aliases=(MEMBER.title,))
    wrong_group = replace(collision, subject_id=MEMBER.subject_id)
    forbidden = [dict(series=MEMBER.series, item_id=MEMBER.item_id, revision_id=historical.revision_id)]
    query = label("name", forbidden=forbidden)
    legal = scored(query, applicable=(group(),), historical=(group(historical),))
    assert legal["gates"]["wrong_revision"]["failures"] == 0
    wrong = scored(query, applicable=(group(MEMBER, historical, wrong_group),))
    assert wrong["gates"]["wrong_revision"]["failures"] == 1
    assert wrong["gates"]["same_name_different_subject"]["failures"] == 1
    assert wrong["gates"]["unsupported_merge"]["failures"] is None
    allowed = label("name", allowed_group_members=[(TARGET, collision.target)],
                    allowed_related=[subject(wrong_group)])
    assert scored(allowed, applicable=(group(MEMBER, wrong_group),))["gates"]["unsupported_merge"]["failures"] == 0


def test_scoped_missing_present_and_dated_gap_including_absent_response():
    expected = {"자료 A": "미수록", "자료 B": "in_force", "자료 C": "해당일 확인 불가"}
    statuses = tuple(ScopeStatus(*entry, (f"status-{index}",)) for index, entry in enumerate(expected.items()))
    query = label("date_specific", expected_statuses=expected,
                  projected_assertions=[dict(type="member", target=subject())])
    result = scored(query, applicable=(group(),), statuses=statuses)
    assert result["gates"]["wrong_missing"] == dict(opportunities=3, failures=0, status="pass")
    assert result["gates"]["assertions"]["status"] == "pass"
    result = scored(query, statuses=(ScopeStatus("자료 B", "미수록"),))
    assert result["gates"]["wrong_missing"]["failures"] == 3
    assert result["gates"]["date_state"]["failures"] == result["gates"]["assertions"]["failures"] == 1
    undeclared = ScopeStatus("독립 응답", "미수록", ("checked",))
    assert scored(label("name"), statuses=(undeclared,))["gates"]["wrong_missing"]["failures"] == 1
    response = LegacyResult(statuses=(replace(undeclared, state="in_force"),))
    missing_claim = evaluate(label("name"), FixtureAdapter(response), manifest=ReleaseManifest("fixture", {}))
    assert missing_claim["gates"]["wrong_missing"]["failures"] == 1


def test_projected_status_assertion_also_declares_a_required_dependency():
    status = ScopeStatus("공식 자료", "미수록", ("status",))
    q = label("date_specific", projected_assertions=[dict(type="status", dependency=status.dependency,
                                                           state=status.state)])
    projected = LegacyResult(applicable=(group(),), statuses=(status,))
    manifest = released(projected, q=q)
    assert evaluate(q, FixtureAdapter(projected), manifest=manifest)["gates"]["wrong_missing"]["status"] == "pass"
    result = evaluate(q, FixtureAdapter(replace(projected, statuses=())), manifest=manifest)
    assert result["gates"]["wrong_missing"]["failures"] == 1
    assert result["gates"]["assertions"]["failures"] is None


def test_dated_representative_and_filters_on_one_matching_member():
    scope = {"filters": {"cancer": ["A", "B"], "line": "1차"}}
    old = replace(MEMBER, member_id="old", valid_to=DAY, memberships=(("cancer", "B", "20200901", DAY),))
    current = replace(MEMBER, memberships=(("line", "1차", "20200901", None),))
    query = label("name", scope=scope)
    adapter = FixtureAdapter(LegacyResult(applicable=(group(current),), historical=(group(old),)))
    result = evaluate(query, adapter, manifest=released(adapter.response, q=query))
    assert adapter.calls == [(CODE.value, DAY, scope)]
    assert result["gates"]["filters"]["failures"] == 2
    assert result["gates"]["date_state"]["failures"] == 0
    eligible = replace(current, memberships=(*current.memberships, ("cancer", "B", "20200901", None)))
    assert scored(query, applicable=(group(eligible),))["gates"]["filters"]["failures"] == 0
    bad_rep = Group(old, (old, eligible), (eligible.member_id,))
    assert scored(query, applicable=(bad_rep,))["gates"]["wrong_revision"]["failures"] == 1


@pytest.mark.parametrize("change", [dict(attachment_sha256="b" * 64), dict(authority="hira"), dict(locator={"table": 2}),
                                    dict(clause="2"), dict(value="다른 금액"), dict(branch="다른 행위")])
def test_evidence_rejects_conflicting_authority_hash_location_value_or_branch(change):
    query = label("related_billing")
    out = scored(query, applicable=(group(),))
    assert (out["evidence_hits"], out["evidence_total"]) == (1, 1)
    bad = replace(MEMBER, evidence=(replace(EVIDENCE, **change),))
    out = scored(query, applicable=(group(bad),))
    assert (out["evidence_hits"], out["evidence_total"]) == (0, 1)


def test_entry_point_parity_checks_build_order_revision_and_evidence():
    code = (ExactHit(CODE, MEMBER.member_id),)
    primary = FixtureAdapter(LegacyResult(applicable=(group(),), exact=code))
    secondary = FixtureAdapter(primary.response)
    query = label("exact_code")
    assert run([query], primary, peer=secondary, manifest=released(primary.response))["overall"]["gates"]["entry_point_parity"]["status"] == "pass"
    secondary.response = LegacyResult(applicable=(group(replace(MEMBER, evidence=())),), exact=code)
    assert run([query], primary, peer=secondary, manifest=released(primary.response))["overall"]["gates"]["entry_point_parity"]["status"] == "fail"
    secondary.build_id = "different"
    with pytest.raises(ValueError, match="동일한 게시 빌드"):
        run([query], primary, peer=secondary, manifest=released(primary.response))


def test_unverified_queries_remain_visible_without_weight():
    checked = label("name")
    unchecked = label("exact_code", verification="unverified", query_id="A002")
    result = run([checked, unchecked], LegacyAdapter([record()]), DAY)
    assert result["overall"]["verified"] == result["overall"]["unverified"] == 1
    assert result["overall"]["exact_hit"] == {"n": 0, "rate": None}
    assert result["queries"][1]["label_unknown"] == "적용일 미확인"


def test_exact_assignment_uses_assignment_identity_and_forbidden_panel():
    assignment = replace(MEMBER, revision_id=None, assignment_id="assignment-a")
    target = subject(assignment)
    target.pop("revision_id")
    target["assignment_id"] = assignment.assignment_id
    exact = (ExactHit(CODE, assignment.member_id),)
    query = label("exact_code", expected_top_subjects=[target])
    assert scored(query, applicable=(group(assignment),), exact=exact)["exact_hit"]
    forbidden = dict(series=TARGET[0], item_id=TARGET[1], assignment_id="assignment-b")
    other = replace(assignment, member_id="b", assignment_id="assignment-b")
    query["forbidden"] = [forbidden]
    legal = scored(query, applicable=(group(assignment),), historical=(group(other),), exact=exact)
    assert legal["exact_hit"] and legal["gates"]["wrong_revision"]["failures"] == 0
    wrong = scored(query, applicable=(group(assignment, other),), exact=exact)
    assert wrong["gates"]["wrong_revision"]["failures"] == 1


def test_conjunctive_filters_apply_to_matching_members_and_scope_applies_to_expansion():
    sibling = replace(MEMBER, member_id="sibling")
    scoped = replace(MEMBER, memberships=(("cancer", "B", DAY, None), ("line", "1차", DAY, None)))
    q = label("name", scope={"filters": {"cancer": "B", "line": "1차"}})
    accepted = scored(q, applicable=(group(scoped, sibling),))
    assert accepted["mrr"] == 1 and accepted["gates"]["filters"]["failures"] == 0
    denied = replace(sibling, projections=("ledger_research",))
    out = scored(q, applicable=(group(scoped, denied),))
    assert out["mrr"] == 0 and out["gates"]["scope"]["failures"] == 1
    assert out["gates"]["wrong_revision"]["failures"] == 0


@pytest.mark.parametrize("changes", [
    {"regime": "other"}, {"projections": ("ledger_research",)}, {"series": "other"},
    {"revision_id": "wrong"}, {"valid_to": DAY},
])
def test_rank_requires_display_and_each_matching_members_scope_and_date(changes):
    sibling = replace(MEMBER, member_id="sibling", **changes)
    response = Group(MEMBER, (MEMBER, sibling), (MEMBER.member_id, sibling.member_id))
    out = scored(label("name", scope={"regime": "국민건강보험", "source_series": [TARGET[0]],
                                      "projection": "citation_targets"}), applicable=(response,))
    assert out["mrr"] == out["ndcg_at_10"] == 0


@pytest.mark.parametrize("exact", [None, (), {"code": "wrong"}, (ExactHit(CODE, MEMBER.member_id), None)])
def test_candidate_counts_missing_or_malformed_exact_as_miss(exact):
    result = scored(label("exact_code"), applicable=(group(),), exact=exact)
    assert result["gates"]["code_retrieval"]["failures"] == 1
    assert result["gates"]["code_priority"]["opportunities"] == 0
    assert not result["exact_lookup_retrieved"]


def test_build_capability_and_authorized_exploration_are_reported_independently():
    second = replace(MEMBER, member_id="other", subject_id="other", item_id="other", title="다른 항목")
    response = LegacyResult(applicable=(group(),), exploration=(group(), group(second)))
    adapter = FixtureAdapter(response)
    adapter.supports_exact_lookup = False
    exact = label("exact_code")
    broad = label("name", rank_mode="relevance_sample", broad={"published_explorable_count": 2})
    adapter.response = replace(response, exploration=None)
    run_result = run([exact], adapter, manifest=replace(released(response), supports_exact_lookup=False))
    assert run_result["build_capabilities"] == {"exact_lookup": False}
    assert run_result["overall"]["exact_lookup"]["misses"] == 1
    assert run_result["overall"]["gates"]["code_retrieval"]["status"] == "unevaluable"
    adapter.response = response
    manifest = replace(released(response), exploration_members={query_digest(broad): frozenset({"a", "other"})})
    result = evaluate(broad, adapter, manifest=manifest)
    assert result["exhaustive_authorized_count"] == 2
    assert result["relevance_sample_size"] == 1
    assert result["gates"]["exhaustive_count"]["status"] == "pass"
    adapter.response = replace(response, exploration=(group(),))
    partial = evaluate(broad, adapter, manifest=manifest)
    assert partial["gates"]["scope"]["status"] == "fail"
    assert partial["gates"]["exhaustive_count"]["status"] == "unevaluable"
    no_count = dict(broad, broad={})
    assert evaluate(no_count, adapter, manifest=manifest)["gates"]["exhaustive_count"]["status"] == "unevaluable"


def test_support_requires_every_carried_binding_and_checks_physical_page():
    origin = dict(SOURCE, edition="old", attachment_ordinal=2,
                  location=dict(SOURCE["location"], physical_pages=[5], clause_or_row="가"))
    carry = dict(SOURCE, edition="new", attachment_ordinal=3, sha256="b" * 64,
                 location=dict(SOURCE["location"], physical_pages=[7], clause_or_row="나"))
    original = replace(EVIDENCE, edition="old", attachment_ordinal=2, physical_pages=(5,), source_clause="가")
    new = replace(EVIDENCE, edition="new", attachment_ordinal=3, attachment_sha256="b" * 64,
                  physical_pages=(7,), source_clause="나")
    expected = subject()
    expected["clauses"][0].update(sources=[origin, carry], source_alternatives=[[0, 1]])
    query = label("related_billing", expected_top_subjects=[expected])
    for evidence, hits in (((original,), 0), ((original, replace(new, physical_pages=(8,))), 0),
                           ((original, replace(new, source_clause="다")), 0), ((original, new), 1)):
        assert scored(query, applicable=(group(replace(MEMBER, evidence=evidence)),))["evidence_hits"] == hits
    expected["clauses"][0]["source_alternatives"] = [[0], [1]]
    assert scored(query, applicable=(group(replace(MEMBER, evidence=(new,))),))["evidence_hits"] == 1


def test_locked_witnesses_require_projected_status_and_history_group():
    old = replace(MEMBER, member_id="prior", item_id="prior", revision_id="c" * 16, valid_to=DAY)
    status = ScopeStatus("data", "미수록", ("proof-dependency",))
    response = LegacyResult(applicable=(group(),), historical=(group(MEMBER, old),), statuses=(status,))
    q = label("date_specific", split="locked_regression", witnesses=["approved_coil_join", "missing_dependency"],
              expected_statuses={"data":"미수록"}, allowed_group_members=[(MEMBER.target, old.target)],
              allowed_related=[subject(old)],
              projected_assertions=[dict(type="group", panel="history", targets=[MEMBER.target,old.target])])
    manifest = released(response, q["allowed_group_members"], q)
    success = run([q], FixtureAdapter(response), manifest=manifest)
    assert success["overall"]["gates"]["witness_coverage"]["failures"] == len(evaluator.WITNESSES) - 2
    bad = replace(response, historical=(), statuses=(replace(status, state="in_force"),))
    failure = run([q], FixtureAdapter(bad), manifest=manifest)
    assert failure["overall"]["gates"]["witness_coverage"]["failures"] == len(evaluator.WITNESSES)


def test_frozen_release_manifest_rejects_wrong_digest_and_undeclared_exact_binding(tmp_path):
    import json
    from dataclasses import asdict
    from hashlib import sha256

    path = tmp_path / "manifest.json"
    member = asdict(replace(MEMBER, evidence=()))
    path.write_text(json.dumps(dict(build_id="fixture", members=[member])), encoding="utf-8")
    digest = sha256(path.read_bytes()).hexdigest()
    with pytest.raises(ValueError, match="매니페스트 해시"):
        read_manifest(path, "0" * 64)
    manifest = read_manifest(path, digest)
    result = evaluate(label("exact_code"), FixtureAdapter(
        LegacyResult(applicable=(group(),), exact=(ExactHit(CODE, MEMBER.member_id),))), manifest=manifest)
    assert result["gates"]["code_retrieval"]["failures"] == 1


def test_nonmatching_sibling_can_invalidate_the_public_group():
    sibling = replace(MEMBER, member_id="hidden-until-expanded", projections=("ledger_research",))
    response = LegacyResult(applicable=(group(MEMBER, sibling),))
    candidate = FixtureAdapter(response)
    result = evaluate(label("name"), candidate, manifest=released(response))
    assert result["mrr"] == result["ndcg_at_10"] == 0
    assert result["gates"]["scope"]["failures"] == 1


def test_exact_lookup_checks_the_complete_namespace_set_and_surplus_hits():
    second = replace(MEMBER, member_id="second", subject_id="second", series="other", title="별도 분류")
    alternative = replace(CODE, scheme="procedure", target=second.target)
    first_hit, second_hit = ExactHit(CODE, MEMBER.member_id), ExactHit(alternative, second.member_id)
    full = LegacyResult(applicable=(group(), group(second)), exact=(first_hit, second_hit))
    manifest = replace(released(full), exact_codes=frozenset(full.exact))
    q = label("exact_code", exact_codes=[vars(CODE), vars(alternative)], expected_top_subjects=[subject(), subject(second)])
    assert evaluate(q, FixtureAdapter(full), manifest=manifest)["exact_hit"]
    invented = ExactHit(replace(CODE, scheme="unreviewed"), MEMBER.member_id)
    for exact in ((first_hit,), (*full.exact, invented), (*full.exact, first_hit)):
        candidate = FixtureAdapter(replace(full, exact=exact))
        result = evaluate(q, candidate, manifest=manifest)
        assert not result["exact_lookup_retrieved"]
        assert result["gates"]["code_retrieval"]["failures"] == 1
    q = label("exact_code")
    surplus = replace(full, exact=(first_hit, invented))
    assert not evaluate(q, FixtureAdapter(surplus), manifest=manifest)["exact_hit"]


def test_evidence_source_url_and_billing_must_be_bound_to_emitting_member(tmp_path):
    from dataclasses import asdict
    from hashlib import sha256

    billing = (("cable_fraction", "1/4"), ("rounding", "none"))
    valid = replace(MEMBER, billing=billing, source_links=(PUBLIC_URL,))
    other = replace(valid, member_id="other", item_id="other")
    q = label("related_billing", projected_assertions=[
        {"type": "billing", "target": subject(), "fields": {"cable_fraction": "1/4"}}])
    path = tmp_path / "manifest.json"
    path.write_text(json.dumps({"build_id": "fixture", "members": list(map(asdict, (valid, other))),
                                "query_matches": {query_digest(q): [valid.member_id]},
                                "match_claims": {query_digest(q): {valid.member_id: asdict(match_claim(valid))}}}))
    manifest = read_manifest(path, sha256(path.read_bytes()).hexdigest())
    success = evaluate(q, FixtureAdapter(LegacyResult(applicable=(group(valid),))), manifest=manifest)
    assert success["evidence_hits"] == 1
    assert success["gates"]["assertions"]["status"] == "pass"
    wrong_link = "https://www.law.go.kr/admRulInfoP.do?admRulSeq=2"
    valid_ref = member_ref(valid)
    for invalid in (replace(valid_ref, evidence=(EvidenceRef(other.member_id, 0),)),
                    replace(valid_ref, evidence=(EvidenceRef(valid.member_id, 99),)),
                    replace(valid_ref, links=(wrong_link,)),
                    replace(valid_ref, billing=("invented_field",))):
        candidate = CandidateResult(applicable=(GroupRef(valid.member_id, (invalid,)),))
        result = evaluate(q, FixtureAdapter(candidate), manifest=manifest)
        assert result["evidence_hits"] == 0 and result["gates"]["member_claims"]["status"] == "fail"
    unbound = replace(valid, evidence=(), billing=(), source_links=())
    conflicting = replace(manifest, members={valid.member_id: unbound, other.member_id: other})
    attack = evaluate(q, FixtureAdapter(LegacyResult(applicable=(group(valid),))), manifest=conflicting)
    assert attack["evidence_hits"] == 0 and attack["gates"]["assertions"]["status"] == "fail"
    assert attack["gates"]["member_claims"]["failures"] == 1


def test_expired_same_name_member_is_checked_in_its_history_panel():
    old = replace(MEMBER, member_id="old", item_id="old-subject", revision_id="b" * 16, valid_to=DAY)
    q = label("name", allowed_related=[subject(old)], forbidden=[subject(old)],
              allowed_group_members=[(MEMBER.target, old.target)],
              witnesses=["expired_homonym"],
              projected_assertions=[dict(type="member", panel="history", target=subject(old), expired=True)])
    valid = scored(q, applicable=(group(),), historical=(group(MEMBER, old),))
    assert valid["witnesses"]["expired_homonym"] and valid["mrr"] == 1
    bad = scored(q, applicable=(group(MEMBER, old),))
    assert not bad["witnesses"]["expired_homonym"] and bad["mrr"] == 0


def test_locked_public_labels_require_their_projected_panels():
    labels = {row["query_id"]: row for row in map(json.loads, (Path(__file__).parents[1] / "eval/queries_v1.jsonl").open())}

    def projected(target, subject_id=None):
        return Member(target["revision_id"], subject_id or target["item_id"], target["series"], target["item_id"],
                      target["revision_id"], target["date_state"], target["title"], target["valid_from"],
                      target["valid_to"], proof_keys=("fixture",))

    for query_id in ("A035", "A064", "A139"):
        q = labels[query_id]
        lead, = [projected(target, "coil" if query_id != "A139" else None) for target in q["expected_top_subjects"]]
        prior = [projected(target, "coil" if query_id != "A139" else None) for target in q["allowed_related"]]
        historical = tuple(map(group, [lead, *prior])) if query_id == "A139" else (group(lead, *prior),)
        response = LegacyResult(applicable=(group(lead),), historical=historical)
        manifest = released(response, q.get("allowed_group_members", ()), q)
        assert all(evaluate(q, FixtureAdapter(response), manifest=manifest)["witnesses"].values())
        assert not any(evaluate(q, FixtureAdapter(replace(response, historical=())), manifest=manifest)["witnesses"].values())

    q = labels["A136"]
    left, right = (group(projected(target)) for target in q["expected_top_subjects"])
    response = LegacyResult(applicable=(left,), historical=(left, right), exploration=(left, right))
    manifest = replace(released(response, q=q), exploration_members={
        query_digest(q): frozenset({left.representative.member_id, right.representative.member_id})})
    checked = replace(response, applicable=(left, right))
    result = evaluate(q, FixtureAdapter(checked), manifest=manifest)
    assert result["exhaustive_authorized_count"] == 2
    assert all(result["witnesses"].values())
    partial = replace(response, exploration=(left,))
    assert not evaluate(q, FixtureAdapter(partial), manifest=manifest)["witnesses"]["broad_exploration"]

    q = labels["A138"]
    target, = q["expected_top_subjects"]
    clause, = target["clauses"]
    source, = clause["sources"]
    proof = Evidence("mohw", source["sha256"], source["location"]["ledger_locator"], clause["path"],
                     clause["expected"], edition=source["edition"], attachment=source["attachment"],
                     attachment_ordinal=source["attachment_ordinal"],
                     physical_pages=tuple(source["location"]["physical_pages"]), public_url=source["url"])
    billing = next(rule["fields"] for rule in q["projected_assertions"] if rule["type"] == "billing")
    lead = replace(projected(target), evidence=(proof,), billing=tuple(billing.items()))
    lead = replace(lead, memberships=(("area", "치료재료", lead.valid_from, None),
                                      ("document_type", "criterion", lead.valid_from, None)))
    good = scored(q, applicable=(group(lead),))
    assert good["witnesses"]["filtered_compound"]
    wrong = scored(q, applicable=(group(replace(lead, memberships=lead.memberships[1:])),))
    assert not wrong["witnesses"]["filtered_compound"] and wrong["gates"]["filters"]["failures"] == 1


@pytest.mark.parametrize("probe", ["wrong-basis", "missing-billing", "wrong-url", "wrong-cell", "wrong-branch",
                                  "bool-page", "identifier-only"])
def test_a138_checks_rendered_claims_from_each_entry_point(probe):
    q = frozen_label("A138")
    billing = next(rule["fields"] for rule in q["projected_assertions"] if rule["type"] == "billing")
    member = frozen_member(q["expected_top_subjects"][0])
    member = replace(member, billing=tuple(billing.items()),
                     memberships=(("area", "치료재료", member.valid_from, None),
                                  ("document_type", "criterion", member.valid_from, None)))
    projected = LegacyResult(applicable=(group(member),))
    manifest = released(projected, q=q)
    good = refs(projected)
    displayed, = good.applicable
    claim, = displayed.members
    citation, = claim.evidence
    marker = "PRIVATE_RENDERED_CLAIM_SENTINEL"
    corrupted = {
        "wrong-basis": replace(claim, billing=tuple({**billing, "cable_price_basis": marker}.items())),
        "missing-billing": replace(claim, billing=(("cable_fraction", "1/4"),)),
        "wrong-url": replace(claim, evidence=(replace(citation, public_url=marker),)),
        "wrong-cell": replace(claim, evidence=(replace(citation, locator={"table": 9}),)),
        "wrong-branch": replace(claim, evidence=(replace(citation, branch=marker),)),
        "bool-page": replace(claim, evidence=(replace(citation, physical_pages=(True, 5)),)),
        "identifier-only": replace(claim, evidence=(EvidenceRef(claim.member_id, 0),)),
    }[probe]
    bad = replace(good, applicable=(replace(displayed, members=(corrupted,)),))
    control = evaluate(q, FixtureAdapter(good), FixtureAdapter(good), manifest=manifest)
    assert control["gates"]["entry_point_parity"]["status"] == "pass"
    for primary, peer in ((bad, good), (good, bad), (bad, bad)):
        result = evaluate(q, FixtureAdapter(primary), FixtureAdapter(peer), manifest=manifest)
        gate = "member_claims" if primary is bad else "entry_point_parity"
        assert result["gates"][gate]["status"] == "fail"
        assert not result["witnesses"]["filtered_compound"]
        assert marker not in json.dumps(result)


def test_expected_group_ranks_through_matching_sibling_with_either_permitted_representative():
    sibling = replace(MEMBER, member_id="sibling", item_id="sibling", title="승계 자료")
    q = label("name", expected_top_subjects=[subject(), subject(sibling)],
              allowed_group_members=[(TARGET, sibling.target)])
    ids = (MEMBER.member_id, sibling.member_id)
    for lead in (MEMBER, sibling):
        response = LegacyResult(applicable=(Group(lead, (MEMBER, sibling), ids),))
        manifest = released(response, q["allowed_group_members"], q)
        result = evaluate(q, FixtureAdapter(response), manifest=manifest)
        assert result["mrr"] == result["ndcg_at_10"] == 1
    q = dict(q, expected_top_subjects=[subject()], allowed_related=[subject(sibling)])
    response = LegacyResult(applicable=(Group(sibling, (sibling, MEMBER), ids),))
    manifest = released(response, q["allowed_group_members"], q)
    assert evaluate(q, FixtureAdapter(response), manifest=manifest)["mrr"] == 1
    unmatched = replace(manifest, query_matches={query_digest(q): frozenset({sibling.member_id})})
    assert evaluate(q, FixtureAdapter(response), manifest=unmatched)["mrr"] == 0


def test_semantic_rank_tie_checks_order_under_input_permutations_and_report_claims(red_team, monkeypatch):
    q, manifest, first, second, status, _, _ = red_team
    q = dict(q, intent="name")
    key = query_digest(q)
    ranked = tuple(replace(group, match=replace(group.match, tier="semantic", path=("approved_chunk",), score=19))
                   for group in (first, second))
    claims = {group.representative: group.match for group in ranked}
    response = None
    for order in permutations(ranked):
        ids = tuple(group.representative for group in order)
        m = replace(manifest, rank_ties={key: (ids,)}, match_claims={key: claims},
                    members={member_id: manifest.members[member_id] for member_id in ids})
        output = tuple(sorted(order, key=lambda group: group.match.tie_key))
        candidate = CandidateResult(applicable=output, statuses=(status,))
        assert response is None or response == candidate
        response = candidate
        result = evaluate(q, FixtureAdapter(candidate), FixtureAdapter(candidate), manifest=m)
        assert result["rank_tie_witnessed"] and result["mrr"] == 1
        assert result["gates"]["entry_point_parity"]["status"] == "pass"
    first, second = ranked
    for bad_match in (None, replace(first.match, tier="whole_phrase"),
                      replace(first.match, path=("invented",)), replace(first.match, tie_key=second.match.tie_key)):
        bad = replace(response, applicable=(replace(first, match=bad_match), second))
        result = evaluate(q, FixtureAdapter(bad), manifest=m)
        assert not result["rank_tie_witnessed"] and result["gates"]["scope"]["status"] == "fail"
    empty = replace(m, rank_ties={key: ()})
    result = evaluate(q, FixtureAdapter(response), manifest=empty)
    assert not result["rank_tie_declared"] and not result["rank_tie_witnessed"]
    monkeypatch.setattr(evaluator, "release_inventory", lambda _: {"ready": True, "invalid_rows": [], "sha256": "fixture"})
    good = run([q], FixtureAdapter(response), peer=FixtureAdapter(response), manifest=m)["overall"]
    unavailable = run([q], FixtureAdapter(response), peer=FixtureAdapter(response), manifest=empty)["overall"]
    assert good["verdict_type"] == "release" and good["gates"]["rank_tie"]["status"] == "pass"
    assert unavailable["verdict_type"] == "diagnostic" and unavailable["gates"]["rank_tie"]["status"] == "unevaluable"


def test_release_inventory_is_pinned_and_subset_can_never_pass(monkeypatch):
    labels = [json.loads(line) for line in (Path(__file__).parents[1] / "eval/queries_v1.jsonl").read_text().splitlines()]
    inventory = evaluator.release_inventory(labels)
    assert inventory["digest_matches"]
    subset = [row for row in labels if row.get("witnesses")]

    def perfect_projection(q, *args, **kwargs):
        return {**q, "gates": {name: evaluator.gate(1, 0) for name in evaluator.GATES},
                "witnesses": dict.fromkeys(q["witnesses"], True), "rank_tie_declared": True, "rank_tie_witnessed": True,
                "expected_subject_retrieved": True, "eligible_expected_subject_retrieved": True,
                "explicit_missing_state_returned": False}

    monkeypatch.setattr(evaluator, "evaluate", perfect_projection)
    result = run(subset, FixtureAdapter(LegacyResult()), manifest=ReleaseManifest("fixture", {}))
    assert all(gate["status"] == "pass" for gate in result["overall"]["gates"].values())
    assert result["overall"]["launch_verdict"] == "unevaluable"
    assert result["overall"]["verdict_type"] == "diagnostic"


def test_pinned_release_schema_and_inventory():
    if os.environ.get("MATERIAL_AUDIT_REQUIRED") == "1":
        __import__("jsonschema")
    else:
        pytest.importorskip("jsonschema", reason="출시 질의 스키마와 인벤토리 단언을 건너뜁니다 (requirements-audit.txt).")
    labels = [json.loads(line) for line in (Path(__file__).parents[1] / "eval/queries_v1.jsonl").read_text().splitlines()]
    inventory = evaluator.release_inventory(labels)
    assert inventory["schema_valid"]
    assert inventory["checks"]["split_disjoint"] and inventory["checks"]["minimum_verified"]
    assert inventory["checks"]["locked_area_intent_coverage"] and inventory["checks"]["locked_witnesses"]
    assert inventory["missing_mandatory_cases"] == {
        "tavi": ["A038", "A041"], "carboplatin": ["A006"],
    }
    changed = [dict(labels[0], query=labels[0]["query"] + " "), *labels[1:]]
    assert not evaluator.release_inventory(changed)["digest_matches"]
    invalid = [dict(labels[0], area="invalid"), *labels[1:]]
    assert not evaluator.release_inventory(invalid)["schema_valid"]


@pytest.fixture
def red_team():
    alternate = replace(MEMBER, member_id="same-subject", title="일치하지 않는 대표")
    second = replace(MEMBER, member_id="other", subject_id="other", item_id="other", title="둘째 제품")
    scoped_out = replace(MEMBER, member_id="private", projections=("ledger_research",))
    primary = replace(MEMBER, source_links=(PUBLIC_URL,), billing=(("fee", "1/4"),))
    good = group_ref(group(primary))
    second_ref = group_ref(group(second))
    q = label("related_billing", expected_statuses={"공식 의존 자료": "미수록"})
    key = query_digest(q)
    status, unrelated = StatusRef("공식 의존 자료", "미수록"), StatusRef("독립 자료", "미수록")
    claims = tuple(DependencyClaim(ScopeStatus(ref.dependency, ref.state, ("official-proof",)),
                                   "국민건강보험", "citation_targets", TARGET[0], "20200901", None)
                   for ref in (status, unrelated))
    hits = ExactHit(CODE, primary.member_id), ExactHit(CODE, alternate.member_id)
    manifest = ReleaseManifest(
        "fixture", {member.member_id: member for member in (primary, alternate, second, scoped_out)},
        claims, frozenset(hits), exploration_members={key: frozenset({primary.member_id, second.member_id})},
        sha256="a" * 64, query_matches={key: frozenset({primary.member_id, second.member_id})},
        rank_ties={key: ((primary.member_id, second.member_id),)},
        match_claims={key: {member.member_id: match_claim(member) for member in (primary, second, alternate)}},
    )
    return q, manifest, good, second_ref, status, unrelated, hits


@pytest.mark.parametrize("probe", ["eligible-unmatched", "different-member-same-subject", "reversed-tie", "omitted-tie-leader"])
def test_red_team_rank_credit(red_team, probe):
    q, manifest, good, second, _, _, _ = red_team
    q = dict(q, intent="name")
    alternate = group_ref(group(manifest.members["same-subject"]))
    if probe == "eligible-unmatched":
        manifest = replace(manifest, query_matches={query_digest(q): frozenset({"other"})}, rank_ties={})
        candidate = CandidateResult(applicable=(good,))
    elif probe == "different-member-same-subject":
        q = dict(q, broad={"published_explorable_count": 2})
        candidate = CandidateResult(applicable=(alternate,), exploration=(good, second))
    elif probe == "omitted-tie-leader":
        earlier = replace(manifest.members["other"], item_id="0")
        manifest = replace(manifest, members={**manifest.members, "other": earlier},
                           match_claims={query_digest(q): {**manifest.match_claims[query_digest(q)],
                                                          "other": match_claim(earlier)}})
        candidate = CandidateResult(applicable=(good,))
    else:
        candidate = CandidateResult(applicable=(second, good))
    adapter = FixtureAdapter(candidate)
    out = evaluate(q, adapter, peer=adapter, manifest=manifest)
    assert out["mrr"] == out["ndcg_at_10"] == 0
    assert out["gates"]["scope"]["failures"] == 1
    assert out.get("exhaustive_authorized_count") is None
    if probe == "reversed-tie":
        assert out["gates"]["entry_point_parity"]["status"] == "unevaluable"
        assert evaluate(q, FixtureAdapter(replace(candidate, applicable=(good, second))),
                        manifest=manifest)["mrr"] == 1


@pytest.mark.parametrize("probe", ["duplicate-key-different-member", "duplicate-key-same-member", "exact-member-not-first"])
def test_red_team_exact_hit(red_team, probe):
    q, manifest, good, second, _, _, hits = red_team
    q = dict(q, intent="exact_code")
    manifest = replace(manifest, query_matches={query_digest(q): frozenset({"a", "same-subject", "other"})})
    candidate = CandidateResult(applicable=(good, second), exact=hits)
    if probe == "duplicate-key-same-member":
        candidate = replace(candidate, exact=(hits[0], hits[0]))
    elif probe == "exact-member-not-first":
        candidate = replace(candidate, applicable=(second, good), exact=(hits[0],))
        manifest = replace(manifest, rank_ties={})
    result = evaluate(q, FixtureAdapter(candidate), manifest=manifest)
    assert not result["exact_hit"]
    assert result["exact_lookup_retrieved"] == (probe == "exact-member-not-first")


@pytest.mark.parametrize("probe", ["omitted", "invented-namespace", "wrong-dated-binding"])
def test_red_team_retrieval(red_team, probe):
    q, manifest, good, _, _, _, hits = red_team
    q = dict(q, intent="exact_code")
    hit = hits[0]
    if probe == "invented-namespace":
        hit = replace(hit, code=replace(CODE, scheme="other"))
    if probe == "wrong-dated-binding":
        member = replace(manifest.members[hit.member_id], valid_from="20200903")
        manifest = replace(manifest, members={**manifest.members, hit.member_id: member})
    candidate = CandidateResult(applicable=(good,), exact=() if probe == "omitted" else (hit,))
    result = evaluate(q, FixtureAdapter(candidate), manifest=manifest)
    assert not result["exact_lookup_retrieved"]
    assert result["gates"]["code_retrieval"]["failures"] == 1


@pytest.mark.parametrize("probe", ["omitted", "cross-member", "duplicate", "approved-index-wrong-clause"])
def test_red_team_evidence(red_team, probe):
    q, manifest, good, _, status, _, _ = red_team
    emitted = {
        "omitted": (), "cross-member": (EvidenceRef("other", 0),),
        "duplicate": (EvidenceRef("a", 0), EvidenceRef("a", 0)),
        "approved-index-wrong-clause": (evaluator.rendered_evidence("a", 1, replace(EVIDENCE, clause="2")),),
    }[probe]
    member = manifest.members["a"]
    member = replace(member, evidence=(*member.evidence, replace(EVIDENCE, clause="2")))
    manifest = replace(manifest, members={**manifest.members, "a": member})
    altered = replace(good, members=(replace(good.members[0], evidence=emitted),))
    result = evaluate(q, FixtureAdapter(CandidateResult(applicable=(altered,), statuses=(status,))), manifest=manifest)
    assert (result["evidence_hits"], result["evidence_total"]) == (0, 1)
    assert result["gates"]["member_claims"]["failures"] == 1


@pytest.mark.parametrize("probe", ["missing", "wrong-url", "surplus-url", "duplicate"])
def test_red_team_links(red_team, probe):
    q, manifest, good, _, status, _, _ = red_team
    wrong = "https://www.law.go.kr/admRulInfoP.do?admRulSeq=2"
    links = {"missing": (), "wrong-url": (wrong,), "surplus-url": (PUBLIC_URL, wrong),
             "duplicate": (PUBLIC_URL, PUBLIC_URL)}[probe]
    altered = replace(good, members=(replace(good.members[0], links=links),))
    result = evaluate(q, FixtureAdapter(CandidateResult(applicable=(altered,), statuses=(status,))), manifest=manifest)
    assert result["evidence_hits"] == 0
    assert result["gates"]["member_claims"]["failures"] == 1
    assert result["rejected_references"] == {"member_claims": 1}


@pytest.mark.parametrize("probe", ["unrelated-proved-negative", "missing", "false-positive", "false-negative", "duplicate"])
def test_red_team_statuses(red_team, probe):
    q, manifest, good, _, status, unrelated, _ = red_team
    if probe == "false-negative":
        q = dict(q, expected_statuses={status.dependency: "in_force"})
        claims = (replace(manifest.dependencies[0], status=ScopeStatus(status.dependency, "in_force", ("public",))),)
        manifest = replace(manifest, dependencies=claims)
    statuses = {"unrelated-proved-negative": (status, unrelated), "missing": (),
                "false-positive": (replace(status, state="in_force"),), "false-negative": (status,),
                "duplicate": (status, status)}[probe]
    result = evaluate(q, FixtureAdapter(CandidateResult(applicable=(good,), statuses=statuses)), manifest=manifest)
    assert result["gates"]["wrong_missing"]["failures"] == 1
    assert result["explicit_missing_state_returned"] == (probe == "unrelated-proved-negative")


@pytest.mark.parametrize("probe", ["missing-member", "same-subject-substitution", "duplicate-group", "omitted-panel"])
def test_red_team_exploration(red_team, probe):
    q, manifest, good, second, status, _, _ = red_team
    q = dict(q, intent="name", broad={"published_explorable_count": 2, "expected_targets": [TARGET, ("mohw_benefit", "other")]})
    alternate = group_ref(group(manifest.members["same-subject"]))
    panels = {"missing-member": (good,), "same-subject-substitution": (alternate, second),
              "duplicate-group": (good, good, second), "omitted-panel": None}
    result = evaluate(q, FixtureAdapter(CandidateResult(applicable=(good,), exploration=panels[probe],
                                                       statuses=(status,))), manifest=manifest)
    assert result["exhaustive_authorized_count"] is None
    category = "exhaustive_count" if probe == "omitted-panel" else "scope"
    assert result["gates"][category]["failures"] == 1


@pytest.mark.parametrize("probe", ["subset", "mutated-inventory", "agreeing-invalid-adapters"])
def test_red_team_release_verdict(red_team, probe, monkeypatch):
    q, manifest, good, _, status, _, _ = red_team
    labels = [q]
    if probe == "mutated-inventory":
        labels = [json.loads(line) for line in RELEASE_SCHEMA.with_name("queries_v1.jsonl").read_text().splitlines()]
        labels[0]["query"] += " changed"
    if probe == "agreeing-invalid-adapters":
        monkeypatch.setattr(evaluator, "release_inventory", lambda _: {"ready": True, "invalid_rows": [], "sha256": "fixture"})
    candidate = CandidateResult(applicable=(good,), statuses=(status,))
    if probe == "agreeing-invalid-adapters":
        candidate = replace(candidate, applicable=(replace(good, members=(replace(good.members[0], links=()),)),))
    adapter = FixtureAdapter(candidate)
    result = run(labels, adapter, peer=FixtureAdapter(candidate), manifest=manifest)["overall"]
    assert result["launch_verdict"] == "unevaluable"
    if probe == "agreeing-invalid-adapters":
        assert result["gates"]["member_claims"]["status"] == "fail"


@pytest.mark.parametrize("defect,category", [("out-of-projection", "scope"), ("wrong-revision", "wrong_revision")])
def test_expanded_and_exploration_errors_count_once_per_query(red_team, defect, category):
    q, manifest, good, second, status, _, _ = red_team
    q = dict(q, intent="name", broad={"published_explorable_count": 2})
    sibling = member_ref(manifest.members["private"]) if category == "scope" else replace(
        member_ref(manifest.members["same-subject"]), revision="wrong")
    expanded = replace(good, members=(*good.members, sibling))
    candidate = CandidateResult(applicable=(expanded,), exploration=(expanded, second), statuses=(status,))
    result = evaluate(q, FixtureAdapter(candidate), manifest=manifest)
    assert result["rejected_references"] == {category: 1}
    assert sum(gate["failures"] or 0 for gate in result["gates"].values()) == 1


@pytest.mark.parametrize("verified", ["verified", "unverified"])
def test_reports_do_not_serialize_rejected_values_in_any_candidate_field(red_team, verified):
    q, manifest, good, second, status, _, hits = red_team
    q = dict(q, verification=verified, intent="name", scope={"filters": {"area": ["재료"]}},
             broad={"published_explorable_count": 2})
    marker = "RESTRICTED_" + "EVALUATOR_SENTINEL"
    base = good.members[0]
    refs = (replace(base, revision=marker), replace(base, links=(marker,)),
            replace(base, evidence=(EvidenceRef(marker, 0),)), replace(base, billing=(marker,)))
    raw = replace(MEMBER, member_id=marker, subject_id=marker, series=marker, item_id=marker,
                  revision_id=marker, notice=marker, valid_from=marker, title=marker)
    candidates = [
        CandidateResult(applicable=(GroupRef(marker, (MemberRef(marker, marker),)),),
                        historical=(GroupRef(marker, (MemberRef(marker, marker),)),),
                        exploration=(GroupRef(marker, (MemberRef(marker, marker),)),),
                        exact=(replace(hits[0], member_id=marker, code=EvaluationCodeKey(marker, marker, marker, marker, (marker, marker))),),
                        statuses=(StatusRef(marker, marker), replace(status, state=marker))),
        *(CandidateResult(applicable=(replace(good, members=(ref,)),)) for ref in refs),
        CandidateResult(applicable=(Group(raw, (raw,), (marker,)),)),
        {"applicable": {"matching_member_ids": [marker], "series": marker, "notice": marker}},
    ]
    key = query_digest(q)
    approved = replace(manifest.members["a"], memberships=(("area", "재료", DAY, None),))
    manifest = replace(manifest, query_matches={key: frozenset({"a", "other"})},
                       members={**manifest.members, "a": approved}, exploration_members={key: frozenset({"a", "other"})})

    class MutatingAdapter(FixtureAdapter):
        def search(self, phrase, *, care_date, scope):
            scope["filters"]["area"].append(marker)
            return self.response

    for candidate in candidates:
        result = run([q], MutatingAdapter(candidate), manifest=manifest)
        assert marker not in json.dumps(result, ensure_ascii=False)
        assert result["queries"][0]["rejected_references"]


def test_checked_multi_key_label_with_two_namespaces_and_two_keys_in_one_group():
    q = frozen_label("A140")
    members = {member.target: member for member in map(frozen_member, q["expected_top_subjects"])}
    hits = tuple(ExactHit(key, members[key.target].member_id)
                 for key in sorted(evaluator.labelled_codes(q), key=lambda key: (key.scheme, key.value)))
    assert {hit.code.scheme for hit in hits} == {"procedure", "selective_benefit"}
    assert len(hits) == 3 and len({hit.member_id for hit in hits}) == 2
    full = LegacyResult(applicable=tuple(map(group, members.values())), exact=hits)
    manifest = replace(released(full, q=q), exact_codes=frozenset(hits))
    out = evaluate(q, FixtureAdapter(full), manifest=manifest)
    assert out["exact_hit"] and out["gates"]["assertions"]["status"] == "pass"
    for index, hit in enumerate(hits):
        for false_hits in (hits[:index] + hits[index + 1:], (*hits, hit),
                           (*hits[:index], replace(hit, code=replace(hit.code, scheme="drug_price")), *hits[index + 1:])):
            false = evaluate(q, FixtureAdapter(replace(full, exact=false_hits)), manifest=manifest)
            assert not false["exact_lookup_retrieved"]
            assert false["gates"]["code_retrieval"]["failures"] == 1
    one_displayed = evaluate(q, FixtureAdapter(replace(full, applicable=full.applicable[:1])), manifest=manifest)
    assert one_displayed["exact_lookup_retrieved"] and not one_displayed["exact_hit"]
    assert one_displayed["gates"]["code_priority"]["failures"] == 1
    rejected = GroupRef("PRIVATE_SCOPE_SENTINEL", (MemberRef("PRIVATE_SCOPE_SENTINEL", "bad"),))
    displaced = CandidateResult(applicable=(rejected, *map(group_ref, full.applicable)), exact=hits)
    out = evaluate(q, FixtureAdapter(displaced), manifest=manifest)
    assert out["exact_lookup_retrieved"] and not out["exact_hit"]
    assert out["gates"]["code_priority"] == evaluator.gate(1, 1)
    assert out["gates"]["scope"]["failures"] == 1
    assert "PRIVATE_SCOPE_SENTINEL" not in json.dumps(out)
