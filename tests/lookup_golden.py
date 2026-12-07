import json
import sys
from pathlib import Path

from drug_criteria.contracts.lookup_scoring import SCORING
from drug_criteria.search.local import (
    LOOKUP_VERSION, alias_scores, checked_lookup, lookup_candidates, lookup_words, term_scores,
)


GOLDEN_PATH = Path(__file__).with_name("fixtures") / "lookup_golden.json"
QUERIES = [
    "당뇨병", "당뇨병 혈당", "혈당 당뇨병", "자누비아 렌벨라", "듀피젠트 프리필드 당뇨병", "메트포르민 인슐린",
    "당뇨병 주사", "당뇨병 경구제", "혈당 먹는", "인슐린 급여", "가 나", "다 라", "렌벨 당뇨", "메트포르민 듀피젠트",
    "Ｅliquis 엘리퀴스", "무관한 말", "항암 인슐린", "항암 당뇨병 주사를", "치료 당뇨병", "치료제 당뇨병",
    "생물학적제제를 당뇨병", "B형 간염", "b형 혈당", "약제 당뇨병", "당뇨병 면역억제제", "항암 고혈압", "고혈 당뇨병",
    "당뇨병 가", " ".join(["무관"] * 64 + ["인슐린"]), "혈압", "급여 당뇨병 급여", "당뇨병 혈당 가", "당뇨병 피하주사",
    "당뇨병 주사제를", "캡슐내시경 당뇨병", "당뇨병 정맥주사로", "당뇨병 먹어야", "당뇨병 검사", "당뇨병 항응고제",
    "제2형 당뇨병", "치료제는 당뇨병", "자누비아 주사", "주사 고혈압", "당뇨병 실제", "당뇨병 치료제로", "약제를 혈당",
    "당뇨병 알약으로", "당뇨병 주사에", "당뇨병 크림을", "당뇨병 피하주사제", "정맥주사용 당뇨병", "당뇨병 근육주사부위",
    "당뇨병 약물", "치료약 혈당", "당뇨병 처방",
]


def golden_lookup(scoring=SCORING):
    dates = ["20240101", "20250101", "20230101", "20220101", "20260101", "20210101", "20210101", "20200101",
             "", "20190101"]
    return {
        "version": LOOKUP_VERSION, "as_of": "20261208", "model": "golden", "commit": "golden",
        "onnx_sha256": "golden", "index_sha256": "0" * 64, "scoring": scoring,
        "targets": [[f"t{index}", date] for index, date in enumerate(dates)],
        "codes": {}, "relations": {},
        "aliases": {"자누비아": [0], "렌벨라정": [1], "듀피젠트 프리필드": [2], "메트포르민": [3, 4],
                    "엘리퀴스": [5, 6], "다수": [0, 1, 2, 3, 4]},
        "title_terms": {"약제": [700, [5, 7]], "급여": [50, [0, 1, 2, 3, 4, 5, 6, 7]], "검사": [300, [8, 9]]},
        "generic": ["고혈당증", "급여", "약제", "치료"],
        "forms": {"injection": [5, 7], "oral": [3, 6]},
        "formless": [0, 1, 2],
        "terms": {
            "당뇨병": [2000, [5, 6, 3, 7, 0, 8]], "혈당": [1500, [6, 5, 2]], "당뇨병 혈당": [800, [6]],
            "인슐린": [2500, [7]], "가": [1000, [3, 4]], "나": [1000, [4, 3]], "다": [1000, [5, 6]],
            "라": [1000, [6, 5]], "eliquis": [3000, [6]], "항암제": [2200, [7, 8, 3]], "항암화학요법": [2600, [8, 9]],
            "생물학적제제": [2400, [6, 9]], "b형간염": [3100, [1, 9]], "간염": [1800, [9, 1, 2]],
            "면역억제제": [300, [8]], "고혈압": [1300, [4, 5]], "치료제": [1500, [2]], "고혈압 약물": [500, [9]],
            "검사료": [1500, [4]], "실제": [400, [1]], "치료제로": [1500, [1]], "약제를": [1500, [3]],
            "약물": [1500, [4]], "처방": [1500, [0]],
        },
    }


def expected_for(lookup):
    expected = []
    for query in QUERIES:
        words = lookup_words(query)[:lookup["scoring"]["terms"]["words"]]
        expected.append({
            "query": query,
            "aliases": [[lookup["targets"][target][0], list(score)] for target, score in alias_scores(lookup, words)],
            "terms": [[lookup["targets"][target][0], list(score)] for target, score in term_scores(lookup, words)],
            "candidates": list(lookup_candidates(lookup, query).semantic),
        })
    return expected


def golden():
    bigrams = {**SCORING, "terms": {**SCORING["terms"], "bigrams": not SCORING["terms"]["bigrams"]}}
    cases = []
    for scoring in (SCORING, bigrams):
        lookup = checked_lookup(golden_lookup(scoring))
        cases.append({"lookup": lookup, "expected": expected_for(lookup)})
    return {"cases": cases}


def content():
    return json.dumps(golden(), ensure_ascii=False, indent=1) + "\n"


if __name__ == "__main__":
    if sys.argv[1:] == ["--write"]:
        GOLDEN_PATH.write_text(content(), encoding="utf-8")
    else:
        sys.stdout.write(content())
