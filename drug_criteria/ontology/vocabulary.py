import csv
import re
import sqlite3

from drug_criteria.ontology.schema import Node, Source


SYSTEMS = {"KCD7": "KCD", "EDI": "EDI", "LOINC": "LOINC", "ATC": "ATC", "KDC": "HIRA_PRODUCT"}
EDI_DOMAINS = {
    "Procedure": "procedure", "Device": "material", "Measurement": "lab_test",
    "Observation": "procedure", "Condition/Device": "material",
}
CODED = {"KCD7": "disease", "LOINC": "lab_test", "ATC": "atc", "KDC": "product"}
MATERIAL_TERM = re.compile(
    r"catheter|cannula|stent|wire|balloon|tube|probe|patch|mesh|membrane|clip|plug|"
    r"envelope|dressing|screw|rod|plate|implant|introducer|prote(?:s|th)|protector|"
    r"카테터|도관|유치침|스텐트|드레싱|나사|고정체|인공판막|막대|봉합재|재료",
    re.I,
)
SINGLE_WORD_PROCEDURES = {"tracheostomy", "hemoperfusion", "cholecystectomy", "appendectomy",
                          "bronchoscopy", "gastroscopy", "colonoscopy"}
RELATIONSHIPS = {"Maps to", "ATC - RxNorm", "ATC - RxNorm name", "ATC - RxNorm pr lat",
                 "ATC - RxNorm sec lat", "ATC - RxNorm pr up", "ATC - RxNorm sec up"}


def tsv(path, markers):
    pattern = re.compile(b"\t(?:" + b"|".join(re.escape(marker.strip(b"\t")) for marker in markers) + b")\t")
    with path.open("rb", buffering=1024 * 1024) as source:
        header = source.readline().decode("utf-8-sig").rstrip("\r\n").split("\t")
        for line in source:
            if pattern.search(line):
                yield dict(zip(header, line.decode().rstrip("\r\n").split("\t"), strict=True))


def eligible_alias(label, node):
    if node.system != "EDI":
        return True
    words = label.split()
    if node.kind == "material":
        return (len(words) >= 3 and MATERIAL_TERM.search(label)) or (
            len(words) >= 2 and bool(re.search(r"\b[A-Z]+[A-Z0-9]*[-0-9][A-Z0-9-]+\b", label))
        )
    if node.kind == "procedure" and len(words) == 1 and label.isascii():
        return label.lower() in SINGLE_WORD_PROCEDURES
    return True


def code_key(code):
    return code.upper().replace(".", "")


class Vocabulary:
    def __init__(self, athena=None, snomed=None):
        self.athena = athena
        self.snomed = snomed
        self.codes = {}
        self.edi_versions = {}
        self.concepts = {}
        self.rxnorm = {}

    def index(self, aliases):
        if not self.athena:
            return
        path = self.athena / "CONCEPT.csv"
        markers = [f"\t{system}\t".encode() for system in (
            *SYSTEMS, "RxNorm", "RxNorm Extension",
        )]
        for row in tsv(path, markers):
            vocab = row["vocabulary_id"]
            code = row["concept_code"]
            label = row["concept_name"]
            concept_id = row["concept_id"]
            if vocab == "EDI" and (kind := EDI_DOMAINS.get(row["domain_id"])):
                node = Node(kind, "EDI", code)
                self.edi_versions.setdefault(code_key(code), []).append((
                    row["valid_start_date"], row["valid_end_date"], node, concept_id,
                ))
            if row["invalid_reason"]:
                continue
            if vocab in {"RxNorm", "RxNorm Extension"}:
                self.rxnorm[concept_id] = (vocab, code)
                if row["concept_class_id"] == "Ingredient" and re.fullmatch(r"[a-zA-Z][a-zA-Z -]{3,}", label):
                    node = Node("ingredient", "INN", re.sub(r"\s+", " ", label.strip().lower()))
                    aliases.add(label, node, self.source(path, concept_id))
                    self.concepts.setdefault(node.id, []).append((concept_id, vocab))
                continue
            if vocab == "LOINC" and (row["concept_class_id"] != "Lab Test"
                                     or not re.fullmatch(r"\d+-\d", code)):
                continue
            kind = CODED.get(vocab) or (EDI_DOMAINS.get(row["domain_id"]) if vocab == "EDI" else None)
            if not kind:
                continue
            node = Node(kind, SYSTEMS[vocab], code)
            self.codes.setdefault((node.system, code_key(code)), []).append(node)
            self.concepts.setdefault(node.id, []).append((concept_id, vocab))
            if kind not in {"atc", "product"} and eligible_alias(label, node):
                aliases.add(label, node, self.source(path, concept_id))
        synonyms = self.athena / "CONCEPT_SYNONYM.csv"
        if synonyms.exists():
            coded_ids = {concept.encode(): node for nodes in self.codes.values() for node in nodes
                         if node.system in {"EDI", "KCD", "LOINC"}
                         for concept, _ in self.concepts[node.id]}
            with synonyms.open("rb") as rows:
                next(rows)
                for line in rows:
                    identifier, _, rest = line.partition(b"\t")
                    if node := coded_ids.get(identifier):
                        name, _, _ = rest.rpartition(b"\t")
                        label = name.decode()
                        if re.search(r"[가-힣]", label) and eligible_alias(label, node):
                            aliases.add(label, node, self.source(synonyms, identifier.decode()))

    def edi_citations(self, code, effective):
        versions = self.edi_versions.get(code_key(code), ())
        path = self.athena / "CONCEPT.csv" if self.athena else None
        active = [(node, self.source(path, identifier), "valid")
                  for start, end, node, identifier in versions if effective and start <= effective <= end]
        active_nodes = {node for node, _, _ in active}
        status = "outside_vocabulary_dates" if effective else "unknown_effective_date"
        return active + [(node, None, status)
                         for node in dict.fromkeys(version[2] for version in versions)
                         if node not in active_nodes]

    def add_snomed(self, aliases):
        if not self.snomed:
            return
        with sqlite3.connect(self.snomed.resolve().as_uri() + "?mode=ro", uri=True) as db:
            description_fields = {column[1] for column in db.execute("PRAGMA table_info(description)")}
            concept_fields = {column[1] for column in db.execute("PRAGMA table_info(concept)")}
            common = {"id", "concept_id", "active", "term"}
            if common | {"lang"} <= description_fields and {"id", "active", "fsn"} <= concept_fields:
                rows = db.execute("""
                    SELECT d.concept_id, d.id, d.term
                    FROM description d JOIN concept c ON c.id = d.concept_id
                    WHERE d.active = 1 AND c.active = 1 AND d.lang = 'ko' AND c.fsn LIKE '%(disorder)'
                """)
            elif common | {"language", "type"} <= description_fields and {"id", "active"} <= concept_fields:
                rows = db.execute("""
                    SELECT d.concept_id, d.id, d.term
                    FROM description d CROSS JOIN concept c ON c.id = d.concept_id
                    WHERE d.active = 1 AND c.active = 1 AND d.language = 'ko'
                      AND EXISTS (
                          SELECT 1 FROM description fsn WHERE fsn.concept_id = d.concept_id
                            AND fsn.active = 1 AND fsn.language = 'en' AND fsn.type = '900000000000003001'
                            AND fsn.term LIKE '%(disorder)'
                      )
                """)
            else:
                raise ValueError("지원하는 SNOMED CT KR SQLite 스키마를 확인할 수 없습니다.")
            for concept, description, label in rows:
                aliases.add(label, Node("disease", "SNOMED CT", concept),
                            Source(self.snomed.name, description, "term", release=self.snomed.stem))

    def source(self, path, locator):
        return Source(path.name, locator, release=self.athena.name)

    def connect(self, graph):
        if not self.athena:
            return
        sources = {}
        snomed_nodes = {}
        for node_id, row in tuple(graph.nodes.items()):
            node = Node(row["kind"], row["system"], row["code"], row["label"], row["attributes"])
            for concept_id, vocab in self.concepts.get(node_id, []):
                source = self.source(self.athena / "CONCEPT.csv", concept_id)
                sources[concept_id] = (Node("omop", "OMOP", concept_id), vocab)
                graph.link(node, "omop_source", sources[concept_id][0], source)
            if node.system == "SNOMED CT":
                snomed_nodes[node.code] = node
        if snomed_nodes:
            for row in tsv(self.athena / "CONCEPT.csv", [b"\tSNOMED\t"]):
                code = row["concept_code"]
                if row["vocabulary_id"] == "SNOMED" and not row["invalid_reason"] and code in snomed_nodes:
                    concept_id = row["concept_id"]
                    target = Node("omop", "OMOP", concept_id)
                    sources[concept_id] = (target, "SNOMED")
                    graph.link(snomed_nodes[code], "omop_source", target,
                               self.source(self.athena / "CONCEPT.csv", concept_id))
        if not sources:
            return
        path = self.athena / "CONCEPT_RELATIONSHIP.csv"
        markers = [f"\t{name}\t".encode() for name in sorted(RELATIONSHIPS)]
        for row in tsv(path, markers):
            first, second = row["concept_id_1"], row["concept_id_2"]
            relation = row["relationship_id"]
            if first not in sources or row["invalid_reason"] or first == second:
                continue
            origin, vocab = sources[first]
            if vocab == "ATC" and second not in self.rxnorm:
                continue
            if vocab != "ATC" and relation != "Maps to":
                continue
            target = Node("omop", "OMOP", second)
            graph.link(origin, "omop_maps_to", target, self.source(path, f"{first}/{relation}/{second}"))
