import gzip
import hashlib
import json
import os
import shutil
import sqlite3
import subprocess
import sys
from functools import partial
from pathlib import Path
from urllib.parse import quote

import pytest

from drug_criteria.cli import build_site as publication_cli
from drug_criteria.cli import verify as verification_cli
from drug_criteria.cli.ingest import main as run_ingest
from drug_criteria.contracts.paths import DATA
from drug_criteria.ingest import drug as ingest
from drug_criteria.search import local as search
from drug_criteria.storage import search_records
from drug_criteria.sources.mfds.collector import merge_item_docs
from drug_criteria.storage.shared_qa import load_records
from drug_criteria.verify import hira_snapshot, law, runner, mfds
from drug_criteria.site import assets
from tests.site_test_support import ingest_search_documents
from tests.site_test_support import normalized_document
from tests.site_test_support import publish_search_indexes
from tests.site_test_support import search_db_document
from tests.test_hira_drug_site import hira_input


@pytest.fixture
def redirect_build(tmp_path, site_class_names):
    normalized = tmp_path / "normalized"
    normalized.mkdir()
    document = normalized_document()
    (normalized / "seq-1.json").write_text(json.dumps(document), encoding="utf-8")
    return tmp_path / "public", tmp_path / "page_redirects.json"


def test_build_requires_class_names(redirect_build, site_class_names):
    public, _ = redirect_build
    site_class_names.unlink()
    with pytest.raises(FileNotFoundError, match="약제 분류명 파일이 없습니다"):
        publication_cli.publish(public.parent, public)
    assert not public.exists()


def test_build_writes_redirects_outside_sitemap_and_search_index(redirect_build):
    public, mapping = redirect_build
    publication_cli.publish(public.parent, public)
    index = (public / "search-index.json").read_bytes()
    old_slug = "219-dapagliflozin-경구제"
    new_slug = "219-dapagliflozin경구제"
    mapping.write_text(json.dumps({old_slug: new_slug}, ensure_ascii=False), encoding="utf-8")
    publication_cli.publish(public.parent, public)

    target = f"{quote(new_slug)}.html"
    page = (public / "criteria" / f"{old_slug}.html").read_text(encoding="utf-8")
    assert '<html lang="ko">' in page
    assert f'<meta http-equiv="refresh" content="0; url={target}">' in page
    assert f'<link rel="canonical" href="{target}">' in page
    assert '<meta name="robots" content="noindex">' in page
    assert f'<a href="{target}">이 기준은 새 주소로 옮겨졌습니다</a>' in page
    assert (public / "criteria" / f"{new_slug}.html").is_file()
    sitemap = (public / "sitemap.xml").read_text(encoding="utf-8")
    assert f"/criteria/{target}</loc>" in sitemap
    assert f"/criteria/{quote(old_slug)}.html</loc>" not in sitemap
    assert (public / "search-index.json").read_bytes() == index
    assert (public / "404.html").read_bytes() == (assets.SITE_FILES / "404.html").read_bytes()


@pytest.mark.parametrize(("old_slug", "new_slug", "error"), [
    ("219-이전주소", "219-없는페이지", "이동할 기준 페이지가 생성되지 않았습니다"),
    ("219-dapagliflozin경구제", "219-dapagliflozin경구제", "이전 기준 주소가 실제 기준 페이지와 겹칩니다"),
])
def test_build_rejects_invalid_redirects(redirect_build, old_slug, new_slug, error):
    public, mapping = redirect_build
    mapping.write_text(json.dumps({old_slug: new_slug}, ensure_ascii=False), encoding="utf-8")
    with pytest.raises(ValueError, match=error):
        publication_cli.publish(public.parent, public)


@pytest.mark.parametrize(("args", "message"), [
    ([], "명시적인 --output"),
    (["--output", "public"], "표준 public"),
    (["--output", "alias/preview"], "표준 public"),
])
def test_body_mode_rejects_public_output(monkeypatch, tmp_path, args, message):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(publication_cli, "BASE", tmp_path)
    (tmp_path / "alias").symlink_to(tmp_path / "public", target_is_directory=True)
    monkeypatch.setattr(sys, "argv", ["build_site", "--hira-book-mode", "body", *args])
    with pytest.raises(SystemExit, match=message):
        publication_cli.main()
    assert not (tmp_path / "public").exists()


def test_failed_build_keeps_live_output_and_success_replaces_it(redirect_build, monkeypatch):
    public, _ = redirect_build
    public.mkdir()
    live = public / "index.html"
    live.write_text("기존 게시물", encoding="utf-8")
    items = public.parent / "mfds" / "items"
    items.mkdir(parents=True)
    broken = items / "42.json"
    broken.write_text("{}", encoding="utf-8")

    with pytest.raises(RuntimeError, match="incomplete MFDS item"):
        publication_cli.publish(public.parent, public)

    assert live.is_file() and live.read_text(encoding="utf-8") == "기존 게시물"
    assert sorted(path.name for path in public.iterdir()) == ["index.html"]
    broken.unlink()
    (public / "retired.html").touch()
    publication_cli.publish(public.parent, public)
    assert "약제 급여기준 변경 이력 검색" in live.read_text(encoding="utf-8")
    assert not (public / "retired.html").exists()


def test_build_removes_fingerprint_when_normalized_has_notice_missing_from_db(
    redirect_build, monkeypatch, capsys,
):
    public, _ = redirect_build
    database = public.parent / "criteria.db"
    monkeypatch.setattr(search_records, "DB_PATH", database)
    ((public.parent / "normalized") / "seq-1.json").unlink()
    document = search_db_document()
    document["complete"] = True
    normalized = (public.parent / "normalized") / "9000000000001.json"
    ingest_search_documents(monkeypatch, database, [document])
    publication_cli.publish(public.parent, public)
    fingerprint = database.with_name("site-build.json")
    assert fingerprint.is_file()
    capsys.readouterr()

    document["version"].update({
        "행정규칙일련번호": "9000000000002", "시행일자": "20260602", "발령번호": "2026-117",
    })
    normalized.with_name("9000000000002.json").write_text(json.dumps(document), encoding="utf-8")
    publication_cli.publish(public.parent, public)

    assert not fingerprint.exists()
    assert "`python ingest.py` 실행 후 `python build_site.py`를 실행하세요." in capsys.readouterr().err
    index = json.loads((public / "search-index.json").read_text(encoding="utf-8"))
    assert {row["sequence"] for row in index} == {"9000000000001", "9000000000002"}
    assert search.query(["2026-06-02"]) == []



def test_build_rejects_a_paired_ingest_from_an_old_parser(tmp_path, monkeypatch):
    document = search_db_document()
    document["parser_version"] = "documents-38-confirmed-shared-qa-rhwp-0.8.4"
    database = tmp_path / "criteria.db"
    ingest_search_documents(monkeypatch, database, [document])
    public = tmp_path / "public"

    with pytest.raises(publication_cli.PublicationInputError, match="python ingest.py"):
        publish_search_indexes(monkeypatch, tmp_path, [document])

    assert not public.exists()
    assert not database.with_name("site-build.json").exists()


def test_failed_ingest_invalidates_pair_before_writing_a_changed_class_header(tmp_path, monkeypatch):
    from drug_criteria.ingest import drug as ingest

    database = (tmp_path / "criteria.db")
    monkeypatch.setattr(search_records, "DB_PATH", database)
    document = search_db_document()
    ingest_search_documents(monkeypatch, database, [document])
    publish_search_indexes(monkeypatch, tmp_path, [document])
    original_db = database.read_bytes()
    fingerprint = database.with_name("site-build.json")
    run = database.with_name("ingest-run.json")
    assert run.is_file() and fingerprint.is_file()

    def fail_after_writing_first_notice():
        assert not run.exists()
        document["entries"][0]["class_header"] = "[219] 새 분류명"
        ingest._write_version(document)
        raise RuntimeError("메타데이터 오류")

    monkeypatch.setattr(ingest, "DATA", tmp_path)
    monkeypatch.setattr(ingest, "DB_PATH", database)
    monkeypatch.setattr(ingest, "NORMALIZED", tmp_path / "normalized")
    monkeypatch.setattr(ingest, "parse_notices", fail_after_writing_first_notice)
    with pytest.raises(RuntimeError, match="메타데이터 오류"):
        run_ingest()

    assert not run.exists()
    assert database.read_bytes() == original_db
    publish_search_indexes(monkeypatch, tmp_path, [document])
    assert not fingerprint.exists()
    assert "새 분류명" in json.loads(((tmp_path / "public") / "search-index.json").read_bytes())[0]["class_header"]
    assert search.query(["새 분류명"]) == []


def test_fingerprint_directory_keeps_live_output_when_publish_fails(tmp_path, monkeypatch):
    document = search_db_document()
    ingest_search_documents(monkeypatch, (tmp_path / "criteria.db"), [document])
    publish_search_indexes(monkeypatch, tmp_path, [document])
    public = (tmp_path / "public")
    live_inode = public.stat().st_ino
    live = {path.name: path.read_bytes() for path in public.iterdir()}
    fingerprint = (tmp_path / "criteria.db").with_name("site-build.json")
    fingerprint.unlink()
    fingerprint.mkdir()
    key = document["entries"][0]["block_identity"]
    names = {key: {"ingredient": "다파글리플로진", "brands": [("다포진정", "")]}}

    with pytest.raises(publication_cli.FingerprintWriteError, match="게시 색인 지문을 갱신하지 못했습니다"):
        publish_search_indexes(monkeypatch, tmp_path, [document], names)

    assert public.stat().st_ino == live_inode
    assert {path.name: path.read_bytes() for path in public.iterdir()} == live
    assert fingerprint.is_dir()
    assert not list(tmp_path.glob(".public-*/previous"))


def test_failed_fingerprint_write_removes_temporary_json(tmp_path, monkeypatch):
    document = search_db_document()
    ingest_search_documents(monkeypatch, (tmp_path / "criteria.db"), [document])
    publish_search_indexes(monkeypatch, tmp_path, [document])
    fingerprint = (tmp_path / "criteria.db").with_name("site-build.json")
    original = fingerprint.read_bytes()
    replace = os.replace

    def fail_fingerprint_replace(source, destination):
        if destination == fingerprint:
            assert source.is_file()
            raise PermissionError(destination)
        replace(source, destination)

    monkeypatch.setattr(os, "replace", fail_fingerprint_replace)
    with pytest.raises(publication_cli.FingerprintWriteError, match="게시 색인 지문을 갱신하지 못했습니다"):
        publish_search_indexes(monkeypatch, tmp_path, [document])

    assert fingerprint.read_bytes() == original
    assert not list(tmp_path.glob(".json-*.tmp"))


def test_failed_publish_rename_restores_live_output(redirect_build, monkeypatch):
    public, _ = redirect_build
    public.mkdir()
    live = public / "index.html"
    live.write_text("기존 게시물", encoding="utf-8")
    rename = type(public).rename

    def fail_install(source, target):
        if source.name == "site" and target == public:
            raise OSError("install failed")
        return rename(source, target)

    monkeypatch.setattr(type(public), "rename", fail_install)
    with pytest.raises(OSError, match="install failed"):
        publication_cli.publish(public.parent, public)

    assert live.read_text(encoding="utf-8") == "기존 게시물"
    assert not list(public.parent.glob(".public-*"))


def test_interrupt_after_moving_output_restores_live_site(redirect_build, monkeypatch):
    public, _ = redirect_build
    public.mkdir()
    live = public / "index.html"
    live.write_text("기존 게시물", encoding="utf-8")
    rename = type(public).rename

    def interrupt_after_move(source, target):
        result = rename(source, target)
        if source == public:
            raise KeyboardInterrupt
        return result

    monkeypatch.setattr(type(public), "rename", interrupt_after_move)
    with pytest.raises(KeyboardInterrupt):
        publication_cli.publish(public.parent, public)

    assert live.read_text(encoding="utf-8") == "기존 게시물"
    assert not list(public.parent.glob(".public-*"))


def test_publish_reports_both_errors_and_next_build_recovers_backup(redirect_build, monkeypatch):
    public, _ = redirect_build
    public.mkdir()
    live = public / "index.html"
    live.write_text("기존 게시물", encoding="utf-8")
    rename = type(public).rename

    def fail_install_and_restore(source, target):
        if target == public:
            raise OSError(f"{source.name} failed")
        return rename(source, target)

    with monkeypatch.context() as patch:
        patch.setattr(type(public), "rename", fail_install_and_restore)
        with pytest.raises(RuntimeError, match=r"site failed.*previous failed.*\.public-.*/previous") as failure:
            publication_cli.publish(public.parent, public)

    backup, = public.parent.glob(".public-*/previous/index.html")
    assert str(backup.parent) in str(failure.value)
    assert backup.read_text(encoding="utf-8") == "기존 게시물"
    assert not public.exists()

    def fail_new_build(*args):
        raise OSError("build failed")

    monkeypatch.setattr(publication_cli, "build_output", fail_new_build)
    with pytest.raises(OSError, match="build failed"):
        publication_cli.publish(public.parent, public)
    assert live.read_text(encoding="utf-8") == "기존 게시물"
    assert not list(public.parent.glob(".public-*"))


def test_consecutive_publish_interruptions_recover_newest_live_output(tmp_path, site_class_names):
    script = """
import os
import sys
from urllib.parse import quote
from pathlib import Path
from drug_criteria.cli import build_site as publication_cli

public = Path(sys.argv[1])
stop = sys.argv[2]
rename = Path.rename

def publish_rename(source, target):
    result = rename(source, target)
    if (stop == "installed" and target == public) or (stop == "backed-up" and source == public):
        os._exit(71)
    return result

def build(staged, inputs):
    if stop == "check":
        assert (public / "index.html").read_text() == "installed"
    staged.mkdir()
    (staged / "index.html").write_text(stop)
    return 0, 0, 0, 0

Path.rename = publish_rename
publication_cli.build_output = build
publication_cli.publish(public.parent, public)
"""
    public = tmp_path / "public"
    public.mkdir()
    (public / "index.html").write_text("initial")
    for phase in ("installed", "backed-up"):
        result = subprocess.run([sys.executable, "-c", script, str(public), phase])
        assert result.returncode == 71
    subprocess.run([sys.executable, "-c", script, str(public), "check"], check=True)
    assert (public / "index.html").read_text() == "check"
    assert not list(tmp_path.glob(".public-*/previous"))


def write_notice_fixture(data):
    version = {
        "행정규칙일련번호": "9000000000001", "시행일자": "20260101", "발령일자": "20251231",
        "발령번호": "2025-999", "행정규칙명": "게시 검증용 합성 고시",
    }
    raw = data / "raw/20260101_2025-999"
    raw.mkdir(parents=True)
    attachments = []
    for ordinal, role in enumerate(("annex", "notice"), 1):
        name = f"{role}.pdf"
        source = Path(__file__).parent / "fixtures/publication-notice" / name
        payload = source.read_bytes()
        (raw / name).write_bytes(payload)
        attachments.append({
            "ordinal": ordinal, "source_url": f"https://www.law.go.kr/fixture/{name}",
            "original_name": name, "stored_name": name, "format": "pdf", "role": role,
            "size": len(payload), "sha256": hashlib.sha256(payload).hexdigest(), "status": "complete",
        })
    (raw / "meta.json").write_text(json.dumps({
        "schema_version": 1, "complete": True, "version": version, "attachments": attachments,
    }), encoding="utf-8")
    (data / "versions.json").write_text(json.dumps([version]), encoding="utf-8")
    (data / "shared_qa_blocks.json").write_text("[]", encoding="utf-8")
    (data / "drug_class_names.json").write_text(json.dumps({
        "source": {
            "title": "합성 분류명 표", "issuer": "시험", "rule": "시험", "effective": "20251231",
            "url": "https://www.law.go.kr/fixture/classes",
        },
        "names": {"114": "해열·진통·소염제"},
    }), encoding="utf-8")


def write_local_rules(data):
    rules = data / "rules"
    draft = rules / "drafts_v2/sol/example.json"
    draft.parent.mkdir(parents=True)
    inputs = {
        draft: {"when": "UNREVIEWED_DRAFT_SENTINEL_3B"},
        rules / "aliases.json": {"example-revision": {"clinical_fact": {"예시": "LOCAL_ALIAS_SENTINEL_3B"}}},
        rules / "expectations.json": [{"agreed_contains": ["LOCAL_EXPECTATION_SENTINEL_3B"]}],
    }
    for path, value in inputs.items():
        path.write_text(json.dumps(value, ensure_ascii=False), encoding="utf-8")
    embeddings = data / "embeddings"
    embeddings.mkdir()
    (embeddings / "index.json").write_text('"LOCAL_EMBEDDINGS_SENTINEL_3B"', encoding="utf-8")
    return tuple(f"{kind}_SENTINEL_3B".encode() for kind in
                 ("UNREVIEWED_DRAFT", "LOCAL_ALIAS", "LOCAL_EXPECTATION", "LOCAL_EMBEDDINGS"))


def patch_publication_paths(patch, data):
    database = data / "criteria.db"
    for module in (ingest, runner):
        for name, path in {"DATA": data, "RAW": data / "raw", "NORMALIZED": data / "normalized",
                           "DB_PATH": database}.items():
            patch.setattr(module, name, path)
    records = partial(load_records, data / "shared_qa_blocks.json")
    patch.setattr(ingest, "load_records", records)
    patch.setattr(law, "load_records", records)
    patch.setattr(runner, "validate_mfds_items", partial(mfds.validate_mfds_items, data / "mfds/items"))
    patch.setattr(runner, "CAUTIONS_PATH", data / "mfds/cautions.jsonl")
    patch.setattr(hira_snapshot, "today_kst", lambda: "20261204")
    patch.setattr(publication_cli, "DATA", data)
    patch.setattr(publication_cli, "BASE", data.parent)


def run_publication(patch, data):
    patch_publication_paths(patch, data)
    patch.setattr(sys, "argv", ["build_site"])
    run_ingest()
    verification_cli.main()
    publication_cli.main()


def publication_outputs(data):
    public = data.parent / "public"
    outputs = {
        str(path.relative_to(data.parent)): path.read_bytes()
        for directory in (public, data / "normalized")
        for path in directory.rglob("*") if path.is_file()
    }
    assert not (data / "publication-inputs.json").exists()
    for name in ("criteria.db", "ingest-run.json", "site-build.json"):
        outputs[f"data/{name}"] = (data / name).read_bytes()
    with sqlite3.connect(data / "criteria.db") as connection:
        outputs["data/criteria.sql"] = "\n".join(sorted(connection.iterdump())).encode()
    assert b"Fixture coverage text" in outputs["data/criteria.sql"]
    assert b"Fixture coverage text" in outputs["public/search-index.json"]
    assert b"Fixture notice text" in outputs["public/documents-index.json"]
    return outputs


def test_rules_and_drafts_do_not_reach_publication(tmp_path, monkeypatch):
    baseline_data = tmp_path / "baseline/data"
    research_data = tmp_path / "research/data"
    write_notice_fixture(baseline_data)
    shutil.copytree(baseline_data, research_data)
    sentinels = write_local_rules(research_data)
    for data in (baseline_data, research_data):
        with monkeypatch.context() as patch:
            run_publication(patch, data)
    baseline = publication_outputs(baseline_data)
    outputs = publication_outputs(research_data)
    assert outputs.keys() == baseline.keys()
    for name, payload in outputs.items():
        decoded = gzip.decompress(payload) if payload.startswith(b"\x1f\x8b") else payload
        for sentinel in sentinels:
            assert sentinel not in payload and sentinel not in decoded, name
        assert payload == baseline[name], name


@pytest.mark.parametrize(("entry", "output", "include_hira"), [
    ("module", False, False),
    ("module", True, False),
    ("module", False, True),
    ("module", True, True),
    ("shim", False, False),
    ("shim", True, False),
    ("shim", False, True),
    ("shim", True, True),
    ("mfds", False, False),
])
def test_publication_never_opens_research_files(hira_input, entry, output, include_hira):
    data, _, row, _ = hira_input
    root = data.parent
    source = DATA.parent
    shutil.copytree(source / "drug_criteria", root / "drug_criteria",
                    ignore=shutil.ignore_patterns("__pycache__"))
    shutil.copytree(source / "data/coverage", data / "coverage")
    for shim in ("ingest.py", "build_site.py"):
        shutil.copyfile(source / shim, root / shim)
    startup = root / "startup"
    startup.mkdir()
    shutil.copyfile(Path(__file__).parent / "fixtures/publication-notice/sitecustomize.py",
                    startup / "sitecustomize.py")

    write_notice_fixture(data)
    write_local_rules(data)
    observed = "2026-10-03T00:00:00Z"
    merge_item_docs({"ITEM_SEQ": "1", "EE_DOC_DATA": "합성 효능"}, data / "mfds/items", observed)
    cautions = data / "cautions/cautions.jsonl"
    cautions.parent.mkdir()
    cautions.write_text(json.dumps({
        "item_seq": "1", "text": "합성 주의사항", "doc_id": "", "observed_at": observed,
    }) + "\n", encoding="utf-8")
    env = {**os.environ, "PYTHONPATH": os.pathsep.join(map(str, (startup, root))),
           "PYTHONDONTWRITEBYTECODE": "1"}

    def run(command, *args, shim=False):
        target = [f"{command}.py"] if shim else ["-m", f"drug_criteria.cli.{command}"]
        result = subprocess.run([sys.executable, *target, *args], cwd=root, env=env,
                                capture_output=True, text=True, timeout=60)
        assert result.returncode == 0, result.stdout + result.stderr
        assert "게시 경로 감사 훅을 설치했습니다." in result.stderr, result.stderr

    if entry == "mfds":
        run("build_mfds_db", "--output", "data/mfds.db")
        with sqlite3.connect(data / "mfds.db") as connection:
            assert connection.execute("SELECT item_seq, text FROM cautions").fetchall() == [("1", "합성 주의사항")]
    else:
        run("ingest", shim=entry == "shim")
        run("verify")
        destination = "preview" if output else "public"
        flags = (["--output", destination] if output else []) + (["--include-hira"] if include_hira else [])
        run("build_site", *flags, shim=entry == "shim")
        rows = json.loads((root / destination / "search-index.json").read_text(encoding="utf-8"))
        assert rows
        if include_hira:
            assert any(record.get("hira_url") == row["popup_url"] for record in rows)
