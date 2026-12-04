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
        "build_mfds_db", "build_site", "fetch_law", "fetch_mfds", "hira_drug",
        "ingest", "outline_export", "search", "verify",
    )
}
IMPLEMENTATION_ENTRIES = {
    "ingest.drug", "search.local", "site.build", "sources.law.drug", "storage.outline_export",
}
PURE_MODULES = {
    "contracts.criteria_constants", "contracts.criterion_text", "contracts.text_normalization", "parsing.outline",
    "contracts.table_records", "parsing.annex_titles", "parsing.hira_drug", "parsing.mfds_text",
    "parsing.table_grid", "parsing.table_ownership", "parsing.table_placement", "parsing.tables",
    "search.mfds_match", "site.data", "site.presentation.criterion", "site.presentation.tables", "storage.table_text",
}
# These entry points execute existing guarded blocks in place for the remaining CLI adapters.
RUN_MODULE_TARGETS = {
    "build_site": "drug_criteria.site.build",
    "ingest": "drug_criteria.ingest.drug",
    "search": "drug_criteria.search.local",
    "drug_criteria.cli.build_site": "drug_criteria.site.build",
}
PURE_STDLIB = {"__future__", "bisect", "collections", "collections.abc", "copy", "dataclasses", "hashlib", "re", "typing", "unicodedata", "xml.etree.ElementTree", "html", "html.parser", "datetime", "urllib.parse"}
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
    "cli.build_mfds_db": {"contracts.mfds_paths", "storage.mfds_db"},
    "cli.build_site": {"site.build"},
    "cli.fetch_law": {"sources.law.drug"},
    "cli.fetch_mfds": {"infra.common", "sources.mfds.collector", "storage.mfds_state"},
    "cli.hira_drug": {
        "contracts.criteria_constants", "contracts.text_normalization", "infra.common", "l1.drug_evidence",
        "parsing.hira_drug", "sources.hira.cache", "storage.criteria_source", "storage.hira_snapshot",
        "verify.hira_snapshot",
    },
    "cli.ingest": {"ingest.drug"},
    "cli.outline_export": {"storage.outline_export"},
    "cli.search": {"search.local"},
    "cli.verify": {"verify.runner"},
    "contracts.criteria_constants": set(),
    "contracts.criterion_text": {"contracts.criteria_constants", "contracts.table_records", "contracts.text_normalization"},
    "contracts.mfds_paths": {"contracts.paths"},
    "contracts.paths": set(),
    "contracts.table_records": set(),
    "contracts.text_normalization": set(),
    "infra.clock": set(),
    "infra.common": {"contracts.paths"},
    "ingest.drug": {
        "contracts.criteria_constants", "contracts.criterion_text", "contracts.text_normalization", "infra.common", "parsing.criteria_annex",
        "parsing.documents", "parsing.shared_qa", "sources.hira.drug_site", "storage.criteria_source",
        "storage.shared_qa",
    },
    "l1.drug_evidence": {"contracts.text_normalization", "parsing.hira_drug"},
    "parsing.annex_boundaries": {
        "contracts.criteria_constants", "contracts.text_normalization", "parsing.annex_titles",
        "parsing.table_ownership", "parsing.table_placement",
    },
    "parsing.annex_titles": {"contracts.criteria_constants"},
    "parsing.criteria_annex": {
        "contracts.criteria_constants", "contracts.text_normalization", "parsing.annex_boundaries",
        "parsing.documents", "parsing.outline", "parsing.shared_qa", "parsing.tables",
    },
    "parsing.documents": {"contracts.text_normalization", "parsing.tables"},
    "parsing.hira_drug": {"contracts.text_normalization"},
    "parsing.mfds_text": {"contracts.criteria_constants"},
    "parsing.outline": {"contracts.criteria_constants", "parsing.tables"},
    "parsing.shared_qa": {"contracts.text_normalization", "parsing.outline", "parsing.tables"},
    "parsing.table_grid": {"contracts.table_records"},
    "parsing.table_ownership": {
        "contracts.criteria_constants", "contracts.text_normalization", "parsing.table_grid",
    },
    "parsing.table_placement": {"contracts.table_records", "contracts.text_normalization", "parsing.table_grid"},
    "parsing.tables": {
        "contracts.table_records", "parsing.table_grid", "parsing.table_ownership", "parsing.table_placement",
        "site.presentation.tables", "storage.table_text",
    },
    "search.indexes": {"contracts.criteria_constants", "contracts.criterion_text", "infra.common", "parsing.tables", "site.data"},
    "search.local": {"contracts.criteria_constants", "infra.common"},
    "search.mfds_match": set(),
    "site.build": {
        "infra.common", "search.indexes", "site.data", "site.pages", "sources.hira.drug_site",
        "storage.class_names", "storage.criteria_source",
    },
    "site.data": {"contracts.criteria_constants", "contracts.criterion_text", "search.mfds_match"},
    "site.pages": {"contracts.criteria_constants", "infra.common", "parsing.tables", "site.data", "site.presentation.criterion"},
    "site.presentation.criterion": {"contracts.criterion_text"},
    "site.presentation.tables": {"contracts.table_records"},
    "sources.hira.cache": {"contracts.criteria_constants", "contracts.text_normalization", "parsing.hira_drug"},
    "sources.hira.drug_site": {"verify.hira_snapshot"},
    "sources.law.drug": {"infra.common"},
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
    "storage.class_names": {"infra.common"},
    "storage.criteria_source": {"contracts.criterion_text", "infra.common", "parsing.documents"},
    "storage.hira_snapshot": {"infra.common"},
    "storage.mfds": {"contracts.criteria_constants", "contracts.mfds_paths", "infra.clock", "infra.common"},
    "storage.mfds_db": {"contracts.criteria_constants", "storage.mfds"},
    "storage.mfds_state": {"infra.common"},
    "storage.outline_export": {"infra.common", "parsing.outline", "parsing.tables", "storage.criteria_source"},
    "storage.shared_qa": {"infra.common"},
    "storage.table_text": {"contracts.table_records"},
    "verify.db": {"contracts.criteria_constants"},
    "verify.hira_snapshot": {
        "contracts.criteria_constants", "contracts.text_normalization", "infra.common", "l1.drug_evidence",
        "parsing.hira_drug", "sources.hira.cache", "storage.hira_snapshot",
    },
    "verify.law": {
        "contracts.criteria_constants", "contracts.text_normalization", "infra.common", "parsing.documents",
        "parsing.shared_qa", "storage.class_names", "storage.criteria_source", "storage.shared_qa",
        "verify.hira_snapshot", "verify.outline", "verify.tables",
    },
    "verify.mfds": {"storage.mfds"},
    "verify.outline": {"parsing.outline"},
    "verify.runner": {
        "infra.common", "parsing.documents", "parsing.outline", "storage.criteria_source", "storage.mfds",
        "verify.db", "verify.law", "verify.mfds", "verify.outline", "verify.tables",
    },
    "verify.tables": {
        "contracts.criteria_constants", "parsing.criteria_annex", "parsing.documents", "parsing.tables",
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
    "ontology": {"contracts", "l1", "storage"},
    "rules": {"contracts", "l1", "storage"},
    "search": {"contracts", "storage"},
    "site": {"contracts", "storage"},
}
DEFERRED_CROSS_LAYER_IMPORTS = {
    ("search.indexes", "infra.common"),
    ("search.indexes", "parsing.tables"),
    ("search.indexes", "site.data"),
    ("search.local", "infra.common"),
    ("site.build", "infra.common"),
    ("site.build", "search.indexes"),
    ("site.build", "sources.hira.drug_site"),
    ("site.data", "search.mfds_match"),
    ("site.pages", "infra.common"),
    ("site.pages", "parsing.tables"),
    ("storage.criteria_source", "parsing.documents"),
    ("storage.outline_export", "parsing.outline"),
    ("storage.outline_export", "parsing.tables"),
}


COMPATIBILITY_REEXPORTS = {
    ("parsing.tables", "site.presentation.tables"),
    ("parsing.tables", "storage.table_text"),
    ("sources.hira.drug_site", "verify.hira_snapshot"),
}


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
        assert all(not isinstance(node, ast.Name) or node.id != "__import__" for node in ast.walk(tree)), module
        graph[module] = (set(project_imports(imports)) & modules.keys()) - {module}

        if "runpy" in imports:
            calls = [node for node in ast.walk(tree) if isinstance(node, ast.Call)
                     and isinstance(node.func, ast.Name) and node.func.id == "run_module"]
            assert module in RUN_MODULE_TARGETS and len(calls) == 1, module
            target = RUN_MODULE_TARGETS[module]
            assert len(calls[0].args) == 1 and isinstance(calls[0].args[0], ast.Constant), module
            assert calls[0].args[0].value == target, module
            graph[module].add(target)
        else:
            assert module not in RUN_MODULE_TARGETS, module
    return graph


def test_project_import_graph(import_graph):
    expected = {f"{PACKAGE}.{name}": {f"{PACKAGE}.{target}" for target in targets}
                for name, targets in ALLOWED_IMPORTS.items()}
    expected[PACKAGE] = set()
    expected.update({shim: {RUN_MODULE_TARGETS[shim]} for shim in ROOT_SHIMS})
    assert import_graph.keys() == expected.keys(), sorted(import_graph.keys() ^ expected.keys())
    for module, targets in import_graph.items():
        dependencies = targets - {PACKAGE}
        assert dependencies == expected[module], (module, dependencies ^ expected[module])
        assert targets.isdisjoint(CLI_MODULES | ROOT_SHIMS), (module, targets)
    try:
        tuple(TopologicalSorter(import_graph).static_order())
    except CycleError as exc:
        pytest.fail("순환 import: " + " → ".join(exc.args[1]))


def test_stage_1_cross_layer_imports(import_graph):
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
    expected = DEFERRED_CROSS_LAYER_IMPORTS | COMPATIBILITY_REEXPORTS
    assert exceptions == expected, sorted(exceptions ^ expected)


def test_main_entries_are_classified(modules):
    entries = {name for name, tree in modules.items() if has_main_entry(name, tree)}
    implementations = {f"{PACKAGE}.{name}" for name in IMPLEMENTATION_ENTRIES}
    expected = CLI_MODULES | implementations | ROOT_SHIMS
    assert entries == expected, sorted(entries ^ expected)


def test_pure_modules_have_no_io(modules):
    pure = {f"{PACKAGE}.{name}" for name in PURE_MODULES}
    for module in sorted(pure):
        tree = modules[module]
        imports = set(imported_modules(module, tree))
        standard = {name for name in imports if project_spec(name) is None}
        assert standard <= PURE_STDLIB, (module, standard - PURE_STDLIB)
        project = set(project_imports(imports)) & modules.keys()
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
