from dataclasses import dataclass
from datetime import date, timedelta
import re


@dataclass(frozen=True)
class SourceLocator:
    edition: str
    ordinal: int
    digest: str
    table: int
    rows: tuple[int, int]
    cells: tuple[tuple[int, int], ...]
    side: str

    def checked(self):
        return (self.edition.isdecimal() and self.ordinal > 0
                and re.fullmatch(r"[0-9a-f]{64}", self.digest) is not None
                and self.table >= 0 and 0 <= self.rows[0] <= self.rows[1]
                and bool(self.cells)
                and all(self.rows[0] <= row <= self.rows[1] and column >= 0
                        for row, column in self.cells)
                and self.side in {"old", "new"})


@dataclass(frozen=True)
class CriterionFact:
    title: str
    scope: str
    domain: str
    body_digest: str
    date: str
    locator: SourceLocator


def compare_succession(prior, observation, revised, *, reviewed_scope, instruction_checked):
    if not all(fact.locator.checked() and fact.title and fact.scope and fact.body_digest
               for fact in (prior, observation, revised)):
        return "dated_conflict"
    if reviewed_scope == "distinct":
        return "distinct"
    if (reviewed_scope != "same" or not instruction_checked or not prior.date or not revised.date
            or prior.date >= revised.date or observation.date != revised.date
            or prior.domain == revised.domain or observation.domain != revised.domain
            or (prior.title, prior.scope, prior.body_digest) !=
               (observation.title, observation.scope, observation.body_digest)
            or revised.scope != prior.scope
            or (prior.locator.side, observation.locator.side, revised.locator.side) != ("new", "old", "new")
            or prior.locator.edition == revised.locator.edition
            or (observation.locator.edition, observation.locator.ordinal, observation.locator.digest,
                observation.locator.table) != (revised.locator.edition, revised.locator.ordinal,
                                               revised.locator.digest, revised.locator.table)
            or observation.locator.rows != revised.locator.rows
            or set(observation.locator.cells) & set(revised.locator.cells)):
        return "dated_conflict"
    return "succession"


def succession_acceptance(boundary, prior, revised, observation, paths):
    previous_day = (date.fromisoformat(boundary) - timedelta(days=1)).strftime("%Y%m%d")
    expected = {previous_day: prior["revision_id"], boundary: revised["revision_id"]}
    members = (dict(prior, valid_to=boundary), revised, observation)
    if len({row["revision_id"] for row in members}) != len(members) or set(paths) != {row["revision_id"] for row in members}:
        raise ValueError("승계의 이력 링크가 누락되었습니다.")
    if len(set(paths.values())) != len(members) or any(not path for path in paths.values()):
        raise ValueError("승계의 이력 링크를 구분할 수 없습니다.")
    for day, revision in expected.items():
        applicable = [row["revision_id"] for row in members if row["status"] == "in_force" and row["valid_from"]
                      and row["valid_from"] <= day and (row["valid_to"] is None or day < row["valid_to"])]
        if applicable != [revision]:
            raise ValueError("승계 경계 양쪽에서 적용 개정을 하나씩 확인해야 합니다.")
    return {"old_end_exclusive": boundary, "new_start_inclusive": boundary,
            "corroborating_observation": observation["revision_id"], "checks": expected, "historical_paths": paths}
