#!/bin/sh
set -eu
cd "$(dirname "$0")/.."
audit_env=$(mktemp -d "${TMPDIR:-/tmp}/material-workbooks.XXXXXXXX")
trap 'rm -rf "$audit_env"' EXIT
python -m venv "$audit_env"
"$audit_env/bin/python" -m pip install --no-cache-dir -r requirements.txt -r requirements-audit.txt pytest pyyaml
MATERIAL_AUDIT_REQUIRED=1 "$audit_env/bin/python" -m pytest -q -rs --import-mode=importlib \
    tests/test_material_workbooks.py tests/test_material_ledger_build.py tests/test_material_relations.py \
    tests/test_ledger.py tests/test_eval_search.py tests/test_import_graph.py tests/test_shadow_benefit.py \
    tests/test_workflow.py::test_material_audit_is_a_merge_check_independent_of_publication
