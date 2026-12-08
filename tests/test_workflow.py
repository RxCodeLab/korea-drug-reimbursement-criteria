import json
from fnmatch import fnmatchcase
import os
import re
import shutil
import sys
import tarfile
import subprocess
from datetime import datetime
from hashlib import sha256
from io import BytesIO
from pathlib import Path
from zipfile import ZipFile

import pytest
import yaml

from drug_criteria.infra import common
from drug_criteria.sources.law.benefit import RULE_NAME, version_dir

WORKFLOW = Path(__file__).parents[1] / ".github" / "workflows" / "update.yml"


def _source() -> str:
    return WORKFLOW.read_text(encoding="utf-8")


AUDIT = "Audit collected data for leaked secrets"
COLLECTION_ONLY = "github.event_name != 'push'"


def _workflow(path=WORKFLOW) -> dict:
    document = yaml.safe_load(path.read_text(encoding="utf-8"))
    if True in document:
        document["on"] = document.pop(True)
    return document


def _steps(job: str) -> list[dict]:
    return _workflow()["jobs"][job]["steps"]


def _step(job: str, name: str) -> dict:
    matches = [step for step in _steps(job) if step.get("name") == name]
    assert len(matches) == 1, f"step {name!r} not found in job {job!r}"
    return matches[0]


@pytest.fixture
def benefit_candidate(tmp_path, monkeypatch):
    monkeypatch.setenv("PYTHONPATH", str(WORKFLOW.parents[2]))
    data = tmp_path / "data"
    item = {"행정규칙일련번호": "42", "행정규칙명": RULE_NAME, "발령번호": "2026-42",
            "발령일자": "20261201", "시행일자": "20261202"}
    directory = version_dir(item, data / "raw_benefit")
    directory.mkdir(parents=True)
    payload = b"%PDF-1.4 benefit fixture"
    attachment = directory / "001_별지.pdf"
    attachment.write_bytes(payload)
    manifest = directory / "meta.json"
    manifest.write_text(json.dumps({
        "schema_version": 1, "complete": True, "version": item, "attachments": [{
            "ordinal": 1, "source_url": "https://www.law.go.kr/flDownload.do?flSeq=42",
            "original_name": "별지.pdf", "stored_name": attachment.name, "format": "pdf",
            "role": "annex", "size": len(payload), "sha256": sha256(payload).hexdigest(),
            "status": "complete",
        }],
    }))
    versions = data / "versions_benefit.json"
    versions.write_text(json.dumps([item]))
    (data / "lineage_benefit.json").write_text("[]")
    return {str(path.relative_to(tmp_path)): path.read_bytes() for path in (attachment, manifest, versions, data / "lineage_benefit.json")}


def test_workflow_parses_as_yaml():
    assert set(_workflow()["jobs"]) == {"gate", "build", "publish-data", "report-upstream", "deploy-pages"}
    assert "Run tests" in [step.get("name") for step in _steps("build")]


def test_code_and_workflow_changes_trigger_publication():
    """*.py 변경이 다음 cron까지 배포되지 않던 문제: push 트리거가 소스도 포함해야 한다."""
    paths = _workflow()["on"]["push"]["paths"]
    assert "data/coverage/*.json" in paths
    assert {".github/workflows/update.yml", "*.py", "drug_criteria/**", "requirements.txt", "tests/**"} <= set(paths)

    law = _step("build", "Fetch law notices")
    law_commands = {line.strip() for line in law["run"].splitlines()}
    assert {'python -m drug_criteria.cli.fetch_law --changes-since "$law_changes_since"',
            "python -m drug_criteria.cli.fetch_law"} <= law_commands
    assert _step("build", "Normalize and build SQLite")["run"] == "python -m drug_criteria.cli.ingest"
    assert _step("build", "Verify candidate publication")["run"] == "python -m drug_criteria.cli.verify --require-series"


def test_push_builds_from_cache_and_collection_still_runs_on_schedule_and_dispatch():
    workflow = _workflow()
    triggers = workflow["on"]
    assert triggers["push"]["branches"] == ["main"]
    assert [entry["cron"] for entry in triggers["schedule"]] == ["23 12 * * 1-5", "23 12 * * 6", "23 14 * * 1-6"]
    assert set(triggers["workflow_dispatch"]["inputs"]) == {"law_changes_since", "mfds_changes_since", "full_sweep"}
    assert workflow["concurrency"] == {"group": "drug-criteria-publication", "cancel-in-progress": False}
    for name in ("Fetch law notices", "Check ministry supplementary attachments", "Identify MFDS checkpoint base",
                 "Restore MFDS collection checkpoint", "Fetch MFDS permit data", "Fetch MOHW benefit notices",
                 "Fetch HIRA oncology and guidelines"):
        assert _step("build", name)["if"] == COLLECTION_ONLY
    for name in ("Apply verified MFDS checkpoint", "Validate MFDS collection checkpoint", "Save verified MFDS checkpoint",
                 "Save verified supplement cache", "Require successful collection", "Record last successful collection date",
                 "Encrypt audited HIRA cache", "Save audited encrypted HIRA cache"):
        assert COLLECTION_ONLY in _step("build", name)["if"]
    assert _step("build", "Fetch HIRA oncology and guidelines")["run"].endswith(" --publication")
    mfds = _step("build", "Fetch MFDS permit data")
    assert "github.event.schedule == '23 12 * * 6' || inputs.full_sweep" in mfds["env"]["MFDS_FULL_SWEEP"]
    assert mfds["run"].count("python -m drug_criteria.cli.fetch_mfds") == 3
    assert workflow["jobs"]["publish-data"]["if"] == COLLECTION_ONLY
    assert COLLECTION_ONLY in workflow["jobs"]["report-upstream"]["if"]
    checkout = workflow["jobs"]["build"]["steps"][0]
    assert checkout["with"]["ref"] == "${{ github.event_name == 'workflow_dispatch' && github.sha || 'refs/heads/main' }}"
    assert checkout["with"]["fetch-depth"] == 0
    for name in ("Run tests", "Run search script tests", "Normalize benefit and HIRA series", "Normalize and build SQLite",
                 "Verify candidate publication", "Build static search", "Check target page links", "Audit research caches",
                 AUDIT):
        step = _step("build", name)
        assert "if" not in step and not step.get("continue-on-error")
    assert "--require-series --hira-book-mode links" in _step("build", "Build static search")["run"]
    assert _step("build", "Check target page links")["run"] == "python -m drug_criteria.cli.check_site_links public"
    steps = _steps("build")
    names = [step.get("name") for step in steps]
    uploads = [index for index, step in enumerate(steps) if step.get("uses", "").startswith("actions/upload-")]
    assert names.index("Build static search") + 1 == names.index("Check target page links") < min(uploads)

def test_material_audit_is_a_merge_check_independent_of_publication(tmp_path):
    audit_path = WORKFLOW.with_name("material-audit.yml")
    workflow = _workflow(audit_path)
    assert {"pull_request", "merge_group", "push"} == workflow["on"].keys()
    assert all("paths" not in (event or {}) for event in workflow["on"].values())
    steps = {step["name"]: step for step in workflow["jobs"]["material-audit"]["steps"] if "name" in step}
    audit = steps["Run pinned material workbook audit"]
    assert audit["if"] == "steps.material_paths.outputs.changed == 'true'"
    assert audit["run"] == "sh scripts/test_material_workbooks.sh"

    publication = _workflow()
    assert "material-audit" not in str(publication["jobs"])
    assert "requirements-audit.txt" not in _step("build", "Install dependencies")["run"]
    root = WORKFLOW.parents[2]
    requirements = (root / "requirements-audit.txt").read_text().splitlines()
    assert {"openpyxl==3.1.5", "jsonschema==4.26.0"} <= set(requirements)
    runner = (root / "scripts/test_material_workbooks.sh").read_text()
    assert "-r requirements-audit.txt" in runner
    assert "tests/test_material_ledger_build.py" in runner
    assert "tests/test_workflow.py::test_material_audit_is_a_merge_check_independent_of_publication" in runner
    publication_tests = _step("build", "Run tests")["run"]
    for ignored in ("--ignore-glob='tests/test_material*.py'", "--ignore=tests/test_ledger.py",
                    "--ignore=tests/test_eval_search.py", "--ignore=tests/test_shadow_benefit.py",
                    "--deselect=tests/test_workflow.py::test_material_audit_is_a_merge_check_independent_of_publication"):
        assert ignored in publication_tests

    paths = publication["on"]["push"]["paths"]

    def triggers_publication(path):
        applicable = [pattern for pattern in paths if pattern != "*.py" or "/" not in path]
        matches = [not pattern.startswith("!") for pattern in applicable
                   if fnmatchcase(path, pattern.removeprefix("!"))]
        return bool(matches and matches[-1])

    for path in (".github/workflows/material-audit.yml", "requirements-audit.txt", "pytest.ini",
                 "scripts/audit_material_current.py", "eval/queries_v1.jsonl",
                 "drug_criteria/parsing/material_full.py", "drug_criteria/verify/material_current.py",
                 "drug_criteria/search/evaluation.py", "tests/test_material_workbooks.py",
                 "drug_criteria/contracts/ledger_contract.md", "tests/fixtures/ledger/tariff.json"):
        assert not triggers_publication(path), path
    assert triggers_publication("drug_criteria/parsing/benefit.py")

    def git(*args):
        return subprocess.check_output(["git", *args], cwd=tmp_path, text=True).strip()

    git("init", "-q")
    commit = ("-c", "user.name=Fixture", "-c", "user.email=fixture@example.test", "commit")
    git(*commit, "--allow-empty", "-qm", "base")
    base = git("rev-parse", "HEAD")
    check = steps["Check for material audit changes"]["run"]
    output = tmp_path / "output"
    for path, expected in (
        ("README.md", "false"),
        ("scripts/audit_material_current.py", "true"),
        ("eval/queries_v1.jsonl", "true"),
        ("drug_criteria/parsing/benefit.py", "true"),
        ("drug_criteria/parsing/documents.py", "true"),
        ("drug_criteria/sources/law/benefit.py", "true"),
        ("drug_criteria/sources/law/renditions.py", "true"),
        ("drug_criteria/sources/hira/cache.py", "true"),
        ("drug_criteria/ingest/drug.py", "true"),
        ("tests/conftest.py", "true"),
        ("drug_criteria/cli/ingest.py", "true"),
        ("tests/fixtures/ledger/tariff.json", "true"),
    ):
        target = tmp_path / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.touch()
        git("add", path)
        git(*commit, "-qm", "change")
        head = git("rev-parse", "HEAD")
        subprocess.run(["bash", "-e", "-c", check], cwd=tmp_path, check=True,
                       env={**os.environ, "BEFORE": base, "GITHUB_SHA": head, "GITHUB_EVENT_NAME": "push",
                            "GITHUB_OUTPUT": str(output)})
        assert output.read_text().splitlines()[-1] == f"changed={expected}", path
        base = head

def test_supplement_collection_failure_blocks_publication():
    steps = [step.get("name") for step in _steps("build")]
    supplement = "Check ministry supplementary attachments"
    assert steps.index("Fetch law notices") < steps.index(supplement) < steps.index("Normalize and build SQLite")
    step = _step("build", supplement)
    assert not step.get("continue-on-error", False)
    assert "mohw --new" in step["run"]
    reviewed = _step("build", "Restore reviewed supplementary attachments")
    assert "if" not in reviewed and not reviewed.get("continue-on-error")
    assert reviewed["env"]["OFFLINE"] == "${{ github.event_name == 'push' }}"
    assert 'if [ "$OFFLINE" = true ]; then args+=(--offline); fi' in reviewed["run"]
    assert 'args=(--cache "$RUNNER_TEMP/qa-cache")' in reviewed["run"]
    assert 'fetch_qa_sources restore "${args[@]}"' in reviewed["run"]
    restore = _step("build", "Restore reviewed supplement cache")
    save = _step("build", "Save verified supplement cache")
    ordered = ("Restore reviewed supplement cache", supplement, reviewed["name"], "Save verified supplement cache")
    assert [steps.index(name) for name in ordered] == sorted(steps.index(name) for name in ordered)
    assert restore["uses"].startswith("actions/cache/restore@") and save["uses"].startswith("actions/cache/save@")
    assert restore["with"]["path"] == save["with"]["path"] == "${{ runner.temp }}/qa-cache"
    assert "hashFiles('data/qa_publication.json')" in restore["with"]["key"]
    assert save["if"] == f"{COLLECTION_ONLY} && steps.qa_cache.outputs.cache-hit != 'true'"


def test_upstream_failures_block_publication_and_are_reported():
    jobs = _workflow()["jobs"]
    assert jobs["build"]["outputs"]["mfds_fetch"] == "${{ steps.fetch_mfds.outcome }}"
    mfds = _step("build", "Fetch MFDS permit data")
    law = _step("build", "Fetch law notices")
    assert (mfds["id"], law["id"]) == ("fetch_mfds", "fetch_law")
    assert mfds["continue-on-error"] is True and law["continue-on-error"] is True
    assert 'test -n "$DATA_GO_KEY" || {' in mfds["run"]
    products = _step("build", "Fetch HIRA product prices")
    assert products["continue-on-error"] is True
    assert products["if"] == COLLECTION_ONLY
    assert products["env"] == {"HIRA_DATA_GO_KEY": "${{ secrets.HIRA_DATA_GO_KEY }}"}
    assert jobs["build"]["outputs"]["hira_products_fetch"] == "${{ steps.fetch_hira_products.outcome }}"
    sources = ("law", "mfds", "benefit", "hira", "hira_products")
    gate = _step("build", "Require successful collection")
    assert gate["if"] == f"{COLLECTION_ONLY} && (" + " || ".join(
        f"steps.fetch_{source}.outcome != 'success'" for source in sources
    ) + ")"
    assert gate["run"] == "exit 1"
    assert jobs["report-upstream"]["if"] == f"always() && !cancelled() && {COLLECTION_ONLY} && (" + " || ".join(
        f"needs.build.outputs.{source}_fetch == 'failure'" for source in sources
    ) + ")"


def test_secret_audit_is_a_fail_closed_step_before_publication():
    """비밀값 누출 검사가 continue-on-error 스텝 안에 있으면 감지해도 게시가 진행된다.

    게시되는 모든 산출물(정규화, MFDS, 공개 DB, Pages)이 만들어진 뒤, artifact 업로드 전에 검사한다.
    """
    steps = _steps("build")
    names = [step.get("name") for step in steps]
    audit = _step("build", AUDIT)
    assert "continue-on-error" not in audit
    assert "if" not in audit
    assert audit["env"]["LAW_OC"] == "${{ secrets.LAW_OC }}"
    assert audit["env"]["DATA_GO_KEY"] == "${{ secrets.DATA_GO_KEY }}"
    assert audit["env"]["HIRA_DATA_GO_KEY"] == "${{ secrets.HIRA_DATA_GO_KEY }}"
    assert audit["env"]["PREPARE_CANDIDATE"] == f"${{{{ {COLLECTION_ONLY} }}}}"
    order = [names.index(name) for name in
             ("Fetch law notices", "Fetch MFDS permit data", "Normalize and build SQLite",
              "Verify candidate publication", "Build static search", AUDIT)]
    assert order == sorted(order)
    expected_uploads = {
        "actions/upload-artifact": ("publication-candidate", "candidate"),
        "actions/upload-pages-artifact": ("github-pages", "public"),
    }
    for index, step in enumerate(steps):
        action = step.get("uses", "").split("@", 1)[0]
        if action.startswith("actions/upload-"):
            assert order[-1] < index, f"{action} must follow the audit"
            guard = COLLECTION_ONLY if action == "actions/upload-artifact" else None
            assert step.get("if") == guard, f"{action} must require a successful build for its publication path"
            assert action in expected_uploads, f"{action} must be one of the two distinct publication uploads"
            expected_name, expected_path = expected_uploads.pop(action)
            inputs = step.get("with", {})
            assert inputs.get("path") == expected_path, f"{action} must upload from {expected_path}"
            default_name = "github-pages" if action == "actions/upload-pages-artifact" else None
            assert inputs.get("name", default_name) == expected_name, f"{action} must upload as {expected_name}"
            if action == "actions/upload-pages-artifact":
                assert inputs.get("include-hidden-files") == "false"
    assert not expected_uploads
    assert "leaked" not in _step("build", "Fetch law notices")["run"]


def test_workflow_contracts_accept_yaml_quoting(monkeypatch):
    expected = _workflow()
    quoted = _source().replace("on:\n", '"on":\n', 1)
    quoted = quoted.replace(f"name: {AUDIT}\n", f'name: "{AUDIT}"\n')
    quoted = quoted.replace('- "*.py"', "- '*.py'")
    monkeypatch.setitem(globals(), "_source", lambda: quoted)
    assert _workflow() == expected
    test_code_and_workflow_changes_trigger_publication()
    test_secret_audit_is_a_fail_closed_step_before_publication()


@pytest.mark.parametrize("action", ["actions/upload-artifact", "actions/upload-pages-artifact"])
@pytest.mark.parametrize("mutation", [
    "before_audit", "always", "extra_unaudited", "wrong_path", "wrong_name", "duplicate",
])
def test_secret_audit_contract_rejects_unsafe_uploads(monkeypatch, action, mutation):
    document = _workflow()
    steps = document["jobs"]["build"]["steps"]
    upload = next(step for step in steps if step.get("uses", "").startswith(f"{action}@"))
    if mutation == "before_audit":
        audit_index = next(index for index, step in enumerate(steps) if step.get("name") == AUDIT)
        steps.insert(audit_index, upload.copy())
    elif mutation == "always":
        upload["if"] = "always()"
    elif mutation == "extra_unaudited":
        steps.append({**upload, "with": {**upload["with"], "path": "scratch-output"}})
    elif mutation == "wrong_path":
        upload["with"]["path"] = "scratch-output"
    elif mutation == "wrong_name":
        upload["with"]["name"] = "unexpected-artifact"
    else:
        steps.append(upload.copy())
    monkeypatch.setitem(globals(), "_workflow", lambda: document)
    with pytest.raises(AssertionError, match=re.escape(action + " must ")):
        test_secret_audit_is_a_fail_closed_step_before_publication()


def test_actions_are_pinned_to_full_commits():
    actions = [step["uses"] for job in _workflow()["jobs"].values() for step in job["steps"] if "uses" in step]
    assert actions
    assert all(re.fullmatch(r"[^@]+@[0-9a-f]{40}", action) for action in actions)


def test_checkout_persists_credentials_only_for_data_push():
    for name, job in _workflow()["jobs"].items():
        for step in job["steps"]:
            if step.get("uses", "").startswith("actions/checkout@"):
                assert step["with"].get("persist-credentials", True) is (name == "publish-data")
    assert 'git push origin "HEAD:$GITHUB_REF"' in _step("publish-data", "Promote canonical data and commit")["run"]


def test_raw_archive_cache_is_gone():
    """raw는 git에 커밋되므로 run_id별 55MB 캐시는 무의미했고 실패한 실행의 자료까지 보존했다."""
    assert all(not step.get("uses", "").startswith("actions/cache@")
               for job in _workflow()["jobs"].values() for step in job["steps"])


def test_hira_cache_path_is_encrypted_and_saved_after_gates():
    names = [step.get("name") for step in _steps("build")]
    restore, open_cache = "Restore encrypted HIRA cache", "Open HIRA cache"
    encrypt, save = "Encrypt audited HIRA cache", "Save audited encrypted HIRA cache"
    order = [names.index(name) for name in (
        restore, open_cache, "Fetch HIRA oncology and guidelines", "Require successful collection",
        "Verify candidate publication", "Audit research caches", AUDIT, encrypt, save,
    )]
    assert order == sorted(order)
    restored = _step("build", restore)["with"]
    saved = _step("build", save)
    assert restored["path"] == saved["with"]["path"] == "${{ runner.temp }}/hira-cache.tar.gz.gpg"
    assert "${{ github.run_id }}-${{ github.run_attempt }}" in restored["key"]
    assert restored["key"].startswith(restored["restore-keys"].strip())
    assert restored["key"].startswith("hira-raw-v2-")
    assert "steps.hira_cache_config.outputs.enabled" in _step("build", restore)["if"]
    assert saved["with"]["key"] == "${{ steps.hira_cache.outputs.cache-primary-key }}"
    assert saved["if"].startswith("success()")
    assert "--cipher-algo AES256" in _step("build", encrypt)["run"]
    assert "--decrypt" in _step("build", open_cache)["run"]
    for name in (open_cache, encrypt):
        step = _step("build", name)
        assert step["continue-on-error"] is True
        assert step["env"]["HIRA_CACHE_KEY"] == "${{ secrets.HIRA_CACHE_KEY }}"
        assert step["run"].startswith("set +x\n")
        assert "--passphrase-fd 3" in step["run"]
        assert "unset HIRA_CACHE_KEY" in step["run"]
        subprocess.run(["bash", "-n"], input=step["run"], text=True, check=True)
    assert saved["continue-on-error"] is True
    assert "steps.encrypt_hira_cache.outcome == 'success'" in saved["if"]


def test_push_requires_hira_cache_before_normalizing(tmp_path):
    from drug_criteria.contracts.hira_products import API_FIELDS, CATALOGUE_BASELINE_COUNT, PRODUCTS_FILE, PRODUCT_FIELDS, PROVENANCE_FILE
    from drug_criteria.parsing.hira_guideline_pdf import GUIDELINE_BOOK
    from drug_criteria.parsing.hira_onc_history import COMPILATION
    from drug_criteria.storage.hira_products import store_products

    guard = _step("build", "Require restored HIRA publication cache")
    assert guard["if"] == "github.event_name == 'push'" and not guard.get("continue-on-error")
    names = [step.get("name") for step in _steps("build")]
    assert names.index(guard["name"]) < names.index("Normalize benefit and HIRA series")
    command = ["bash", "-e", "-c", guard["run"].replace("python -", '"$TEST_PYTHON" -')]
    env = {**os.environ, "PYTHONPATH": str(WORKFLOW.parents[2]), "TEST_PYTHON": sys.executable}
    result = subprocess.run(command, cwd=tmp_path, env=env, capture_output=True, text=True)
    assert result.returncode == 1 and "심평원 게시 원본 캐시" in result.stdout
    cache = tmp_path / "data/raw_hira"
    for name in ("onc.json", "guideline.json", "guideline_amendment.json", "listings.json", COMPILATION):
        path = cache / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"fixture")
    result = subprocess.run(command, cwd=tmp_path, env=env, capture_output=True, text=True)
    assert result.returncode == 1 and GUIDELINE_BOOK in result.stdout
    book = cache / GUIDELINE_BOOK
    book.parent.mkdir(parents=True, exist_ok=True)
    book.write_bytes(b"fixture")
    result = subprocess.run(command, cwd=tmp_path, env=env, capture_output=True, text=True)
    assert result.returncode == 1 and "약가기준 수집 자료와 매니페스트" in result.stderr
    data = tmp_path / "data"
    product = dict.fromkeys(PRODUCT_FIELDS, "") | {
        "insurance_code": "073400340", "name": "리피토정", "coverage": "급여",
        "ceiling_price": "638", "prescription": "전문", "effective_date": "20260101",
        "manufacturer": "제조사", "ingredient_code": "111501ATB", "unit": "정",
        "class_no": "218",
    }
    raw = json.dumps([product]).encode()
    (data / PRODUCTS_FILE).write_bytes(raw)
    result = subprocess.run(command, cwd=tmp_path, env=env, capture_output=True, text=True)
    assert result.returncode == 1 and "약가기준 수집 자료와 매니페스트" in result.stderr
    manifest_path = data / PROVENANCE_FILE
    source = dict(zip(API_FIELDS, [product[field] for field in PRODUCT_FIELDS], strict=True)) | {"meftDivNo": "218"}
    rows = [product | {"insurance_code": code, "source_fields": source | {"mdsCd": code}}
            for i in range(CATALOGUE_BASELINE_COUNT) for code in (f"{100000000 + i:09}",)]
    receipt = store_products(data, rows, "20260101")
    subprocess.run(command, cwd=tmp_path, env=env, check=True)
    manifest_path.write_text(json.dumps(receipt | {"query": {"mdsCd": product["insurance_code"]}}))
    result = subprocess.run(command, cwd=tmp_path, env=env, capture_output=True, text=True)
    assert result.returncode == 1 and "약가기준 수집 자료와 매니페스트" in result.stderr
    manifest_path.write_text(json.dumps(receipt))
    store_products(data, [rows[0] | {"ceiling_price": "9999999"}, *rows[1:]], "20260101")
    result = subprocess.run(command, cwd=tmp_path, env=env, capture_output=True, text=True)
    assert result.returncode == 1 and "약가기준 수집 자료와 매니페스트" in result.stderr


@pytest.mark.parametrize("leaked", [False, True, "product", "compressed-product", "receipt"])
def test_push_audits_pages_without_creating_a_candidate(tmp_path, benefit_candidate, leaked):
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    marker = "fixture-push-secret"
    public = tmp_path / "public"
    public.mkdir()
    (public / "index.html").write_text(marker if leaked is True else "published")
    if leaked == "compressed-product":
        import gzip
        from hashlib import sha256
        from drug_criteria.contracts.hira_products import CATALOGUE_SCHEMA_VERSION, PROVENANCE_FILE, catalogue_blob

        data = tmp_path / "data"
        payload = gzip.compress(marker.encode(), mtime=0)
        digest = sha256(payload).hexdigest()
        path = data / catalogue_blob(digest)
        path.parent.mkdir(parents=True)
        path.write_bytes(payload)
        (data / PROVENANCE_FILE).write_text(json.dumps({"schema_version": CATALOGUE_SCHEMA_VERSION, "sha256": digest}))
    elif isinstance(leaked, str):
        filename = "hira_products.json" if leaked == "product" else "hira_products.manifest.json"
        (tmp_path / "data").mkdir(exist_ok=True)
        (tmp_path / "data" / filename).write_text(marker)
    env = {**os.environ, "PREPARE_CANDIDATE": "false", "LAW_OC": marker, "DATA_GO_KEY": "", "QA_REVIEW_PATH": ""}
    result = subprocess.run(["bash", "-e", "-c", _step("build", AUDIT)["run"]], cwd=tmp_path, env=env,
                            capture_output=True, text=True)
    assert result.returncode == int(bool(leaked))
    assert marker not in result.stdout + result.stderr
    assert not (tmp_path / "candidate").exists()


@pytest.mark.parametrize("mode", ["race", "conflict", "outside_data", "outside_after_rebase", "push_rejected"])
def test_publish_data_rebases_and_retries_only_data(tmp_path, mode):
    remote = tmp_path / "remote.git"
    source = tmp_path / "source"
    publisher = tmp_path / "publisher"

    def git(directory, *args):
        return subprocess.check_output(["git", "-C", str(directory), *args], text=True).strip()

    git(tmp_path, "init", "--bare", "-q", str(remote))
    git(tmp_path, "init", "-q", "-b", "main", str(source))
    git(source, "config", "user.name", "Fixture")
    git(source, "config", "user.email", "fixture@example.test")
    (source / "data/series").mkdir(parents=True)
    (source / "data/series/state.txt").write_text("base\n")
    git(source, "add", "data")
    git(source, "commit", "-qm", "base")
    git(source, "push", "-q", str(remote), "main")
    base = git(source, "rev-parse", "HEAD")
    git(tmp_path, "clone", "-q", "-b", "main", str(remote), str(publisher))
    git(publisher, "checkout", "-q", "--detach")
    candidate = publisher / "candidate"
    changed = {
        "outside_data": "workflow.txt",
        "outside_after_rebase": "data/series/new.txt",
    }.get(mode, "data/series/state.txt")
    file = candidate / "canonical" / changed
    file.parent.mkdir(parents=True)
    file.write_text("collected\n")
    (candidate / "canonical-paths").write_bytes(os.fsencode(changed) + b"\0")

    if mode in {"race", "conflict"}:
        upstream_path = "code.txt" if mode == "race" else changed
        (source / upstream_path).write_text("upstream\n")
        git(source, "add", upstream_path)
        git(source, "commit", "-qm", "concurrent change")
    elif mode == "outside_after_rebase":
        git(source, "mv", "data/series", "archive")
        git(source, "commit", "-qm", "move series")
        git(publisher, "config", "merge.directoryRenames", "true")
    upstream = git(source, "rev-parse", "HEAD")
    hook = publisher / ".git/hooks/pre-push"
    if mode == "race":
        hook.write_text('#!/bin/bash\nif [ ! -e "$PUSH_MARKER" ]; then\n'
                        '  touch "$PUSH_MARKER"\n  git -C "$SOURCE" push -q "$REMOTE" main\nfi\n')
        hook.chmod(0o755)
    elif mode in {"conflict", "outside_after_rebase"}:
        git(source, "push", "-q", str(remote), "main")
    elif mode == "push_rejected":
        hook.write_text('#!/bin/bash\necho attempted >> "$PUSH_MARKER"\nexit 1\n')
        hook.chmod(0o755)

    output = tmp_path / "output"
    marker = tmp_path / "push-marker"
    env = {**os.environ, "GITHUB_REF": "refs/heads/main", "GITHUB_RUN_ID": "42", "GITHUB_OUTPUT": str(output),
           "SOURCE": str(source), "REMOTE": str(remote), "PUSH_MARKER": str(marker)}
    script = _step("publish-data", "Promote canonical data and commit")["run"]
    result = subprocess.run(["bash", "-eo", "pipefail", "-c", script], cwd=publisher, env=env,
                            capture_output=True, text=True)
    published = git(remote, "rev-parse", "refs/heads/main")
    if mode == "race":
        assert result.returncode == 0, result.stdout + result.stderr
        assert "failed to push" in result.stderr and marker.exists()
        assert git(remote, "rev-parse", f"{published}^") == upstream
        assert git(remote, "diff", "--name-only", upstream, published) == changed
        assert git(remote, "show", f"{published}:{changed}") == "collected"
        assert output.read_text() == "changed=true\ntag=data-42\n"
    else:
        assert result.returncode == 1 and not output.exists()
        assert published == upstream
        if mode == "conflict":
            assert "충돌했습니다" in result.stdout
            assert not (publisher / ".git/rebase-merge").exists()
        elif mode == "outside_data":
            assert "데이터 경로 밖" in result.stdout
            assert git(publisher, "rev-parse", "HEAD") == base
        elif mode == "outside_after_rebase":
            assert "적용한 변경에 데이터 경로 밖" in result.stdout
            assert git(publisher, "diff", "--name-only", upstream, "HEAD") == "archive/new.txt"
        else:
            assert marker.read_text().splitlines() == ["attempted"] * 3


@pytest.mark.skipif(shutil.which("gpg") is None, reason="GnuPG executable unavailable")
def test_hira_encrypted_cache_round_trip(tmp_path):
    runner_temp = tmp_path / "runner"
    runner_temp.mkdir()
    home = tmp_path / "gpg"
    home.mkdir(mode=0o700)
    root = tmp_path / "data/raw_hira"
    root.mkdir(parents=True)
    book = root / "linked.pdf"
    book.write_bytes(b"local HIRA cache fixture")
    env = {**os.environ, "RUNNER_TEMP": str(runner_temp), "GNUPGHOME": str(home),
           "HIRA_CACHE_KEY": "fixture-passphrase"}
    encrypt = _step("build", "Encrypt audited HIRA cache")["run"]
    restore = _step("build", "Open HIRA cache")["run"].replace(
        "python .github/scripts/restore_hira_cache.py", f'"{sys.executable}" "{WORKFLOW.parents[1] / "scripts/restore_hira_cache.py"}"',
    )

    subprocess.run(["bash", "-e", "-c", encrypt], cwd=tmp_path, env=env, check=True)
    archive, = runner_temp.iterdir()
    assert book.read_bytes() not in archive.read_bytes()
    book.unlink()
    root.rmdir()
    wrong_key = {**env, "HIRA_CACHE_KEY": "changed-fixture-passphrase"}
    subprocess.run(["bash", "-e", "-c", restore], cwd=tmp_path, env=wrong_key, check=True)
    assert not book.exists()
    subprocess.run(["bash", "-e", "-c", restore], cwd=tmp_path, env=env, check=True)
    assert book.read_bytes() == b"local HIRA cache fixture"
    assert list(runner_temp.iterdir()) == [archive]


def test_build_site_no_longer_receives_collection_status():
    """푸터는 실패·시도 정보를 담지 않으므로 COLLECTION_STATUS 경로는 사라져야 한다."""
    build = _step("build", "Build static search")
    assert {"COLLECTION_STATUS", "LAW_FETCH"}.isdisjoint(build.get("env", {}))
    assert build["run"] == 'time python -m drug_criteria.cli.build_site --require-series --hira-book-mode links --semantic-cache "$RUNNER_TEMP/semantic-cache"'


def test_last_success_recorded_only_when_both_fetches_succeed_before_build():
    """법제처·식약처 둘 다 성공한 실행만 상태 파일을 갱신한다. 하나라도 실패하면 구식 자료로 검증되지 않은 자료가 있을 수 있어
    "안전한 날짜"로 신뢰할 수 없다."""
    record_name = "Record last successful collection date"
    record_step = _step("build", record_name)
    assert record_step["if"].split(" && ") == [COLLECTION_ONLY] + [
        f"steps.fetch_{source}.outcome == 'success'" for source in ("law", "mfds", "benefit", "hira", "hira_products")
    ]
    assert "data/collection.json" in record_step["run"]
    assert "last_success_date" in record_step["run"]

    names = [step.get("name") for step in _steps("build")]
    order = [names.index(name) for name in
             ("Verify candidate publication", record_name, "Build static search")]
    assert order == sorted(order)


def _run_collection_step(tmp_path, script):
    subprocess.run(["bash", "-c", script], capture_output=True, text=True, cwd=tmp_path, check=True)
    state = json.loads((tmp_path / "data" / "collection.json").read_text(encoding="utf-8"))
    assert set(state) == {"last_success_date"}
    value = state["last_success_date"]
    assert re.fullmatch(r"[0-9]{8}", value)
    return datetime.strptime(value, "%Y%m%d").date()


def test_record_last_success_step_actually_runs(tmp_path):
    script = _step("build", "Record last successful collection date")["run"]
    _run_collection_step(tmp_path, script)


def test_record_last_success_step_check_rejects_impossible_date(tmp_path):
    script = _step("build", "Record last successful collection date")["run"]
    script, changed = re.subn(r"^today = .*$", 'today = "20250229"', script, flags=re.MULTILINE)
    assert changed == 1
    with pytest.raises(ValueError):
        _run_collection_step(tmp_path, script)


def test_upstream_failure_opens_or_updates_issue():
    report = _workflow()["jobs"]["report-upstream"]
    assert report["permissions"]["issues"] == "write"
    step = _step("report-upstream", "Report stale upstream data")
    assert step["env"]["GH_TOKEN"] == "${{ github.token }}"
    run = step["run"]
    assert "gh issue list --label upstream-failure --state open" in run
    assert "gh issue edit" in run and "gh issue create --title" in run
    assert "gh issue comment" not in run
    assert "GITHUB_STEP_SUMMARY" in run
    assert "exit 1" not in run


def test_pages_deploy_does_not_wait_for_data_commit():
    deploy = _workflow()["jobs"]["deploy-pages"]
    assert deploy["needs"] == "build"
    assert deploy["permissions"] == {"pages": "write", "id-token": "write"}


def test_http_timeout_is_short_enough_to_fail_fast():
    """차단된 상위 서버에 60초×3회씩 기다리면 실행당 30분을 버린다."""
    assert common.HTTP_TIMEOUT_SECONDS <= 15


def _schedule_crons(document):
    return [entry["cron"] for entry in document["on"]["schedule"]]


def test_schedule_has_separate_weekday_and_saturday_crons():
    """평일 증분 / 토요일 전량을 서로 다른 cron으로 나눈다. 일요일은 어느 쪽에도 없어야 한다."""
    document = _workflow()
    crons = _schedule_crons(document)
    assert len(crons) == 3
    dow_fields = [cron.split()[-1] for cron in crons]
    assert "1-5" in dow_fields, dow_fields
    assert "6" in dow_fields, dow_fields
    for field in dow_fields:
        assert "0" not in field.split(",")
        assert "7" not in field.split(",")
        assert "*" != field


def _mfds_full_sweep_expression() -> str:
    value = _step("build", "Fetch MFDS permit data")["env"]["MFDS_FULL_SWEEP"]
    return value.removeprefix("${{").removesuffix("}}").strip()


def test_full_sweep_only_on_saturday_schedule():
    crons = _schedule_crons(_workflow())
    saturday_cron = next(cron for cron in crons if cron.split()[-1] == "6")
    weekday_cron = next(cron for cron in crons if cron.split()[-1] == "1-5")
    expression = _mfds_full_sweep_expression()
    assert f"github.event.schedule == '{saturday_cron}'" in expression
    assert weekday_cron not in expression
    assert "inputs.full_sweep" in expression
    assert "--full" in _step("build", "Fetch MFDS permit data")["run"]


def test_saturday_cron_literal_in_expression_matches_actual_schedule():
    """cron 표현을 바꾸면 MFDS_FULL_SWEEP 식 안의 리터럴도 같이 바뀌지 않으면 토요일에도 전량이 안 돌아간다."""
    crons = _schedule_crons(_workflow())
    saturday_cron = next(cron for cron in crons if cron.split()[-1] == "6")
    assert f"github.event.schedule == '{saturday_cron}'" in _mfds_full_sweep_expression()


def test_boolean_full_sweep_input_is_not_compared_to_a_string_literal():
    """full_sweep은 type: boolean이라 inputs.full_sweep은 문자열이 아니라 불리언이다. GitHub Actions 식의
    loose equality는 타입이 다르면 숫자로 변환하므로(Boolean true -> 1, String 'true' -> NaN),
    ``inputs.full_sweep == 'true'``는 항상 false로 평가된다. 식은 불리언 입력을 문자열 리터럴과
    ``==``로 비교하지 않고 그대로 써야 한다.
    """
    inputs = _workflow()["on"]["workflow_dispatch"]["inputs"]
    assert inputs["full_sweep"]["type"] == "boolean"
    expression = _mfds_full_sweep_expression()
    assert "inputs.full_sweep" in expression
    assert expression.count("==") == 1
    assert expression.endswith("inputs.full_sweep")


def test_push_trigger_stays_incremental():
    """push로 도는 실행에서는 github.event.schedule이 빈 값이고 inputs.full_sweep도 없어 증분 경로로 떨어져야 한다."""
    assert _mfds_full_sweep_expression().startswith("github.event.schedule ==")


def test_workflow_dispatch_has_full_sweep_input():
    document = _workflow()
    inputs = document["on"]["workflow_dispatch"]["inputs"]
    assert "full_sweep" in inputs
    assert inputs["full_sweep"]["type"] == "boolean"
    assert inputs["full_sweep"]["default"] is False
    assert "law_changes_since" in inputs
    assert "mfds_changes_since" in inputs


def test_full_and_changes_since_are_mutually_exclusive_in_branch():
    """--full과 --changes-since를 함께 붙이면 drug_criteria.cli.fetch_mfds의 argparse가 거부한다. 워크플로도 그 조합을 만들면 안 된다."""
    fetch_mfds = _step("build", "Fetch MFDS permit data")["run"]
    assert 'if [ "$MFDS_FULL_SWEEP" = "true" ]; then' in fetch_mfds
    branch = fetch_mfds.split('if [ "$MFDS_FULL_SWEEP" = "true" ]; then', 1)[1].split("fi\n", 1)[0]
    full_branch = branch.split("elif", 1)[0]
    invocation_lines = [line for line in full_branch.splitlines() if "python -m drug_criteria.cli.fetch_mfds" in line]
    assert len(invocation_lines) == 1
    assert "--full" in invocation_lines[0]
    assert "--changes-since" not in invocation_lines[0]


def test_mfds_fetch_branches_execute_expected_argv():
    """run 블록을 뽑아 bash로 실제 실행하고, 각 트리거 조합의 최종 argv를 검증한다."""
    run_script = _step("build", "Fetch MFDS permit data")["run"]
    script = run_script.replace("timeout --kill-after=10s 89m python -m drug_criteria.cli.fetch_mfds", "echo drug_criteria.cli.fetch_mfds")

    def run(full_sweep: str, changes_since: str = "") -> str:
        env = {
            **os.environ,
            "DATA_GO_KEY": "dummy-key",
            "MFDS_CHANGES_SINCE": changes_since,
            "MFDS_FULL_SWEEP": full_sweep,
        }
        result = subprocess.run(["bash", "-c", script], capture_output=True, text=True, env=env, check=True)
        return result.stdout.strip()

    weekday_cron_argv = run(full_sweep="false")
    assert weekday_cron_argv == "drug_criteria.cli.fetch_mfds"

    saturday_cron_argv = run(full_sweep="true")
    assert saturday_cron_argv == "drug_criteria.cli.fetch_mfds --full"

    dispatch_full_argv = run(full_sweep="true")
    assert dispatch_full_argv == "drug_criteria.cli.fetch_mfds --full"

    dispatch_incremental_argv = run(full_sweep="false")
    assert dispatch_incremental_argv == "drug_criteria.cli.fetch_mfds"

    push_argv = run(full_sweep="false")
    assert push_argv == "drug_criteria.cli.fetch_mfds"

    dispatch_with_changes_since_argv = run(full_sweep="false", changes_since="20260101")
    assert dispatch_with_changes_since_argv == "drug_criteria.cli.fetch_mfds --changes-since 20260101"


def test_timeout_budget_documented_for_full_sweep():
    """토요일 전량 실행(열거 ~8분 + 매칭 + 이력 백필)이 350분 예산 안에 들어온다는 근거가 있어야 한다."""
    document = _workflow()
    assert document["jobs"]["build"]["timeout-minutes"] == 350
    step = _step("build", "Fetch MFDS permit data")
    assert step["timeout-minutes"] == 90
    invocations = [line.strip() for line in step["run"].splitlines() if "python -m drug_criteria.cli.fetch_mfds" in line]
    assert len(invocations) == 3 and all(line.startswith("timeout --kill-after=10s 89m ") for line in invocations)


def test_mfds_snapshot_is_built_on_full_listings_and_published_to_a_fixed_release():
    workflow = _workflow()
    build = {step.get("name"): step for step in workflow["jobs"]["build"]["steps"]}
    publish = {step.get("name"): step for step in workflow["jobs"]["publish-data"]["steps"]}
    assert "python -m drug_criteria.cli.build_mfds_db --output data/mfds.db --current-full-verified" in build["Build MFDS SQLite"]["run"]
    assert '--release-notes "$RUNNER_TEMP/mfds-release.md"' in build["Build MFDS SQLite"]["run"]
    condition = build["Build MFDS SQLite"]["if"]
    assert f"github.event.schedule == '{_schedule_crons(workflow)[1]}'" in condition
    assert "steps.fetch_mfds.outcome == 'success'" in condition
    assert "inputs.full_sweep" not in condition
    order = list(build)
    assert order.index("Build MFDS SQLite") < order.index("Audit collected data for leaked secrets")
    assert order.index("Audit collected data for leaked secrets") < order.index("Compress MFDS SQLite")
    assert build["Compress MFDS SQLite"]["if"] == "steps.build_mfds_db.outcome == 'success'"
    candidate = next(step["with"] for step in _steps("build")
                     if step.get("uses", "").startswith("actions/upload-artifact@"))
    assert "mv data/mfds.db.gz data/mfds.db.gz.sha256 " + candidate["path"] + "/" in build["Compress MFDS SQLite"]["run"]
    run = publish["Publish MFDS SQLite snapshot"]["run"]
    assert "gh release edit mfds-latest --notes-file candidate/mfds-release.md" in run
    assert "--latest=false" in run and "gh release upload mfds-latest" in run and "--clobber" in run


@pytest.mark.parametrize("artifact", ["data/cautions/cautions.jsonl", "data/mfds.db"])
def test_secret_audit_rejects_decoded_mfds_key_across_chunks(tmp_path, artifact, benefit_candidate):
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    audit = _step("build", AUDIT)
    path = tmp_path / artifact
    path.parent.mkdir(parents=True, exist_ok=True)
    encoded, decoded = "fake%2FMFDS%3D", "fake/MFDS="
    path.write_bytes(b"x" * (1024 * 1024 - 3) + decoded.encode())
    result = subprocess.run(["bash", "-c", audit["run"]], cwd=tmp_path,
                            env={**os.environ, "DATA_GO_KEY": encoded, "LAW_OC": ""},
                            capture_output=True, text=True)
    assert result.returncode == 1
    assert artifact in result.stdout
    assert all(value not in result.stdout + result.stderr for value in (encoded, decoded))


@pytest.mark.parametrize("relative_path", [
    "data/raw/notice/001_notice.pdf",
    "data/raw/notice/999_unlisted.txt",
    "data/normalized/nested/extra.txt",
    "data/mfds/items/extra.txt",
    "data/collection.json",
    "data/criteria.db",
    "public/nested/page.html",
    "public/search-lookup.json",
])
def test_secret_audit_rejects_leaks_from_publication_paths(tmp_path, relative_path, benefit_candidate):
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    (tmp_path / "data/mfds/items").mkdir(parents=True)
    content = tmp_path / relative_path
    content.parent.mkdir(parents=True, exist_ok=True)
    marker = "fixture-value/for-audit"
    content.write_text(marker, encoding="utf-8")
    result = subprocess.run(
        ["bash", "-e", "-c", _step("build", AUDIT)["run"]],
        cwd=tmp_path, env={**os.environ, "LAW_OC": marker, "DATA_GO_KEY": ""},
        capture_output=True, text=True,
    )
    assert result.returncode == 1
    assert relative_path in result.stdout
    assert marker not in result.stdout + result.stderr
    assert not (tmp_path / "candidate").exists()


@pytest.mark.parametrize("path_type", ["visible_directory", "hidden_directory", "hidden_directory_link"])
def test_secret_audit_matches_pages_archive_paths(tmp_path, path_type, benefit_candidate):
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    marker = "fixture-pages-marker"
    pages = tmp_path / "public"
    leaked = path_type == "visible_directory"
    if leaked:
        (pages / "nested" / marker).mkdir(parents=True)
    else:
        hidden = pages / "nested" / ".hidden"
        if path_type == "hidden_directory_link":
            hidden.parent.mkdir(parents=True)
            target = tmp_path / "outside"
            target.mkdir()
            hidden.symlink_to(target, target_is_directory=True)
        else:
            hidden.mkdir(parents=True)
        (hidden / "page.html").write_text(marker, encoding="utf-8")
    (tmp_path / "data/criteria.db").touch()

    result = subprocess.run(
        ["bash", "-e", "-c", _step("build", AUDIT)["run"]],
        cwd=tmp_path, env={**os.environ, "LAW_OC": marker, "DATA_GO_KEY": ""},
        capture_output=True, text=True,
    )
    assert result.returncode == int(leaked)
    assert marker not in result.stdout + result.stderr
    assert (tmp_path / "candidate").exists() == (not leaked)


@pytest.mark.parametrize("link_type", ["directory", "file", "dangling", "root"])
def test_secret_audit_rejects_pages_symlinks(tmp_path, link_type, benefit_candidate):
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    (tmp_path / "data/criteria.db").touch()
    marker = "fixture-pages-marker"
    target = tmp_path / "outside"
    target.mkdir()
    page = target / "page.html"
    page.write_text(marker, encoding="utf-8")
    pages = tmp_path / "public"
    if link_type == "root":
        pages.symlink_to(target, target_is_directory=True)
    else:
        nested = pages / "nested"
        nested.mkdir(parents=True)
        link_target = {"directory": target, "file": page, "dangling": target / "absent"}[link_type]
        (nested / "linked").symlink_to(link_target, target_is_directory=link_type == "directory")

    result = subprocess.run(
        ["bash", "-e", "-c", _step("build", AUDIT)["run"]],
        cwd=tmp_path, env={**os.environ, "LAW_OC": marker, "DATA_GO_KEY": ""},
        capture_output=True, text=True,
    )
    assert result.returncode == 1
    assert "심볼릭 링크" in result.stderr
    assert marker not in result.stdout + result.stderr
    assert not (tmp_path / "candidate").exists()


@pytest.mark.parametrize("leaked", [True, False])
def test_secret_audit_checks_mfds_state_without_items(tmp_path, leaked, benefit_candidate):
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    relative_path = Path("data/mfds/sync.json")
    state = tmp_path / relative_path
    state.parent.mkdir(parents=True)
    marker = "fixture-value/for-audit"
    state.write_text(json.dumps({"state": marker if leaked else "clean"}), encoding="utf-8")
    (tmp_path / "data" / "criteria.db").touch()

    result = subprocess.run(
        ["bash", "-e", "-c", _step("build", AUDIT)["run"]],
        cwd=tmp_path, env={**os.environ, "LAW_OC": marker, "DATA_GO_KEY": ""},
        capture_output=True, text=True,
    )
    candidate = tmp_path / "candidate"
    assert result.returncode == int(leaked)
    if leaked:
        assert str(relative_path) in result.stdout
        assert marker not in result.stdout + result.stderr
        assert not candidate.exists()
    else:
        assert set((candidate / "canonical-paths").read_bytes().decode().strip("\0").split("\0")) == set(benefit_candidate)
        assert not (candidate / "canonical" / relative_path).exists()


def test_secret_audit_and_publish_use_identical_canonical_paths(tmp_path, benefit_candidate):
    def git(*args):
        return subprocess.check_output(["git", *args], cwd=tmp_path)

    git("init", "-q")
    (tmp_path / ".gitignore").write_text("data/raw/\ndata/raw_benefit/\n*.tmp\n", encoding="utf-8")
    canonical = {
        "data/raw/notice/001_[첨부] 안내.pdf",
        "data/raw/notice/999_unlisted.txt",
        "data/raw/notice/meta.json",
        "data/normalized/nested/extra.txt",
        "data/mfds/items/extra.txt",
        "data/versions.json",
        "data/collection.json",
        "data/qa_pending.json",
    }
    other = {"data/criteria.db", "data/raw/notice/notes.txt", "data/normalized/ignored.tmp",
             "data/raw_benefit/extra.pdf", "data/raw_hira/books/onc.pdf", "data/hira_portal/raw/popup.html"}
    for relative_path in canonical | other:
        path = tmp_path / relative_path
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(os.fsencode(relative_path))
    expected = {**{path: os.fsencode(path) for path in canonical}, **benefit_candidate}

    qa_review = tmp_path / "qa-review.json"
    qa_review.write_text("[]", encoding="utf-8")
    env = {**os.environ, "LAW_OC": "", "DATA_GO_KEY": "", "QA_REVIEW_PATH": str(qa_review)}
    subprocess.run(["bash", "-e", "-c", _step("build", AUDIT)["run"]], cwd=tmp_path, env=env, check=True)
    candidate = tmp_path / "candidate"
    manifest = set(os.fsdecode((candidate / "canonical-paths").read_bytes()).rstrip("\0").split("\0"))
    assert manifest == set(expected)
    assert (candidate / "criteria.db").read_bytes() == b"data/criteria.db"
    assert (candidate / "qa-review.json").read_bytes() == qa_review.read_bytes()
    assert {str(path.relative_to(candidate / "canonical"))
            for path in (candidate / "canonical").rglob("*") if path.is_file()} == set(expected)

    for relative_path in expected:
        (tmp_path / relative_path).unlink()
    script = _step("publish-data", "Promote canonical data and commit")["run"]
    subprocess.run(["bash", "-e", "-c", script.split("if git diff --cached --quiet", 1)[0]], cwd=tmp_path, check=True)
    staged = set(os.fsdecode(git("diff", "--cached", "--name-only", "-z")).rstrip("\0").split("\0"))
    assert staged == manifest
    for relative_path in staged:
        assert git("show", f":{relative_path}") == expected[relative_path]


def test_candidate_replaces_previous_hira_blobs_with_one_gzip(tmp_path, benefit_candidate):
    from hashlib import sha256
    import gzip

    from drug_criteria.contracts.hira_products import CATALOGUE_SCHEMA_VERSION, PROVENANCE_FILE, catalogue_blob

    def git(*args):
        return subprocess.check_output(["git", *args], cwd=tmp_path)

    git("init", "-q")
    payload = gzip.compress(b"[]", mtime=0)
    digest = sha256(payload).hexdigest()
    current = Path("data") / catalogue_blob(digest)
    old_paths = {str(Path("data") / catalogue_blob("1" * 64, compressed=False)),
                 str(Path("data") / catalogue_blob("2" * 64))}
    (tmp_path / current.parent).mkdir()
    for name in old_paths:
        (tmp_path / name).touch()
        git("add", "--", name)
    git("-c", "user.email=fixture@example.com", "-c", "user.name=Fixture", "commit", "-qm", "fixture")
    (tmp_path / current).write_bytes(payload)
    receipt = Path("data") / PROVENANCE_FILE
    (tmp_path / receipt).write_text(json.dumps({"schema_version": CATALOGUE_SCHEMA_VERSION, "sha256": digest}))
    (tmp_path / "data/criteria.db").touch()
    env = {**os.environ, "LAW_OC": "", "DATA_GO_KEY": "", "HIRA_DATA_GO_KEY": "", "QA_REVIEW_PATH": ""}
    subprocess.run(["bash", "-e", "-c", _step("build", AUDIT)["run"]], cwd=tmp_path, env=env, check=True)
    candidate = tmp_path / "candidate"
    split = lambda path: set((candidate / path).read_text().rstrip("\0").split("\0"))
    assert split("canonical-withdrawals") == old_paths
    assert {name for name in split("canonical-paths") if "hira_products" in name} == {str(receipt), str(current)}
    script = _step("publish-data", "Promote canonical data and commit")["run"]
    subprocess.run(["bash", "-e", "-c", script.split("if git diff --cached --quiet", 1)[0]],
                   cwd=tmp_path, check=True)
    assert git("ls-files", "data/hira_products").decode().splitlines() == [str(current)]


def test_secret_audit_opens_each_file_once_for_all_key_forms(tmp_path, monkeypatch, benefit_candidate):
    monkeypatch.chdir(tmp_path)
    subprocess.run(["git", "init", "-q"], check=True)
    monkeypatch.setenv("LAW_OC", "fixture credential/first")
    monkeypatch.setenv("DATA_GO_KEY", "fixture%2Fsecond")
    paths = [Path("data/raw/notice/meta.json"), Path("data/criteria.db"), Path("public/index.html")]
    for path in paths:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"benign fixture")
    opened = []
    original = Path.open

    def count_open(self, *args, **kwargs):
        if self in paths:
            opened.append(self)
        return original(self, *args, **kwargs)

    monkeypatch.setattr(Path, "open", count_open)
    script = _step("build", AUDIT)["run"].split("python - <<'PY'\n", 1)[1].rsplit("\nPY", 1)[0]
    exec(compile(script, str(WORKFLOW), "exec"), {})
    assert sorted(opened) == sorted(paths)


def test_secret_audit_does_not_print_a_leaked_filename(tmp_path, benefit_candidate):
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    marker = "fixture-value-in-filename"
    attachment = tmp_path / "data" / "raw" / "notice" / f"001_{marker}.pdf"
    attachment.parent.mkdir(parents=True)
    attachment.touch()
    result = subprocess.run(
        ["bash", "-e", "-c", _step("build", AUDIT)["run"]],
        cwd=tmp_path, env={**os.environ, "LAW_OC": marker, "DATA_GO_KEY": ""},
        capture_output=True, text=True,
    )
    assert result.returncode == 1
    assert marker not in result.stdout + result.stderr
    assert not (tmp_path / "candidate").exists()


def test_hira_cache_configuration_does_not_print_key(tmp_path):
    step = _step("build", "Check HIRA cache configuration")
    output = tmp_path / "outputs"

    def check(value):
        env = {**os.environ, "HIRA_CACHE_KEY": value, "GITHUB_OUTPUT": str(output)}
        return subprocess.run(["bash", "-ex", "-c", step["run"]], env=env, text=True,
                              capture_output=True, check=True)

    check("")
    assert not output.exists()
    result = check("synthetic-test-secret-value")
    assert "synthetic-test-secret-value" not in result.stdout + result.stderr
    assert output.read_text() == "enabled=true\n"


@pytest.mark.parametrize("failure", [None, "symlink", "traversal", "truncated"])
def test_hira_cache_restore_installs_only_a_complete_valid_tree(tmp_path, failure):
    runner = tmp_path / "runner"
    runner.mkdir()
    data = tmp_path / "data"
    data.mkdir()
    bin_path = tmp_path / "bin"
    bin_path.mkdir()
    gpg = bin_path / "gpg"
    gpg.write_text(
        '#!/bin/bash\n'
        'test -z "$HIRA_CACHE_KEY" || exit 91\n'
        'IFS= read -r key <&3\n'
        'test "$key" = "fixture-passphrase" || exit 92\n'
        'while [ "$1" != "--output" ]; do shift; done\n'
        'cp "$4" "$2"\n'
    )
    gpg.chmod(0o700)

    archive_path = runner / "hira-cache.tar.gz.gpg"
    payload = b"synthetic HIRA fixture"
    with tarfile.open(archive_path, "w:gz") as archive:
        path = tarfile.TarInfo("raw_hira/valid.bin")
        path.size = len(payload)
        archive.addfile(path, BytesIO(payload))
        if failure == "symlink":
            invalid = tarfile.TarInfo("raw_hira/invalid")
            invalid.type = tarfile.SYMTYPE
            invalid.linkname = "valid.bin"
            archive.addfile(invalid)
        elif failure == "traversal":
            archive.addfile(tarfile.TarInfo("raw_hira/../outside"))
    if failure == "truncated":
        archive_path.write_bytes(archive_path.read_bytes()[:-5])

    script = _step("build", "Open HIRA cache")["run"].replace(
        "python .github/scripts/restore_hira_cache.py", f'"{sys.executable}" "{WORKFLOW.parents[1] / "scripts/restore_hira_cache.py"}"',
    )
    env = {**os.environ, "PATH": f"{bin_path}{os.pathsep}{os.environ['PATH']}", "RUNNER_TEMP": str(runner),
           "HIRA_CACHE_KEY": "fixture-passphrase"}
    result = subprocess.run(["bash", "-ex", "-c", script], cwd=tmp_path, env=env, capture_output=True, text=True, check=True)
    assert "fixture-passphrase" not in result.stdout + result.stderr
    assert not list(data.glob(".hira-cache.*"))
    if failure:
        assert not list(data.iterdir())
        assert "원본을 다시 수집합니다" in result.stdout
    else:
        assert (data / "raw_hira/valid.bin").read_bytes() == payload


def test_mfds_checkpoint_is_saved_independently_of_candidate_gates():
    names = [step.get("name") for step in _steps("build")]
    steps = ("Restore MFDS collection checkpoint", "Apply verified MFDS checkpoint", "Fetch MFDS permit data",
             "Validate MFDS collection checkpoint", "Save verified MFDS checkpoint", "Require successful collection")
    assert [names.index(name) for name in steps] == sorted(names.index(name) for name in steps)
    validate = _step("build", steps[3])
    assert "steps.fetch_mfds.outcome == 'failure'" in validate["if"]
    assert validate["continue-on-error"] is True
    assert _step("build", steps[4])["continue-on-error"] is True


def test_mfds_checkpoint_carries_validated_progress_to_a_clean_runner(tmp_path, monkeypatch):
    from drug_criteria.sources.mfds.merge import merge_history, merge_item
    from drug_criteria.storage.mfds_state import MfdsState

    repo = WORKFLOW.parents[2]
    monkeypatch.setenv("PYTHONPATH", str(repo))
    monkeypatch.setenv("DATA_GO_KEY", "synthetic-private-key-value")
    base = tmp_path / "work"
    base.mkdir()

    def git(*args):
        return subprocess.check_output(["git", *args], cwd=base)

    git("init", "-q")
    git("-c", "user.name=Fixture", "-c", "user.email=fixture@example.test", "commit", "--allow-empty", "-qm", "base")
    data = base / "data"
    items = data / "mfds/items"
    observed = "2026-12-06T00:00:00Z"
    merge_item({"ITEM_SEQ": "42", "ITEM_NAME": "예시", "EE_DOC_DATA": "현재 효능"}, items, observed)
    merge_history("42", [], items, observed)
    state = MfdsState(items.parent / "sync.json", items.parent / "backfill.json")
    state.save_backfill("20261101", "20261201", "20261206")
    queue = {"EE": {"cursor": "42", "retry_after": {}}, "UD": {"cursor": "", "retry_after": {}}}
    state.save_history_queue(queue)
    checkpoint = tmp_path / "checkpoint.zip"
    script = WORKFLOW.parents[1] / "scripts/mfds_checkpoint.py"

    def run(mode):
        return subprocess.run([sys.executable, str(script), mode, str(checkpoint)], cwd=base, capture_output=True, text=True)

    assert run("save").returncode == 0
    shutil.rmtree(data)
    data.mkdir()
    assert run("restore").returncode == 0
    assert state.load_backfill("20261101")["next_date"] == "20261201"
    assert state.load_history_queue() == queue
    assert json.loads((items / "42.json").read_text())["history_fetched_at_verified"] is True

    with ZipFile(checkpoint, "a") as archive:
        archive.writestr("data/raw_hira/private.html", b"not permitted")
    shutil.rmtree(data)
    data.mkdir()
    result = run("restore")
    assert result.returncode == 0 and "검증 실패" in result.stdout
    assert not list(data.iterdir())

    merge_item({"ITEM_SEQ": "42", "EE_DOC_DATA": "synthetic-private-key-value"}, items, observed)
    result = run("save")
    assert result.returncode != 0
    assert "synthetic-private-key-value" not in result.stdout + result.stderr
    assert not checkpoint.exists()


def test_promotion_removes_only_reviewed_benefit_withdrawals(tmp_path, benefit_candidate, monkeypatch):
    from drug_criteria.sources.law import benefit

    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("LAW_OC", "")
    monkeypatch.setenv("DATA_GO_KEY", "")
    (tmp_path / "data/criteria.db").touch()
    raw = Path("data/raw_benefit")
    current = next(raw.glob("*/meta.json")).parent
    reviewed = current / "002_[철회] 별지.pdf"
    unreviewed = current / "003_보존.pdf"
    previous = {"행정규칙일련번호": "41", "행정규칙명": RULE_NAME, "발령번호": "2026-41",
                "발령일자": "20261201", "시행일자": "20261202"}
    withdrawn = version_dir(previous, raw)
    withdrawn.mkdir()
    (withdrawn / "meta.json").write_text(json.dumps({"version": previous}))
    (withdrawn / "001_철회.pdf").touch()
    reviewed.touch()
    unreviewed.touch()

    def git(*args):
        return subprocess.check_output(["git", *args])

    git("init", "-q")
    git("add", "-f", str(raw))
    git("-c", "user.email=fixture@example.com", "-c", "user.name=Fixture", "commit", "-qm", "fixture")
    monkeypatch.setattr(benefit, "REVIEWED_ATTACHMENT_WITHDRAWALS", {("42", reviewed.name)})
    monkeypatch.setattr(benefit, "REVIEWED_LINEAGE_REMOVALS", {"41": None})
    audit = _step("build", AUDIT)["run"].splitlines()[1:-1]
    exec(compile("\n".join(audit), "workflow_audit", "exec"), {})
    paths = Path("candidate/canonical-withdrawals").read_bytes().decode().strip("\0").split("\0")
    assert set(paths) == {str(reviewed), str(withdrawn / "meta.json"), str(withdrawn / "001_철회.pdf")}
    script = _step("publish-data", "Promote canonical data and commit")["run"]
    subprocess.run(["bash", "-e", "-c", script.split("if git diff --cached --quiet", 1)[0]], check=True)
    assert not reviewed.exists()
    assert not withdrawn.exists()
    assert unreviewed.exists()
    assert (current / "001_별지.pdf").is_file()


def _decide_catch_up(tmp_path, schedule, last_success):
    script = re.search(r"python - <<'PY'\n(.*?)\n\s*PY", _step("gate", "Decide whether to run")["run"], re.S).group(1)
    script = "\n".join(line[10:] if line.startswith(" " * 10) else line for line in script.splitlines())
    (tmp_path / "data").mkdir(parents=True)
    (tmp_path / "data" / "collection.json").write_text(json.dumps({"last_success_date": last_success}), encoding="utf-8")
    output = tmp_path / "output"
    subprocess.run([sys.executable, "-c", script], cwd=tmp_path, check=True,
                   env={**os.environ, "SCHEDULE": schedule, "GITHUB_OUTPUT": str(output)})
    return output.read_text(encoding="utf-8").strip()


def test_catch_up_collection_runs_only_when_today_has_no_successful_collection(tmp_path):
    from datetime import timedelta, timezone
    today = datetime.now(timezone(timedelta(hours=9))).strftime("%Y%m%d")
    assert _workflow()["jobs"]["build"]["needs"] == "gate"
    assert _workflow()["jobs"]["build"]["if"] == "needs.gate.outputs.run == 'true'"
    assert _decide_catch_up(tmp_path / "done", "23 14 * * 1-6", today) == "run=false"
    assert _decide_catch_up(tmp_path / "missed", "23 14 * * 1-6", "20000101") == "run=true"
    assert _decide_catch_up(tmp_path / "regular", "23 12 * * 1-5", today) == "run=true"
