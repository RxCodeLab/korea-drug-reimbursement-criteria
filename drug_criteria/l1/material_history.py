from dataclasses import dataclass
from hashlib import sha256
from zipfile import ZipFile

from drug_criteria.l1.material_ledger import SOURCES, edition, initial_events
from drug_criteria.parsing.material_full import MaterialRow, snapshot


JANUARY = (
    "2100000196807", "2020-325", "20201229", "20210101", "93202335",
    "77bbf2efc92ccb0dcd1ab7fae4aabf3c27f32a9d490acd052e467d00eeb49b64",
)
JANUARY_REISSUE = (
    "2100000196978", "2021-2", "20210105", "20210105", "93728619",
    "c10bbdba1201641f22e50f5c72b63d2081faea56080f2b48b8bc28dc5df32363",
)
WINDOWS = (
    (JANUARY, "20210201", frozenset()),
    (SOURCES[1], "20201101", frozenset()),
    (SOURCES[0], "20201001", frozenset()),
    (("2100000191703", "2020-158", "20200727", "20200801", "72266045",
      "a32a391496c689dc7adff82f7d98b312681ccc7e491d08719b6ae8c3b3d377d3"),
     "20200901", frozenset({"K4501772"})),
    (("2100000190455", "2020-129", "20200625", "20200701", "68395789",
      "3ceda831f81869c05efda7a9ac677840f8c3612331810ca77efa617d9cfcfe0a"),
     "20200801", frozenset({"K4501772", "J2721047"})),
    (("2100000189711", "2020-99", "20200525", "20200601", "66053807",
      "6d51f3f76d59f201a954402ef733475274968c1ad042ace93f48f847a052a29b"),
     "20200701", frozenset({"K4501772"})),
)


def january_reissue(root):
    archive_path = root / f"fl-{JANUARY_REISSUE[4]}"
    if sha256(archive_path.read_bytes()).hexdigest() != JANUARY_REISSUE[5]:
        raise ValueError("제2021-2호 ZIP 해시가 검토본과 다릅니다.")
    with ZipFile(archive_path) as archive:
        member, = [entry for entry in archive.namelist() if entry.endswith(".xlsx")]
        digest = sha256(archive.read(member)).hexdigest()
    if digest != JANUARY[5]:
        raise ValueError("1월 1일 전체판과 1월 5일 전체판이 다릅니다.")
    return edition(JANUARY_REISSUE, 2, []), {"member": member, "sha256": digest}


def build_october_window(data):
    return {**data, "covered_from": SOURCES[1][3]}


@dataclass(frozen=True)
class FullWindow:
    ledger: dict
    rows: dict[str, list[MaterialRow]]
    operative: dict[str, list[MaterialRow]]
    ambiguous_codes: set[str]
    following_full: dict | None


def build_full_window(root, source, covered_until, excluded_codes):
    identity, _, _, day, file_id, digest = source
    rows = snapshot(root / f"fl-{file_id}", identity, digest, excluded_codes=excluded_codes)
    live = {code: [row for row in group if row.operative_at(day)] for code, group in rows.items()}
    ambiguous_codes = {code for code, group in live.items() if len(group) > 1}
    events = initial_events(rows, day, ambiguous_codes | excluded_codes)
    editions = [edition(source, 1, events)]
    crosscheck = None
    if source == JANUARY:
        reissue, crosscheck = january_reissue(root)
        editions.append(reissue)
    data = dict(
        schema_version=1, feed_id="mohw:admrul:28658", regime="knhi", scheme="material",
        scope="national coded material rows with positive dated evidence", covered_until=covered_until,
        editions=editions,
    )
    return FullWindow(data, rows, live, ambiguous_codes, crosscheck)
