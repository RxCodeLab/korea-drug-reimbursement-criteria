from collections import Counter, defaultdict
from copy import deepcopy
from dataclasses import replace
from hashlib import sha256
from itertools import combinations
import json
from math import log2
from statistics import mean

from drug_criteria.contracts.coverage_dates import parse_date
from drug_criteria.search.evaluation_inputs import check_label_schema, read_labels, read_manifest
from drug_criteria.search.evaluation_legacy import LegacyAdapter
from drug_criteria.search.evaluation_records import (
    UNKNOWN_STATE, CandidateResult, EvaluationCodeKey, EvidenceRef, ExactHit, Group,
    GroupRef, MatchClaim, MemberRef, StatusRef, member_revision, stable_match_key,
)
from drug_criteria.search.local import normalize_search_text
from drug_criteria.storage.search_records import read_published_indexes


RANK_INTENTS = {"name", "alias", "clinical_phrase"}
GATES = ("wrong_revision", "same_name_different_subject", "unsupported_merge", "wrong_missing",
         "code_priority", "code_retrieval", "date_state", "filters", "scope", "assertions",
         "witness_coverage", "exhaustive_count", "entry_point_parity", "member_claims")
WITNESSES = frozenset({"missing_dependency", "present_dependency", "dated_gap", "known_homonym",
                       "forbidden_join", "approved_coil_join", "filtered_compound",
                       "expired_homonym", "coil_before_move", "broad_exploration"})
MISSING_STATE = "미수록"
APPROVED_STATES = {"in_force", "snapshot"}
AUTHORITIES = {"보건복지부": "mohw", "건강보험심사평가원": "hira"}
RELEASE_LABEL_DIGEST = "1c1c0b9047a49847cfe2c58e7a55009c8950fe96cf21f12c850d0ac7e1256ec8"
RELEASE_AREAS = {"약제", "치료재료", "행위", "본인부담·제도", "심평원 기준"}
RELEASE_INTENTS = RANK_INTENTS | {"exact_code", "related_billing", "date_specific"}
MANDATORY_CASES = {
    "corn_removal": {"A033", "A034", "A045", "A047", "A048"},
    "seeg": {"A065", "A073", "A074"},
    "tavi": {"A031", "A032", "A038", "A041", "A043", "A044", "A046", "A140"},
    "coil": {"A035", "A064"},
    "carboplatin": {"A006", "A012"},
    "selective_benefit_and_special_registration": {"A103", "A104", "A105"},
    "product_strength_and_ingredient": {"A007", "A009", "A014", "A015"},
}


def subject_label(subject):
    return subject["series"], subject["item_id"]


def rank_scores(hits, expected, mode):
    grades = {
        subject_label(subject): len(expected) - position if mode == "ordered" else 1
        for position, subject in enumerate(expected)
    }
    remaining = grades.copy()
    gains = [remaining.pop(hit, 0) for hit in hits]
    return rank_metrics(gains, grades.values())


def rank_metrics(gains, ideal):
    reciprocal_rank = next((1 / i for i, gain in enumerate(gains, 1) if gain), 0.0)

    def dcg(values):
        return sum((2 ** grade - 1) / log2(i + 2) for i, grade in enumerate(values[:10]))

    return reciprocal_rank, dcg(gains) / dcg(sorted(ideal, reverse=True))


def covers(start, end, day):
    return start is not None and start <= day and (end is None or day < end)


def applicable(member, day):
    return (member.state in APPROVED_STATES and bool(member.proof_keys)
            and covers(member.valid_from, member.valid_to, day))


def label_revision(target):
    return target.get("revision_id") or target.get("assignment_id")


def revision_matches(member, target):
    return (member.revision_id or member.assignment_id) == label_revision(target)


def evidence_source_matches(evidence, source):
    location = source.get("location", {})
    locator = location.get("ledger_locator")
    authority = source.get("publisher")
    return ("/ebooksc/" not in source.get("url", "")
            and evidence.authority and (not authority or evidence.authority == AUTHORITIES[authority])
            and evidence.attachment_sha256 and (not source.get("sha256") or evidence.attachment_sha256 == source["sha256"])
            and evidence.locator and (locator is None or evidence.locator == locator)
            and (not source.get("edition") or evidence.edition == source["edition"])
            and (not source.get("attachment") or evidence.attachment == source["attachment"])
            and (not source.get("attachment_ordinal") or evidence.attachment_ordinal == source["attachment_ordinal"])
            and (not source.get("archive_member") or evidence.archive_member == source["archive_member"])
            and (not source.get("archive_member_sha256") or evidence.member_sha256 == source["archive_member_sha256"])
            and (not source.get("url") or evidence.public_url == source["url"])
            and set(location.get("physical_pages", ())) <= set(evidence.physical_pages)
            and (not location.get("clause_or_row") or evidence.source_clause == location["clause_or_row"]))


def evidence_matches(bindings, clause):
    relevant = [evidence for evidence in bindings if evidence.clause == clause["path"]
                and evidence.branch == clause.get("branch")
                and normalize_search_text(evidence.value) == normalize_search_text(clause["expected"])]
    sources = clause["sources"]
    alternatives = clause.get("source_alternatives", [[0]] if len(sources) == 1 else [])
    if not alternatives or any(not spans or any(type(index) is not int or not 0 <= index < len(sources)
                                               for index in spans) for spans in alternatives):
        raise ValueError("필수 근거의 원문 범위 위치가 잘못되었습니다.")
    return any(all(any(evidence_source_matches(evidence, source) for evidence in relevant)
                   for source in (sources[index] for index in spans)) for spans in alternatives)


def group_members(group):
    if group.representative in group.members:
        return group.members
    return (group.representative, *group.members)


def member_filters_match(member, filters, day):
    return all(any(key == axis and value in values and covers(start, end, day)
                   for key, value, start, end in member.memberships)
               for axis, values in filters.items())


def search_label(adapter, label):
    return adapter.search(label["query"], care_date=label["care_date"], scope=deepcopy(label.get("scope", {})))


def in_scope(member, scope):
    return (member.regime == scope.get("regime", "국민건강보험")
            and scope.get("projection", "citation_targets") in member.projections
            and member.series in scope.get("source_series", (member.series,)))


def target_matches(member, target, day):
    return (member.target == subject_label(target) and revision_matches(member, target)
            and member.state == target["date_state"]
            and (member.state not in APPROVED_STATES or covers(target["valid_from"], target["valid_to"], day)))


def history_matches_date(member, day):
    if member.state == "prior_text_observed" and member.valid_from is None:
        return member.valid_to is not None and day < member.valid_to
    return covers(member.valid_from, member.valid_to, day)


def query_digest(label):
    value = [label["query"], label["care_date"], label.get("scope", {})]
    return sha256(json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def evaluate_assertion(assertion, current, history, day):
    mode = assertion["type"]
    panels = {"applicable": current, "history": history}
    groups = panels[assertion.get("panel", "applicable")]
    if mode in {"group", "separate_groups"}:
        targets = {tuple(target) for target in assertion["targets"]}
        sets = [{member.target for member in group_members(group)} for group in groups]
        if mode == "group":
            return any(targets <= members for members in sets)
        return targets <= set().union(*sets) and all(len(targets & members) <= 1 for members in sets)
    target = assertion["target"]
    matches = [member for group in groups for member in group_members(group)
               if (mode == "member" or member.member_id in group.matching_member_ids)
               and member.target == subject_label(target) and revision_matches(member, target)]
    if mode == "member":
        if assertion.get("expired"):
            matches = [member for member in matches if member.valid_to is not None and member.valid_to <= day]
        return bool(matches) == assertion.get("present", True)
    if mode == "billing":
        return any(assertion["fields"].items() <= dict(member.billing).items() for member in matches)
    return any(all(evidence_matches(member.evidence, clause) for clause in assertion["clauses"])
               for member in matches)


def evaluate_legacy_response(label, adapter, peer=None):
    response = search_label(adapter, label)
    leads = [group.representative for group in response.applicable]
    day = label["care_date"]
    scope = label.get("scope", {})
    expected = label["expected_top_subjects"]
    targets = expected + label["allowed_related"]
    known = defaultdict(list)
    for target in targets:
        known[subject_label(target)].append(target)
    observed = [member for group in response.applicable for member in group_members(group)]
    historical = [member for group in response.historical for member in group_members(group)]
    result = {
        "query_id": label["query_id"], "area": label["area"], "intent": label["intent"],
        "split": label["split"], "care_date": day, "verification": label["verification"],
        "declared_scope": scope, "criterion_count": len(leads), "document_count": response.document_count,
        "leading_results": [
            {"series": member.series, "item_id": member.item_id, "effective_date": member.valid_from,
             "notice": member.notice, "member_id": member.member_id, "subject_relevant": member.target in known}
            for member in leads[:10]
        ],
    }
    if label["verification"] != "verified":
        result.update(label_unknown=label["unknown"], unknown_reported=(
            any(member.state == UNKNOWN_STATE for member in (*observed, *historical))
            or any(status.state == UNKNOWN_STATE for status in response.statuses or ())
        ))
    checks = defaultdict(list)
    if peer is not None:
        checks["entry_point_parity"].append(response == search_label(peer, label))
    names = {normalize_search_text(target["title"]) for target in expected}
    expected_keys = {subject_label(target) for target in expected}
    unconfirmed = 0

    def forbidden(member):
        return any(subject_label(target) == member.target and (
            not label_revision(target) or revision_matches(member, target)
            or (not (member.revision_id or member.assignment_id) and any(
                evidence_source_matches(evidence, source)
                for evidence in member.evidence for source in target.get("sources", ())))
        ) for target in label["forbidden"])

    for member in leads:
        matching = known[member.target]
        names_match = any(normalize_search_text(value) in names for value in (member.title, *member.aliases))
        if names_match:
            checks["same_name_different_subject"].append(bool(matching))
        if forbidden(member) or (matching and not covers(member.valid_from, member.valid_to, day)):
            checks["wrong_revision"].append(False)
        elif any(target["date_state"] in APPROVED_STATES for target in matching):
            if member.revision_id:
                checks["wrong_revision"].append(any(revision_matches(member, target)
                    and covers(target["valid_from"], target["valid_to"], day) for target in matching))
            else:
                unconfirmed += 1
    if label["intent"] in RANK_INTENTS and expected:
        result["legacy_lexical_mrr"], result["legacy_lexical_ndcg_at_10"] = rank_scores(
            [member.target for member in leads], expected, label["rank_mode"])
    if label["rank_mode"] == "relevance_sample" or "broad" in label:
        result.update(exhaustive_authorized_count=None, relevance_sample_size=len(expected))
    result["undeclared_matching_members"] = []
    result["unconfirmed_leading_revisions"] = unconfirmed
    result["expected_subject_retrieved"] = any(lead.target in expected_keys for lead in leads)
    result["eligible_expected_subject_retrieved"] = False
    result["explicit_missing_state_returned"] = False
    if label["intent"] == "exact_code" and labelled_codes(label):
        result.update(exact_hit=False, exact_labelled=True, exact_lookup_retrieved=False)
    if label["intent"] == "related_billing":
        result["evidence_total"] = len(required_evidence(expected))
        result["evidence_hits"] = 0
    result["witnesses"] = {}
    result["gates"] = {name: gate(len(checks[name]), checks[name].count(False)) for name in GATES}
    return result


def labelled_codes(label):
    scope = label.get("scope", {})
    day = label["care_date"]
    targets = {subject_label(target) for target in label["expected_top_subjects"]
               if target["date_state"] in APPROVED_STATES and covers(target["valid_from"], target["valid_to"], day)}
    return {EvaluationCodeKey(key["issuer"], key["scheme"], key["level"], key["value"], tuple(key["target"]))
            for key in label.get("exact_codes", ()) if tuple(key["target"]) in targets
            and key["target"][0] in scope.get("source_series", (key["target"][0],))}


def rendered_evidence(member_id, index, evidence):
    return EvidenceRef(member_id, index, evidence.public_url, evidence.locator, evidence.branch,
                       evidence.clause, evidence.value, evidence.physical_pages, evidence.source_clause)


def evidence_claim_matches(ref, member):
    approved = member.evidence[ref.index]
    if not approved.public_url or ref != rendered_evidence(member.member_id, ref.index, approved):
        return False
    try:
        return (json.dumps(ref.locator, sort_keys=True) == json.dumps(approved.locator, sort_keys=True)
                and type(ref.physical_pages) is tuple and all(type(page) is int for page in ref.physical_pages))
    except (TypeError, ValueError):
        return False


def required_evidence(targets):
    required = defaultdict(list)
    for target in targets:
        for clause in target["clauses"]:
            required[subject_label(target), label_revision(target),
                     clause.get("evidence_id", clause["path"]), clause.get("branch")].append(clause)
    return required


def leading_member(member, known):
    return {"series": member.series, "item_id": member.item_id, "effective_date": member.valid_from,
            "notice": member.notice, "member_id": member.member_id, "subject_relevant": member.target in known}


class CandidateEvaluation:
    def __init__(self, label, manifest):
        self.label = label
        self.manifest = manifest
        self.day = label["care_date"]
        self.scope = label.get("scope", {})
        self.expected = label["expected_top_subjects"]
        self.known = defaultdict(list)
        for target in self.expected + label["allowed_related"]:
            self.known[subject_label(target)].append(target)
        self.names = {normalize_search_text(target["title"]) for target in self.expected}
        self.filters = {axis: [values] if isinstance(values, str) else values
                        for axis, values in self.scope.get("filters", {}).items()}
        digest = query_digest(label)
        self.discovery = manifest.exploration_members.get(digest)
        self.matches = manifest.query_matches.get(digest, frozenset())
        self.match_claims = manifest.match_claims.get(digest, {})
        self.ties = manifest.rank_ties.get(digest, ())
        self.checks = defaultdict(dict)
        self.rejected = {}
        self.tie_witnessed = False

    def check(self, category, key, valid):
        checks = self.checks[category]
        checks[key] = checks.get(key, True) and valid

    def reject(self, key, category):
        if key not in self.rejected:
            self.rejected[key] = category
            self.check(category, key, False)
        return self.rejected[key]

    def date_valid(self, member):
        known = self.known.get(member.target, ())
        forbidden = any(subject_label(target) == member.target and (
            not label_revision(target) or revision_matches(member, target)
            or (not member_revision(member) and any(
                evidence_source_matches(evidence, source)
                for evidence in member.evidence for source in target.get("sources", ())))
        ) for target in self.label["forbidden"])
        return (applicable(member, self.day) and not forbidden
                and (not known or any(target_matches(member, target, self.day) for target in known)))

    def resolve(self, ref, *, history, matching, required):
        if type(ref) is not MemberRef or type(ref.member_id) is not str:
            return None, self.reject(("shape", "member"), "scope")
        member = self.manifest.members.get(ref.member_id)
        key = ("history_member" if history else "member", ref.member_id)
        if member is None or not member.proof_keys or not in_scope(member, self.scope):
            return None, self.reject(("member_scope", ref.member_id), "scope")
        self.check("scope", ("member_scope", ref.member_id), True)
        dated = (history_matches_date(member, self.day) or
                 (member.valid_to is not None and member.valid_to <= self.day)) if history else self.date_valid(member)
        date_gate = "date_state" if history else "wrong_revision"
        if (not member_revision(member) or type(ref.revision) is not str
                or ref.revision != member_revision(member) or not dated):
            return None, self.reject(key, date_gate)
        self.check(date_gate, key, True)
        if required and member.member_id not in matching:
            return None, self.reject(("query_match", member.member_id), "scope")
        if self.filters and member.member_id in matching:
            if not member_filters_match(member, self.filters, self.day):
                return None, self.reject(("filter", member.member_id), "filters")
            self.check("filters", ("filter", member.member_id), True)
        if member.target not in self.known and any(
                normalize_search_text(value) in self.names for value in (member.title, *member.aliases)):
            return None, self.reject(("homonym", member.member_id), "same_name_different_subject")
        if any(normalize_search_text(value) in self.names for value in (member.title, *member.aliases)):
            self.check("same_name_different_subject", ("homonym", member.member_id), True)

        evidence = ref.evidence
        if not (type(evidence) is tuple and all(
            type(item) is EvidenceRef and type(item.member_id) is str and item.member_id == member.member_id
            and type(item.index) is int
            and 0 <= item.index < len(member.evidence) and evidence_claim_matches(item, member)
            for item in evidence
        ) and len(evidence) == len({item.index for item in evidence})):
            return None, self.reject(("evidence", member.member_id), "member_claims")
        if not (type(ref.links) is tuple and all(type(link) is str for link in ref.links)
                and Counter(ref.links) == Counter(member.source_links)):
            return None, self.reject(("links", member.member_id), "member_claims")
        if not (type(ref.billing) is tuple and all(
            type(pair) is tuple and len(pair) == 2 and all(type(value) is str for value in pair)
            for pair in ref.billing
        ) and Counter(ref.billing) == Counter(member.billing)):
            return None, self.reject(("billing", member.member_id), "member_claims")
        if evidence or member.source_links or ref.billing:
            self.check("member_claims", ("claims", member.member_id), True)
        return replace(member, evidence=tuple(member.evidence[item.index] for item in evidence),
                       billing=ref.billing), None

    def groups(self, groups, panel):
        if type(groups) is not tuple:
            return [(None, self.reject(("shape", panel), "scope"))]
        history = panel == "history"
        matching = self.matches if self.discovery is None or history else self.matches & self.discovery
        leaders = Counter(group.representative for group in groups
                          if type(group) is GroupRef and type(group.representative) is str)
        subjects = Counter()
        for member_id, count in leaders.items():
            member = self.manifest.members.get(member_id)
            if member is not None and in_scope(member, self.scope):
                subjects[member.subject_id] += count
        resolved = []
        for index, group in enumerate(groups):
            invalid = ("shape", panel, index)
            if not (type(group) is GroupRef and type(group.representative) is str and type(group.members) is tuple
                    and all(type(ref) is MemberRef and type(ref.member_id) is str for ref in group.members)):
                resolved.append((None, self.reject(invalid, "scope")))
                continue
            ids = [ref.member_id for ref in group.members]
            lead_ref = self.manifest.members.get(group.representative)
            if (group.representative not in ids or len(ids) != len(set(ids)) or leaders[group.representative] > 1
                    or (lead_ref is not None and subjects[lead_ref.subject_id] > 1)):
                key = ("group", lead_ref.subject_id if lead_ref is not None else group.representative)
                resolved.append((None, self.reject(key, "scope")))
                continue
            claims = [self.resolve(ref, history=history, matching=matching,
                                   required=ref.member_id == group.representative) for ref in group.members]
            failed = next((error for _, error in claims if error), None)
            if failed:
                resolved.append((None, failed))
                continue
            members = tuple(member for member, _ in claims)
            lead = next(member for member in members if member.member_id == group.representative)
            if (type(group.match) is not MatchClaim or type(group.match.score) is not int
                    or group.match != self.match_claims.get(lead.member_id)):
                resolved.append((None, self.reject(("match_claim", lead.member_id), "scope")))
                continue
            if len(members) > 1:
                key = ("join", frozenset(member.member_id for member in members))
                joined = (all(member.subject_id == lead.subject_id for member in members)
                          and all(frozenset(pair) in self.manifest.approved_joins
                                  for pair in combinations({member.target for member in members}, 2)))
                if not joined:
                    resolved.append((None, self.reject(key, "unsupported_merge")))
                    continue
                self.check("unsupported_merge", key, True)
            ids = tuple(member.member_id for member in members if member.member_id in matching)
            resolved.append((Group(lead, members, ids), None))
        rank_history = self.label.get("expected_date_state") == "prior_text_observed"
        if panel == ("history" if rank_history else "applicable") and self.label["intent"] in RANK_INTENTS:
            for tie in self.ties:
                expected = self.tie_subjects(tie, rank_history)
                if not expected:
                    self.reject(("invalid_tie", panel), "scope")
                    continue
                positions = [(index, group)
                             for index, (group, _) in enumerate(resolved)
                             if group is not None and group.representative.subject_id in expected]
                ids = [group.representative.subject_id for _, group in positions]
                if ids != list(expected)[:len(ids)] or any(
                        expected[group.representative.subject_id] not in group.matching_member_ids for _, group in positions):
                    category = self.reject(("tie", frozenset(tie)), "scope")
                    for index, _ in positions:
                        resolved[index] = (None, category)
                elif len(ids) == len(expected):
                    self.tie_witnessed = True
        return resolved

    def rank_eligible(self, member, history):
        return (member.member_id in self.matches
                and (history or self.discovery is None or member.member_id in self.discovery)
                and member.proof_keys and in_scope(member, self.scope)
                and member_filters_match(member, self.filters, self.day)
                and (history_matches_date(member, self.day) if history else self.date_valid(member)))

    def tie_subjects(self, tie, history):
        entries = [(self.manifest.members[member_id], self.match_claims[member_id]) for member_id in tie
                   if member_id in self.manifest.members and member_id in self.match_claims]
        if (len(tie) < 2 or len(entries) != len(tie)
                or len({member.subject_id for member, _ in entries}) != len(tie)
                or len({(claim.tier, claim.score, member.state, member.valid_from)
                        for member, claim in entries}) != 1
                or not all(self.rank_eligible(member, history) for member, _ in entries)):
            return {}
        return {member.subject_id: member.member_id
                for member, _ in sorted(entries, key=lambda entry: entry[1].tie_key)}

    def rank_scores(self, panel, history):
        indexed = defaultdict(set)
        for member_id in self.matches:
            member = self.manifest.members.get(member_id)
            if member is not None and self.rank_eligible(member, history):
                indexed[member.target, member_revision(member), member.state].add(member.subject_id)
        labels = {}
        ideal = {}
        for position, target in enumerate(self.expected):
            key = subject_label(target), label_revision(target), target["date_state"]
            groups = indexed[key]
            group_id = next(iter(groups)) if len(groups) == 1 else None
            grade = len(self.expected) - position if self.label["rank_mode"] == "ordered" else 1
            labels[key] = (group_id, grade, target)
            canonical = group_id if group_id is not None else key
            ideal[canonical] = max(ideal.get(canonical, 0), grade)
        gains = []
        for group, _ in panel:
            credit = 0
            if group:
                for member in group.members:
                    key = member.target, member_revision(member), member.state
                    group_id, grade, target = labels.get(key, (None, 0, None))
                    if (group_id == group.representative.subject_id and member.member_id in group.matching_member_ids
                            and target_matches(member, target, self.day) and self.rank_eligible(member, history)):
                        credit = max(credit, grade)
            gains.append(credit)
        return rank_metrics(gains, ideal.values())

    def statuses(self, refs):
        required = defaultdict(set)
        for dependency, state in self.label.get("expected_statuses", {}).items():
            required[dependency].add(state)
        for assertion in self.label.get("projected_assertions", ()):
            if assertion["type"] == "status":
                required[assertion["dependency"]].add(assertion["state"])
        emitted = defaultdict(list)
        if type(refs) is not tuple:
            self.reject(("status", "shape"), "wrong_missing")
            return {}
        for ref in refs:
            if (type(ref) is not StatusRef or type(ref.dependency) is not str or type(ref.state) is not str):
                self.reject(("status", "shape"), "wrong_missing")
                continue
            emitted[ref.dependency].append(ref.state)
        proved = {}
        for dependency in required.keys() | emitted.keys():
            states = {claim.status.state for claim in self.manifest.dependencies
                      if claim.status.dependency == dependency and claim.status.proof_keys
                      and covers(claim.valid_from, claim.valid_to, self.day)
                      and claim.regime == self.scope.get("regime", "국민건강보험")
                      and claim.projection == self.scope.get("projection", "citation_targets")
                      and claim.series in self.scope.get("source_series", (claim.series,))}
            expected = required.get(dependency, set())
            key = ("dependency", dependency)
            values = emitted[dependency]
            if len(values) != 1 or states != expected or set(values) != expected:
                self.reject(key, "wrong_missing")
            else:
                self.check("wrong_missing", key, True)
                proved[dependency] = values
        return proved

    def exact(self, refs, display, *, positions_known):
        label = self.label
        codes = labelled_codes(label) if label["intent"] == "exact_code" else set()
        supported = self.manifest.supports_exact_lookup
        exact_ids = set()
        submitted = Counter()
        valid = type(refs) is tuple
        if valid:
            for hit in refs:
                if not (type(hit) is ExactHit and type(hit.member_id) is str and type(hit.code) is EvaluationCodeKey
                        and type(hit.code.target) is tuple and all(type(value) is str for value in
                        (hit.code.issuer, hit.code.scheme, hit.code.level, hit.code.value, *hit.code.target))
                        and hit.code in codes and hit in self.manifest.exact_codes and hit.member_id in self.matches
                        and (member := self.manifest.members.get(hit.member_id)) is not None
                        and member.target == hit.code.target and in_scope(member, self.scope)
                        and self.date_valid(member) and member_filters_match(member, self.filters, self.day)
                        and any(target_matches(member, target, self.day) for target in self.expected)):
                    valid = False
                    continue
                submitted[hit.code] += 1
                exact_ids.add(hit.member_id)
        retrieved = bool(supported and codes and valid and submitted == Counter(codes))
        if (supported and codes) or refs != ():
            self.check("code_retrieval", "query", retrieved)
        if not codes:
            return {}
        priority = False
        if retrieved:
            shown = {member_id for group, _ in display if group
                     for member_id in group.matching_member_ids if member_id in exact_ids}
            exact_groups = {group.representative.subject_id for group, _ in display
                            if group and exact_ids.intersection(group.matching_member_ids)}
            leading = {group.representative.subject_id for group, _ in display[:len(exact_groups)]
                       if group and group.representative.member_id in exact_ids}
            priority = shown == exact_ids and leading == exact_groups
            if positions_known:
                self.check("code_priority", "query", priority)
        return dict(exact_hit=retrieved and priority, exact_labelled=True, exact_lookup_retrieved=retrieved)

    def explore(self, refs, displayed):
        if refs is None:
            return None
        before = len(self.rejected)
        groups = self.groups(refs, "exploration")
        if len(self.rejected) != before or any(not group for group, _ in groups):
            return None
        members = {member.member_id: member for group, _ in groups for member in group.members
                   if member.member_id in group.matching_member_ids}
        expected = self.label.get("broad", {}).get("expected_targets")
        if (self.discovery is None or members.keys() != self.discovery or not displayed <= members.keys()
                or (expected is not None and {member.target for member in members.values()} != set(map(tuple, expected)))):
            self.reject(("exploration", "members"), "scope")
            return None
        self.check("scope", ("exploration", "members"), True)
        return len(groups)

    def adjudicate(self, response, peer):
        label = self.label
        checks = self.checks
        invalid_response = type(response) is not CandidateResult
        if invalid_response:
            category = self.reject(("shape", "response"), "scope")
            response = CandidateResult()
        display = [(None, category)] if invalid_response else self.groups(response.applicable, "applicable")
        history = [(None, category)] if invalid_response else self.groups(response.historical, "history")
        current_groups = [group for group, _ in display if group]
        historical_groups = [group for group, _ in history if group]
        matches = {member.member_id: member for group in current_groups for member in group.members
                   if member.member_id in group.matching_member_ids}
        statuses = self.statuses(response.statuses)
        result = {name: label[name] for name in ("query_id", "area", "intent", "split", "care_date", "verification")}
        result.update(declared_scope=self.scope, criterion_count=len(display), document_count=sum(
            group.representative.document_type == "document" for group in current_groups),
            leading_results=[dict(leading_member(group.representative, self.known), eligible=True) if group
                             else {"rejected": True, "category": category, "eligible": False}
                             for group, category in display[:10]],
            expected_subject_retrieved=any(member.target == subject_label(target)
                                           for member in matches.values() for target in self.expected),
            explicit_missing_state_returned=any(values == [MISSING_STATE] for values in statuses.values()))
        result["eligible_expected_subject_retrieved"] = result["expected_subject_retrieved"]
        if label["verification"] != "verified":
            result.update(label_unknown=label["unknown"], unknown_reported=(
                any(member.state == UNKNOWN_STATE for group in (*current_groups, *historical_groups)
                    for member in group.members) or any(values == [UNKNOWN_STATE] for values in statuses.values())))
        for index, target in enumerate(self.expected):
            is_current = target["date_state"] in APPROVED_STATES
            panel = display if is_current else history
            candidates = matches.values() if is_current else (
                member for group in historical_groups for member in group.members if history_matches_date(member, self.day))
            valid = any(target_matches(member, target, self.day) for member in candidates)
            if valid or (label["intent"] != "exact_code" and not any(error for _, error in panel)):
                self.check("date_state", ("expected", index), valid)
        for index, assertion in enumerate(label.get("projected_assertions", ())):
            if assertion["type"] == "status":
                continue
            valid = evaluate_assertion(assertion, current_groups, historical_groups, self.day)
            panel = history if assertion.get("panel") == "history" else display
            if valid or assertion["type"] == "billing" or not any(error for _, error in panel):
                self.check("assertions", index, valid)
        if (requirement := label.get("history")) is not None and not any(error for _, error in history):
            members = [member for group in historical_groups for member in group.members]
            references = {(subject_label(target), label_revision(target)) for target in requirement["references"]}
            observed = {(member.target, member_revision(member)) for member in members}
            self.check("assertions", "history", references <= observed
                       and len({member.target for member in members}) == requirement["total_items"]
                       and len({member.target for member in members if self.date_valid(member)})
                       == requirement["items_with_date_active_revision"])
        if label["intent"] in RANK_INTENTS and self.expected:
            past = label.get("expected_date_state") == "prior_text_observed"
            result["mrr"], result["ndcg_at_10"] = self.rank_scores(history if past else display, past)
            result["rank_tie_declared"] = any(self.tie_subjects(tie, past) for tie in self.ties)
            result["rank_tie_witnessed"] = self.tie_witnessed
        result.update(self.exact(response.exact, display, positions_known=type(response.applicable) is tuple))

        if label["intent"] == "related_billing":
            shown = defaultdict(list)
            for member in matches.values():
                shown[member.target, member_revision(member)].append(member)
            hits = []
            for index, ((target, revision, _, _), clauses) in enumerate(required_evidence(self.expected).items()):
                candidates = shown[target, revision]
                valid = any(evidence_matches(member.evidence, clause) for member in candidates for clause in clauses)
                hits.append(valid)
                if candidates:
                    self.check("member_claims", ("required_evidence", index), valid)
            result.update(evidence_hits=sum(hits), evidence_total=len(hits))

        broad = label["rank_mode"] == "relevance_sample" or "broad" in label
        before = len(self.rejected)
        count = self.explore(response.exploration, matches.keys())
        if broad:
            expected_count = label.get("broad", {}).get("published_explorable_count")
            if any(error for _, error in display):
                count = None
            elif expected_count is not None and len(self.rejected) == before:
                self.check("exhaustive_count", "query", count == expected_count)
            result.update(exhaustive_authorized_count=count, relevance_sample_size=len(self.expected))

        witness_gates = {
            "missing_dependency": ("wrong_missing",), "present_dependency": ("wrong_missing",),
            "dated_gap": ("wrong_missing",), "known_homonym": ("assertions",),
            "forbidden_join": ("assertions",), "approved_coil_join": ("assertions", "date_state"),
            "filtered_compound": ("filters", "date_state", "assertions"),
            "expired_homonym": ("assertions", "date_state"),
            "coil_before_move": ("assertions", "date_state"),
            "broad_exploration": ("exhaustive_count",),
        }
        clean = all(all(values.values()) for values in checks.values())
        if not invalid_response and peer is not None and clean:
            peer_response = search_label(peer, label)
            peer_result = CandidateEvaluation(label, self.manifest).adjudicate(peer_response, None)
            self.check("entry_point_parity", "query", peer.build_id == self.manifest.build_id
                       and peer_response == response
                       and all(not gate["failures"] for gate in peer_result["gates"].values()))
            clean = self.checks["entry_point_parity"]["query"]
        result["witnesses"] = {
            witness: clean and all(checks[name] for name in witness_gates[witness])
            for witness in label.get("witnesses", ())
        }
        if invalid_response:
            checks = {"scope": self.checks["scope"]}
        result["rejected_references"] = dict(sorted(Counter(self.rejected.values()).items()))
        result["gates"] = {}
        for name in GATES:
            values = checks.get(name, {})
            result["gates"][name] = gate(len(values), sum(not valid for valid in values.values()))
        return result


def evaluate(label, adapter, peer=None, *, manifest=None):
    if isinstance(adapter, LegacyAdapter):
        return evaluate_legacy_response(label, adapter, peer)
    if manifest is None or manifest.build_id != adapter.build_id:
        raise ValueError("후보 평가에는 같은 빌드의 검증된 출시 매니페스트가 필요합니다.")
    return CandidateEvaluation(label, manifest).adjudicate(search_label(adapter, label), peer)


def gate(opportunities, failures):
    return {"opportunities": opportunities, "failures": failures if opportunities else None,
            "status": "unevaluable" if not opportunities else "fail" if failures else "pass"}


def summarize(rows, *, require_witnesses=False, release=False, candidate=False):
    scored = [row for row in rows if row["verification"] == "verified"]
    metrics = {}
    for key in ("exact_hit", "mrr", "ndcg_at_10", "legacy_lexical_mrr", "legacy_lexical_ndcg_at_10"):
        values = [row[key] for row in scored if key in row]
        metrics[key] = {"n": len(values), "rate": mean(values) if values else None}
    evidence_hits = sum(row.get("evidence_hits", 0) for row in scored)
    evidence_total = sum(row.get("evidence_total", 0) for row in scored)
    gates = {name: gate(sum(row["gates"][name]["opportunities"] for row in scored),
                        sum(row["gates"][name]["failures"] or 0 for row in scored)) for name in GATES}
    witness_coverage = {}
    for witness in sorted(WITNESSES):
        values = [row["witnesses"][witness] for row in scored
                  if row["split"] == "locked_regression" and witness in row["witnesses"]]
        witness_coverage[witness] = gate(len(values), values.count(False))
    if require_witnesses:
        gates["witness_coverage"] = gate(len(WITNESSES), sum(row["status"] != "pass" for row in witness_coverage.values()))
        declared_tie = any(row.get("rank_tie_declared") for row in scored)
        witnessed_tie = any(row.get("rank_tie_witnessed") for row in scored)
        gates["rank_tie"] = gate(int(declared_tie), int(declared_tie and not witnessed_tie))
    outcomes = {value["status"] for value in gates.values()}
    verdict = "fail" if "fail" in outcomes else "unevaluable" if "unevaluable" in outcomes else "pass"
    labelled = sum(row.get("exact_labelled", False) for row in scored)
    retrieved = sum(row.get("exact_lookup_retrieved", False) for row in scored)
    diagnostics = {}
    if candidate:
        rejections = Counter()
        for row in rows:
            rejections.update(row.get("rejected_references", {}))
        diagnostics["rejected_references"] = dict(sorted(rejections.items()))
    else:
        diagnostics["unconfirmed_leading_revisions"] = sum(row["unconfirmed_leading_revisions"] for row in scored)
    return {
        "queries": len(rows), "verified": len(scored), "unverified": len(rows) - len(scored),
        **metrics, "evidence_hits": evidence_hits, "evidence_total": evidence_total,
        "required_evidence_rate": evidence_hits / evidence_total if evidence_total else None,
        "exact_lookup": {"labelled": labelled, "hits": retrieved, "misses": labelled - retrieved,
                         "priority": gates["code_priority"]},
        "gates": gates, "launch_verdict": verdict if release else "unevaluable",
        "verdict_type": "release" if release else "diagnostic", "witness_coverage": witness_coverage,
        **diagnostics,
        "expected_subject_retrieved": sum(row["expected_subject_retrieved"] for row in scored),
        "eligible_expected_subject_retrieved": sum(row["eligible_expected_subject_retrieved"] for row in scored),
        "explicit_missing_states_returned": sum(row["explicit_missing_state_returned"] for row in scored),
    }


def inventory_digest(labels):
    return sha256(json.dumps(labels, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode()).hexdigest()


def label_sources(label):
    yield from label.get("witness_sources", ())
    for target in (*label["expected_top_subjects"], *label["allowed_related"], *label["forbidden"]):
        yield from target.get("sources", ())
        for clause in target.get("clauses", ()):
            yield from clause["sources"]
    for assertion in label.get("projected_assertions", ()):
        for clause in assertion.get("clauses", ()):
            yield from clause["sources"]


def release_inventory(labels):
    digest = inventory_digest(labels)
    schema_valid, invalid_rows = check_label_schema(labels)
    result = {"sha256": digest, "digest_matches": digest == RELEASE_LABEL_DIGEST, "schema_valid": schema_valid,
              "invalid_rows": invalid_rows}
    if not schema_valid:
        return {**result, "ready": False}
    subjects = defaultdict(set)
    editions = defaultdict(set)
    ids = set()
    verified_ids = set()
    coverage = defaultdict(set)
    locked = {}
    for label in labels:
        split = label["split"]
        key = label["query_id"]
        ids.add(key)
        subjects[split].update(subject_label(target) for target in
                               (*label["expected_top_subjects"], *label["allowed_related"], *label["forbidden"]))
        editions[split].update((source["publisher"], source["notice_no"], source["edition"])
                               for source in label_sources(label))
        if label["verification"] == "verified":
            verified_ids.add(key)
            coverage[split].add((label["area"], label["intent"]))
            if split == "locked_regression":
                locked[key] = label
    mandatory = {case: sorted(keys - locked.keys()) for case, keys in MANDATORY_CASES.items()}
    if "A006" in locked and locked["A006"].get("broad", {}).get("published_explorable_count") is None:
        mandatory["carboplatin"] = ["A006"]
    tuning, regression = "tuning", "locked_regression"
    cells = {(area, intent) for area in RELEASE_AREAS for intent in RELEASE_INTENTS}
    checks = {"unique_ids": len(ids) == len(labels),
              "split_disjoint": not (subjects[tuning] & subjects[regression]
                                     or editions[tuning] & editions[regression]),
              "minimum_verified": len(verified_ids) >= 120,
              "locked_area_intent_coverage": coverage[regression] == cells,
              "tuning_area_intent_coverage": coverage[tuning] == cells,
              "mandatory_cases": not any(mandatory.values()),
              "locked_witnesses": {name for label in locked.values() for name in label.get("witnesses", ())} == WITNESSES}
    return {**result, "checks": checks, "missing_mandatory_cases": {key: ids for key, ids in mandatory.items() if ids},
            "ready": result["digest_matches"] and all(checks.values())}


def run(labels, adapter, care_date=None, *, peer=None, manifest=None):
    if care_date:
        parse_date(care_date)
    if peer is not None and peer.build_id != adapter.build_id:
        raise ValueError("동일한 게시 빌드의 응답이 필요합니다.")
    candidate = not isinstance(adapter, LegacyAdapter)
    labels = list(labels)
    inventory = release_inventory(labels) if candidate else None
    invalid_rows = set(inventory["invalid_rows"]) if inventory else set()
    rows = []
    cells = defaultdict(list)
    for position, label in enumerate(labels, 1):
        if position in invalid_rows and (not isinstance(label, dict) or "schema_version" in label):
            continue
        parse_date(label["care_date"])
        if care_date and label["care_date"] != care_date:
            continue
        result = evaluate(label, adapter, peer, manifest=manifest)
        rows.append(result)
        cells[label["area"], label["intent"]].append(result)
    if not rows and not invalid_rows:
        raise ValueError("지정한 진료일에 평가 질의가 없습니다.")
    require_witnesses = candidate and care_date is None
    declared = candidate and inventory["ready"] and manifest and any(
        row.get("rank_tie_declared") and row["verification"] == "verified" for row in rows
    ) and all(
        query_digest(label) in manifest.query_matches
        and manifest.match_claims.get(query_digest(label), {}).keys() == manifest.query_matches[query_digest(label)]
        for label in labels if label["verification"] == "verified"
    )
    overall = summarize(rows, require_witnesses=require_witnesses, candidate=candidate,
                        release=bool(require_witnesses and inventory["ready"] and manifest and manifest.sha256 and declared))
    return {
        **({"release_inventory": inventory} if candidate else {}),
        "labels_sha256": inventory["sha256"] if candidate else inventory_digest(labels),
        "build_capabilities": {"exact_lookup": manifest.supports_exact_lookup if candidate else False},
        "overall": overall,
        "materials": summarize([row for row in rows if row["area"] == "치료재료"], candidate=candidate),
        "by_area_intent": [
            {"area": area, "intent": intent, **summarize(group, candidate=candidate)}
            for (area, intent), group in sorted(cells.items())
        ],
        "by_split": {split: summarize([row for row in rows if row["split"] == split],
                                      require_witnesses=require_witnesses and split == "locked_regression",
                                      candidate=candidate)
                     for split in sorted({row["split"] for row in rows})},
        "queries": rows,
    }


def evaluate_site(site, queries, care_date, manifest_path, manifest_sha256, *, adapter_factory=None, peer_factory=None):
    manifest = None
    if adapter_factory is not None:
        if manifest_path is None or not manifest_sha256:
            raise ValueError("후보 평가에는 출시 매니페스트와 검토 해시가 필요합니다.")
        manifest = read_manifest(manifest_path, manifest_sha256)
        adapter = adapter_factory(site)
        inputs = {"build_id": manifest.build_id, "manifest_sha256": manifest.sha256}
    else:
        if manifest_path is not None or manifest_sha256:
            raise ValueError("후보 검색 어댑터가 구성되지 않았습니다.")
        published = read_published_indexes(site)
        if published is None:
            raise ValueError("지정한 경로의 게시 색인을 읽을 수 없습니다.")
        inputs = {"index_sha256": published[1]}
        adapter = LegacyAdapter(published[0], json.dumps(published[1], sort_keys=True))
    labels = read_labels(queries)
    peer = peer_factory(site) if peer_factory is not None else None
    result = run(labels, adapter, care_date, peer=peer, manifest=manifest)
    return {**inputs, **result}
