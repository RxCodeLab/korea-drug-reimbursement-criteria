import json
from pathlib import Path
import sys
import sqlite3

import pytest

from drug_criteria.cli.rules import main as rules_main
from drug_criteria.contracts.publication import PublicationRecords
from drug_criteria.ontology.build import build
from drug_criteria.ontology.hira_snapshot import snapshot
from drug_criteria.ontology.output import query, sample, save
from drug_criteria.ontology.schema import Edge, Node, Source
from drug_criteria.rules.ontology import condition_candidates, resolve_draft
from drug_criteria.site.inputs import load_site_inputs


def test_schema_checks_types_offsets_conditions_and_restricted_labels():
    revision = Node("revision", "mohw_drug", "r1")
    disease = Node("disease", "KCD", "E11")
    source = Source("items/mohw_drug.jsonl", "r1", "text", 2, 5)
    assert Edge(revision, "cites_code", disease, source, "deterministic", 100).record()["id"]
    with pytest.raises(ValueError):
        Source("items/mohw_drug.jsonl", "r1", "text", 5, 2)
    with pytest.raises(ValueError):
        Edge(disease, "cites_code", revision, source, "deterministic", 100)
    with pytest.raises(ValueError):
        Edge(revision, "mentions", disease, Source("items/mohw_drug.jsonl", "r1"), "llm", 50)
    with pytest.raises(ValueError):
        Node("condition", "L2", "bad", attributes={"type": "lab", "comparator": "gte", "threshold": "12"})
    for system in ("KCD", "SNOMED CT", "ATC", "CPT4", "LOINC", "EDI", "OMOP"):
        with pytest.raises(ValueError):
            Node("disease", system, "example", "private vocabulary label")
        with pytest.raises(ValueError):
            Node("disease", system, "example", attributes={"synonym": "private vocabulary label"})


def inputs(tmp_path):
    items = tmp_path / "items"
    items.mkdir()
    row = {
        "series": "mohw_drug", "item_id": "dapa", "revision_id": "r1", "status": "in_force",
        "valid_from": "20260101", "valid_to": "20270101", "title": "Dapagliflozin 경구제",
        "text": ("질병코드 E11. HbA1c 7% 이상. 당화혈색소 검사는 반드시 시행한다. 신경과 전문의. 투여 3개월 이상. "
                 "EGFR 또는 ALK 변이. eGFR 20% 이상 감소. 약제 투여 12개월 간격. "
                 "Primary tumor. Zeta Biliary Stent 적용."),
        "source": {"notice_no": "2025-001"},
    }
    (items / "mohw_drug.jsonl").write_text(json.dumps(row) + "\n", encoding="utf-8")
    athena = tmp_path / "athena"
    athena.mkdir()
    (athena / "CONCEPT.csv").write_text(
        "concept_id\tconcept_name\tdomain_id\tvocabulary_id\tconcept_class_id\tstandard_concept\t"
        "concept_code\tvalid_start_date\tvalid_end_date\tinvalid_reason\n"
        "101\tTERMINOLOGY_SENTINEL\tCondition\tKCD7\t3-char billing\t\tE11\t19700101\t20991231\t\n"
        "102\tdapagliflozin\tDrug\tRxNorm\tIngredient\tS\t1488564\t19700101\t20991231\t\n"
        "103\tATC_SENTINEL\tDrug\tATC\tATC 5th\t\tA10BK01\t19700101\t20991231\t\n"
        "104\tLOINC_SENTINEL\tMeasurement\tLOINC\tLab Test\tS\t4548-4\t19700101\t20991231\t\n"
        "105\tPrimary\tDevice\tEDI\tDevice\t\tBC8000QH\t19700101\t20991231\t\n"
        "106\tZeta Biliary Stent\tDevice\tEDI\tDevice\t\tJ8212799\t19700101\t20991231\t\n",
        encoding="utf-8",
    )
    (athena / "CONCEPT_RELATIONSHIP.csv").write_text(
        "concept_id_1\tconcept_id_2\trelationship_id\tvalid_start_date\tvalid_end_date\tinvalid_reason\n"
        "103\t102\tATC - RxNorm\t19700101\t20991231\t\n",
        encoding="utf-8",
    )
    hira = tmp_path / "hira.csv"
    hira.write_text("ingredient_code,product_code,ingredient_name,file,locator,url,release\n"
                    "655601ATB,640000001,dapagliflozin 10mg,official.xlsx,sheet/2,,20260101\n"
                    "655601BIN,640000002,dapagliflozin 10mg,official.xlsx,sheet/3,,20260101\n",
                    encoding="utf-8")
    mfds = tmp_path / "mfds"
    mfds.mkdir()
    (mfds / "100.json").write_text(json.dumps({
        "complete": True, "item_seq": "100", "item_name": "약물정",
        "main_item_ingr": "[M12345]다파글리플로진", "main_item_ingr_eng": "Dapagliflozin",
        "edi_code": "640000001", "atc_code": "A10BK01",
        "source_url": "https://nedrug.mfds.go.kr/pbp/CCBBB01/getItemDetailCache?cacheSeq=100",
        "revisions": [{"ee_text": "fixture"}],
    }), encoding="utf-8")
    return items, athena, hira, mfds


def test_graph_is_byte_identical_and_serves_all_queries(tmp_path):
    items, athena, hira, mfds = inputs(tmp_path)
    for name in ("first", "second"):
        graph, _, summary, unmatched = build(items, athena=athena, hira=hira, mfds=mfds)
        save(tmp_path / name, graph, summary, unmatched)
    for path in (tmp_path / "first").iterdir():
        assert path.read_bytes() == (tmp_path / "second" / path.name).read_bytes()
        assert b"TERMINOLOGY_SENTINEL" not in path.read_bytes()
        assert b"ATC_SENTINEL" not in path.read_bytes()
        assert b"LOINC_SENTINEL" not in path.read_bytes()
    assert summary["input_fingerprints"]["athena"]["files"] == 2
    assert len(summary["input_fingerprints"]["l1"]["sha256"]) == 64
    path = tmp_path / "first" / "ontology.sqlite"
    for kind, value in (("lab", "4548-4"), ("kcd", "E11"), ("atc", "A10BK")):
        assert [row["code"] for row in query(path, kind, value, "20260601", "mohw_drug")] == ["dapa"]
        assert not query(path, kind, value, "20270101", "mohw_drug")
    assert not query(path, "lab", "egfr", "20260601", "mohw_drug")
    rows = list(sample(path, 100, "fixed"))
    assert {row["code"] for row in rows if row["kind"] == "material"} == {"J8212799"}
    assert sum(row["kind"] == "lab_test" and row["code"] == "egfr" for row in rows) == 1
    assert [row["attributes"]["threshold"] for row in rows if row["kind"] == "duration"] == ["3"]
    products = query(path, "products", "dapa", "20260601", "mohw_drug")
    assert [(row["insurance_code"], row["mfds_item_seq"]) for row in products] == [("640000001", "100")]
    with sqlite3.connect(path) as db:
        assert db.execute("PRAGMA quick_check").fetchone() == ("ok",)
        assert not db.execute("PRAGMA foreign_key_check").fetchall()
    assert list(sample(path, 100, "fixed")) == list(sample(path, 100, "fixed"))


def test_llm_requires_exact_span_and_skips_dictionary_overlap(tmp_path):
    items, athena, _, _ = inputs(tmp_path)
    row = json.loads((items / "mohw_drug.jsonl").read_text())
    fallback = tmp_path / "candidate.jsonl"
    start = row["text"].index("신경과")
    claim = {"series": "mohw_drug", "revision_id": "r1", "kind": "specialty",
             "start": start, "end": start + 3, "quote": "신경과",
             "target": {"kind": "specialty", "system": "NAMED", "code": "신경과"}}
    fallback.write_text(json.dumps(claim), encoding="utf-8")
    _, _, summary, _ = build(items, athena=athena, fallback=fallback)
    assert summary["llm"] == {"accepted": 0, "dictionary_overlap": 1}
    claim["quote"] = "wrong"
    fallback.write_text(json.dumps(claim), encoding="utf-8")
    with pytest.raises(ValueError, match="원문 범위"):
        build(items, athena=athena, fallback=fallback)


def test_publication_input_loader_does_not_open_ontology(tmp_path, monkeypatch):
    data = tmp_path / "data"
    data.mkdir()
    (data / "drug_class_names.json").write_text('{"names": {}}', encoding="utf-8")
    ontology = data / "ontology"
    ontology.mkdir()
    private = ontology / "edges.jsonl"
    private.write_text("TERMINOLOGY_SENTINEL", encoding="utf-8")
    original = Path.open

    def checked_open(path, *args, **kwargs):
        assert not path.is_relative_to(ontology)
        return original(path, *args, **kwargs)

    monkeypatch.setattr(Path, "open", checked_open)
    snapshot = load_site_inputs(data, publication=PublicationRecords([], []))
    assert "TERMINOLOGY_SENTINEL" not in repr(snapshot)


def test_required_lab_queries_exclude_alternatives_stopping_and_negation(tmp_path):
    items, athena, _, _ = inputs(tmp_path)
    path = items / "mohw_drug.jsonl"
    row = json.loads(path.read_text())
    texts = {
        "required": "당화혈색소 검사는 반드시 시행하고 혈청 페리틴 검사는 필요하지 않다.",
        "alternative": ("1. 검사의 급여기준은 다음과 같음\n 가. 급여대상\n  1) 평가가 필요한 경우\n"
                        "    - 당화혈색소가 9%이상인 경우\n  2) 임신성당뇨병"),
        "stopping": "나. 투여 중단 기준\n  1) 당화혈색소가 9% 이상",
        "negated": "당화혈색소 검사가 필요하지 않으므로 다른 검사를 반드시 시행한다.",
        "other_test": "당화혈색소 검사 결과와 별도로 혈청 페리틴 검사를 반드시 시행한다.",
        "not_necessary": "당화혈색소 검사는 반드시 시행할 필요는 없다.",
        "exception": "당화혈색소 검사는 반드시 시행한다. 단, 이미 유효한 결과가 있으면 생략한다.",
        "exception_next_line": "당화혈색소 검사는 반드시 시행한다.\n다만, 결과가 있으면 생략할 수 있다.",
        "different_exception": "당화혈색소 검사는 반드시 시행한다. 단, 혈청 페리틴 검사는 생략한다.",
        "unrelated": "당화혈색소 검사는 반드시 시행한다. 다음 항목에는 적용하지 않는다.",
    }
    path.write_text("".join(json.dumps({**row, "item_id": key, "revision_id": key, "text": text}) + "\n"
                            for key, text in texts.items()), encoding="utf-8")
    graph, _, summary, unmatched = build(items, athena=athena)
    save(tmp_path / "graph", graph, summary, unmatched)
    database = tmp_path / "graph" / "ontology.sqlite"
    assert [result["revision_id"] for result in query(database, "lab", "4548-4",
                                                      "20260601", "mohw_drug")] == [
        "different_exception", "required", "unrelated",
    ]
    assert {result["revision_id"]: result["attributes"]["scope"] for result in sample(database, 100, "fixed")
            if result["kind"] in {"lab", "lab_test"} and result["revision_id"] != "required"
            and "scope" in result["attributes"]} == {
                "alternative": "alternative", "stopping": "stopping", "negated": "negated",
                "not_necessary": "negated", "exception": "exception", "exception_next_line": "exception",
            }


def test_required_lab_queries_follow_shared_verbs_and_keep_conditions(tmp_path):
    items, athena, _, _ = inputs(tmp_path)
    path = items / "mohw_drug.jsonl"
    row = json.loads(path.read_text())
    texts = {
        "negated": "당화혈색소 검사는 반드시 시행해야 하는 것은 아니다.",
        "choice": "당화혈색소 검사를 반드시 시행하거나 혈청 페리틴 결과를 제출한다.",
        "shared": "AST(Aspartate Transaminase)·ALT(Alanine Transaminase)를 측정하여야 한다.",
        "shared_choice": "AST, ALT를 측정하거나 검사 결과지를 제출한다.",
        "conditional": "간이검사 결과가 양성일 때 코로나19 확진검사를 실시해야 한다.",
        "pregnancy": "임신 가능한 여성의 경우 투여시작 전 임신검사를 실시하여 음성임을 확인한 후 투여하여야 함.",
        "reason": ("생물학적제제 및 소분자억제제를 투여하는 경우에는 활동성 결핵 발병 위험이 있으므로 "
                   "약제별 고시에 따라 잠복결핵감염 진단검사를 시행하여야 한다."),
    }
    path.write_text("".join(json.dumps({**row, "item_id": key, "revision_id": key, "text": text}) + "\n"
                            for key, text in texts.items()))
    graph, _, summary, unmatched = build(items, athena=athena)
    save(tmp_path / "graph", graph, summary, unmatched)
    database = tmp_path / "graph" / "ontology.sqlite"
    for lab, expected in {"hba1c": [], "혈청 페리틴": [], "ast": ["shared"], "alt": ["shared"],
                          "코로나19 확진검사": ["conditional"], "임신검사": ["pregnancy"],
                          "잠복결핵감염": ["reason"]}.items():
        assert [r["revision_id"] for r in query(database, "lab", lab, "20260601", "mohw_drug")] == expected
    conditional, = query(database, "lab", "코로나19 확진검사", "20260601", "mohw_drug")
    assert conditional["conditions"] == ["간이검사 결과가 양성일 때"]
    assert conditional["required_without_condition"] is False
    records = [r for r in sample(database, 100, "fixed") if r["relation"] == "requires_test"]
    conditions = {r["revision_id"]: r["relation_attributes"]["condition"] for r in records
                  if "relation_attributes" in r}
    assert conditions == {
        "conditional": "간이검사 결과가 양성일 때", "pregnancy": "임신 가능한 여성의 경우",
        "reason": "생물학적제제 및 소분자억제제를 투여하는 경우에는",
    }
    for r in records:
        span = r["evidence"]
        quote = texts[r["revision_id"]][span["start"]:span["end"]]
        if r["revision_id"] in conditions:
            assert quote.startswith(conditions[r["revision_id"]])
        else:
            assert quote == texts["shared"][:-1]


def test_edi_scientific_threshold_and_shared_prescriber_role(tmp_path):
    items, athena, _, _ = inputs(tmp_path)
    path = items / "mohw_drug.jsonl"
    row = json.loads(path.read_text())
    row["text"] = ("(18) 자776다 역행성 담췌관 내시경 수술-내시경적 담(췌)관 협착확장술(Q7763)\n"
                   "혈소판수: 150×109/L 미만\n"
                   "관련 전문가(호흡기내과, 결핵과, 감염내과, 소아청소년과 전문의)에 의하여 투여한다.")
    path.write_text(json.dumps(row), encoding="utf-8")
    with (athena / "CONCEPT.csv").open("a", encoding="utf-8") as stream:
        stream.write("107\t협착확장술\tProcedure\tEDI\tProcedure\t\tQ7763\t19700101\t20991231\t\n")
    graph, _, summary, unmatched = build(items, athena=athena)
    save(tmp_path / "graph", graph, summary, unmatched)
    results = list(sample(tmp_path / "graph" / "ontology.sqlite", 100, "fixed"))
    assert [r["code"] for r in results if r["relation"] == "cites_code"] == ["Q7763"]
    assert [r["attributes"] for r in results if r["kind"] == "lab"] == [
        {"type": "lab", "comparator": "lt", "threshold": "150000000000", "unit": "/L",
         "scope": "unspecified"},
    ]
    assert {graph.nodes[edge["target"]]["code"] for edge in graph.edges.values()
            if edge["relation"] == "condition_concept" and graph.nodes[edge["target"]]["kind"] == "specialty"
            } == {"호흡기내과", "결핵과", "감염내과", "소아청소년과"}


def test_hira_products_use_one_complete_release(tmp_path):
    items, athena, hira, mfds = inputs(tmp_path)
    with hira.open("a", encoding="utf-8") as stream:
        stream.write("655601ATB,640000003,dapagliflozin 10mg,official.xlsx,sheet/2,,20260201\n"
                     "5300B9COS,640000004,example,official.xlsx,sheet/3,,20260201\n"
                     "BAD,640000005,example,official.xlsx,sheet/4,,20260201\n")
    graph, _, summary, unmatched = build(items, athena=athena, hira=hira, mfds=mfds)
    save(tmp_path / "graph", graph, summary, unmatched)
    database = tmp_path / "graph" / "ontology.sqlite"
    for day, code, release in (("20260131", "640000001", "20260101"), ("20260201", "640000003", "20260201")):
        assert [(row["insurance_code"], row["hira_snapshot"]) for row in
                query(database, "products", "dapa", day, "mohw_drug")] == [(code, release)]
    with pytest.raises(ValueError, match="20251231에 적용할 심평원 약제급여목록"):
        query(database, "products", "dapa", "20251231", "mohw_drug")
    assert query(database, "products", "unknown", "20260101", "mohw_drug") == []
    graph_without_hira, _, empty_summary, empty_unmatched = build(items)
    save(tmp_path / "no-hira", graph_without_hira, empty_summary, empty_unmatched)
    with pytest.raises(ValueError, match="약제급여목록이 온톨로지에 없습니다"):
        query(tmp_path / "no-hira" / "ontology.sqlite", "products", "dapa", "20260601", "mohw_drug")
    assert Node("ingredient", "HIRA_INGREDIENT", "5300B9COS").id in graph.nodes
    assert [row["ingredient_code"] for row in unmatched if row["kind"] == "invalid_hira_code"] == ["BAD"]


def test_snapshot_history_only_uses_latest_post_per_release(tmp_path):
    duckdb = pytest.importorskip("duckdb")
    archive = tmp_path / "archive.duckdb"
    with duckdb.connect(str(archive)) as db:
        db.execute("""
            CREATE TABLE posts (post_id TEXT, list_date DATE, kind TEXT);
            INSERT INTO posts VALUES ('1', '2026-01-01', 'drug list'), ('2', '2026-02-01', 'drug list'),
                                     ('3', '2026-02-01', 'drug list'), ('4', '2026-03-01', 'drug list');
            CREATE TABLE drug_list AS SELECT post_id, list_date, 'file' AS file, '' AS member,
                'sheet' AS sheet, 1 AS row_no, 'code' AS gen_code, post_id AS product_code,
                '' AS gen_name, '' AS route, '' AS product_name FROM posts;
            CREATE TABLE files AS SELECT post_id, file, member, '' AS sha256 FROM drug_list;
        """)
    output = tmp_path / "hira.csv"
    snapshot(archive, "2026-02-28", output, tmp_path, since="2026-02-01")
    rows = output.read_text().splitlines()[1:]
    assert [row.split(",")[1] for row in rows] == ["1", "3"]
    snapshot(archive, "2026-02-28", output, tmp_path)
    assert [row.split(",")[1] for row in output.read_text().splitlines()[1:]] == ["3"]


def test_llm_attributes_are_validated_before_overlap(tmp_path):
    items, athena, _, _ = inputs(tmp_path)
    row = json.loads((items / "mohw_drug.jsonl").read_text())
    fallback = tmp_path / "candidate.jsonl"
    quote = "3개월 이상"
    start = row["text"].index(quote)
    fallback.write_text(json.dumps({"series": "mohw_drug", "revision_id": "r1", "kind": "duration",
                                    "start": start, "end": start + len(quote), "quote": quote,
                                    "attributes": {"threshold": "3", "comparator": "gte", "unit": "weeks",
                                                   "label": "RESTRICTED_FAKE_TERMINOLOGY_SENTINEL"}}))
    with pytest.raises(ValueError, match="허용 속성"):
        build(items, athena=athena, fallback=fallback)


def test_rule_cli_replays_selected_graph_conditions(tmp_path, monkeypatch, capsys):
    items, athena, _, _ = inputs(tmp_path)
    l1 = items / "mohw_drug.jsonl"
    revision = json.loads(l1.read_text())
    graph, _, summary, unmatched = build(items, athena=athena)
    save(tmp_path / "graph", graph, summary, unmatched)
    database = tmp_path / "graph" / "ontology.sqlite"
    candidates = condition_candidates(database, revision)
    lab = next(row for row in candidates.values() if row["condition"] and row["condition"]["type"] == "lab")
    duration = next(row for row in candidates.values() if row["requires_target"])
    assert lab["condition"]["threshold"] == 7
    assert lab["concept"]["system"] == "LOCAL_LAB"
    assert lab["condition"]["source"]["quote"] == "HbA1c 7% 이상"
    with pytest.raises(ValueError, match="일치하지 않습니다"):
        condition_candidates(database, {**revision, "text": revision["text"] + " "})
    rule = {"schema_version": 1, "item_id": "dapa", "revision_id": "r1",
            "when": {"type": "all", "conditions": [
                {"l2_condition": lab["l2_condition"]},
                {"l2_condition": duration["l2_condition"], "target": "dapagliflozin"},
            ]},
            "outcome": {"status": "covered", "source": lab["source"]},
            "otherwise": {"status": "not_covered", "source": lab["source"]}}
    draft = tmp_path / "draft.json"
    draft.write_text(json.dumps(rule))
    authored = tmp_path / "authored.json"
    authored.write_text(json.dumps(resolve_draft(rule, candidates)))
    args = ["--l1", str(l1), "--ontology", str(database), "--as-of", "20260601"]
    monkeypatch.setattr(sys, "argv", ["rules", "compare", str(draft), str(authored), *args])
    rules_main()
    assert "검토 0건" in capsys.readouterr().out
    facts_file = tmp_path / "facts.json"
    for value, status in ((6.99, "not_covered"), (7, "covered"), (7.01, "covered")):
        facts_file.write_text(json.dumps({"lab": {"hba1c": {"": {"%": value}}},
                                         "duration": {"dapagliflozin": {"months": 3}}}))
        monkeypatch.setattr(sys, "argv", ["rules", "evaluate", str(draft), str(facts_file), *args])
        rules_main()
        assert json.loads(capsys.readouterr().out)["outcome"]["status"] == status


@pytest.mark.parametrize(
    ("kind", "facts_context", "status"),
    [
        ("reference", "", None),
        ("reference", "within_3_months", "covered"),
        ("annotated", "within_3_months", "covered"),
        ("manual", "within_3_months", "covered"),
    ],
)
def test_rule_cli_preserves_hba1c_measurement_window(tmp_path, monkeypatch, capsys, kind, facts_context, status):
    items, athena, _, _ = inputs(tmp_path)
    l1 = items / "mohw_drug.jsonl"
    quote = "3개월 이내 측정된 당화혈색소가 9%이상"
    revision = {**json.loads(l1.read_text()), "valid_from": "20200701",
                "text": ("1. 검사의 급여기준은 다음과 같음\n 가. 급여대상\n"
                         f"  2) 단기간에 약물 반응평가가 필요한 경우\n    - {quote}인 경우")}
    l1.write_text(json.dumps(revision))
    graph, _, summary, unmatched = build(items, athena=athena)
    save(tmp_path / "graph", graph, summary, unmatched)
    database = tmp_path / "graph" / "ontology.sqlite"
    lab = next(row for row in condition_candidates(database, revision).values() if row["scope"] == "alternative")
    assert lab["source"]["quote"] == quote
    assert lab["condition"]["context"] == "within_3_months"
    when = {"l2_condition": lab["l2_condition"]}
    if kind == "annotated":
        with pytest.raises(ValueError, match="일치하지 않습니다"):
            resolve_draft({"when": {**when, "context": "within_6_months"}}, {lab["l2_condition"]: lab})
        when["context"] = "within_3_months"
    elif kind == "manual":
        when = {"type": "lab", "analyte": "hba1c", "unit": "%", "threshold": 9, "comparator": "gte",
                "context": "within_3_months", "source": lab["source"]}
    draft = tmp_path / "draft.json"
    draft.write_text(json.dumps({"schema_version": 1, "item_id": "dapa", "revision_id": "r1",
                                 "when": when, "outcome": {"status": "covered", "source": lab["source"]}}))
    facts = tmp_path / "facts.json"
    facts.write_text(json.dumps({"lab": {"hba1c": {facts_context: {"%": 9}}}}))
    monkeypatch.setattr(sys, "argv", ["rules", "evaluate", str(draft), str(facts),
                                      "--l1", str(l1), "--ontology", str(database), "--as-of", "20200701"])
    rules_main()
    outcome = json.loads(capsys.readouterr().out)["outcome"]
    assert (outcome["status"] if outcome else None) == status


def test_edi_citations_use_inclusive_vocabulary_dates(tmp_path):
    items, athena, _, _ = inputs(tmp_path)
    path = items / "mohw_drug.jsonl"
    row = json.loads(path.read_text())
    text = "EDI 코드 Q7771, Q7772, Q9999"
    revisions = {
        "before": ("20181231", None), "first": ("20190101", None), "last": ("20240702", None),
        "after": ("20240703", None), "comparison_prior": (None, "20200901"), "unknown": (None, None),
    }
    path.write_text("".join(json.dumps({**row, "item_id": key, "revision_id": key, "text": text,
                                        "valid_from": dates[0], "valid_to": dates[1]}) + "\n"
                            for key, dates in revisions.items()))
    with (athena / "CONCEPT.csv").open("a", encoding="utf-8") as stream:
        stream.write("107\t과거 행위\tProcedure\tEDI\tProcedure\t\tQ7771\t20190101\t20240702\tD\n"
                     "108\t현재 행위\tProcedure\tEDI\tProcedure\t\tQ7771\t20250101\t20991231\t\n"
                     "109\t다른 행위\tProcedure\tEDI\tProcedure\t\tQ7772\t20180101\t20991231\t\n")
    graph, _, _, unmatched = build(items, athena=athena)
    links = {(graph.nodes[e["subject"]]["code"], graph.nodes[e["target"]]["code"]): e
             for e in graph.edges.values() if e["relation"] == "cites_code"}
    for key, (status, as_of) in {
        "before": ("outside_vocabulary_dates", "20181231"),
        "first": ("valid", "20190101"), "last": ("valid", "20240702"),
        "after": ("outside_vocabulary_dates", "20240703"),
        "comparison_prior": ("valid", "20200831"), "unknown": ("unknown_effective_date", None),
    }.items():
        edge = links[key, "Q7771"]
        assert edge["attributes"] == {"edi_validity": status, "as_of": as_of}
        span = edge["evidence"]
        assert text[span["start"]:span["end"]] == "Q7771"
        if status == "valid":
            assert span["dictionary"]["locator"] == "107"
        else:
            assert "dictionary" not in span
    assert {r["code"] for r in unmatched if r["kind"] == "unresolved_edi"} == {"Q9999"}
    assert links["before", "Q7772"]["evidence"]["dictionary"]["locator"] == "109"


def test_lab_boundaries_preserve_each_audience(tmp_path):
    items, athena, _, _ = inputs(tmp_path)
    path = items / "mohw_drug.jsonl"
    row = json.loads(path.read_text())
    text = ("(3) 헤모글로빈: 12g/dL 미만 (5세 미만 소아 11g/dL 미만)\n"
            "헤모글로빈(Hb) 10g/dL(단, 임신부는 11g/dL) 이하\n"
            "HbA1c 8% 이상, 소아 7% 이상, 성인 9% 이상\n"
            "투여 전 HbA1c 6% 이상")
    row["text"] = text
    path.write_text(json.dumps(row))
    graph, _, summary, unmatched = build(items, athena=athena)
    save(tmp_path / "graph", graph, summary, unmatched)
    candidates = condition_candidates(tmp_path / "graph" / "ontology.sqlite", row)
    labs = {r["condition"]["threshold"]: r for r in candidates.values()
            if r["condition"] and r["condition"]["type"] == "lab" and r["concept"]["code"] == "헤모글로빈"
            and "임신부" not in r["source"]["quote"]}
    assert {value: (r["condition"]["comparator"], r.get("audience")) for value, r in labs.items()} == {
        12: ("lt", None), 11: ("lt", "5세 미만 소아"),
    }
    assert labs[11]["audience_condition"] == {
        "type": "age", "threshold": 5, "comparator": "lt", "unit": "years", "source": labs[11]["source"],
    }
    assert labs[12]["exceptions"] == [labs[11]["l2_condition"]]
    assert "5세 미만 소아 11g/dL 미만" in labs[11]["source"]["quote"]
    assert {(r["condition"]["threshold"], r["condition"]["comparator"], r.get("audience"))
            for r in candidates.values() if "임신부" in r["source"]["quote"]} == {
        (10, "lte", None), (11, "lte", "임신부"),
    }
    assert {(r["condition"]["threshold"], r.get("audience"), r["condition"].get("context"))
            for r in candidates.values() if r["concept"] and r["concept"]["code"] == "hba1c"} == {
        (8, None, None), (7, "소아", None), (9, "성인", None), (6, None, "pre-treatment"),
    }


def test_rule_cli_applies_lab_audience_and_exception(tmp_path, monkeypatch, capsys):
    items, athena, _, _ = inputs(tmp_path)
    l1 = items / "mohw_drug.jsonl"
    revision = {**json.loads(l1.read_text()), "text": "헤모글로빈 12g/dL 미만 (5세 미만 소아 11g/dL 미만)"}
    l1.write_text(json.dumps(revision))
    graph, _, summary, unmatched = build(items, athena=athena)
    save(tmp_path / "graph", graph, summary, unmatched)
    database = tmp_path / "graph" / "ontology.sqlite"
    candidates = condition_candidates(database, revision)

    def ref(kind, threshold):
        return {"l2_condition": next(key for key, r in candidates.items()
                                    if r["condition"]["type"] == kind and r["condition"]["threshold"] == threshold)}

    general, pediatric = ref("lab", 12), ref("lab", 11)
    explicit = {"type": "all", "conditions": [pediatric, ref("age", 5)]}
    draft, facts = tmp_path / "draft.json", tmp_path / "facts.json"
    source = candidates[general["l2_condition"]]["source"]
    for when, age, number, context, expected in [
        (general, 4, 11.5, "", None),
        (pediatric, 4, 10.5, "", "covered"),
        (pediatric, 4, 10.5, "대상: 5세 미만 소아", "covered"),
        (pediatric, 5, 10.5, "대상: 5세 미만 소아", None),
        (explicit, 5, 10.5, "대상: 5세 미만 소아", None),
        ({**pediatric, "context": "대상: 5세 미만 소아"}, 4, 10.5, "", "covered"),
        ({**pediatric, "context": "pre-treatment"}, 4, 10.5, "대상: 5세 미만 소아", None),
        ({**pediatric, "context": "pre-treatment"}, 4, 10.5, "pre-treatment", "covered"),
        (general, 4, 10.5, "", "covered"),
        (general, 5, 11.5, "", "covered"),
        (general, None, 11.5, "", None),
    ]:
        draft.write_text(json.dumps({"schema_version": 1, "item_id": "dapa", "revision_id": "r1",
                                     "when": when, "outcome": {"status": "covered", "source": source}}))
        values = {"lab": {"헤모글로빈": {context: {"g/dL": number}}}}
        if age is not None:
            values["age"] = {"years": age}
        facts.write_text(json.dumps(values))
        monkeypatch.setattr(sys, "argv", ["rules", "evaluate", str(draft), str(facts),
                                          "--l1", str(l1), "--ontology", str(database), "--as-of", "20260601"])
        rules_main()
        outcome = json.loads(capsys.readouterr().out)["outcome"]
        assert (outcome["status"] if outcome else None) == expected
