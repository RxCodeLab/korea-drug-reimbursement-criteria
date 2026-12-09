import pytest

from drug_criteria.cli.check_site_links import main
from drug_criteria.verify.site_links import check_links


TARGET = "targets/drug/x.html"
CRITERION = "criteria/396-다파글리플로진.html"
ENCODED = "../../criteria/396-%EB%8B%A4%ED%8C%8C%EA%B8%80%EB%A6%AC%ED%94%8C%EB%A1%9C%EC%A7%84.html"


def _site(target_html, extra=None):
    files = {
        TARGET: target_html,
        "index.html": "<p id='home'></p>",
        "favicon.ico": "",
        CRITERION: "<section id='revision-1'></section><a name='old'></a>",
        "targets/drug/index.html": "<h1 id='list'></h1>",
    }
    files.update(extra or {})
    return files


def _check(files):
    pages = {path: text for path, text in files.items() if path.startswith("targets/") and path.endswith(".html")}
    return check_links(pages, frozenset(files), files.__getitem__)


def _write(root, files):
    for path, text in files.items():
        (root / path).parent.mkdir(parents=True, exist_ok=True)
        (root / path).write_text(text, encoding="utf-8")


def test_ok_site_resolves_relative_encoded_query_and_directory_links():
    html = (f"<link href='../../favicon.ico'><a href='../../'></a><a href='../../?q=x#home'></a>"
            f"<a href='{ENCODED}#revision-1'></a><a href='{ENCODED}?v=1#old'></a>"
            f"<a href='/criteria/396-다파글리플로진.html'></a><a href='./'></a><a href='.#list'></a>")
    report = _check(_site(html))
    assert report.problems == ()
    assert (report.pages, report.links) == (2, 8)


def test_missing_file_is_reported():
    report = _check(_site("<a href='../../criteria/none.html#revision-1'></a><img src='../../../outside.png'>"))
    assert [(problem.page, problem.link) for problem in report.problems] == [
        (TARGET, "../../criteria/none.html#revision-1"), (TARGET, "../../../outside.png"),
    ]
    assert [problem.reason for problem in report.problems] == ["링크 대상 파일이 없습니다", "사이트 밖을 가리키는 링크입니다"]


def test_missing_anchor_in_target_page_is_reported():
    report = _check(_site(f"<a href='{ENCODED}#revision-2'></a>"))
    assert len(report.problems) == 1
    assert report.problems[0].reason == f"링크 앵커가 없습니다 ({CRITERION})"


def test_same_page_anchor_is_checked():
    report = _check(_site("<nav><a href='#a'>a</a><a href='#b'>b</a><a href='#'>top</a></nav><h2 id='a'></h2>"))
    assert [problem.link for problem in report.problems] == ["#b"]
    assert report.links == 2


def test_external_links_are_ignored():
    html = ("<a href='https://example.org/x.html#y'></a><a href='http://example.org/'></a>"
            "<a href='mailto:a@example.org'></a><a href='//cdn.example.org/a.js'></a><a href='javascript:void(0)'></a>")
    report = _check(_site(html))
    assert report.problems == ()
    assert report.links == 0


def test_cli_exit_codes(tmp_path, capsys):
    _write(tmp_path / "ok", _site(f"<a href='{ENCODED}#revision-1'></a>"))
    main([str(tmp_path / "ok")])
    assert capsys.readouterr().out == "targets/ 페이지 2개의 내부 링크 1개를 확인했습니다 (요법 이름 없는 행 0개)\n"
    _write(tmp_path / "bad", _site("<a href='#missing'></a>"))
    with pytest.raises(SystemExit) as failure:
        main([str(tmp_path / "bad")])
    assert failure.value.code == "깨진 내부 링크 1건 (페이지 2개, 내부 링크 1개 확인)"
    assert capsys.readouterr().err == f"[오류] 링크 앵커가 없습니다 ({TARGET}): {TARGET} → #missing\n"


def test_cli_fails_without_target_pages(tmp_path):
    _write(tmp_path, {"index.html": "<p></p>"})
    with pytest.raises(SystemExit) as failure:
        main([str(tmp_path)])
    assert "HTML 페이지가 없습니다" in str(failure.value.code)


def test_cli_fails_when_a_regimen_row_shows_only_the_series_name(tmp_path, capsys):
    named = ('<ul class="target-rows"><li data-target-row><a href="../../index.html">pembrolizumab + cisplatin</a>'
             '<p class="meta">항암요법 구성 약제</p></li>')
    _write(tmp_path / "ok", _site(named + "</ul>"))
    main([str(tmp_path / "ok")])
    _write(tmp_path / "bad", _site(named + '<li data-target-row>항암요법<p class="meta">항암요법 구성 약제</p></li>'
                                   '<li data-candidate-row> 항암요법 <p class="meta">관련 가능</p></li></ul>'))
    capsys.readouterr()
    with pytest.raises(SystemExit) as failure:
        main([str(tmp_path / "bad")])
    assert failure.value.code == "요법 이름 없는 관계 행 2개 (페이지 1개)"
    assert f"제목이 \"항암요법\"뿐인 요법 행 2개: {TARGET}" in capsys.readouterr().err

