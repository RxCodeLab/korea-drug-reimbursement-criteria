import ast
import subprocess
import sys
from graphlib import CycleError, TopologicalSorter
from pathlib import Path

import pytest


ROOT = Path(__file__).resolve().parents[1]
CLI_MODULES = {
    "build_mfds_db", "build_site", "fetch_law", "fetch_mfds", "ingest", "outline_export", "search", "verify",
}
PURE_MODULES = {"criteria_constants", "mfds_match", "outline", "site_data", "tables", "text_normalization"}
PURE_STDLIB = {"__future__", "collections", "copy", "dataclasses", "hashlib", "re", "unicodedata"}
IO_MEMBERS = {
    "accept", "bind", "connect", "file_digest", "glob", "iterdir", "listen", "mkdir", "open", "read", "read_bytes",
    "read_text", "recv", "rglob", "send", "unlink", "urlopen", "write", "write_bytes", "write_text",
}
UNSAFE_NAMES = {"__builtins__", "__import__", "eval", "exec", "open"}

ALLOWED_IMPORTS = {
    "build_mfds_db": {"criteria_constants", "mfds_storage", "verify_mfds"},
    "build_site": {"class_names", "common", "criteria_source", "hira_drug_site", "site_data", "site_indexes", "site_pages"},
    "class_names": {"common"},
    "common": set(),
    "criteria_annex": {"criteria_constants", "documents", "outline", "tables", "text_normalization"},
    "criteria_constants": set(),
    "criteria_source": {"common"},
    "documents": {"tables", "text_normalization"},
    "fetch_law": {"common"},
    "fetch_mfds": {"common", "criteria_constants", "mfds_storage"},
    "hira_drug_site": {"common", "criteria_constants", "criteria_source", "text_normalization"},
    "ingest": {"common", "criteria_annex", "criteria_constants", "criteria_source", "documents", "hira_drug_site",
               "text_normalization"},
    "mfds_match": set(),
    "mfds_storage": {"common"},
    "outline": {"tables"},
    "outline_export": {"common", "outline", "tables"},
    "search": {"common", "criteria_constants"},
    "site_data": {"criteria_constants", "mfds_match"},
    "site_indexes": {"common", "site_data", "tables"},
    "site_pages": {"common", "criteria_constants", "site_data", "tables"},
    "tables": {"text_normalization"},
    "text_normalization": set(),
    "verify": {"common", "criteria_source", "documents", "mfds_storage", "outline", "verify_db", "verify_law",
               "verify_mfds", "verify_outline", "verify_tables"},
    "verify_db": {"criteria_constants"},
    "verify_law": {"class_names", "common", "criteria_constants", "criteria_source", "documents", "hira_drug_site",
                   "text_normalization", "verify_outline", "verify_tables"},
    "verify_mfds": {"common", "criteria_constants", "mfds_storage"},
    "verify_outline": {"outline"},
    "verify_tables": {"criteria_annex", "criteria_constants", "documents", "tables"},
}


@pytest.fixture(scope="module")
def modules():
    return {path.stem: ast.parse(path.read_text(encoding="utf-8"), filename=str(path)) for path in ROOT.glob("*.py")}


def imported_modules(tree):
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            yield from (alias.name.partition(".")[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            assert node.level == 0, f"{node.lineno}행에 상대 import가 있습니다"
            yield node.module.partition(".")[0]


def test_project_import_graph(modules):
    assert modules.keys() == ALLOWED_IMPORTS.keys(), "import 검사 대상과 허용 목록이 다릅니다"
    graph = {}
    for module, tree in sorted(modules.items()):
        imports = set(imported_modules(tree))
        assert "importlib" not in imports, f"{module}에서 동적 import를 사용합니다"
        assert all(not isinstance(node, ast.Name) or node.id != "__import__" for node in ast.walk(tree)), module
        graph[module] = imports & modules.keys()
        unexpected = (graph[module] - ALLOWED_IMPORTS[module]) | (graph[module] & CLI_MODULES)
        assert not unexpected, f"{module} → {', '.join(sorted(unexpected))}"
    try:
        tuple(TopologicalSorter(graph).static_order())
    except CycleError as exc:
        pytest.fail("순환 import: " + " → ".join(exc.args[1]))


def test_pure_modules_have_no_io(modules):
    for module in sorted(PURE_MODULES):
        tree = modules[module]
        imports = set(imported_modules(tree))
        assert imports <= PURE_MODULES | PURE_STDLIB, (module, imports - PURE_MODULES - PURE_STDLIB)
        for node in ast.walk(tree):
            if isinstance(node, ast.Name):
                assert node.id not in UNSAFE_NAMES, (module, node.lineno, node.id)
            elif isinstance(node, ast.Attribute):
                assert node.attr not in IO_MEMBERS | UNSAFE_NAMES, (module, node.lineno, node.attr)


def test_build_site_import_does_not_load_other_cli_dependencies():
    subprocess.run(
        [sys.executable, "-c", "import sys; import build_site; "
         "assert {'fetch_mfds', 'search', 'sqlite3', 'webbrowser'}.isdisjoint(sys.modules), sys.modules.keys()"],
        cwd=ROOT,
        check=True,
    )
