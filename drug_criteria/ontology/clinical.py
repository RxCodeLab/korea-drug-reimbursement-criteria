from datetime import date, timedelta
from dataclasses import replace
from decimal import Decimal
import re

from drug_criteria.ontology.schema import DIAGNOSIS_CODE, LAB_UNIT, SPECIAL_CASE_CODE, TIME_UNITS, Node, digest
from drug_criteria.ontology.vocabulary import code_key


REGISTRATION_PERIOD = re.compile(r"등록\s*일\s*(?:로부터|부터)\s*(\d+)\s*(년|개월|일)\s*간")
DIAGNOSIS_RANGE = re.compile(rf"(?<![\w.])({DIAGNOSIS_CODE.pattern})\s*[~～∼–-]\s*"
                             rf"({DIAGNOSIS_CODE.pattern})(?![A-Z0-9]|\.\d)")
TOKEN_START = re.compile(r"(?<![\w])[^\W_]")
HANGUL = re.compile(r"[가-힣]")
SUFFIX = re.compile(
    r"(?:환자|질환|병증|검사|측정|수치|치료|요법|투여|사용|제제|경구제|주사제|흡입제|"
    r"에서는|으로서|으로는|에서|에게|으로|까지|부터|에도|에는|이고|이며|의|은|는|이|가|"
    r"을|를|에|와|과|로|도|및|인)(?![\w])"
)
KCD_CODE = re.compile(r"(?<![A-Za-z0-9.])[A-Z]\d{2}(?:\.\d{1,4}|\d{1,4})?(?![A-Za-z0-9]|\.\d)")
EDI_CODE = re.compile(r"(?<![A-Za-z0-9.])(?:[A-Z]{1,3}\d{3,7}[A-Z0-9]{0,2}|\d{5}|\d{8})(?![A-Za-z0-9]|\.\d)")
KCD_CUE = re.compile(r"상병|질병분류|질병코드|진단코드|KCD|ICD", re.I)
EDI_CUE = re.compile(r"코드|수가|급여목록|품목|EDI|청구|재료", re.I)
CODE_PREFIX = re.compile(r"\s*(?:[-~∼,，ㆍ·/]\s*|및\s+)?$")
OPERATORS = {"이상": "gte", "이하": "lte", "초과": "gt", "미만": "lt", "≥": "gte",
             "≤": "lte", ">=": "gte", "<=": "lte", ">": "gt", "<": "lt", "=": "eq"}
VALUE = r"\d+(?:\.\d+)?"
LAB_VALUE = re.compile(
    rf"\s*(?:\([^()\n]{{1,45}}\)\s*)?(?:(?:수치|농도|값|는|이|가|이었을 때|:\s*)\s*)?"
    rf"(?:(?P<pre>>=|<=|≥|≤|>|<|=)\s*)?(?P<value>{VALUE})(?:\s*[×x]\s*10\^?(?P<exponent>[0-9]{{1,2}}))?\s*(?P<unit>{LAB_UNIT})"
    r"(?![A-Za-z0-9/])\s*(?P<post>이상|이하|초과|미만)?", re.I
)
MEASUREMENT_WINDOW = re.compile(
    rf"(?P<value>{VALUE})\s*(?P<unit>년|개월|주|일|시간)\s*(?P<bound>이내|이전)\s*(?:에\s*)?"
    r"(?:측정|검사|확인)(?:된|한|했던|하여\s*얻은)\s*$"
)
TREATMENT_TIMING = re.compile(
    r"(?:투여|치료)\s*(?:시작\s*)?(?P<anchor>전|후)\s*(?:(?:측정|검사|확인)(?:된|한)\s*)?$"
)
LAB_VARIANT = re.compile(r"[ \t]*(?:\((?P<parenthetical>[^()\n]+)\)|[,，]\s*(?P<listed>[^,，;。\n]+))")
LAB_AUDIENCE = re.compile(
    rf"(?:단[,，]\s*)?(?P<audience>(?:(?:만\s*)?{VALUE}\s*(?:세|개월)\s*(?:이상|이하|초과|미만)"
    r"(?:\s*(?:소아|환아|성인|환자))?|소아|성인|청소년|영유아|신생아|임신부|임산부|남성|여성))"
    r"\s*(?:에서는|에는|에서|은|는)?(?=\s|[:：]|[0-9])\s*[:：]?"
)
AGE = re.compile(rf"(?:만\s*)?(?P<value>{VALUE})\s*(?P<unit>세|개월)\s*(?P<post>이상|이하|초과|미만)")
LINE = re.compile(r"(?<!\d)(?P<value>[1-9])\s*차[ \t]*(?P<post>이상|이하|초과|미만)?(?:[ \t]*(?P<context>치료|항암|요법|투여|약제))?")
DURATION = re.compile(
    rf"(?<![\d.])(?:(?P<minimum>최소한?|적어도)\s*)?(?P<value>{VALUE})"
    r"\s*(?P<unit>년|개월|주|일|시간)\s*(?P<post>이상|이하|초과|미만|동안|간(?!격))"
)
EGFR_GENE = re.compile(r"ALK|변이|돌연변이|wild[ -]?type|exon|TKI", re.I)
CHANGE = re.compile(r"^\s*(?:의\s*)?(?:절대적|상대적)?\s*(?:감소|증가|변화)")
EXAM = re.compile(r"\s*(?:검사(?:\s*결과)?|검측|측정|확인)")
EXAM_PARTICLES = re.compile(r"^\s*(?:(?:을|를|이|가|는|은)\s*)?(?:투여\s*전\s*)?")
REQUIRED_ACTION = r"(?:시행|실시|확인|측정)"
EXAM_ALIAS = re.compile(r"\s*(?:\([^()\n]{1,45}\)\s*)?")
TEST_FREQUENCY = r"(?:(?:평가시점으로부터\s*)?\d+\s*(?:일|주|개월)\s*이내에?\s*(?:최소\s*\d+\s*회\s*이상\s*)?)?"
PRESCRIBES = re.compile(r"^\s*(?:가|이|의|는|은)?\s*(?:처방|약물\s*처방)|^\s*\)\s*에\s*의하여\s*투여")
REQUIRED = re.compile(
    rf"^{TEST_FREQUENCY}(?:필수|필요(?:하다|함|합니다)|"
    rf"{REQUIRED_ACTION}\s*(?:하여야|해야)|반드시\s*{REQUIRED_ACTION}|"
    rf"{REQUIRED_ACTION}하여\s*(?:양성|음성)임을\s*확인한\s*후\s*(?:투여|치료)(?:하여야|해야))"
)
NEGATIVE_TEST = re.compile(
    r"(?:필요|필수(?:적)?)\s*(?:하지\s*않|하지\s*못|이지\s*않|(?:는|가)?\s*없)|"
    r"(?:하는|해야\s*하는)\s*(?:것|건)(?:은|이)?\s*아니|"
    r"(?:필요한|필수적인)\s*검사가\s*아니|(?:시행|실시|측정|확인)\s*(?:하지\s*(?:않|못)|할\s*수\s*있)|검사\s*불필요|검사\s*없이"
)
SENTENCE_END = r"[;。]|\.(?![0-9])"
CLAUSE_BREAK = re.compile(rf"{SENTENCE_END}|(?:으므로|이므로|이지만|하나|하며|하고)(?:[,，]\s*|\s+)")
EXCEPTION_CLAUSE = re.compile(r"^\s*(?:[.;。]\s*)?(?:단|다만)(?:\s*[,，]\s*|\s+)")
OMIT_TEST = re.compile(r"(?:검사\s*생략|생략\s*(?:한[다며]|함|할\s*수\s*있|가능)|검사(?:는|를)?\s*대체\s*(?:한[다며]|함|할\s*수\s*있|가능))")
STOP_SCOPE = re.compile(r"(?:투여|치료|사용)\s*중단|중단\s*(?:기준|대상|요건|함|한다)|중단\s*(?:하여야|해야)|중단한다")
ALTERNATIVE = re.compile(rf"다음\s*중|중\s*(?:하나|\d+\s*개)|또는|이거나|중\s*어느|{REQUIRED_ACTION}\s*하거나")
LAB_CONJUNCTION = re.compile(r"\s*(?:(?:검사|측정)\s*)?(?:,|，|·|ㆍ|및|와|과)\s*")
LAB_TRIGGER = re.compile(
    r"(?:^|[,，:：;。\]\-]|\d+\.\s+|[가-하]\.\s+)"
    r"\s*(?P<trigger>[^,，:：;。\]\-]+?(?:일\s*때|인\s*경우(?:에는)?|의\s*경우(?:에는)?|"
    r"하는\s*경우(?:에는)?|이면|라면))\s*(?:(?:투여|치료)\s*(?:시작\s*)?전\s*)?$"
)
LAB_TRIGGER_REASON = re.compile(
    r"^\s*(?P<trigger>\S.*?하는\s*경우에는)\s+[^\n]{1,70}으므로\s+[^\n]{1,35}에\s*따라\s*$"
)
HEADING = re.compile(r"([ \t]*)(?:[가-하]\.|\d+\.|[가-하]\)|\d+\)|\(\d+\))\s+(.+)")
ELIGIBILITY = re.compile(r"^(?:급여|투여|인정)\s*(?:대상|기준|요건)")
CONJUNCTIVE = re.compile(r"(?:모두|전부)\s*(?:만족|충족|해당)")
EDI_PAREN = re.compile(r"[가-힣A-Za-z0-9)\]]\(\s*$")
FEE_ITEM = re.compile(r"(?:^|\s)[가-힣]\d{1,4}[가-힣]?(?:\(\d+\))?\s+")
SPECIALTY_SEPARATOR = re.compile(r"\s*(?:,|，|·|ㆍ|및|또는|와|과|/)\s*")
PRIOR_BEFORE = re.compile(r"(?:이전|종전|기존|과거|선행|사전)\s*(?:에\s*)?(?:[^,;\n.]{0,12})$")
PRIOR_AFTER = re.compile(
    r"^[^\n.;]{0,24}(?:사용|투여|치료|요법)[^\n.;]{0,35}"
    r"(?:실패|불응|반응이\s*없|반응이\s*불충분|후에도|에도\s*불구|받은\s*(?:적|경험)|이력|경험)"
)
SPECIALTIES = (
    "내과", "신경과", "정신건강의학과", "외과", "정형외과", "신경외과", "심장혈관흉부외과",
    "성형외과", "마취통증의학과", "산부인과", "소아청소년과", "안과", "이비인후과", "피부과",
    "비뇨의학과", "영상의학과", "방사선종양학과", "진단검사의학과", "재활의학과", "가정의학과",
    "응급의학과", "결핵과", "감염내과", "혈액종양내과", "호흡기내과", "소화기내과", "내분비내과", "류마티스내과",
)
LAB_ALIASES = {
    "hba1c": ("HbA1c", "당화혈색소", "당화 혈색소", "A1C"),
    "egfr": ("eGFR", "추정사구체여과율", "추정 사구체 여과율"),
    "혈청 크레아티닌": ("혈청 크레아티닌", "serum creatinine"),
    "혈청 페리틴": ("혈청 페리틴", "serum ferritin"),
    "트랜스페린포화도": ("트랜스페린포화도", "트랜스페린 포화도", "TSAT"),
    "헤모글로빈": ("헤모글로빈", "혈색소", "hemoglobin"),
    "면역글로불린 e": ("면역글로불린 E", "IgE"),
    "fev1": ("FEV1", "1초 강제호기량"),
    "ldl-c": ("LDL-C", "LDL 콜레스테롤", "LDL-콜레스테롤", "저밀도 지단백 콜레스테롤"),
    "alt": ("ALT", "알라닌아미노전이효소"),
    "ast": ("AST", "아스파르테이트아미노전이효소"),
    "anc": ("ANC", "절대호중구수", "절대 호중구 수"),
    "crp": ("CRP", "C반응단백", "C-반응단백"),
    "esr": ("ESR", "적혈구 침강속도", "적혈구침강속도"),
    "혈소판수": ("혈소판 수", "혈소판수", "platelet count"),
    "bilirubin": ("빌리루빈", "bilirubin"),
    "alp": ("ALP", "알칼리성 인산분해효소"),
    "fvc": ("FVC", "노력성 폐활량"),
    "hbsag": ("HBsAg", "B형간염 표면항원"),
    "hbv dna": ("HBV DNA", "HBV-DNA"),
    "hcv rna": ("HCV RNA", "HCV-RNA"),
    "ufc": ("UFC", "24시간 요중 코르티솔"),
    "백혈구": ("백혈구", "감별 백혈구"),
    "임신검사": ("임신검사", "임신 검사"),
    "잠복결핵감염": ("잠복결핵감염 진단검사", "잠복결핵감염 검사"),
    "코로나19 확진검사": ("코로나19 확진검사", "코로나19 확진 검사"),
}
LAB_MAPPINGS = {
    "hba1c": "4548-4",
    "혈청 크레아티닌": "2160-0",
    "혈청 페리틴": "2276-4",
    "트랜스페린포화도": "2502-3",
    "헤모글로빈": "718-7",
}
DISEASE_ALIASES = {
    "E11": ("제2형 당뇨병", "제2형당뇨병", "2형 당뇨병", "type 2 diabetes"),
    "I63": ("뇌경색증", "cerebral infarction"),
    "C34": ("기관지 및 폐의 악성 신생물", "기관지 및 폐의 악성신생물"),
}
GENERIC = {
    "patient", "disorder", "disease", "other", "procedure", "panel", "test", "blood", "other test",
    "치료", "질환", "검사", "기타", "기타 검사", "기타 질환", "재료", "수술", "환자", "처치", "시술",
    "정상", "악성", "양성", "상세불명", "급성", "만성", "확인", "미상", "병변", "약제",
}


def folded(text):
    return re.sub(r"\s+", " ", text.strip()).lower()


def boundary(text, index):
    return index == len(text) or not text[index].isalnum() or SUFFIX.match(text, index)


class Dictionary:
    def __init__(self):
        self.trie = {}

    def add(self, label, target, source):
        key = folded(label)
        if (key in GENERIC or not 2 <= len(key) <= 95 or key.isdecimal()
            or (target.system in {"KCD", "SNOMED CT", "EDI", "LOINC"} and len(key) < 4)
            or (target.system == "SNOMED CT" and (not HANGUL.search(key) or re.fullmatch(r"[가-힣]{1,4}", key)))):
            return
        branch = self.trie
        for character in key:
            branch = branch.setdefault(character, {})
        branch.setdefault("", set()).add((target.kind, target.system, target.code, source))

    def matches(self, text, kinds):
        lower = "".join(character.lower() if len(character.lower()) == 1 else character for character in text)
        for token in TOKEN_START.finditer(text):
            start = token.start()
            branch = self.trie
            selected = {}
            for index in range(start, len(lower)):
                branch = branch.get(lower[index])
                if branch is None:
                    break
                end = index + 1
                candidates = branch.get("")
                if not candidates or not boundary(text, end):
                    continue
                for kind, system, code, source in sorted(candidates, key=lambda row: (row[:3], row[3].file, row[3].locator)):
                    if kind not in kinds:
                        continue
                    previous_end, options = selected.setdefault(kind, (end, {}))
                    if end < previous_end:
                        continue
                    if end > previous_end:
                        options = {}
                        selected[kind] = (end, options)
                    options.setdefault((system, code), source)
            for kind, (end, options) in sorted(selected.items()):
                for preferred in ("LOCAL_LAB", "KCD", "INN", "NAMED", "LOINC", "EDI", "SNOMED CT", "MFDS_MAIN_ITEM_INGR"):
                    preferred_options = {key: source for key, source in options.items() if key[0] == preferred}
                    if preferred_options:
                        options = preferred_options
                        break
                if len(options) == 1:
                    (system, code), source = next(iter(options.items()))
                    yield start, end, Node(kind, system, code), source


def add_curated(dictionary, vocab, graph, source):
    for code, names in LAB_ALIASES.items():
        node = Node("lab_test", "LOCAL_LAB", code)
        for name in names:
            dictionary.add(name, node, source)
        loinc = LAB_MAPPINGS.get(code)
        if loinc:
            for target in vocab.codes.get(("LOINC", code_key(loinc)), []):
                graph.link(node, "concept_code", target, source, "dictionary", 90)
    for code, names in DISEASE_ALIASES.items():
        for name in names:
            dictionary.add(name, Node("disease", "KCD", code), source)
    for name in SPECIALTIES:
        dictionary.add(name, Node("specialty", "NAMED", name), source)


def condition(graph, revision, kind, evidence, method, confidence, attributes=None, concept=None, dictionary_source=None):
    attrs = {"type": kind, **(attributes or {})}
    key = digest([revision.id, evidence.field, evidence.start, evidence.end, attrs, concept.id if concept else None])
    node = Node("condition", "L2", key, attributes=attrs)
    graph.link(revision, "has_condition", node, evidence, method, confidence, dictionary_source)
    if concept:
        graph.link(node, "condition_concept", concept, evidence, method, confidence, dictionary_source)
    return node


def quantity(match):
    parts = match.groupdict()
    operator = parts.get("pre") or parts.get("post") or "="
    if parts.get("minimum") and operator in {"간", "동안"}:
        operator = "이상"
    value = parts["value"]
    if exponent := parts.get("exponent"):
        value = format(Decimal(f"{value}e{exponent}"), "f")
    result = {"comparator": OPERATORS.get(operator, "eq"), "threshold": value}
    if parts.get("unit"):
        result["unit"] = TIME_UNITS.get(parts["unit"], parts["unit"])
    return result


def cited_codes(graph, revision, text, evidence, vocabulary, unresolved):
    effective = revision.attributes["valid_from"]
    if not effective and (end := revision.attributes["valid_to"]):
        effective = (date.fromisoformat(end) - timedelta(days=1)).strftime("%Y%m%d")
    for system, pattern, cue in (("KCD", KCD_CODE, KCD_CUE), ("EDI", EDI_CODE, EDI_CUE)):
        last_end = -1
        for match in pattern.finditer(text):
            code = match.group()
            before = text[max(0, match.start() - 21):match.start()]
            after = text[match.end():match.end() + 12]
            line_before = text[text.rfind("\n", 0, match.start()) + 1:match.start()]
            continuation = last_end >= 0 and CODE_PREFIX.fullmatch(text[last_end:match.start()])
            parenthetical = (
                system == "EDI" and after.lstrip().startswith(")") and EDI_PAREN.search(line_before)
                and FEE_ITEM.search(line_before)
            )
            contextual = cue.search(before) or cue.match(after.strip(" ():：[]")) or continuation or parenthetical
            if not (contextual or (system == "KCD" and "." in code)):
                continue
            span = evidence(*match.span())
            if system == "EDI":
                citations = vocabulary.edi_citations(code, effective)
                if not citations:
                    unresolved.append((system, code, match.start(), match.end()))
                for node, origin, status in citations:
                    graph.link(revision, "cites_code", node, span, dictionary_source=origin,
                               attributes={"edi_validity": status, "as_of": effective})
                last_end = match.end()
            else:
                targets = vocabulary.codes.get((system, code_key(code)), ())
                if not targets and contextual:
                    unresolved.append((system, code, match.start(), match.end()))
                if targets:
                    last_end = match.end()
                for node in targets:
                    graph.link(revision, "cites_code", node, span)



def lab_contexts(text):
    headings = []
    for line in text.splitlines(keepends=True):
        heading = HEADING.match(line)
        if heading:
            depth = len(heading[1].expandtabs())
            while headings and headings[-1][0] >= depth:
                headings.pop()
            headings.append((depth, CLAUSE_BREAK.split(heading[2], maxsplit=1)[0]))
        yield line, tuple(label for _, label in headings)


def lab_scope(clause, context, headings):
    if NEGATIVE_TEST.search(clause):
        return "negated"
    heading_text = " ".join(headings)
    if STOP_SCOPE.search(context) or STOP_SCOPE.search(heading_text):
        return "stopping"
    if ALTERNATIVE.search(context) or ALTERNATIVE.search(heading_text) or (
        any(ELIGIBILITY.match(label) for label in headings)
        and "경우" in heading_text and not CONJUNCTIVE.search(heading_text)
    ):
        return "alternative"
    return "unspecified"


def lab_boundaries(start, end, prefix, following):
    match = LAB_VALUE.match(following)
    if not match:
        return
    if match["unit"] == "%" and CHANGE.match(following[match.end():]):
        return
    qualifier = MEASUREMENT_WINDOW.search(prefix)
    context = ""
    if qualifier:
        bound = "within" if qualifier["bound"] == "이내" else "before"
        context = f'{bound}_{qualifier["value"]}_{TIME_UNITS[qualifier["unit"]]}'
        start -= len(qualifier[0])
    elif timing := TREATMENT_TIMING.search(prefix):
        context = "pre-treatment" if timing["anchor"] == "전" else "post-treatment"
        start -= len(timing[0])
    cursor = match.end()
    variants = []
    while variant := LAB_VARIANT.match(following, cursor):
        field = variant.lastgroup
        part = variant[field]
        audience = LAB_AUDIENCE.match(part)
        value = LAB_VALUE.match(part, audience.end()) if audience else None
        if not value:
            break
        if field == "parenthetical" and part[value.end():].strip():
            break
        cursor = variant.end() if field == "parenthetical" else variant.start(field) + value.end()
        label = folded(audience["audience"])
        age = AGE.match(label)
        attrs = {"label": label, **({"age": quantity(age)} if age else {})}
        variants.append((cursor, value, attrs))
    shared = re.match(r"\s*(이상|이하|초과|미만)", following[cursor:]) if variants and not match["post"] else None
    tail = cursor + shared.end() if shared else cursor
    for position, value, audience in [(match.end(), match, None), *variants]:
        if not (value["pre"] or value["post"] or shared):
            continue
        attrs = quantity(value)
        if not (value["pre"] or value["post"]):
            attrs["comparator"] = OPERATORS[shared[1]]
        if context:
            attrs["context"] = context
        if audience:
            attrs["audience"] = audience
        yield start, end + (tail if shared else position), attrs


def omission_exception(following, node, dictionary):
    marker = EXCEPTION_CLAUSE.match(following)
    if marker:
        clause = re.split(r"[;。]|\.(?![0-9])|\n", following[marker.end():], maxsplit=1)[0]
        omitted = OMIT_TEST.search(clause) or NEGATIVE_TEST.search(clause)
        if omitted:
            named = {test for _, end, test, _ in dictionary.matches(clause, {"lab_test"})
                     if end <= omitted.start()
                     and re.fullmatch(r"\s*(?:검사\s*)?(?:을|를|은|는|이|가)?\s*", clause[end:omitted.start()])}
            if not named or node in named:
                return marker.end() + len(clause.rstrip())
    return 0


def lab_groups(line, dictionary):
    groups = {}
    group = []
    end = 0
    for start, stop, _, _ in dictionary.matches(line, {"lab_test"}):
        if start < end:
            continue
        if group and not LAB_CONJUNCTION.fullmatch(line[EXAM_ALIAS.match(line, end).end():start]):
            group = []
        group.append((start, stop))
        for member in group:
            groups[member] = (group[0][0], stop)
        end = stop
    return groups


def lab_requirement(graph, revision, text, line, line_start, start, end, group, headings, node, evidence,
                    dictionary, source):
    first, last = group.get((start - line_start, end - line_start), (start - line_start, end - line_start))
    prefix = line[:first]
    preceding = CLAUSE_BREAK.split(prefix)[-1]
    clause = CLAUSE_BREAK.split(line[last:], maxsplit=1)[0]
    condition_prefix = preceding
    trigger = LAB_TRIGGER.search(preceding)
    if trigger is None:
        condition_prefix = re.split(SENTENCE_END, prefix)[-1]
        trigger = LAB_TRIGGER_REASON.match(condition_prefix)
    scope = lab_scope(clause, (condition_prefix[:trigger.start()] if trigger else preceding) + clause, headings)
    subject = EXAM_ALIAS.match(clause)
    exam = EXAM.match(clause, subject.end())
    tail = clause[exam.end() if exam else subject.end():]
    opening = EXAM_PARTICLES.match(tail)
    cue = REQUIRED.match(tail[opening.end():])
    clause_end = line_start + last + len(clause)
    if exam and re.fullmatch(r"\s*(?:을|를)\s*(?:실시|시행)", tail):
        cue = re.match(r"하고\s*검사\s*결과지(?:를)?\s*첨부(?:하여야|해야)\s*(?:한다|함)?", text[clause_end:])
        if cue:
            clause += cue[0]
            clause_end += cue.end()
    exception = omission_exception(text[clause_end:], node, dictionary) if cue else 0
    if cue and (exception or OMIT_TEST.search(tail)):
        scope = "exception"
    stop = clause_end + exception if exception else clause_end - (len(clause) - len(clause.rstrip()))
    if (exam or cue) and scope != "unspecified":
        condition(graph, revision, "lab_test", evidence(start, stop),
                  "dictionary", 72, {"scope": scope}, node, source)
    elif cue:
        span_start = line_start + first
        attributes = {}
        if trigger:
            span_start += trigger.start("trigger") - len(condition_prefix)
            attributes["condition"] = trigger["trigger"]
        graph.link(revision, "requires_test", node, evidence(span_start, stop),
                   "dictionary", 72, source, attributes=attributes)


def prescriber_conditions(graph, revision, text, evidence, specialties):
    group = []
    for start, end, node, source in specialties:
        if group and start < group[-1][1]:
            continue
        if group and not SPECIALTY_SEPARATOR.fullmatch(text[group[-1][1]:start]):
            group.clear()
        group.append((start, end, node, source))
        role = re.match(r"[ \t]*(?:전문의|의사)", text[end:])
        if role and (action := PRESCRIBES.match(text[end + role.end():])):
            span = evidence(group[0][0], end + role.end() + action.end())
            for _, _, member, origin in group:
                condition(graph, revision, "prescriber", span, "dictionary", 85,
                          concept=member, dictionary_source=origin)


def extract_clinical(graph, revision, text, evidence, vocabulary, dictionary):
    unresolved = []
    cited_codes(graph, revision, text, evidence, vocabulary, unresolved)
    matches = dictionary.matches(text, {"disease", "lab_test", "procedure", "material", "specialty", "ingredient"})
    specialties = []
    lab_ends = {}
    contexts = iter(lab_contexts(text))
    line_start, line_end, line, headings = 0, 0, "", ()
    groups = None
    for start, end, node, source in matches:
        while start >= line_end:
            line_start = line_end
            line, headings = next(contexts)
            line_end += len(line)
            groups = None
        before = text[max(0, start - 32):start]
        after = text[end:end + 88]
        span = evidence(start, end)
        if node.code == "egfr" and text[start:end] == "EGFR" and EGFR_GENE.search(before + after[:23]):
            continue
        if node.kind == "ingredient":
            prefix = PRIOR_BEFORE.search(before)
            suffix = PRIOR_AFTER.match(after)
            if suffix or prefix:
                full = evidence(start - (len(prefix.group()) if prefix else 0),
                                end + (suffix.end() if suffix else 0))
                condition(graph, revision, "prior_therapy", full, "dictionary", 74, concept=node, dictionary_source=source)
            continue
        if node.kind == "lab_test":
            if start < lab_ends.get(node.id, 0):
                continue
            lab_ends[node.id] = end
        graph.link(revision, "mentions", node, span, "dictionary", 80, source)
        if node.kind == "lab_test":
            preceding = CLAUSE_BREAK.split(line[:start - line_start])[-1]
            clause = CLAUSE_BREAK.split(line[end - line_start:], maxsplit=1)[0]
            scope = lab_scope(clause, preceding + clause, headings)
            bounds = list(lab_boundaries(start, end, preceding, line[end - line_start:]))
            general = None
            for first, last, attrs in bounds:
                boundary_span = evidence(first, last)
                bound = condition(graph, revision, "lab", boundary_span, "dictionary", 88,
                                  {**attrs, "scope": scope}, node, source)
                if "audience" not in attrs:
                    general = bound
                elif general:
                    graph.link(general, "lab_exception", bound, boundary_span)
            if bounds:
                continue
            if groups is None:
                groups = lab_groups(line, dictionary)
            lab_requirement(graph, revision, text, line, line_start, start, end, groups, headings, node, evidence,
                            dictionary, source)
        if node.kind == "specialty":
            specialties.append((start, end, node, source))
    prescriber_conditions(graph, revision, text, evidence, specialties)
    for kind, pattern in (("age", AGE), ("line_of_therapy", LINE), ("duration", DURATION)):
        for match in pattern.finditer(text):
            if kind == "line_of_therapy" and not match["context"]:
                if not re.search(r"투여단계\s*[:：]\s*$", text[max(0, match.start() - 20):match.start()]):
                    continue
            if kind == "age" and match["unit"] == "개월":
                context = text[max(0, match.start() - 10):match.end() + 12]
                if not re.search(r"연령|생후|미숙아|영유아", context):
                    continue
            if kind == "duration":
                before = text[max(0, match.start() - 14):match.start()]
                if re.search(r"\d\s*[-~∼–—]\s*$", before):
                    continue
                context = text[max(0, match.start() - 22):match.end() + 16]
                if not re.search(r"치료|복용|투여|사용|요법|지속|유지|처방", context):
                    continue
            condition(graph, revision, kind, evidence(*match.span()), "deterministic", 88, quantity(match))
    return unresolved


def extract_table_conditions(graph, revision, tables, source, vocabulary, dictionary, field="tables"):
    for table_index, table in enumerate(tables):
        columns = {cell["col"] for cell in table["cells"] if re.sub(r"\s+", "", cell["text"]) == "특정기호"}
        for cell_index, cell in enumerate(table["cells"]):
            path = f"{field}.{table_index}.cells.{cell_index}"
            locator = f"{source.locator} 표 {table['index']} 행 {cell['row']} 열 {cell['col']}"
            cell_source = replace(source, locator=locator, field=f"{path}.text")
            text = cell["text"]

            def evidence(start, end):
                return replace(cell_source, start=start, end=end)

            for system, code, start, end in extract_clinical(graph, revision, text, evidence, vocabulary, dictionary):
                yield system, code, evidence(start, end)
            if cell["col"] in columns:
                for match in re.finditer(rf"(?<![A-Z0-9]){SPECIAL_CASE_CODE.pattern}(?![A-Z0-9])", text):
                    condition(graph, revision, "special_case_code", evidence(*match.span()), "deterministic", 100,
                              {"value": match[0]})
            for match in REGISTRATION_PERIOD.finditer(text):
                condition(graph, revision, "registration_period", evidence(*match.span()), "deterministic", 100,
                          {"comparator": "lte", "threshold": match[1], "unit": TIME_UNITS[match[2]]})
            for match in DIAGNOSIS_RANGE.finditer(text):
                condition(graph, revision, "diagnosis_range", evidence(*match.span()), "deterministic", 100,
                          {"first_code": match[1], "last_code": match[2]})
            if cell.get("nested"):
                yield from extract_table_conditions(graph, revision, cell["nested"], cell_source,
                                                    vocabulary, dictionary, f"{path}.nested")
