import re
import unicodedata

from drug_criteria.contracts.hira_products import EDI_PATTERN, insurance_code

_INGREDIENT = r"[0-9]{6}[A-Z]{3}"
_KOREAN_PROCEDURE = r"([가나다라마바사아자차카타파하거너더러머버서어저처고노도로모보소오조초])[ \t]*(?:-[ \t]*)?([0-9]{2,4}(?:[가-힣][0-9]{1,2}|-[0-9]{1,3})?)"
_PROCEDURE = rf"(?:[A-Z][0-9]{{4,5}}|[A-Z]{{2}}[0-9]{{3,4}})|{_KOREAN_PROCEDURE}"
_KCD = r"[A-Z][0-9]{2}(?:\.[0-9]{1,3})?"
_MATERIAL = r"[A-Z][0-9]{7}|[0-9]{6}"
_NOTICE = r"(?:19|20)[0-9]{2}-[0-9]{1,4}"
_INGREDIENT_LOOKUP = r"[0-9]{4}[0-9A-Z]{2}[A-Z]{3}"
_CODE = re.compile(rf"(?:{EDI_PATTERN}|{_INGREDIENT_LOOKUP}|{_PROCEDURE}|{_KCD}|{_MATERIAL})\Z")
_NOTICE_QUERY = re.compile(rf"(?:(?:고시|공고)\s*)?제?\s*({_NOTICE})\s*호?\Z")
_CITED = re.compile(rf"(?<![A-Za-z0-9가-힣._-])(?:{_INGREDIENT}|{EDI_PATTERN}|{_PROCEDURE}|{_MATERIAL}|{_KCD})"
                    r"(?![A-Za-z0-9_-]|\.[0-9]|\s*(?:원|밀리그램|mg|mm|mL|%))")
_CITED_NOTICE = re.compile(rf"(?:제\s*({_NOTICE})\s*호|(?:고시|공고)\s*(?:제\s*)?({_NOTICE})(?![0-9-]))")
_DIAGNOSIS = re.compile(r"상병(?:분류|명|코드)?|질병\s*(?:분류\s*)?코드|\bKCD\b", re.I)
_DIAGNOSIS_LIST = re.compile(rf"\s*(?:[※○·•-]\s*)?{_KCD}(?:\s*[,/·]\s*{_KCD})+\s*", re.I)
_DASHES = str.maketrans("‐‑‒–−", "-----")


def diagnosis_code(value: str) -> bool:
    return bool(re.fullmatch(_KCD, value.upper()))


def code_key(phrase: str) -> str:
    text = unicodedata.normalize("NFKC", phrase).translate(_DASHES).strip()
    if notice := _NOTICE_QUERY.fullmatch(text):
        return notice[1]
    if procedure := re.fullmatch(_KOREAN_PROCEDURE, text):
        return procedure[1] + procedure[2]
    return text.lower() if _CODE.fullmatch(text.upper()) else ""


def cited_codes(text: str) -> set[str]:
    text = unicodedata.normalize("NFKC", text).translate(_DASHES)
    codes = {
        match[1] or match[2] for match in _CITED_NOTICE.finditer(text)
    }
    for line in text.splitlines():
        code_list = _DIAGNOSIS_LIST.fullmatch(line)
        for match in _CITED.finditer(line):
            code = match[0]
            if (not diagnosis_code(code) or code_list
                    or _DIAGNOSIS.search(line[max(0, match.start() - 32):match.end() + 24])):
                codes.add(code_key(code))
    return codes


def criterion_citations(title, body, notice_number):
    codes = cited_codes(title + "\n" + body)
    if re.fullmatch(_NOTICE, notice_number):
        codes.add(notice_number)
    return sorted(codes)


def published_citations(codes, product_codes):
    return [code for code in codes if not insurance_code(code) or code in product_codes]


def criterion_code_postings(records):
    postings = {}
    for row in records:
        for code in row.get("cited_codes", ()):
            postings.setdefault(code, set()).add(row["key"])
    return postings
