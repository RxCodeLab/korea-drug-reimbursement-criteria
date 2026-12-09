import ast
import subprocess
import sys
from functools import cache
from graphlib import CycleError, TopologicalSorter
from importlib.machinery import PathFinder
from importlib.util import resolve_name
from pathlib import Path

import pytest


ROOT = Path(__file__).resolve().parents[1]
PACKAGE = "drug_criteria"
ROOT_SHIMS = {"build_site", "ingest", "search"}
CLI_MODULES = {
    f"{PACKAGE}.cli.{name}" for name in (
        "adjacent",
        "audit_attachment_cache",
        "audit_hira_drug",
        "audit_material_bridges",
        "audit_material_current",
        "build_material_history",
        "build_material_ledger",
        "build_material_ledger_sample",
        "build_mfds_db",
        "build_semantic_preview",
        "build_site",
        "check_site_links",
        "consolidate_benefit",
        "consolidate_drug",
        "conversion_factor",
        "copay_exception",
        "embed_items",
        "eval_search",
        "fetch_hira",
        "fetch_hira_products",
        "fetch_law",
        "fetch_law_benefit",
        "fetch_mfds",
        "fetch_qa_sources",
        "hira_drug",
        "hira_onc_notices",
        "ingest",
        "link_material_criteria",
        "measure_material_ledger",
        "onc_title_names",
        "ontology",
        "outline_export",
        "parse_benefit",
        "parse_hira_guideline",
        "parse_hira_onc",
        "relations",
        "rules",
        "replay_ledger",
        "search",
        "selective_benefit",
        "shadow_benefit",
        "verify",
    )
}
IMPLEMENTATION_ENTRIES = {
    "sources.law.drug",
}
PURE_MODULES = {
    "ontology.aliases", "rules.compare", "rules.evaluate", "l1.benefit_succession", "l1.ledger_schedule",
    "contracts.coverage_dates", "contracts.coverage_display", "contracts.ledger",
    "contracts.hira_records", "contracts.site_series", "contracts.onc_scope", "parsing.hira_dates",
    "contracts.drug_l1", "contracts.law_fields", "contracts.ledger_successions", "contracts.ingredient_keys",
    "contracts.criteria_constants", "contracts.criterion_text", "contracts.text_normalization", "parsing.outline",
    "contracts.table_records", "parsing.annex_titles", "parsing.hira_drug", "parsing.mfds_text",
    "parsing.table_grid", "parsing.table_ownership", "parsing.table_placement",
    "search.mfds_match", "site.data", "site.presentation.criterion", "site.presentation.tables", "contracts.table_text",
    "contracts.product_names", "contracts.public_paths", "search.names", "contracts.relations",
    "verify.site_links",
}
PURE_STDLIB = {"decimal", "itertools", "json", "operator", "__future__", "bisect", "collections", "collections.abc", "copy", "dataclasses", "hashlib", "re", "typing", "unicodedata", "xml.etree.ElementTree", "html", "html.parser", "datetime", "urllib.parse", "functools"}
IO_MEMBERS = {
    "accept", "bind", "connect", "create_connection", "exec_module", "file_digest", "get_data", "get_resource_reader",
    "get_source", "glob", "iterdir", "listen", "load_module", "mkdir", "open", "open_code", "read", "read_bytes",
    "read_text", "recv", "rglob", "send", "unlink", "urlopen", "write", "write_bytes", "write_text",
}
UNSAFE_NAMES = {
    "__builtins__", "__class__", "__dict__", "__getattribute__", "__globals__", "__import__", "__loader__",
    "__spec__", "__subclasses__", "breakpoint", "builtins", "eval", "exec", "getattr", "globals",
    "importlib", "input", "io", "locals", "open", "os", "pathlib", "print", "shutil", "socket", "sqlite3",
    "subprocess", "sys", "urllib", "vars",
}

ALLOWED_IMPORTS = {
    "cli.audit_material_bridges": {"infra.common", "verify.material_bridges"},
    "cli.audit_material_current": {"infra.common", "verify.audit_output", "verify.material_current"},
    "cli.build_material_history": {"infra.common", "l1.material_history", "verify.audit_output",
                                   "verify.material_history", "verify.material_snapshot"},
    "cli.build_material_ledger": {"infra.common", "verify.audit_output", "verify.material_snapshot"},
    "cli.build_material_ledger_sample": {"infra.common", "l1.material_sample", "verify.audit_output"},
    "cli.conversion_factor": {"contracts.coverage_dates", "contracts.ledger", "infra.common", "l1.conversion_factor",
                              "storage.l1", "verify.conversion_factor"},
    "cli.copay_exception": {"contracts.coverage_dates", "contracts.ledger", "infra.common", "l1.copay_exception",
                            "storage.l1", "verify.copay_exception"},
    "cli.selective_benefit": {"contracts.coverage_dates", "contracts.ledger", "infra.common", "l1.selective_benefit",
                              "storage.l1", "verify.selective_benefit"},
    "cli.eval_search": {"search.evaluation"},
    "cli.link_material_criteria": {"infra.common", "parsing.documents", "site.criterion", "site.data",
                                   "verify.audit_output", "verify.material_relations", "verify.series"},
    "cli.measure_material_ledger": {"contracts.ledger", "infra.common", "verify.material_measurements"},
    "cli.replay_ledger": {"contracts.coverage_dates", "contracts.ledger", "infra.common", "storage.l1",
                          "verify.audit_output"},
    "contracts.ledger": {"contracts.coverage_dates"},
    "l1.conversion_factor": {"parsing.conversion_factor"},
    "l1.copay_exception": {"l1.copay_exception_sources", "parsing.copay_exception"},
    "l1.copay_exception_sources": set(),
    "l1.selective_benefit": {"l1.selective_benefit_sources", "parsing.selective_benefit"},
    "l1.selective_benefit_sources": set(),
    "l1.ledger_schedule": set(),
    "l1.material_history": {"l1.material_ledger", "parsing.material_full"},
    "l1.material_ledger": {"parsing.material_full", "parsing.material_fx_annex"},
    "l1.material_sample": {"l1.material_ledger", "parsing.material_sample", "parsing.material_workbook"},
    "parsing.conversion_factor": {"parsing.documents"},
    "parsing.copay_exception": {"parsing.conversion_factor", "parsing.documents"},
    "parsing.selective_benefit": {"parsing.conversion_factor", "parsing.documents"},
    "parsing.material_bridge_annex": {"parsing.material_workbook"},
    "parsing.material_december_annex": {"parsing.material_hira_reference", "parsing.material_workbook"},
    "parsing.material_full": {"parsing.material_workbook"},
    "parsing.material_fx_annex": {"parsing.material_workbook"},
    "parsing.material_hira_reference": {"parsing.material_workbook"},
    "parsing.material_sample": {"parsing.material_hira_reference", "parsing.material_workbook"},
    "parsing.material_workbook": {"contracts.coverage_dates"},
    "search.evaluation": {"contracts.coverage_dates", "search.evaluation_inputs", "search.evaluation_legacy",
                           "search.evaluation_records", "search.local", "storage.search_records"},
    "search.evaluation_inputs": {"search.evaluation_records"},
    "search.evaluation_legacy": {"search.evaluation_records", "search.local"},
    "search.evaluation_records": set(),
    "verify.audit_output": {"contracts.paths"},
    "verify.site_links": set(),
    "verify.conversion_factor": {"contracts.ledger", "l1.conversion_factor"},
    "verify.copay_exception": {"contracts.ledger", "l1.copay_exception", "l1.copay_exception_sources"},
    "verify.selective_benefit": {"contracts.ledger", "l1.selective_benefit"},
    "verify.material_bridges": {"l1.material_history", "l1.material_ledger", "parsing.material_bridge_annex",
                                "parsing.material_full", "parsing.material_hira_reference"},
    "verify.material_current": {"parsing.material_december_annex", "parsing.material_hira_reference",
                                "parsing.material_workbook", "verify.material_measurements"},
    "verify.material_history": {"contracts.ledger", "l1.ledger_schedule", "l1.material_history",
                                "l1.material_ledger", "verify.material_measurements", "verify.material_snapshot"},
    "verify.material_measurements": {"l1.ledger_schedule", "l1.material_ledger", "parsing.material_full",
                                     "parsing.material_hira_reference", "parsing.material_workbook"},
    "verify.material_relations": {"contracts.ledger", "infra.common", "l1.benefit_inputs", "l1.benefit_records",
                                  "l1.benefit_succession", "l1.ledger_schedule", "l1.material_history",
                                  "l1.material_ledger", "parsing.documents", "verify.material_history",
                                  "verify.material_snapshot"},
    "verify.material_snapshot": {"contracts.ledger", "l1.material_ledger"},
    "cli.adjacent": {"l1.adjacent", "l1.drug_price", "sources.law.adjacent"},
    "l1.drug_price": {"infra.common", "l1.adjacent", "parsing.documents", "parsing.drug_price", "sources.law.adjacent",
                      "sources.law.benefit", "storage.l1"},
    "parsing.drug_price": {"parsing.adjacent", "parsing.documents"},
    "l1.adjacent": {"infra.common", "parsing.adjacent", "parsing.documents", "sources.law.adjacent",
                    "sources.law.benefit", "storage.l1"},
    "parsing.adjacent": {"parsing.documents"},
    "sources.law.adjacent": {"infra.checked_files", "infra.common", "sources.law.benefit", "sources.law.drug"},
    "cli.audit_attachment_cache": {
        "contracts.research_paths", "infra.attachment_urls", "infra.common", "sources.hira.cache",
    },
    "cli.audit_hira_drug": {
        "contracts.paths", "infra.checked_files", "infra.common", "l1.drug_evidence", "l1.mohw_drug",
        "parsing.hira_drug", "sources.hira.drug_portal", "storage.hira_snapshot", "storage.l1",
        "storage.normalized", "verify.hira_audit", "verify.hira_snapshot",
    },
    "cli.check_site_links": {"verify.site_links"},
    "cli.build_mfds_db": {"contracts.mfds_paths", "storage.mfds_db"},
    "cli.build_semantic_preview": {"contracts.paths", "site.semantic.build"},
    "cli.embed_items": {"contracts.paths", "contracts.research_paths", "infra.common", "search.semantic.build"},
    "cli.rules": {
        "contracts.paths", "contracts.research_paths", "ontology.aliases", "rules.compare", "rules.evaluate",
        "rules.ontology", "sources.law.adjacent", "storage.rule_audit", "storage.rule_review",
    },
    "cli.build_site": {
        "contracts.paths", "contracts.publication", "contracts.site_series", "infra.common", "ingest.publication", "site.build",
        "site.inputs", "site.publish", "storage.criteria_db", "storage.fingerprints", "storage.normalized", "storage.qa_sources",
        "l1.drug_evidence", "parsing.documents", "storage.l1", "verify.book_text", "verify.hira_audit", "verify.hira_snapshot", "verify.series", "verify.coverage", "site.urls",
        "verify.relation_publication", "search.product_membership",
        "site.semantic.publication", "verify.hira_faq",
    },
    "cli.consolidate_benefit": {
        "contracts.paths", "contracts.research_paths", "l1.benefit_audit", "sources.law.benefit", "storage.l1",
    },
    "cli.consolidate_drug": {
        "contracts.paths", "infra.common", "l1.drug_evidence", "l1.mohw_drug", "parsing.hira_drug", "storage.l1",
    },
    "cli.fetch_hira": {
        "contracts.research_paths", "infra.checked_files", "infra.common", "parsing.hira_guideline_pdf",
        "parsing.hira_onc_history", "sources.hira.boards",
        "sources.hira.cache", "sources.hira.guideline", "sources.hira.onc",
    },
    "cli.fetch_hira_products": {"contracts.hira_products", "contracts.paths", "infra.common", "sources.hira.products",
                                "storage.hira_products"},
    "cli.fetch_law": {"sources.law.drug"},
    "cli.fetch_law_benefit": {
        "contracts.research_paths", "infra.attachment_refresh", "infra.checked_files", "sources.law.benefit", "storage.l1",
    },
    "cli.fetch_qa_sources": {
        "contracts.paths", "infra.attachment_urls", "infra.checked_files", "infra.common",
        "sources.hira.qa", "sources.law.drug", "sources.law.mohw", "sources.law.renditions", "storage.qa_sources",
    },
    "cli.fetch_mfds": {"infra.common", "sources.mfds.collector", "storage.mfds_state"},
    "cli.hira_drug": {
        "contracts.criteria_constants", "contracts.text_normalization", "infra.common", "l1.drug_evidence",
        "parsing.hira_drug", "sources.hira.cache", "storage.hira_snapshot", "storage.normalized",
        "verify.hira_audit", "verify.hira_snapshot",
    },
    "cli.ingest": {"contracts.publication", "ingest.drug", "parsing.documents", "verify.hira_snapshot"},
    "cli.ontology": {"contracts.paths", "ontology.build", "ontology.hira_snapshot", "ontology.output", "ontology.schema"},
    "cli.relations": {"contracts.ingredient_keys", "contracts.onc_titles", "contracts.paths", "contracts.relations",
                      "l1.drug_evidence", "ontology.relations", "verify.relation_publication", "verify.relations"},
    "contracts.relations": set(),
    "ontology.relations": {"contracts.coverage_display", "contracts.ingredient_keys", "contracts.onc_titles", "contracts.relations"},
    "contracts.ingredient_keys": set(),
    "search.drug_targets": {"contracts.criterion_codes", "contracts.ingredient_keys", "contracts.moiety_synonyms",
                            "contracts.product_names",
                            "search.product_membership", "search.query_shape"},
    "search.product_membership": {"contracts.ingredient_keys", "contracts.moiety_synonyms", "contracts.product_names"},
    "search.hira_faq": {"search.drug_targets", "search.names", "search.product_identity", "search.products",
                        "search.query_shape"},
    "verify.hira_faq": {"infra.common", "parsing.documents", "sources.hira.boards", "sources.hira.cache",
                        "verify.series"},
    "contracts.moiety_synonyms": set(),
    "contracts.instruction_placements": set(),
    "site.targets": {"contracts.coverage_dates", "contracts.hira_products", "contracts.site_series", "search.drug_targets",
                     "search.names", "site.assets", "site.coverage", "site.criterion", "site.metadata", "site.urls"},
    "verify.relation_publication": {"contracts.paths", "contracts.relations", "parsing.hira_guideline_pdf",
                                    "parsing.hira_onc_history", "sources.hira.boards"},
    "verify.relations": {"contracts.relations", "parsing.documents", "parsing.hira_drug"},
    "cli.outline_export": {"ingest.outline_export"},
    "cli.parse_benefit": {
        "contracts.research_paths", "infra.checked_files", "infra.common", "l1.benefit_inputs",
        "parsing.benefit", "sources.law.benefit",
    },
    "cli.parse_hira_guideline": {"contracts.research_paths", "l1.hira_guideline"},
    "cli.parse_hira_onc": {"contracts.research_paths", "l1.hira_onc"},
    "cli.hira_onc_notices": {
        "contracts.coverage_dates", "contracts.paths", "contracts.research_paths", "infra.common",
        "l1.hira_onc_notices", "parsing.documents", "verify.onc_notices",
    },
    "cli.search": {
        "contracts.hira_products", "contracts.paths", "contracts.site_series", "contracts.criterion_codes", "search.local",
        "search.drug_targets", "search.products", "search.query_shape",
        "site.presentation.search_report",
        "storage.search_records",
    },
    "cli.shadow_benefit": {
        "infra.checked_files", "infra.common", "l1.benefit_inputs", "l1.benefit_records",
        "l1.benefit_succession", "l1.mohw_benefit", "parsing.benefit", "parsing.documents",
        "site.build", "site.criterion", "site.data", "site.inputs", "sources.law.benefit", "verify.series",
    },
    "cli.verify": {"contracts.paths", "contracts.publication", "contracts.site_series", "site.urls",
                   "verify.coverage", "verify.runner", "verify.series"},
    "contracts.criteria_constants": set(),
    "contracts.criterion_text": {
        "contracts.criteria_constants", "contracts.table_records", "contracts.text_normalization",
    },
    "contracts.drug_l1": set(),
    "contracts.ledger_successions": set(),
    "contracts.hira_records": set(),
    "contracts.law_fields": set(),
    "contracts.hira_products": set(),
    "contracts.lookup_scoring": set(),
    "contracts.mfds_paths": {"contracts.paths"},
    "contracts.paths": set(),
    "contracts.product_names": set(),
    "contracts.coverage_dates": set(),
    "contracts.coverage_display": {"contracts.text_normalization"},
    "contracts.public_paths": set(),
    "contracts.publication": {"contracts.site_series"},
    "contracts.site_series": set(),
    "contracts.onc_scope": set(),
    "contracts.onc_titles": set(),
    "cli.onc_title_names": {"contracts.onc_titles", "contracts.paths", "storage.mfds"},
    "contracts.research_paths": {"contracts.paths"},
    "contracts.table_records": set(),
    "contracts.table_text": {"contracts.table_records"},
    "contracts.text_normalization": set(),
    "infra.attachment_refresh": {"infra.common"},
    "infra.pagination": set(),
    "infra.attachment_urls": {"infra.common"},
    "infra.checked_files": {"infra.common"},
    "infra.clock": set(),
    "infra.common": {"contracts.paths"},
    "ingest.drug": {
        "contracts.criteria_constants", "contracts.criterion_text", "contracts.text_normalization",
        "infra.common", "ingest.paragraphs", "parsing.criteria_annex",
        "parsing.documents", "parsing.shared_qa", "sources.law.renditions", "storage.fingerprints",
        "storage.normalized", "storage.qa_sources", "storage.shared_qa",
    },
    "ingest.outline_export": {
        "contracts.table_records", "contracts.table_text", "infra.common", "parsing.outline",
        "storage.criteria_db", "storage.fingerprints",
    },
    "ingest.paragraphs": {
        "contracts.criterion_text", "contracts.publication", "parsing.documents", "sources.law.renditions",
    },
    "ingest.publication": {
        "contracts.criterion_text", "ingest.paragraphs",
    },
    "l1.benefit_audit": {
        "infra.checked_files", "l1.benefit_inputs", "l1.benefit_portal", "l1.benefit_records",
        "l1.mohw_benefit", "sources.law.benefit", "storage.l1",
    },
    "l1.benefit_effective": {"l1.benefit_patch", "l1.benefit_records", "parsing.benefit"},
    "l1.benefit_inputs": {
        "contracts.instruction_placements", "infra.common", "parsing.benefit", "parsing.documents", "sources.law.benefit",
        "sources.law.renditions",
    },
    "l1.benefit_patch": {"l1.benefit_records", "parsing.benefit"},
    "l1.benefit_portal": {
        "infra.common", "l1.benefit_patch", "l1.benefit_records", "parsing.benefit", "parsing.hira_drug",
    },
    "l1.benefit_records": {"contracts.text_normalization", "infra.common"},
    "l1.benefit_succession": set(),
    "l1.drug_evidence": {
        "contracts.criteria_constants", "contracts.drug_l1", "contracts.law_fields", "contracts.publication",
        "contracts.text_normalization", "infra.common", "l1.mohw_drug", "parsing.hira_drug",
        "sources.hira.cache", "sources.hira.drug_portal", "storage.l1",
    },
    "l1.hira_guideline": {
        "contracts.hira_records", "infra.checked_files", "l1.hira_records", "parsing.hira_dates",
        "parsing.hira_guideline", "storage.l1",
    },
    "l1.hira_onc": {
        "contracts.hira_records", "l1.hira_onc_changes", "l1.hira_onc_reconciliation", "l1.hira_records",
        "parsing.documents", "parsing.hira_onc", "parsing.hira_onc_history", "parsing.hira_onc_pdf",
        "storage.l1",
    },
    "l1.hira_onc_changes": {"contracts.hira_records", "parsing.hira_onc"},
    "l1.hira_onc_notices": {
        "contracts.ledger", "contracts.onc_scope", "contracts.onc_titles", "l1.hira_records", "parsing.documents",
        "parsing.hira_dates",
        "parsing.hira_onc", "parsing.hira_onc_notices", "sources.hira.onc", "storage.l1",
    },
    "l1.hira_onc_reconciliation": {"parsing.hira_onc"},
    "l1.hira_records": {"contracts.hira_records", "contracts.text_normalization", "infra.checked_files"},
    "l1.mohw_benefit": {
        "contracts.ledger_successions", "infra.common", "l1.benefit_effective", "l1.benefit_patch", "l1.benefit_portal", "l1.benefit_records",
        "parsing.benefit", "sources.law.benefit",
    },
    "l1.mohw_drug": {
        "contracts.criteria_constants", "contracts.drug_l1", "contracts.law_fields", "contracts.ledger_successions",
        "contracts.text_normalization", "infra.checked_files", "infra.common", "parsing.documents",
        "parsing.hira_drug", "storage.l1",
    },
    "parsing.annex_boundaries": {
        "contracts.criteria_constants", "contracts.text_normalization", "parsing.annex_titles",
        "parsing.table_ownership", "parsing.table_placement",
    },
    "parsing.annex_titles": {"contracts.criteria_constants"},
    "parsing.benefit": {"contracts.text_normalization", "parsing.documents", "parsing.table_placement"},
    "parsing.criteria_annex": {
        "contracts.criteria_constants", "contracts.table_records", "contracts.text_normalization",
        "parsing.annex_boundaries", "parsing.documents", "parsing.outline", "parsing.shared_qa",
        "parsing.table_placement",
    },
    "parsing.documents": {
        "contracts.table_records", "contracts.text_normalization", "parsing.table_grid",
        "parsing.table_placement",
    },
    "parsing.hira_dates": set(),
    "parsing.hira_drug": {"contracts.text_normalization"},
    "parsing.hira_guideline": {"contracts.hira_records", "parsing.documents", "parsing.hira_dates"},
    "parsing.hira_guideline_pdf": set(),
    "parsing.hira_onc": {
        "contracts.hira_records", "contracts.text_normalization", "parsing.documents", "parsing.hira_dates",
    },
    "parsing.hira_onc_history": {"parsing.hira_dates"},
    "parsing.hira_onc_notices": {"parsing.documents", "parsing.hira_dates", "parsing.hira_onc"},
    "parsing.hira_onc_pdf": {"contracts.hira_records", "parsing.hira_onc", "parsing.hira_onc_history"},
    "parsing.mfds_text": {"contracts.criteria_constants"},
    "parsing.outline": {"contracts.criteria_constants", "contracts.table_records", "contracts.table_text"},
    "parsing.shared_qa": {
        "contracts.table_records", "contracts.text_normalization", "parsing.outline", "parsing.table_placement",
    },
    "parsing.table_grid": {"contracts.table_records"},
    "parsing.table_ownership": {
        "contracts.criteria_constants", "contracts.text_normalization", "parsing.table_grid",
    },
    "parsing.table_placement": {
        "contracts.table_records", "contracts.table_text", "contracts.text_normalization", "parsing.table_grid",
    },
    "ontology.aliases": {"contracts.text_normalization"},
    "ontology.build": {"ontology.clinical", "ontology.drugs", "ontology.schema", "ontology.vocabulary",
                       "storage.fingerprints", "storage.hira_snapshot"},
    "ontology.clinical": {"ontology.schema", "ontology.vocabulary"},
    "ontology.drugs": {"contracts.product_names", "ontology.clinical", "ontology.schema", "storage.mfds_public"},
    "ontology.hira_snapshot": set(),
    "ontology.output": {"ontology.schema"},
    "ontology.schema": set(),
    "ontology.vocabulary": {"ontology.schema"},
    "rules.evaluate": set(),
    "rules.ontology": {"ontology.schema"},
    "rules.compare": {"contracts.text_normalization", "ontology.aliases", "rules.evaluate", "storage.rule_defaults"},
    "search.semantic.build": {"storage.semantic"},
    "site.semantic.build": {"search.semantic.build", "site.publish"},
    "site.semantic.publication": {"contracts.criterion_text", "contracts.lookup_scoring", "infra.common", "search.local", "search.semantic.build", "site.urls", "storage.semantic"},
    "storage.rule_audit": {"contracts.paths", "storage.rule_defaults"},
    "storage.rule_defaults": set(),
    "storage.rule_review": {"contracts.paths", "storage.rule_defaults"},
    "storage.semantic": {"infra.common"},
    "contracts.criterion_codes": {"contracts.hira_products"},
    "search.indexes": {"contracts.criteria_constants", "contracts.criterion_text", "contracts.site_series", "contracts.criterion_codes"},
    "search.local": {"contracts.criteria_constants", "contracts.lookup_scoring", "contracts.site_series",
                     "contracts.criterion_codes", "search.query_shape", "storage.search_records"},
    "search.mfds_indexes": {"contracts.product_names", "search.names"},
    "search.mfds_match": set(),
    "search.products": {"contracts.criteria_constants", "contracts.hira_products", "contracts.ingredient_keys", "contracts.product_names",
                        "contracts.coverage_dates", "contracts.criterion_codes", "search.names", "search.product_identity",
                        "search.product_membership", "search.query_shape"},
    "search.product_identity": {"contracts.criteria_constants", "contracts.hira_products", "contracts.product_names", "search.query_shape"},
    "search.product_shards": {"contracts.hira_products", "search.query_shape"},
    "search.query_shape": {"contracts.criteria_constants", "contracts.criterion_codes"},
    "search.names": {"contracts.criteria_constants", "contracts.product_names", "search.mfds_match"},
    "site.annex": {"contracts.public_paths", "site.criterion", "site.metadata"},
    "site.assets": set(),
    "site.build": {
        "contracts.hira_products", "search.drug_targets", "search.indexes", "search.mfds_indexes", "search.names",
        "search.products", "search.product_shards", "search.hira_faq", "site.annex", "site.assets", "site.criterion",
        "site.changes", "site.coverage", "site.data", "site.home", "site.inputs", "site.metadata", "site.presentation.tables",
        "site.targets", "site.urls",
    },
    "site.changes": {"contracts.coverage_dates", "contracts.site_series", "search.names", "site.assets", "site.urls"},
    "site.coverage": {"contracts.coverage_display", "site.assets"},
    "site.criterion": {"contracts.coverage_dates", "contracts.site_series", "search.names", "site.assets", "site.coverage", "site.metadata", "site.presentation.body", "site.urls"},
    "site.data": {"contracts.criterion_text", "contracts.site_series"},
    "site.home": {"contracts.criteria_constants", "contracts.hira_products", "contracts.site_series", "search.drug_targets", "search.names", "site.assets", "site.coverage", "site.metadata", "site.urls"},
    "site.inputs": {
        "contracts.publication", "storage.class_names", "storage.hira_products", "storage.hira_snapshot", "storage.mfds_public",
        "storage.mfds_state",
    },
    "site.metadata": {"search.names", "site.assets", "site.urls"},
    "site.presentation.body": {
        "contracts.criteria_constants", "contracts.table_records", "site.presentation.criterion",
        "site.presentation.tables",
    },
    "site.presentation.criterion": {"contracts.criterion_text"},
    "site.presentation.search_report": {
        "contracts.criteria_constants", "contracts.hira_products", "contracts.site_series", "search.local", "site.urls",
    },
    "site.presentation.tables": {"contracts.public_paths", "contracts.table_records"},
    "site.publish": set(),
    "site.urls": set(),
    "sources.hira.boards": {"infra.pagination", "parsing.hira_dates", "parsing.hira_drug", "sources.hira.cache"},
    "sources.hira.cache": {
        "contracts.criteria_constants", "contracts.research_paths", "contracts.text_normalization",
        "infra.attachment_refresh", "infra.attachment_urls", "infra.checked_files", "infra.common", "parsing.hira_drug",
    },
    "sources.hira.drug_portal": {
        "contracts.law_fields", "infra.checked_files", "infra.common", "parsing.hira_drug", "sources.law.drug",
    },
    "sources.hira.guideline": {"infra.pagination", "parsing.hira_dates", "sources.hira.boards"},
    "sources.hira.products": {"contracts.hira_products", "infra.common"},
    "sources.hira.qa": {
        "infra.checked_files", "infra.common", "parsing.documents", "parsing.hira_drug",
        "sources.hira.boards", "sources.hira.cache", "sources.law.drug",
    },
    "sources.hira.onc": {"parsing.documents", "parsing.hira_dates", "parsing.hira_onc_history"},
    "sources.law.benefit": {
        "contracts.research_paths", "infra.attachment_refresh", "infra.attachment_urls", "infra.checked_files", "infra.common", "parsing.hira_drug",
        "sources.hira.drug_portal", "sources.law.drug",
    },
    "sources.law.drug": {"infra.common", "infra.pagination"},
    "sources.law.mohw": {
        "infra.attachment_urls", "infra.checked_files", "infra.common", "parsing.documents",
        "parsing.hira_dates", "sources.law.drug", "sources.law.renditions",
    },
    "sources.law.renditions": {"infra.common"},
    "sources.mfds.client": {
        "contracts.criteria_constants", "infra.common", "parsing.mfds_text", "sources.mfds.history_html",
        "sources.mfds.merge",
    },
    "sources.mfds.collector": {
        "contracts.criteria_constants", "contracts.mfds_paths", "infra.clock", "infra.common",
        "parsing.mfds_text", "sources.mfds.client", "sources.mfds.history_html", "sources.mfds.merge",
    },
    "sources.mfds.history_html": {"contracts.criteria_constants", "parsing.mfds_text"},
    "sources.mfds.merge": {
        "contracts.criteria_constants", "infra.clock", "infra.common", "parsing.mfds_text",
        "sources.mfds.history_html",
    },
    "storage.class_names": {"contracts.paths"},
    "storage.criteria_db": {"infra.common"},
    "storage.fingerprints": {"infra.common"},
    "storage.hira_snapshot": {"infra.common"},
    "storage.l1": {"infra.checked_files", "infra.common"},
    "storage.mfds": {"contracts.criteria_constants", "contracts.mfds_paths", "infra.clock", "infra.common"},
    "storage.mfds_db": {"contracts.criteria_constants", "storage.mfds", "storage.mfds_state"},
    "storage.mfds_public": {"infra.common"},
    "storage.mfds_state": {"infra.common"},
    "storage.normalized": {"contracts.criteria_constants", "contracts.paths"},
    "storage.qa_sources": {"contracts.criteria_constants", "infra.checked_files", "infra.common"},
    "storage.hira_products": {"contracts.hira_products", "infra.checked_files", "infra.common"},
    "storage.search_records": {
        "contracts.coverage_display", "contracts.criteria_constants", "contracts.hira_products", "contracts.paths", "storage.fingerprints",
    },
    "storage.shared_qa": {"infra.common"},
    "verify.db": {"contracts.criteria_constants"},
    "verify.hira_audit": {
        "contracts.criteria_constants", "contracts.text_normalization", "l1.drug_evidence",
        "parsing.hira_drug", "sources.hira.cache", "verify.hira_snapshot",
    },
    "verify.hira_snapshot": {
        "contracts.criteria_constants", "contracts.text_normalization", "infra.common", "l1.drug_evidence",
        "parsing.hira_drug", "storage.hira_snapshot",
    },
    "verify.law": {
        "contracts.criteria_constants", "contracts.text_normalization", "infra.common", "parsing.documents",
        "parsing.shared_qa", "sources.law.renditions", "storage.class_names", "storage.qa_sources", "storage.shared_qa",
        "verify.hira_snapshot", "verify.outline", "verify.tables",
    },
    "verify.mfds": {"storage.mfds"},
    "verify.outline": {"parsing.outline"},
    "verify.runner": {
        "infra.common", "parsing.documents", "parsing.outline", "storage.mfds", "storage.normalized",
        "verify.db", "verify.law", "verify.mfds", "verify.outline", "verify.tables",
    },
    "verify.book_text": {"contracts.lookup_scoring", "contracts.table_records"},
    "verify.coverage": {"contracts.coverage_dates", "contracts.coverage_display", "contracts.hira_products", "contracts.paths",
                        "contracts.onc_titles", "contracts.site_series", "infra.common", "l1.benefit_succession",
                        "contracts.criterion_codes", "contracts.ledger_successions", "verify.series"},
    "verify.onc_notices": {"contracts.coverage_dates", "contracts.ledger", "contracts.onc_scope", "contracts.onc_titles",
                           "infra.common"},
    "verify.series": {
        "contracts.onc_titles", "contracts.paths", "contracts.site_series", "infra.common", "verify.onc_notices", "l1.benefit_inputs", "l1.mohw_benefit",
        "parsing.hira_dates", "parsing.hira_guideline", "parsing.hira_guideline_pdf", "parsing.hira_onc", "parsing.hira_onc_history", "parsing.hira_onc_pdf", "sources.hira.boards", "sources.hira.cache", "sources.law.benefit",
    },
    "verify.tables": {
        "contracts.criteria_constants", "contracts.table_records", "contracts.table_text",
        "parsing.criteria_annex", "parsing.documents",
    },
}

LAYER_IMPORTS = {
    "contracts": set(),
    "infra": {"contracts"},
    "sources": {"contracts", "infra", "parsing"},
    "parsing": {"contracts"},
    "storage": {"contracts", "infra"},
    "ingest": {"contracts", "infra", "parsing", "sources", "storage"},
    "l1": {"contracts", "infra", "parsing", "sources", "storage"},
    "verify": {"contracts", "infra", "l1", "parsing", "sources", "storage"},
    "ontology": {"contracts", "storage"},
    "rules": {"contracts", "l1", "ontology", "storage"},
    "search": {"contracts", "storage"},
    "site": {"contracts", "infra", "storage", "search"},
}
CROSS_LAYER_EXCEPTIONS = set()


@cache
def project_spec(module):
    parent, _, leaf = module.rpartition(".")
    if parent:
        spec = project_spec(parent)
        if spec is None or spec.submodule_search_locations is None:
            return None
        locations = spec.submodule_search_locations
    else:
        locations = [str(ROOT)]
    spec = PathFinder.find_spec(leaf, locations)
    if spec is None:
        return None
    paths = [spec.origin] if spec.origin else spec.submodule_search_locations or []
    if any(Path(path).resolve().is_relative_to(ROOT) for path in paths):
        return spec
    return None


@pytest.fixture(scope="module")
def modules():
    paths = set((ROOT / PACKAGE).rglob("*.py")) | set(ROOT.glob("*.py"))
    modules = {}
    for path in sorted(paths):
        parts = path.relative_to(ROOT).with_suffix("").parts
        if parts[-1] == "__init__":
            parts = parts[:-1]
        name = ".".join(parts)
        assert name not in modules, name
        spec = project_spec(name)
        assert spec is not None and Path(spec.origin) == path, name
        modules[name] = ast.parse(path.read_bytes(), filename=str(path))
    return modules


def imported_modules(module, tree):
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            yield from (alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            source = node.module or ""
            if node.level:
                spec = project_spec(module)
                package = module if spec.submodule_search_locations is not None else module.rpartition(".")[0]
                assert package, f"{module}:{node.lineno}에 잘못된 상대 import가 있습니다"
                source = resolve_name("." * node.level + source, package)
            yield source
            for alias in node.names:
                candidate = f"{source}.{alias.name}"
                if project_spec(candidate) is not None:
                    yield candidate


def project_imports(imports):
    for name in imports:
        parts = name.split(".")
        for length in range(1, len(parts) + 1):
            candidate = ".".join(parts[:length])
            if project_spec(candidate) is not None:
                yield candidate


def has_main_entry(module, tree):
    if module.rsplit(".", 1)[-1] == "__main__":
        return True
    for statement in tree.body:
        if isinstance(statement, ast.If):
            for condition in ast.walk(statement.test):
                match condition:
                    case (ast.Compare(left=ast.Name(id="__name__"), ops=[ast.Eq()],
                                      comparators=[ast.Constant(value="__main__")])
                          | ast.Compare(left=ast.Constant(value="__main__"), ops=[ast.Eq()],
                                        comparators=[ast.Name(id="__name__")])):
                        return True
    return False


def implementation_name(module):
    return module.removeprefix(f"{PACKAGE}.")


@pytest.fixture(scope="module")
def import_graph(modules):
    graph = {}
    for module, tree in modules.items():
        imports = set(imported_modules(module, tree))
        assert not any(name.partition(".")[0] == "importlib" for name in imports), module
        assert not any(name.partition(".")[0] == "scripts" for name in imports), module
        assert all(not isinstance(node, ast.Name) or node.id != "__import__" for node in ast.walk(tree)), module
        graph[module] = (set(project_imports(imports)) & modules.keys()) - {module}

        assert "runpy" not in imports, module
    return graph


def test_project_import_graph(import_graph):
    expected = {f"{PACKAGE}.{name}": {f"{PACKAGE}.{target}" for target in targets}
                for name, targets in ALLOWED_IMPORTS.items()}
    expected[PACKAGE] = set()
    expected.update({
        "build_site": {f"{PACKAGE}.cli.build_site"},
        "ingest": {f"{PACKAGE}.cli.ingest"},
        "search": {f"{PACKAGE}.cli.search"},
    })
    assert import_graph.keys() == expected.keys(), sorted(import_graph.keys() ^ expected.keys())
    for module, targets in import_graph.items():
        dependencies = targets - {PACKAGE}
        assert dependencies == expected[module], (module, dependencies ^ expected[module])
        if module not in ROOT_SHIMS:
            assert targets.isdisjoint(CLI_MODULES | ROOT_SHIMS), (module, targets)
    try:
        tuple(TopologicalSorter(import_graph).static_order())
    except CycleError as exc:
        pytest.fail("순환 import: " + " → ".join(exc.args[1]))


def test_cross_layer_imports(import_graph):
    exceptions = set()
    for module, targets in import_graph.items():
        if module == PACKAGE or module in CLI_MODULES | ROOT_SHIMS:
            continue
        source = implementation_name(module)
        layer = source.partition(".")[0]
        allowed = LAYER_IMPORTS[layer] | {layer}
        for target in targets - {PACKAGE}:
            dependency = implementation_name(target)
            if dependency.partition(".")[0] not in allowed:
                exceptions.add((source, dependency))
    assert exceptions == CROSS_LAYER_EXCEPTIONS, sorted(exceptions ^ CROSS_LAYER_EXCEPTIONS)


def test_main_entries_are_classified(modules):
    entries = {name for name, tree in modules.items() if has_main_entry(name, tree)}
    implementations = {f"{PACKAGE}.{name}" for name in IMPLEMENTATION_ENTRIES}
    expected = CLI_MODULES | implementations | ROOT_SHIMS
    assert entries == expected, sorted(entries ^ expected)


@pytest.mark.parametrize("path", sorted((ROOT / "scripts").glob("*.py")), ids=lambda path: path.name)
def test_script_delegates_to_one_cli(path):
    target = f"{PACKAGE}.cli.{path.stem}"
    assert target in CLI_MODULES
    expected = ast.parse(f'from {target} import main\nif __name__ == "__main__":\n    main()')
    assert ast.dump(ast.parse(path.read_text())) == ast.dump(expected)


def test_pure_modules_have_no_io(modules):
    pure = {f"{PACKAGE}.{name}" for name in PURE_MODULES}
    for module in sorted(pure):
        tree = modules[module]
        imports = set(imported_modules(module, tree))
        standard = {name for name in imports if project_spec(name) is None}
        assert standard <= PURE_STDLIB, (module, standard - PURE_STDLIB)
        project = set(project_imports(imports)) & modules.keys()
        resources = f"{PACKAGE}.storage.rule_defaults"
        if module == f"{PACKAGE}.rules.compare":
            declarations = [node for node in tree.body if isinstance(node, ast.ImportFrom) and node.module == resources]
            assert len(declarations) == 1
            assert {alias.name for alias in declarations[0].names} == {"l2_mappings", "rule_schema"}
            project.discard(resources)
        assert project <= pure | {PACKAGE}, (module, project - pure - {PACKAGE})
        for node in ast.walk(tree):
            if isinstance(node, ast.Name):
                assert node.id not in UNSAFE_NAMES, (module, node.lineno, node.id)
            elif isinstance(node, ast.Attribute):
                assert node.attr not in IO_MEMBERS | UNSAFE_NAMES, (module, node.lineno, node.attr)
            elif isinstance(node, ast.alias):
                assert node.name not in IO_MEMBERS | UNSAFE_NAMES | {"*"}, (module, node.lineno, node.name)


def test_build_site_import_does_not_load_other_cli_dependencies():
    subprocess.run(
        [sys.executable, "-c", "import sys; import drug_criteria.site.build; "
         "assert {'drug_criteria.sources.mfds.collector', 'drug_criteria.search.local', "
         "'drug_criteria.parsing.documents', 'pypdf', 'sqlite3', 'webbrowser'}.isdisjoint(sys.modules), "
         "sys.modules.keys(); "
         "assert all(not name.startswith('drug_criteria.cli.') for name in sys.modules)"],
        cwd=ROOT,
        check=True,
    )


@pytest.mark.parametrize("name", ["build_mfds_db", "build_site", "fetch_law", "fetch_mfds", "hira_drug", "search"])
def test_public_cli_help_uses_public_module_name(name):
    module = f"{PACKAGE}.cli.{name}"
    result = subprocess.run(
        [sys.executable, "-m", module, "--help"], cwd=ROOT, capture_output=True, text=True, check=True,
    )
    assert result.stdout.splitlines()[0].removeprefix("사용법: ").removeprefix("usage: ").startswith(
        f"python -m {module} "
    )


def test_site_build_import_stays_within_publication_layers():
    subprocess.run(
        [sys.executable, "-c", """
import sys
import drug_criteria.site.build

forbidden = (
    "drug_criteria.parsing", "drug_criteria.sources", "drug_criteria.ingest",
    "drug_criteria.l1", "drug_criteria.verify", "drug_criteria.ontology", "drug_criteria.rules",
    "drug_criteria.site.semantic", "drug_criteria.search.semantic", "onnxruntime", "tokenizers", "numpy",
    "rhwp", "pypdf",
)
loaded = sorted(name for name in sys.modules
                if any(name == prefix or name.startswith(prefix + ".") for prefix in forbidden))
assert not loaded, loaded
"""],
        cwd=ROOT,
        check=True,
    )


def test_publication_cannot_import_rules_or_semantic_preview(import_graph):
    roots = {f"{PACKAGE}.cli.{name}" for name in (
        "ingest", "verify", "build_site", "build_mfds_db", "outline_export",
    )}
    roots.update(name for name in import_graph if name.startswith(f"{PACKAGE}.site.")
                 and not name.startswith(f"{PACKAGE}.site.semantic."))
    seen = set()
    pending = list(roots)
    while pending:
        name = pending.pop()
        if name not in seen:
            pending.extend(import_graph[name])
            seen.add(name)
    forbidden = ("ontology.", "rules.", "storage.rule_", "site.semantic.build")
    assert not sorted(name for name in seen if implementation_name(name).startswith(forbidden))
