import json
import os
import subprocess
import sys
from urllib.parse import quote

import pytest

from drug_criteria.cli import build_site as publication_cli
from drug_criteria.cli.ingest import main as run_ingest
from drug_criteria.search import local as search
from drug_criteria.site import assets
from tests.site_test_support import ingest_search_documents
from tests.site_test_support import normalized_document
from tests.site_test_support import publish_search_indexes
from tests.site_test_support import search_db_document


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
    monkeypatch.setattr(search, "DB_PATH", database)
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


def test_failed_ingest_invalidates_pair_before_writing_a_changed_class_header(tmp_path, monkeypatch):
    from drug_criteria.ingest import drug as ingest

    database = (tmp_path / "criteria.db")
    monkeypatch.setattr(search, "DB_PATH", database)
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
