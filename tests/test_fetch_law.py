import hashlib
import json
import urllib.parse

import pytest

from drug_criteria.sources.law import drug as fetch_law
from drug_criteria.ingest import drug as ingest
from drug_criteria.infra.common import credential_free_url, has_credential_query, parse_changes_since, redact_url
from drug_criteria.sources.law.drug import attachment_pairs, attachment_role, completed_meta_valid, filter_versions


def test_list_versions_filters_by_lineage_and_effective_date(monkeypatch):
    name = "요양급여의 적용기준 및 방법에 관한 세부사항"
    typo = {
        "행정규칙명": name + "(악제)", "행정규칙ID": "37382", "행정규칙일련번호": "3",
        "시행일자": "20240201", "발령일자": "20240131", "발령번호": "2024-20",
    }
    first = dict(typo, 행정규칙명=name + "(약제)", 행정규칙일련번호="2",
                 시행일자="20180101", 발령일자="20171229", 발령번호="2017-253")
    older = dict(first, 행정규칙일련번호="1", 시행일자="20171231")
    unrelated = dict(first, 행정규칙일련번호="4", 행정규칙ID="37383")

    def fake_api_json(url, params):
        assert url == fetch_law.LIST_URL
        assert params["query"] == name
        if params["nw"] == 1:
            return {"AdmRulSearch": {"totalCnt": "1", "admrul": typo}}
        return {"AdmRulSearch": {"totalCnt": "4", "admrul": [typo, first, older, unrelated]}}

    monkeypatch.setattr(fetch_law, "require_oc", lambda: "unused")
    monkeypatch.setattr(fetch_law, "api_json", fake_api_json)
    assert fetch_law.list_versions() == [first, typo]
    assert fetch_law.version_metadata(typo)["행정규칙명"] == name + "(악제)"


def test_urls_redact_or_remove_query_secrets():
    url = "https://example.test/file?OC=secret@example.test&token=abc&safe=1"
    assert credential_free_url(url) == "https://example.test/file?safe=1"
    assert "secret@example.test" not in redact_url(url)
    assert "abc" not in redact_url(url)


@pytest.mark.parametrize(("name", "expected"), [
    ("별지 제1호.hwp", "annex"),
    ("신구 대비표.pdf", "comparison"),
    ("경과조치.hwp", "transition"),
    ("개정이유서.pdf", "reason"),
    ("질의응답.hwp", "qa"),
    ("고시문.pdf", "notice"),
    ("붙임_성인 ADHD 소견서.hwp", "other"),
    ("첨부자료.txt", "other"),
])
def test_attachment_role_is_deterministic(name, expected):
    assert attachment_role(name) == expected


def test_attachment_pairs_rejects_mismatched_cardinality():
    with pytest.raises(ValueError, match="링크와 이름의 개수가 다릅니다"):
        attachment_pairs(["/one", "/two"], ["one.pdf"])


def test_attachment_pairs_rejects_external_hosts():
    with pytest.raises(ValueError, match="신뢰할 수 없는 첨부파일 URL"):
        attachment_pairs(["https://example.test/file.pdf"], ["notice.pdf"])


def test_attachment_pairs_deduplicates_exact_repeats_with_first_ordinal():
    assert attachment_pairs(
        ["/file?OC=secret", "/file?OC=secret"], ["notice.pdf", "notice.pdf"],
    ) == [(1, "https://www.law.go.kr/file?OC=secret", "notice.pdf")]


def test_completed_meta_validation_rejects_corrupt_payload(tmp_path):
    version = {
        "행정규칙일련번호": "1", "시행일자": "20260101", "발령일자": "20251201",
        "발령번호": "1", "행정규칙명": "name",
    }
    payload = b"%PDF-1.7\ncontents"
    file_path = tmp_path / "001_notice.pdf"
    file_path.write_bytes(payload)
    meta = {
        "schema_version": 1,
        "complete": True,
        "version": version,
        "attachments": [{
            "ordinal": 1, "source_url": "https://example.test/file", "original_name": "notice.pdf",
            "stored_name": file_path.name, "format": "pdf", "role": "notice", "size": len(payload),
            "sha256": hashlib.sha256(payload).hexdigest(), "status": "complete",
        }],
    }
    meta_path = tmp_path / "meta.json"
    meta_path.write_text(json.dumps(meta), encoding="utf-8")
    assert completed_meta_valid(meta_path, version)
    file_path.write_bytes(b"not a PDF")
    assert not completed_meta_valid(meta_path, version)
    file_path.write_bytes(payload)
    meta["attachments"][0]["role"] = "annex"
    meta_path.write_text(json.dumps(meta), encoding="utf-8")
    assert not completed_meta_valid(meta_path, version)


def test_fetch_skips_only_a_revalidated_completed_meta(tmp_path, monkeypatch):
    version = {
        "행정규칙일련번호": "1", "시행일자": "20260101", "발령일자": "20251201",
        "발령번호": "1", "행정규칙명": "name",
    }
    version_dir = tmp_path / "20260101_1"
    version_dir.mkdir()
    payload = b"%PDF-1.7\\ncontents"
    attachment = version_dir / "001_notice.pdf"
    attachment.write_bytes(payload)
    (version_dir / "meta.json").write_text(json.dumps({
        "schema_version": 1, "complete": True, "version": version,
        "attachments": [{
            "ordinal": 1, "source_url": "https://example.test/file",
            "original_name": "notice.pdf", "stored_name": attachment.name, "format": "pdf",
            "role": "notice", "size": len(payload), "sha256": hashlib.sha256(payload).hexdigest(),
            "status": "complete",
        }],
    }), encoding="utf-8")
    monkeypatch.setattr(fetch_law, "RAW", tmp_path)
    monkeypatch.setattr(fetch_law, "require_oc", lambda: "unused")
    monkeypatch.setattr(fetch_law, "api_json", lambda *args, **kwargs: pytest.fail("should not fetch"))
    fetch_law.fetch_version(version)


def _version_with_effective(effective):
    return {
        "행정규칙일련번호": "1", "시행일자": effective, "발령일자": "20200101",
        "발령번호": "1", "행정규칙명": "name",
    }


@pytest.mark.parametrize("value", ["19990101", "20180101", "20200101"])
def test_parse_changes_since_accepts_eight_digit_past_dates(value):
    assert parse_changes_since(value) == value


@pytest.mark.parametrize("value", ["2020-01-01", "202001", "abcdefgh", "20200101x"])
def test_parse_changes_since_rejects_invalid_format(value):
    with pytest.raises(ValueError, match="YYYYMMDD"):
        parse_changes_since(value)


def test_parse_changes_since_rejects_future_dates():
    with pytest.raises(ValueError, match="오늘 이후"):
        parse_changes_since("99991231")


def test_filter_versions_changes_since_is_inclusive():
    versions = [_version_with_effective(d) for d in ("20200101", "20200201", "20200301")]
    assert [v["시행일자"] for v in filter_versions(versions, "20200201")] == [
        "20200201", "20200301",
    ]


def test_filter_versions_without_changes_since_keeps_all():
    versions = [_version_with_effective(d) for d in ("20200101", "20200201")]
    assert filter_versions(versions, None) == versions
    assert filter_versions(versions, "") == versions


def test_fetch_reconcile_refetches_even_when_meta_is_valid(tmp_path, monkeypatch):
    version = _version_with_effective("20260101")
    version_dir = tmp_path / "20260101_1"
    version_dir.mkdir()
    payload = b"%PDF-1.7\ncontents"
    attachment = version_dir / "001_notice.pdf"
    attachment.write_bytes(payload)
    (version_dir / "meta.json").write_text(json.dumps({
        "schema_version": 1, "complete": True, "version": version,
        "attachments": [{
            "ordinal": 1, "source_url": "https://example.test/file",
            "original_name": "notice.pdf", "stored_name": attachment.name, "format": "pdf",
            "role": "notice", "size": len(payload), "sha256": hashlib.sha256(payload).hexdigest(),
            "status": "complete",
        }],
    }), encoding="utf-8")
    monkeypatch.setattr(fetch_law, "RAW", tmp_path)
    monkeypatch.setattr(fetch_law, "require_oc", lambda: "unused")
    calls = []

    def fake_api_json(url, params):
        calls.append((url, params))
        return {"AdmRulService": {}}

    monkeypatch.setattr(fetch_law, "api_json", fake_api_json)
    with pytest.raises(ValueError, match="첨부파일이 없습니다"):
        fetch_law.fetch_version(version, reconcile=True)
    assert len(calls) == 1
    url, params = calls[0]
    assert url == fetch_law.SVC_URL
    assert params["ID"] == "1"


def test_fetch_version_rejects_response_without_service_envelope(tmp_path, monkeypatch):
    """오류 JSON을 빈 서비스로 취급하면 첨부 0건의 complete manifest가 정상 manifest를 덮어쓴다."""
    monkeypatch.setattr(fetch_law, "RAW", tmp_path)
    monkeypatch.setattr(fetch_law, "require_oc", lambda: "oc")
    monkeypatch.setattr(fetch_law, "api_json", lambda url, params: {"Law": {"오류": "인증 실패 OC=secret"}})
    item = {"행정규칙일련번호": "1", "시행일자": "20260101", "발령일자": "20251231", "발령번호": "1", "행정규칙명": "약제"}
    with pytest.raises(RuntimeError, match="AdmRulService"):
        fetch_law.fetch_version(item)
    assert not (tmp_path / "20260101_1" / "meta.json").exists()


@pytest.mark.parametrize("url", ["https://www.law.go.kr:443/file", "https://files.law.go.kr/file"])
def test_round_two_collected_source_links_pass_normalized_validation(url):
    from drug_criteria.verify.runner import _validate_normalized_links

    [(ordinal, source, name)] = attachment_pairs(url, "notice.pdf")
    assert (ordinal, source, name) == (1, url, "notice.pdf")
    _validate_normalized_links({"source_url": source})


@pytest.mark.parametrize("url", [
    "https://www.law.go.kr:444/file",
    "https://law.go.kr.example.test/file",
])
def test_collector_and_normalized_validation_reject_the_same_source_urls(url):
    from drug_criteria.verify.runner import _validate_normalized_links

    with pytest.raises(ValueError, match="신뢰할 수 없는 첨부파일 URL"):
        attachment_pairs(url, "notice.pdf")
    with pytest.raises(ValueError, match="허용된 HTTPS"):
        _validate_normalized_links({"source_url": url})


@pytest.fixture
def law_fetch(tmp_path, monkeypatch):
    raw = tmp_path / "raw"
    monkeypatch.setattr(fetch_law, "RAW", raw)
    monkeypatch.setattr(fetch_law, "require_oc", lambda: "unused")
    monkeypatch.setattr(fetch_law, "api_json", lambda *args: {"AdmRulService": {
        "첨부파일": {"첨부파일링크": "/notice.pdf", "첨부파일명": "notice.pdf"},
    }})
    monkeypatch.setattr(fetch_law, "http_get", lambda url: b"%PDF-1.7\nfixture")
    pauses = []
    monkeypatch.setattr(fetch_law.time, "sleep", pauses.append)
    return raw, _version_with_effective("20260101"), pauses


def test_colliding_notices_keep_the_legacy_path_and_both_manifests(law_fetch):
    raw, first, _ = law_fetch
    second = dict(first, 행정규칙일련번호="2")
    fetch_law.fetch_version(first)
    legacy = raw / "20260101_1" / "meta.json"
    before = legacy.read_bytes()
    fetch_law.fetch_version(second)
    assert legacy.read_bytes() == before
    assert {json.loads(p.read_text())["version"]["행정규칙일련번호"]
            for p in raw.glob("*/meta.json")} == {"1", "2"}
    fetch_law.fetch_version(second, reconcile=True)
    assert legacy.read_bytes() == before
    assert len(list(raw.glob("*/meta.json"))) == 2


def test_completed_meta_rejects_duplicate_ordinals(law_fetch):
    raw, version, _ = law_fetch
    fetch_law.fetch_version(version)
    meta_path = next(raw.glob("*/meta.json"))
    meta = json.loads(meta_path.read_text())
    meta["attachments"].append(meta["attachments"][0])
    meta_path.write_text(json.dumps(meta))
    assert not completed_meta_valid(meta_path, version)


def test_cache_and_ingest_reject_unsupported_annex_format(law_fetch):
    raw, version, _ = law_fetch
    fetch_law.fetch_version(version)
    meta_path = next(raw.glob("*/meta.json"))
    meta = json.loads(meta_path.read_text())
    attachment = meta["attachments"][0]
    payload = b"synthetic annex"
    attachment.update(original_name="별지.txt", stored_name="001_별지.txt", format="txt",
                      role="annex", size=len(payload), sha256=hashlib.sha256(payload).hexdigest())
    (meta_path.parent / attachment["stored_name"]).write_bytes(payload)
    meta_path.write_text(json.dumps(meta))
    with pytest.raises(RuntimeError, match="지원하지 않거나"):
        ingest._validate_meta(meta_path)
    assert not completed_meta_valid(meta_path, version)


@pytest.mark.parametrize("first_page_size", [1, 100])
def test_list_versions_rejects_shrunken_pages(monkeypatch, first_page_size):
    row = dict(_version_with_effective("20260101"), 행정규칙ID=fetch_law.RULE_ID)
    monkeypatch.setattr(fetch_law, "require_oc", lambda: "unused")

    def response(url, params):
        if params["nw"] == 2:
            return {"AdmRulSearch": {"totalCnt": 0}}
        rows = [dict(row, 행정규칙일련번호=str(i)) for i in range(first_page_size)]
        return {"AdmRulSearch": {"totalCnt": 101, "admrul": rows if params["page"] == 1 else []}}

    monkeypatch.setattr(fetch_law, "api_json", response)
    with pytest.raises(ValueError, match="건수"):
        fetch_law.list_versions()


def test_list_versions_rejects_repeated_serial_across_pages(monkeypatch):
    row = dict(_version_with_effective("20260101"), 행정규칙ID=fetch_law.RULE_ID)
    rows = [dict(row, 행정규칙일련번호=str(number)) for number in range(1, 101)]
    monkeypatch.setattr(fetch_law, "require_oc", lambda: "unused")

    def response(url, params):
        if params["nw"] == 2:
            return {"AdmRulSearch": {"totalCnt": 0}}
        return {"AdmRulSearch": {"totalCnt": 101, "admrul": rows if params["page"] == 1 else rows[:1]}}

    monkeypatch.setattr(fetch_law, "api_json", response)
    with pytest.raises(ValueError, match="중복 ID"):
        fetch_law.list_versions()


@pytest.mark.parametrize("total", [1.8, True, -1, "１", " 1", "+1"])
def test_list_versions_rejects_non_integer_total_with_one_row(monkeypatch, total):
    row = dict(_version_with_effective("20260101"), 행정규칙ID=fetch_law.RULE_ID)
    monkeypatch.setattr(fetch_law, "require_oc", lambda: "unused")

    def response(url, params):
        if params["nw"] == 2:
            return {"AdmRulSearch": {"totalCnt": 0}}
        return {"AdmRulSearch": {"totalCnt": total, "admrul": [row]}}

    monkeypatch.setattr(fetch_law, "api_json", response)
    with pytest.raises(ValueError, match="전체 건수"):
        fetch_law.list_versions()


def test_empty_attachments_do_not_replace_manifest(law_fetch, monkeypatch):
    raw, version, _ = law_fetch
    fetch_law.fetch_version(version)
    meta_path = next(raw.glob("*/meta.json"))
    before = meta_path.read_bytes()
    monkeypatch.setattr(fetch_law, "api_json", lambda *args: {"AdmRulService": {}})
    with pytest.raises(ValueError, match="첨부파일이 없습니다"):
        fetch_law.fetch_version(version, reconcile=True)
    assert meta_path.read_bytes() == before


def test_completed_meta_rejects_empty_attachments(law_fetch):
    raw, version, _ = law_fetch
    fetch_law.fetch_version(version)
    meta_path = next(raw.glob("*/meta.json"))
    meta = json.loads(meta_path.read_text())
    meta["attachments"] = []
    meta_path.write_text(json.dumps(meta))
    assert not completed_meta_valid(meta_path, version)


@pytest.mark.parametrize("url", [
    "https://www.law.go.kr/file?safe=1&amp;serviceKey=fixture-query",
    "https://www.law.go.kr/file?safe=1&amp%74oken=fixture",
    "https://fixture-user:fixture-pass@www.law.go.kr/file?safe=1",
    "//fixture-user@www.law.go.kr/file?safe=1",
])
def test_url_parsing_removes_detected_credentials(url):
    assert has_credential_query(url)
    safe = credential_free_url(url)
    assert safe == url.split("//", 1)[0] + "//www.law.go.kr/file?safe=1"
    assert not has_credential_query(safe)
    assert "fixture" not in redact_url(url)


def test_url_validation_checks_query_before_html_decoding():
    url = "https://www.law.go.kr/file?safe=1&num;&serviceKey=fixture-query"
    assert has_credential_query(url)
    safe = credential_free_url(url)
    assert safe == "https://www.law.go.kr/file?safe=1"
    assert not has_credential_query(safe)


def test_stored_url_is_checked_after_sanitization():
    with pytest.raises(ValueError, match="인증정보"):
        credential_free_url("https://www.law.go.kr/law_oc/file?token=fixture-query")


def test_collector_sanitizes_userinfo_but_normalized_validation_rejects_it():
    from drug_criteria.verify.runner import _validate_normalized_links

    url = "https://user@www.law.go.kr/file"
    assert attachment_pairs(url, "notice.pdf") == [(1, "https://www.law.go.kr/file", "notice.pdf")]
    with pytest.raises(ValueError, match="허용된 HTTPS"):
        _validate_normalized_links({"source_url": url})


def test_attachment_request_strips_userinfo_and_decodes_html_query_separator():
    url = "https://fixture-user:fixture-pass@www.law.go.kr/file?safe=1&amp;OC=fixture-request"
    assert attachment_pairs(url, "notice.pdf") == [
        (1, "https://www.law.go.kr/file?safe=1&OC=fixture-request", "notice.pdf"),
    ]


def test_service_error_omits_remote_json(law_fetch, monkeypatch):
    _, version, _ = law_fetch
    monkeypatch.setattr(fetch_law, "api_json", lambda *args: {
        "error": "x" * 165, "OC": 'fixture-"quoted"\\secret' * 2,
    })
    with pytest.raises(RuntimeError, match="유효한 AdmRulService 정보가 없습니다") as exc:
        fetch_law.fetch_version(version)
    assert "fixture" not in str(exc.value) and "xxxxx" not in str(exc.value)


@pytest.mark.parametrize(("account", "encode"), [
    ("fixture-account", str),
    ('fixture-"quoted"\\account', str),
    ("fixture+account@example.test", urllib.parse.quote_plus),
])
def test_service_error_does_not_log_account_in_message(law_fetch, monkeypatch, capsys, account, encode):
    _, version, _ = law_fetch
    monkeypatch.setattr(fetch_law, "require_oc", lambda: account)
    monkeypatch.setattr(fetch_law, "list_versions", lambda: [version])
    monkeypatch.setattr(fetch_law, "api_json", lambda url, params: {
        "error": {"message": "요청 계정 " + encode(params["OC"]) + " 인증 실패"},
    })
    monkeypatch.setattr("sys.argv", ["fetch_law.py"])
    with pytest.raises(SystemExit, match="1개 버전을 처리하지 못했습니다"):
        fetch_law.main()
    stderr = capsys.readouterr().err
    assert "AdmRulService" in stderr
    assert "fixture-" not in stderr and encode(account) not in stderr


def test_fetch_waits_for_requests_and_failures_but_not_cache_hits(law_fetch, monkeypatch):
    _, version, pauses = law_fetch
    fetch_law.fetch_version(version)
    assert 0.2 in pauses
    pauses.clear()
    monkeypatch.setattr(fetch_law, "list_versions", lambda: [version])
    monkeypatch.setattr("sys.argv", ["fetch_law.py"])
    fetch_law.main()
    assert pauses == []

    def request_failure(*args):
        raise OSError("합성 요청 실패")

    monkeypatch.setattr(fetch_law, "api_json", request_failure)
    monkeypatch.setattr("sys.argv", ["fetch_law.py", "--reconcile"])
    with pytest.raises(SystemExit):
        fetch_law.main()
    assert pauses == [0.2]


def test_law_list_refetches_first_page_before_returning_repaired_rows(monkeypatch):
    rows = [{"행정규칙일련번호": str(identity)} for identity in range(101)]
    calls = []

    def response(_url, params):
        page = params["page"]
        calls.append((params["nw"], page))
        if params["nw"] == 2:
            return {"AdmRulSearch": {"totalCnt": 0}}
        if page == 1:
            return {"AdmRulSearch": {"totalCnt": 101, "admrul": rows[:100]}}
        if len(calls) == 2:
            return {"AdmRulSearch": {"totalCnt": 100}}
        return {"AdmRulSearch": {"totalCnt": 101, "admrul": rows[100:]}}

    monkeypatch.setattr(fetch_law, "require_oc", lambda: "fixture")
    assert list(fetch_law.list_search_items("고시", response)) == rows
    assert calls == [(1, 1), (1, 2), (1, 1), (1, 2), (2, 1)]
