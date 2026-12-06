import re
import unicodedata

from drug_criteria.contracts.text_normalization import normalize_punctuation


BENEFIT_SERIES = "mohw_benefit"
BENEFIT_DOMAINS = ("행위", "치료재료", "요양병원", "호스피스", "신의료기술", "공공정책수가", "관리급여", "미분류")

_SECTION = re.compile(
    r"^(I\. 행위|III\. 치료재료|IV\. 국민건강보험 요양급여의 기준에 관한 규칙 제10조에 의거 신의료기술로 신청된 .+"
    r"|VI\. 요양병원|VII\. 호스피스|VIII\. 신의료기술 평가 유예 감염병 체외진단검사"
    r"|IX\. 공공정책수가|X\. 관리급여)(?=$|[ ,])"
)
_DOMAIN_BY_SECTION = dict(zip(("I", "III", "VI", "VII", "IV", "IX", "X"), BENEFIT_DOMAINS))
_DOMAIN_BY_SECTION["VIII"] = "신의료기술"

_CHAPTER_ALIASES = {
    ("행위", "제3장 영상진단 및 방사선치료료"): "제3장 영상진단 및 방사선 치료료",
    ("행위", "제10장 치과 처치‧수술료"): "제10장 치과 처치·수술료",
    ("치료재료", "1. 일반사항"): "제1장 일반사항",
    ("치료재료", "2. 검사료"): "제2장 검사료",
    ("치료재료", "3. 마취료"): "제3장 마취료",
    ("치료재료", "4. 처치 및 수술료 등"): "제4장 처치 및 수술료 등",
    ("치료재료", "5. 중재적 시술료"): "제5장 중재적 시술료",
}


def title_display(title: str) -> str:
    return " ".join(title.split())


def benefit_path(series: str, original_path: tuple[str, ...]) -> tuple[str, tuple[str, ...]]:
    path = tuple(title_display(part) for part in original_path)
    if not path or series != BENEFIT_SERIES:
        return "미분류", path
    root = normalize_punctuation(unicodedata.normalize("NFKC", path[0]))
    match = _SECTION.match(root)
    if not match:
        return "미분류", path
    domain = _DOMAIN_BY_SECTION[match[1].split(".", 1)[0]]
    remaining = path[1:]
    if match[1] != root:
        remaining = (root[match.end():].lstrip(" ,"), *remaining)
    if remaining:
        first, *tail = remaining
        remaining = (_CHAPTER_ALIASES.get((domain, first), first), *tail)
    return domain, (domain, *remaining)
