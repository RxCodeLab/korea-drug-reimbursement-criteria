from collections import defaultdict
import json
import os
from pathlib import Path
import random
import sqlite3
from tempfile import TemporaryDirectory

from drug_criteria.ontology.schema import VERSION, canonical, digest


HIRA_RELEASE_INDEX = """
CREATE INDEX IF NOT EXISTS edges_hira_release ON edges(json_extract(evidence, '$.release'))
WHERE relation = 'has_product' AND json_extract(evidence, '$.release') != '';
"""

DDL = f"""
PRAGMA foreign_keys = ON;
CREATE TABLE nodes (
    id TEXT PRIMARY KEY, kind TEXT NOT NULL, system TEXT NOT NULL, code TEXT NOT NULL,
    label TEXT NOT NULL, attributes TEXT NOT NULL, UNIQUE(kind, system, code)
) WITHOUT ROWID;
CREATE INDEX nodes_by_system_code ON nodes(system, code);
CREATE TABLE edges (
    id TEXT PRIMARY KEY, subject TEXT NOT NULL REFERENCES nodes(id), relation TEXT NOT NULL,
    target TEXT NOT NULL REFERENCES nodes(id), method TEXT NOT NULL, confidence INTEGER NOT NULL,
    evidence TEXT NOT NULL, attributes TEXT NOT NULL
) WITHOUT ROWID;
CREATE INDEX edges_from ON edges(subject, relation, target);
CREATE INDEX edges_to ON edges(target, relation, subject);
PRAGMA user_version = {VERSION};
"""

LIVE = """
AND (
    json_extract(r.attributes, '$.status') = 'in_force'
    OR (r.system = 'mohw_drug_price'
        AND json_extract(r.attributes, '$.status') = 'deleted'
        AND :as_of <= json_extract(r.attributes, '$.grace_until'))
)
AND (json_extract(r.attributes, '$.valid_from') IS NULL OR json_extract(r.attributes, '$.valid_from') <= :as_of)
AND (json_extract(r.attributes, '$.valid_to') IS NULL OR :as_of < json_extract(r.attributes, '$.valid_to'))
AND (json_extract(r.attributes, '$.unverified_from') IS NULL OR :as_of < json_extract(r.attributes, '$.unverified_from'))
"""

CRITERIA = """
SELECT DISTINCT c.system, c.code, r.code AS revision_id, r.label
FROM matched m JOIN nodes r ON r.id = m.revision
JOIN edges e ON e.target = r.id AND e.relation = 'has_revision'
JOIN nodes c ON c.id = e.subject
WHERE 1 = 1
"""

HIRA_RELEASE = """
    SELECT max(json_extract(e.evidence, '$.release'))
    FROM edges e
    WHERE e.relation = 'has_product' AND json_extract(e.evidence, '$.release') != ''
      AND json_extract(e.evidence, '$.release') <= :as_of
      AND EXISTS (SELECT 1 FROM nodes n WHERE n.id = e.subject AND n.system = 'HIRA_INGREDIENT')
"""

LAB_MATCHES = """
    WITH labs AS (
        SELECT id FROM nodes WHERE kind = 'lab_test' AND lower(code) = lower(:value)
        UNION SELECT e.subject FROM edges e JOIN nodes n ON n.id = e.target
        WHERE e.relation = 'concept_code' AND n.system = 'LOINC' AND n.code = :value
    ), matched AS (
        SELECT e.subject AS revision, e.attributes FROM edges e JOIN labs l ON e.target = l.id
        WHERE e.relation = 'requires_test'
    )
"""

QUERIES = {
    "price": """
        SELECT r.code AS revision_id, r.label, p.code AS product_code,
               CASE json_extract(r.attributes, '$.status')
                 WHEN 'deleted' THEN json_extract(r.attributes, '$.grace_ceiling_krw')
                 ELSE json_extract(r.attributes, '$.ceiling_krw')
               END AS ceiling_krw,
               CASE json_extract(r.attributes, '$.status')
                 WHEN 'deleted' THEN 'grace'
                 ELSE json_extract(r.attributes, '$.price_status')
               END AS price_status,
               json_extract(r.attributes, '$.grace_until') AS grace_until
        FROM nodes p JOIN edges e ON p.id = e.target JOIN nodes r ON r.id = e.subject
        WHERE p.kind = 'product' AND p.system = 'HIRA_PRODUCT' AND p.code = upper(:value)
          AND e.relation = 'has_price_product' AND r.system = 'mohw_drug_price'
    """ + LIVE + " ORDER BY r.code",
    "lab": LAB_MATCHES + CRITERIA + LIVE + " ORDER BY 1,2,3",
    "atc": """
        WITH matched AS (
            SELECT drug.subject AS revision FROM edges drug
            JOIN edges class ON class.subject = drug.target AND class.relation = 'classified_as'
            JOIN nodes a ON a.id = class.target
            WHERE drug.relation = 'has_ingredient' AND a.system = 'ATC'
              AND substr(a.code, 1, length(:value)) = upper(:value)
        )
    """ + CRITERIA + LIVE + " ORDER BY 1,2,3",
    "kcd": """
        WITH matched AS (
            SELECT e.subject AS revision FROM nodes n JOIN edges e ON e.target = n.id
            WHERE n.system = 'KCD' AND e.relation = 'cites_code'
              AND replace(n.code, '.', '') = replace(upper(:value), '.', '')
        )
    """ + CRITERIA + LIVE + " ORDER BY 1,2,3",
    "products": """
        WITH selected AS (
            SELECT r.id AS revision, r.code AS revision_id, json_extract(r.attributes, '$.route') AS route
            FROM nodes c JOIN edges e ON e.subject = c.id AND e.relation = 'has_revision'
            JOIN nodes r ON r.id = e.target
            WHERE c.kind = 'criterion' AND c.system = :series AND c.code = :value
    """ + LIVE + """
        ), candidates AS (
            SELECT DISTINCT s.revision, s.revision_id, list.target AS product,
                            h.code, :release AS release
            FROM selected s JOIN edges drug ON drug.subject = s.revision AND drug.relation = 'has_ingredient'
            JOIN edges code ON code.subject = drug.target AND code.relation = 'has_ingredient_code'
            JOIN nodes h ON h.id = code.target AND h.system = 'HIRA_INGREDIENT'
            JOIN edges list ON list.subject = h.id AND list.relation = 'has_product'
                           AND json_extract(list.evidence, '$.release') = :release
            WHERE json_extract(code.evidence, '$.release') = :release
              AND (s.route = '' OR (s.route = '경구제' AND substr(h.code,7,1) = 'A')
               OR (s.route = '주사제' AND substr(h.code,7,1) = 'B')
               OR (s.route NOT IN ('경구제', '주사제') AND substr(h.code,7,1) = 'C'))
        )
        SELECT DISTINCT c.revision_id, p.code AS insurance_code, c.code AS ingredient_code,
               m.code AS mfds_item_seq, m.label AS mfds_name, c.release AS hira_snapshot
        FROM candidates c JOIN nodes p ON p.id = c.product
        LEFT JOIN edges crosswalk ON crosswalk.relation = 'has_insurance_code' AND crosswalk.target = p.id
        LEFT JOIN nodes m ON m.id = crosswalk.subject
        WHERE NOT EXISTS (
            SELECT 1 FROM edges origin
            WHERE origin.relation = 'has_product' AND origin.target = m.id
            AND NOT EXISTS (
                SELECT 1 FROM edges named WHERE named.subject = c.revision
                AND named.relation = 'has_ingredient' AND named.target = origin.subject
            )
        )
        ORDER BY 1,2,3,4
    """,
}


def write_jsonl(path, records):
    with path.open("w", encoding="utf-8", newline="\n") as stream:
        for record in records:
            stream.write(canonical(record) + "\n")


def save(output, graph, summary, unmatched):
    output.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=output) as temporary:
        staging = Path(temporary)
        nodes = [graph.nodes[key] for key in sorted(graph.nodes)]
        edges = [graph.edges[key] for key in sorted(graph.edges)]
        write_jsonl(staging / "nodes.jsonl", nodes)
        write_jsonl(staging / "edges.jsonl", edges)
        write_jsonl(staging / "unmatched.jsonl", sorted(unmatched, key=canonical))
        (staging / "coverage.json").write_text(canonical({"schema_version": VERSION, **summary}) + "\n",
                                               encoding="utf-8")
        path = staging / "ontology.sqlite"
        with sqlite3.connect(path) as db:
            db.executescript(DDL)
            db.executemany("INSERT INTO nodes VALUES (?,?,?,?,?,?)", (
                (n["id"], n["kind"], n["system"], n["code"], n["label"], canonical(n["attributes"])) for n in nodes
            ))
            db.executemany("INSERT INTO edges VALUES (?,?,?,?,?,?,?,?)", (
                (e["id"], e["subject"], e["relation"], e["target"], e["method"], e["confidence"],
                 canonical(e["evidence"]), canonical(e.get("attributes", {}))) for e in edges
            ))
            db.execute(HIRA_RELEASE_INDEX)
        for name in ("nodes.jsonl", "edges.jsonl", "unmatched.jsonl", "coverage.json", "ontology.sqlite"):
            os.replace(staging / name, output / name)


def query(path, kind, value, as_of, series):
    with sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True) as db:
        db.row_factory = sqlite3.Row
        if kind in {"lab", "products"} and db.execute("PRAGMA user_version").fetchone()[0] != VERSION:
            raise ValueError("온톨로지 데이터베이스를 다시 생성해야 합니다.")
        params = {"value": value, "as_of": as_of, "series": series}
        if kind == "products":
            release = db.execute(HIRA_RELEASE, params).fetchone()[0]
            if release is None:
                raise ValueError(f"{as_of}에 적용할 심평원 약제급여목록이 온톨로지에 없습니다.")
            params["release"] = release
        results = [dict(row) for row in db.execute(QUERIES[kind], params)]
        if kind == "lab" and results:
            requirements = defaultdict(set)
            for series, revision_id, trigger in db.execute(LAB_MATCHES + """
                SELECT r.system, r.code, json_extract(m.attributes, '$.condition')
                FROM matched m JOIN nodes r ON r.id = m.revision
            """, params):
                requirements[series, revision_id].add(trigger)
            for row in results:
                triggers = requirements[row["system"], row["revision_id"]]
                if conditions := sorted(trigger for trigger in triggers if trigger is not None):
                    row.update(conditions=conditions, required_without_condition=None in triggers)
        return results


def sample(path, limit, seed):
    groups = defaultdict(dict)
    with sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True) as db:
        if db.execute("PRAGMA user_version").fetchone()[0] != VERSION:
            raise ValueError("온톨로지 데이터베이스를 다시 생성해야 합니다.")
        for edge_id, system, revision, relation, kind, code, attrs, evidence, method, edge_attrs in db.execute("""
            SELECT e.id, r.system, r.code, e.relation, n.kind, n.code, n.attributes, e.evidence, e.method, e.attributes
            FROM edges e JOIN nodes r ON r.id = e.subject JOIN nodes n ON n.id = e.target
            WHERE r.kind = 'revision' AND e.relation IN ('mentions', 'cites_code', 'has_condition', 'requires_test')
            ORDER BY e.id
        """):
            attributes = json.loads(attrs)
            category = "required_test" if relation == "requires_test" else attributes.get("type", kind)
            record = dict(id=edge_id, series=system, revision_id=revision, relation=relation, kind=category,
                          code=code, attributes=attributes, evidence=json.loads(evidence), method=method)
            if relation_attrs := json.loads(edge_attrs):
                record["relation_attributes"] = relation_attrs
            groups[category][edge_id] = record
    for kind, records in sorted(groups.items()):
        randomizer = random.Random(digest([seed, kind]))
        for edge_id in randomizer.sample(list(records), min(limit, len(records))):
            yield records[edge_id]
