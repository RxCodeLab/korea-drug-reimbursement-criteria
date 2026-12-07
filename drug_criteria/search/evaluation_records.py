from dataclasses import dataclass, field
from typing import Protocol


MATCH_TIERS = {"exact_code", "exact_title_alias", "whole_phrase", "related", "semantic"}
UNKNOWN_STATE = "해당일 확인 불가"


@dataclass(frozen=True)
class EvaluationCodeKey:
    issuer: str
    scheme: str
    level: str
    value: str
    target: tuple[str, str]


@dataclass(frozen=True)
class Evidence:
    authority: str
    attachment_sha256: str
    locator: object
    clause: str
    value: str
    branch: str | None = None
    member_sha256: str | None = None
    edition: str | None = None
    attachment_ordinal: int | None = None
    attachment: str | None = None
    archive_member: str | None = None
    physical_pages: tuple[int, ...] = ()
    source_clause: str | None = None
    public_url: str | None = None


@dataclass(frozen=True)
class Member:
    member_id: str
    subject_id: str
    series: str
    item_id: str
    revision_id: str | None
    state: str
    title: str
    valid_from: str | None
    valid_to: str | None
    evidence: tuple[Evidence, ...] = ()
    assignment_id: str | None = None
    document_type: str = "criterion"
    memberships: tuple[tuple[str, str, str | None, str | None], ...] = ()
    aliases: tuple[str, ...] = ()
    proof_keys: tuple[str, ...] = ()
    notice: str | None = None
    regime: str = "국민건강보험"
    projections: tuple[str, ...] = ("citation_targets",)
    billing: tuple[tuple[str, str], ...] = ()
    source_links: tuple[str, ...] = ()

    @property
    def target(self):
        return self.series, self.item_id


@dataclass(frozen=True)
class Group:
    representative: Member
    members: tuple[Member, ...]
    matching_member_ids: tuple[str, ...] = ()


@dataclass(frozen=True)
class ExactHit:
    code: EvaluationCodeKey
    member_id: str


@dataclass(frozen=True)
class ScopeStatus:
    dependency: str
    state: str
    proof_keys: tuple[str, ...] = ()


@dataclass(frozen=True)
class DependencyClaim:
    status: ScopeStatus
    regime: str
    projection: str
    series: str
    valid_from: str
    valid_to: str | None


@dataclass(frozen=True)
class EvidenceRef:
    member_id: str
    index: int
    public_url: str | None = None
    locator: object = None
    branch: str | None = None
    clause: str | None = None
    value: str | None = None
    physical_pages: tuple[int, ...] = ()
    source_clause: str | None = None


@dataclass(frozen=True)
class MemberRef:
    member_id: str
    revision: str
    evidence: tuple[EvidenceRef, ...] = ()
    links: tuple[str, ...] = ()
    billing: tuple[tuple[str, str], ...] = ()


@dataclass(frozen=True)
class MatchClaim:
    tier: str
    path: tuple[str, ...]
    tie_key: tuple[str, ...]
    score: int = 0


@dataclass(frozen=True)
class GroupRef:
    representative: str
    members: tuple[MemberRef, ...]
    match: MatchClaim | None = None


@dataclass(frozen=True)
class StatusRef:
    dependency: str
    state: str


@dataclass(frozen=True)
class CandidateResult:
    applicable: tuple[GroupRef, ...] = ()
    historical: tuple[GroupRef, ...] = ()
    exact: tuple[ExactHit, ...] = ()
    statuses: tuple[StatusRef, ...] = ()
    exploration: tuple[GroupRef, ...] | None = None


@dataclass(frozen=True)
class ReleaseManifest:
    build_id: str
    members: dict[str, Member]
    dependencies: tuple[DependencyClaim, ...] = ()
    exact_codes: frozenset[ExactHit] = frozenset()
    approved_joins: frozenset[frozenset[tuple[str, str]]] = frozenset()
    exploration_members: dict[str, frozenset[str]] = field(default_factory=dict)
    sha256: str | None = None
    query_matches: dict[str, frozenset[str]] = field(default_factory=dict)
    rank_ties: dict[str, tuple[tuple[str, ...], ...]] = field(default_factory=dict)
    supports_exact_lookup: bool = True
    match_claims: dict[str, dict[str, MatchClaim]] = field(default_factory=dict)


@dataclass(frozen=True)
class LegacyResult:
    applicable: tuple[Group, ...] = ()
    historical: tuple[Group, ...] = ()
    exact: tuple[ExactHit, ...] | None = ()
    statuses: tuple[ScopeStatus, ...] | None = ()
    exploration: tuple[Group, ...] | None = None
    document_count: int = 0
    legacy: bool = False


class SearchAdapter(Protocol):
    build_id: str

    def search(self, phrase: str, *, care_date: str, scope: dict) -> CandidateResult: ...


def member_revision(member):
    return member.revision_id or member.assignment_id


def stable_match_key(member):
    return (*member.target, member_revision(member), member.member_id)
