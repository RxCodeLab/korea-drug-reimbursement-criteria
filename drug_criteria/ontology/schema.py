from dataclasses import asdict, dataclass, field
from hashlib import sha256
import json
import re


VERSION = 4
KINDS = {
    "criterion", "revision", "ingredient", "product", "atc", "disease", "procedure",
    "material", "lab_test", "specialty", "condition", "omop",
}
RESTRICTED = {"ATC", "KCD", "SNOMED CT", "LOINC", "EDI", "OMOP", "CPT4"}
CONDITION_FIELDS = {
    "age": {"comparator", "threshold", "unit"},
    "line_of_therapy": {"comparator", "threshold"},
    "lab": {"comparator", "threshold", "unit", "scope", "context", "audience"},
    "lab_test": {"scope"},
    "prior_therapy": set(),
    "prescriber": set(),
    "duration": {"comparator", "threshold", "unit"},
    "registration_period": {"comparator", "threshold", "unit"},
    "special_case_code": {"value"},
    "diagnosis_range": {"first_code", "last_code"},
}
CONDITION_CONCEPTS = {"lab": "lab_test", "lab_test": "lab_test", "prior_therapy": "ingredient",
                      "prescriber": "specialty"}
TABLE_FIELD = re.compile(r"tables\.\d+\.cells\.\d+(?:\.nested\.\d+\.cells\.\d+)*\.text")
SPECIAL_CASE_CODE = re.compile(r"V[0-9]{3}")
DIAGNOSIS_CODE = re.compile(r"[A-Z][0-9]{2}(?:\.[0-9]{1,4})?")
LAB_SCOPES = {"alternative", "stopping", "negated", "unspecified", "exception"}
LAB_UNIT = r"(?:mL/min(?:/1\.73\s*m[²2])?|mmol/[lL]|[mμµu]?[gG]/[dm]?[lL]|[mμµu]?I?U/[dm]?[lL]|ng/m[lL]|mmHg|%|[kK]?[uU]/[lL]|cells/(?:[μµu][lL]|mm[³3])|/mm[³3]|/[lL]|[lL])"
TIME_UNITS = {"세": "years", "년": "years", "개월": "months", "주": "weeks", "일": "days", "시간": "hours"}
COMPARATORS = {"lt", "lte", "eq", "gte", "gt"}
RELATIONS = {
    "has_revision": ({"criterion"}, {"revision"}),
    "supersedes": ({"revision"}, {"revision"}),
    "has_ingredient": ({"revision"}, {"ingredient"}),
    "has_ingredient_code": ({"ingredient"}, {"ingredient"}),
    "has_product": ({"ingredient"}, {"product"}),
    "has_price_product": ({"revision"}, {"product"}),
    "has_insurance_code": ({"product"}, {"product"}),
    "concept_code": ({"lab_test"}, {"lab_test"}),
    "requires_test": ({"revision"}, {"lab_test"}),
    "classified_as": ({"ingredient"}, {"atc"}),
    "mentions": ({"revision"}, {"disease", "procedure", "material", "lab_test", "specialty"}),
    "cites_code": ({"revision"}, {"disease", "procedure", "material", "lab_test"}),
    "has_condition": ({"revision"}, {"condition"}),
    "lab_exception": ({"condition"}, {"condition"}),
    "condition_concept": ({"condition"}, {"lab_test", "ingredient", "specialty"}),
    "omop_source": (KINDS - {"omop", "criterion", "revision", "condition"}, {"omop"}),
    "omop_maps_to": ({"omop"}, {"omop"}),
}


def canonical(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


def digest(value):
    return sha256(canonical(value).encode()).hexdigest()


@dataclass(frozen=True)
class Source:
    file: str
    locator: str
    field: str = ""
    start: int | None = None
    end: int | None = None
    url: str = ""
    release: str = ""
    sha256: str = ""

    def __post_init__(self):
        if not self.file or not self.locator:
            raise ValueError("출처 파일과 위치가 필요합니다.")
        if (self.start, self.end) != (None, None) and (
            (self.field not in {"title", "text"} and not TABLE_FIELD.fullmatch(self.field))
            or type(self.start) is not int
            or type(self.end) is not int or not 0 <= self.start < self.end
        ):
            raise ValueError("원문 범위가 올바르지 않습니다.")
        if self.sha256 and not re.fullmatch(r"[0-9a-f]{64}", self.sha256):
            raise ValueError("출처 해시가 올바르지 않습니다.")


@dataclass(frozen=True)
class Node:
    kind: str
    system: str
    code: str
    label: str = ""
    attributes: dict = field(default_factory=dict)

    def __post_init__(self):
        if self.kind not in KINDS or not self.system or not self.code:
            raise ValueError("노드 종류, 코드 체계 또는 코드가 올바르지 않습니다.")
        if self.system in RESTRICTED and (self.label or self.attributes):
            raise ValueError("제한 어휘 노드에는 코드만 기록할 수 있습니다.")
        if self.kind == "condition":
            kind = self.attributes.get("type")
            fields = CONDITION_FIELDS.get(kind)
            keys = self.attributes.keys() - {"type"}
            if fields is None or not fields - {"scope", "context", "audience"} <= keys <= fields:
                raise ValueError("조건 종류 또는 속성이 올바르지 않습니다.")
            if kind == "lab_test" and "scope" not in keys:
                raise ValueError("검사 조건의 적용 구분이 필요합니다.")
            if "scope" in keys and self.attributes["scope"] not in LAB_SCOPES:
                raise ValueError("검사 조건의 적용 구분이 올바르지 않습니다.")
            if "context" in keys:
                context = self.attributes["context"]
                if not isinstance(context, str) or not re.fullmatch(
                    r"(?:within|before)_[0-9]+(?:\.[0-9]+)?_(?:hours|days|weeks|months|years)|(?:pre|post)-treatment",
                    context,
                ):
                    raise ValueError("검사 조건의 문맥이 올바르지 않습니다.")
            if "audience" in keys:
                audience = self.attributes["audience"]
                if (not isinstance(audience, dict) or audience.keys() not in ({"label"}, {"label", "age"})
                    or not isinstance(audience["label"], str) or not audience["label"].strip()):
                    raise ValueError("검사 조건의 적용 대상이 올바르지 않습니다.")
                if "age" in audience:
                    age = audience["age"]
                    if not isinstance(age, dict) or age.keys() != CONDITION_FIELDS["age"]:
                        raise ValueError("검사 조건의 연령 범위가 올바르지 않습니다.")
                    Node("condition", "L2", "age", attributes={"type": "age", **age})
            if kind == "special_case_code" and not SPECIAL_CASE_CODE.fullmatch(str(self.attributes["value"])):
                raise ValueError("특정기호 형식이 올바르지 않습니다.")
            if kind == "diagnosis_range" and not all(
                DIAGNOSIS_CODE.fullmatch(str(self.attributes[field])) for field in fields
            ):
                raise ValueError("상병 범위 코드가 올바르지 않습니다.")
            if "threshold" in fields:
                threshold = self.attributes["threshold"]
                if (self.attributes["comparator"] not in COMPARATORS or not isinstance(threshold, str)
                    or len(threshold) > 120 or not re.fullmatch(r"[0-9]+(?:\.[0-9]+)?", threshold)):
                    raise ValueError("조건 비교 연산자와 경계값이 필요합니다.")
                if kind == "line_of_therapy" and (not threshold.isdigit() or int(threshold) < 1):
                    raise ValueError("치료 차수는 양의 정수여야 합니다.")
            if "unit" in fields:
                unit = self.attributes["unit"]
                if not isinstance(unit, str) or not (
                    re.fullmatch(LAB_UNIT, unit, re.I) if kind == "lab"
                    else unit in ({"years", "months", "days"} if kind == "age" else TIME_UNITS.values())
                ):
                    raise ValueError("조건 단위가 올바르지 않습니다.")

    @property
    def id(self):
        return canonical([self.kind, self.system, self.code])

    def __hash__(self):
        return hash((self.kind, self.system, self.code))

    def record(self):
        return {"id": self.id, **asdict(self)}


@dataclass(frozen=True)
class Edge:
    subject: Node
    relation: str
    target: Node
    evidence: Source
    method: str
    confidence: int
    dictionary_source: Source | None = None
    attributes: dict = field(default_factory=dict)

    def __post_init__(self):
        if self.relation not in RELATIONS:
            raise ValueError("정의되지 않은 관계입니다.")
        subjects, targets = RELATIONS[self.relation]
        if self.subject.kind not in subjects or self.target.kind not in targets:
            raise ValueError("관계와 노드 종류가 맞지 않습니다.")
        if self.method not in {"deterministic", "dictionary", "llm"}:
            raise ValueError("추출 방법이 올바르지 않습니다.")
        if type(self.confidence) is not int or not 0 <= self.confidence <= 100:
            raise ValueError("신뢰도는 0–100 정수여야 합니다.")
        if self.method == "llm" and self.evidence.start is None:
            raise ValueError("LLM 후보에는 원문 범위가 필요합니다.")

    def record(self):
        row = {
            "subject": self.subject.id, "relation": self.relation, "target": self.target.id,
            "evidence": asdict(self.evidence), "method": self.method, "confidence": self.confidence,
        }
        if self.attributes:
            row["attributes"] = self.attributes
        if self.dictionary_source:
            row["evidence"]["dictionary"] = asdict(self.dictionary_source)
        return {"id": digest(row), **row}


class Graph:
    def __init__(self):
        self.nodes = {}
        self.edges = {}

    def add(self, node):
        record = node.record()
        existing = self.nodes.setdefault(node.id, record)
        if existing != record:
            raise ValueError(f"노드 정의가 충돌합니다. {node.id}")
        return node

    def link(self, subject, relation, target, evidence, method="deterministic", confidence=100,
             dictionary_source=None, *, attributes=None):
        edge = Edge(subject, relation, target, evidence, method, confidence, dictionary_source, attributes or {}).record()
        self.add(subject)
        self.add(target)
        self.edges[edge["id"]] = edge
