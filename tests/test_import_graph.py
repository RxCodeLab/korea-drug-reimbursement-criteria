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
CLI_MODULES = {
    "build_mfds_db", "build_site", "fetch_law", "fetch_mfds", "ingest", "outline_export", "search", "verify",
}
DUAL_ROLE_MODULES = {"hira_drug_site"}
PURE_MODULES = {"criteria_constants", "mfds_match", "outline", "site_data", "tables", "text_normalization"}
PURE_STDLIB = {"__future__", "collections", "collections.abc", "copy", "dataclasses", "hashlib", "re", "unicodedata"}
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
    "build_mfds_db": {"criteria_constants", "mfds_storage", "verify_mfds"},
    "build_site": {"class_names", "common", "criteria_source", "hira_drug_site", "site_data", "site_indexes", "site_pages"},
    "class_names": {"common"},
    "common": set(),
    "criteria_annex": {"criteria_constants", "documents", "outline", "shared_qa", "tables", "text_normalization"},
    "criteria_constants": set(),
    "criteria_source": {"common"},
    "documents": {"tables", "text_normalization"},
    "fetch_law": {"common"},
    "fetch_mfds": {"common", "criteria_constants", "mfds_storage"},
    "hira_drug_site": {"common", "criteria_constants", "criteria_source", "text_normalization"},
    "ingest": {"common", "criteria_annex", "criteria_constants", "criteria_source", "documents", "hira_drug_site",
               "shared_qa", "text_normalization"},
    "mfds_match": set(),
    "mfds_storage": {"common"},
    "outline": {"tables"},
    "outline_export": {"common", "outline", "tables"},
    "search": {"common", "criteria_constants"},
    "shared_qa": {"common", "outline", "tables", "text_normalization"},
    "site_data": {"criteria_constants", "mfds_match"},
    "site_indexes": {"common", "site_data", "tables"},
    "site_pages": {"common", "criteria_constants", "site_data", "tables"},
    "tables": {"text_normalization"},
    "text_normalization": set(),
    "verify": {"common", "criteria_source", "documents", "mfds_storage", "outline", "verify_db", "verify_law",
               "verify_mfds", "verify_outline", "verify_tables"},
    "verify_db": {"criteria_constants"},
    "verify_law": {"class_names", "common", "criteria_constants", "criteria_source", "documents", "hira_drug_site",
                   "shared_qa", "text_normalization", "verify_outline", "verify_tables"},
    "verify_mfds": {"common", "criteria_constants", "mfds_storage"},
    "verify_outline": {"outline"},
    "verify_tables": {"criteria_annex", "criteria_constants", "documents", "tables"},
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
    names = {path.stem for path in ROOT.glob("*.py")} | ALLOWED_IMPORTS.keys()
    modules = {}
    for name in sorted(names):
        spec = project_spec(name)
        assert spec is not None, f"{name} 모듈을 찾을 수 없습니다"
        if spec.origin is None:
            modules[name] = ast.Module(body=[], type_ignores=[])
        else:
            path = Path(spec.origin)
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


def test_project_import_graph(modules):
    assert modules.keys() == ALLOWED_IMPORTS.keys(), sorted(modules.keys() ^ ALLOWED_IMPORTS.keys())
    graph = {}
    for module, tree in sorted(modules.items()):
        imports = set(imported_modules(module, tree))
        assert not any(name.partition(".")[0] == "importlib" for name in imports), f"{module}에서 동적 import를 사용합니다"
        assert all(not isinstance(node, ast.Name) or node.id != "__import__" for node in ast.walk(tree)), module
        graph[module] = set(project_imports(imports)) - {module}
        unexpected = (graph[module] - ALLOWED_IMPORTS[module]) | (graph[module] & CLI_MODULES)
        assert not unexpected, f"{module} → {', '.join(sorted(unexpected))}"
    try:
        tuple(TopologicalSorter(graph).static_order())
    except CycleError as exc:
        pytest.fail("순환 import: " + " → ".join(exc.args[1]))


def test_main_entries_are_classified(modules):
    entries = {name for name, tree in modules.items() if has_main_entry(name, tree)}
    assert CLI_MODULES.isdisjoint(DUAL_ROLE_MODULES)
    assert entries == CLI_MODULES | DUAL_ROLE_MODULES, sorted(entries ^ (CLI_MODULES | DUAL_ROLE_MODULES))


def test_pure_modules_have_no_io(modules):
    for module in sorted(PURE_MODULES):
        tree = modules[module]
        imports = set(imported_modules(module, tree))
        assert imports <= PURE_MODULES | PURE_STDLIB, (module, imports - PURE_MODULES - PURE_STDLIB)
        project = set(project_imports(imports))
        assert project <= PURE_MODULES, (module, project - PURE_MODULES)
        for node in ast.walk(tree):
            if isinstance(node, ast.Name):
                assert node.id not in UNSAFE_NAMES, (module, node.lineno, node.id)
            elif isinstance(node, ast.Attribute):
                assert node.attr not in IO_MEMBERS | UNSAFE_NAMES, (module, node.lineno, node.attr)
            elif isinstance(node, ast.alias):
                assert node.name not in IO_MEMBERS | UNSAFE_NAMES | {"*"}, (module, node.lineno, node.name)


def test_build_site_import_does_not_load_other_cli_dependencies():
    subprocess.run(
        [sys.executable, "-c", "import sys; import build_site; "
         "assert {'fetch_mfds', 'search', 'sqlite3', 'webbrowser'}.isdisjoint(sys.modules), sys.modules.keys()"],
        cwd=ROOT,
        check=True,
    )
