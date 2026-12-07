import json
import re

from drug_criteria.search.evaluation_records import Group, LegacyResult, Member, UNKNOWN_STATE
from drug_criteria.search.local import group_criteria, query, search_phrase


def subject_key(row):
    key = row.get("item_id") or row["key"]
    series = row.get("series")
    if not series and re.match(r"^\[[^]]+\]", key):
        series = "mohw_drug"
    if series in {"hira_onc", "hira_guideline"}:
        key = key.removeprefix(series + ":")
    return series or "", key


def revision_id(row):
    return row.get("revision_id") or (
        row["sequence"].rsplit(":", 1)[-1] if ":" in row["sequence"] else None
    )


def legacy_tie_key(row):
    return subject_key(row), revision_id(row) or "", row["title"], json.dumps(row, sort_keys=True)


class LegacyAdapter:
    supports_exact_lookup = False
    def __init__(self, records, build_id="legacy"):
        self.records = records
        self.build_id = build_id

    def search(self, phrase, *, care_date, scope):
        matches = query([phrase], self.records)
        rows = sorted((row for row in matches if not row.get("role")), key=legacy_tie_key)
        groups = group_criteria(rows, search_phrase([phrase]))

        def project(row):
            series, key = subject_key(row)
            return Member(member_id=f"{series}/{key}/{row['sequence']}", subject_id=key,
                          series=series, item_id=key, revision_id=revision_id(row),
                          state=row.get("date_state", UNKNOWN_STATE), title=row["title"],
                          valid_from=row["effective_date"], valid_to=row.get("valid_to"),
                          aliases=(row["aliases"],) if row.get("aliases") else (),
                          notice=row["notice_number"])

        members = [tuple(map(project, group)) for group in groups]
        return LegacyResult(
            applicable=tuple(Group(group[0], (group[0],)) for group in members),
            historical=tuple(Group(group[0], group) for group in members),
            exact=None, statuses=None, document_count=len(matches) - len(rows), legacy=True,
        )
