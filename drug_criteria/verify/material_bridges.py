from collections import Counter, defaultdict
from typing import NotRequired, TypedDict

from drug_criteria.l1.material_history import WINDOWS
from drug_criteria.l1.material_ledger import OCTOBER_ANNEX
from drug_criteria.parsing.material_bridge_annex import BridgeWorkbook, parse_bridge_annex, simple
from drug_criteria.parsing.material_full import snapshot
from drug_criteria.parsing.material_hira_reference import COMPARE_FIELDS


ANNEX_HASHES = {
    OCTOBER_ANNEX[0]: OCTOBER_ANNEX[1],
    "fl-55724107": "37298634265239acdb1e19267e6707934c63d5475c61ecfea2e6e9b55252a1c6",
    "fl-55724115": "049bf62b5ee333285bb4a07ddae49a424e40188be2f838234ff19c17c221d7bd",
    "fl-72670891": "cee88c5ccbf3c770b3edcab50dc6297eebd6874280b12a2730a60aa1865fd00d",
    "mohw-355496-2": "0f505db0727b454f5da1142321d589113680aa4cd450429792d845a3b664ea21",
    "mohw-357733-3": "01e3022acf6f495684d8a68ec903b741a728d96516501c0d361a6270b0b328f2",
    "mohw-359204-2": "53b6af9260a711a0e42a6f63ebf8fcec534f755df6775a27dd2989cb66d348e4",
    "mohw-360426-2": "1577d202c01da2600a7e96b50b6458fd8a37b38ad698679677065957e210993a",
    "mohw-360882-2": "aabfa22f7927be96d6dd3be639102c0c20a47f673c2220aab59705c3e940522d",
    "mohw-361554-2": "97d3f5a8afc420cd41c15342d363362386a745da70824827b63c008e596510a1",
    "mohw-361579-2": "46902a6f0fa3e7d0a0dd70388b19b60171f01e49f6d84eb5823220a08904c4de",
    "mohw-361785-2": "5b7e3ce8114b8bad1b678102ddedbdd8e6f25c849a7a8fff236d4708923d1c5d",
    "mohw-362703-2": "3d8839e4943c28cdf3d96fc647283e47b3e173b652592d4d834709aa682d5483",
    "mohw-363991-2": "218f9ee54a348cc198117350df1ff39bdc5a772527ec1292526062da5ece5430",
}


type BridgeStates = dict[str, tuple[str, dict[str, str | None]]]


class BridgeComparison(TypedDict):
    agree_on_compared_fields: int
    differ: int
    replay_only: int
    full_only: int
    differing_fields: Counter[str]
    unproved_fields: Counter[str]


class BridgeReport(TypedDict):
    start: str
    checkpoint: str
    source_files: dict[str, str]
    known_gaps: list[str] | tuple[str, ...]
    operation_counts: Counter[str]
    deferred_after_checkpoint: Counter[str]
    invalid_dates: int
    annex_rows: dict[str, Counter[str]]
    unresolved_transitions: dict[str, int]
    checkpoint_comparison: NotRequired[BridgeComparison]


def workbook_rows(root, filename):
    return parse_bridge_annex(root, filename, ANNEX_HASHES[filename])


def apply(before: BridgeStates, sourced: dict[str, BridgeWorkbook], baseline, day):
    known=dict(before)
    operations=Counter()
    exceptions=defaultdict(list)
    deferred=Counter()
    counts = {filename: tally.copy() for filename, (_, tally, _) in sourced.items()}
    events = [(row['effective'], index, sequence, filename, row)
              for index,(filename,(rows,_,_)) in enumerate(sourced.items())
              for sequence,row in enumerate(rows)]
    for date,_,__,filename,row in sorted(events):
        op,code = row['operation'],row['code']
        counted = counts[filename]
        if date<=baseline:
            counted["at_or_before_baseline"] += 1
            continue
        if date>day:
            deferred[op]+=1
            counted["deferred"] += 1
            continue
        operations[op]+=1
        prior = known.get(code)
        if op.startswith('new_'):
            if prior and prior[0]=='active':
                exceptions['new_with_prior'].append([filename,code])
            known[code]=('active',dict(row['fields'],coverage_category=op[4:]))
        elif not prior:
            exceptions['missing_prior_'+op].append([filename,code])
            counted["unresolved_transition"] += 1
            continue
        elif op=='delete':
            del known[code]
        else:
            status, fields = prior
            if op=='suspension':
                known[code]=('suspended',fields)
            elif op=='resume':
                known[code]=('active',dict(fields,**row['fields']))
            else:
                known[code]=(status,dict(fields,**row['fields']))
        counted["applied"] += 1
    for counted in counts.values():
        if counted["parsed"] != sum(counted[key] for key in
                                    ("at_or_before_baseline", "deferred", "applied", "unresolved_transition")):
            raise ValueError("증분 적용 행 집계가 일치하지 않습니다.")
    return known, operations, deferred, exceptions, counts

def comparison(actual: BridgeStates, expected: BridgeStates) -> BridgeComparison:
    common=actual.keys()&expected.keys()
    differences=Counter()
    mismatched=0
    unproved=Counter()
    for code in common:
        stat,values=actual[code]
        other_stat,other=expected[code]
        diff=['status'] if stat!=other_stat else []
        for field in (*COMPARE_FIELDS,'class_name','class_code','coverage_category'):
            if field not in values and other.get(field):
                unproved[field]+=1
            elif simple(values.get(field))!=simple(other.get(field)):
                diff.append(field)
        differences.update(diff)
        mismatched+=bool(diff)
    return dict(agree_on_compared_fields=len(common)-mismatched,differ=mismatched,
                replay_only=len(actual.keys()-expected.keys()),full_only=len(expected.keys()-actual.keys()),
                differing_fields=differences,unproved_fields=unproved)

def statuses(rows, day) -> BridgeStates:
    result = {}
    for code, group in rows.items():
        operative = [row for row in group if row.operative_at(day)]
        if len(operative) == 1:
            row, = operative
            result[code] = row.status, row.fields
    return result


def bridge(annexes: dict[str, BridgeWorkbook], before, baseline, after, at, files, known_gaps) -> BridgeReport:
    initial = statuses(before, baseline)
    sourced = {filename: annexes[filename] for filename in files}
    actual, operations, deferred, exceptions, counts = apply(initial, sourced, baseline, at)
    result: BridgeReport = dict(
        start=baseline, checkpoint=at, source_files={name: row[2] for name, row in sourced.items()},
        known_gaps=known_gaps, operation_counts=operations, deferred_after_checkpoint=deferred,
        invalid_dates=sum(tally["invalid_dates"] for tally in counts.values()), annex_rows=counts,
        unresolved_transitions={key: len(rows) for key, rows in exceptions.items()},
    )
    if after is not None:
        result["checkpoint_comparison"] = comparison(actual, statuses(after, at))
    return result


def build_bridges(full_originals, annexes):
    def read(source, excluded=frozenset()):
        return snapshot(full_originals / f"fl-{source[4]}", source[0], source[5], excluded_codes=excluded)

    jan, october, sep, aug, july, june = (read(source, excluded) for source, _, excluded in WINDOWS)
    cases=[
      ('june_to_july_partial',june,'20200601',july,'20200701',['fl-55724107','fl-55724115','mohw-355496-2'],['2019-312 comparison workbook fl-55724107 has an unparsed column layout']),
      ('july_to_august',july,'20200701',aug,'20200801',['mohw-355496-2','mohw-357733-3'],[]),
      ('august_to_september',aug,'20200801',sep,'20200901',['fl-72670891','mohw-359204-2'],[]),
      ('september_to_october',sep,'20200901',october,'20201001',['mohw-360039-2'],[]),
      ('october_to_january',october,'20201031',jan,'20210101',
       ['mohw-355496-2','mohw-357733-3','mohw-360039-2','mohw-360426-2','mohw-360882-2','mohw-361554-2','mohw-361579-2','mohw-361785-2','mohw-362703-2'],[]),
      ('october_to_november_candidate',october,'20201031',None,'20201130',['mohw-360426-2'],[]),
      ('january_to_february_candidate',jan,'20210131',None,'20210201',['mohw-363991-2'],['2021-50 correction needs an old/new row overlay']),
    ]
    parsed = {name: workbook_rows(annexes, name) for name in
              dict.fromkeys(name for *_, files, _ in cases for name in files)}
    return {label: bridge(parsed, *args) for label, *args in cases}
