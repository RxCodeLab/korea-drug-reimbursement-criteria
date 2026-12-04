from urllib.parse import parse_qsl, urlsplit

import pytest

from functools import partial

from drug_criteria.infra.common import has_credential_query, validate_credential_fields, validate_credential_urls
from drug_criteria.infra.checked_files import checked_urls, write_checked_json, write_manifest
from drug_criteria.sources.hira.cache import Cache
from drug_criteria.sources.law import benefit
from drug_criteria.storage.l1 import write_jsonl


@pytest.mark.parametrize("url", [
    *[f"/detail?{key}=fixture" for key in (
        "OC", "LAW_OC", "api_key", "APIKEY", "Key", "serviceKey", "token", "ACCESS_TOKEN",
    )],
    "https://example.test/detail?x=&num;&token=fixture",
    "/detail?%74oken",
    "/LAW_OC/fixture",
    "https://[invalid",
])
def test_preserves_pre_g_direct_url_rejection(url):
    old_keys = {"oc", "law_oc", "api_key", "apikey", "key", "servicekey", "token", "access_token"}

    def pre_g(url):
        if "law_oc" in url.casefold():
            return True
        try:
            query = parse_qsl(urlsplit(url).query, keep_blank_values=True)
        except ValueError:
            return True
        return any(key.casefold() in old_keys for key, _ in query)

    assert pre_g(url)
    assert has_credential_query(url)


@pytest.mark.parametrize("url", [
    "https://example.test/detail?x=&num;&token=fixture",
    "detail&#63;%73erviceKey=fixture",
    "detail?%73erviceKey=fixture",
    "?data_go_key=fixture",
    "detail/LAW_OC/fixture",
    "detail?pgmid=HI&amp;notice=42",
])
def test_same_fixtures_at_writer_boundaries(tmp_path, monkeypatch, url):
    public = "pgmid" in url
    page = f'<a href="{url}">원문</a>'
    value = {"attachments": [{"source_url": url}], "error": {"detail": page}}
    assert has_credential_query(url) is not public
    manifest = tmp_path / "manifest.json"
    if public:
        validate_credential_fields(value)
        write_checked_json(manifest, value)
        assert checked_urls(value) == value
    else:
        with pytest.raises(ValueError, match="인증정보"):
            validate_credential_fields(value)
        with pytest.raises(ValueError, match="인증정보"):
            write_checked_json(manifest, value)
        assert not manifest.exists()
        assert checked_urls(value)["attachments"][0]["source_url"] == "[인증 주소 제외]"
        assert checked_urls(value)["error"]["detail"] == '<a href="[인증 주소 제외]">원문</a>'
    output = tmp_path / "rows.jsonl"
    write_jsonl(output, [value], compact=True)
    assert (url in output.read_text()) is public
    assert "fixture" not in output.read_text()

    monkeypatch.setattr("drug_criteria.sources.hira.cache.http_get", lambda *_args, **_kwargs: page.encode())
    cache = Cache(tmp_path)
    address = "https://www.hira.or.kr/item"
    if public:
        assert cache.get(address, "detail.html") == page.encode()
    else:
        with pytest.raises(ValueError, match="인증정보"):
            cache.get(address, "detail.html")
        assert not (tmp_path / "detail.html").exists()


def test_entity_decoding_preserves_surrounding_prose():
    prose = "공고 &amp; 원문 detail&#63;%73erviceKey=fixture 확인"
    assert validate_credential_urls(prose, replacement="[가림]") == "공고 &amp; 원문 [가림] 확인"


@pytest.mark.parametrize("prose,sanitized", [
    ('<button formaction="detail/LAW_OC/fixture">원문</button>',
     '<button formaction="[인증 주소 제외]">원문</button>'),
    ("공고 detail?to\tken=fixture 확인", "공고 [인증 주소 제외] 확인"),
    ("공고 &amp; 원문 detail&#63;to&Tab;ken=fixture 확인", "공고 &amp; 원문 [인증 주소 제외] 확인"),
    ('<video poster="detail/LAW_OC/fixture"></video>', '<video poster="[인증 주소 제외]"></video>'),
    ('<img srcset="/safe.jpg 1x, detail?to\rken=fixture 2x">',
     '<img srcset="/safe.jpg 1x, [인증 주소 제외] 2x">'),
    ('<button formaction="detail?pgmid=HI&amp;notice=42">원문</button>', None),
])
def test_embedded_credentials_through_writers(tmp_path, monkeypatch, prose, sanitized):
    import json

    value = {"error": {"detail": prose}}
    public = sanitized is None
    redacted = {"error": {"detail": prose if public else sanitized}}
    html = f'<div class="title">제목</div><div class="view">{prose}</div>'
    body = html.encode()
    monkeypatch.setattr("drug_criteria.sources.hira.cache.http_get", lambda *_: body)
    monkeypatch.setattr(benefit, "PORTAL_CACHE", tmp_path)
    monkeypatch.setattr(benefit.time, "sleep", lambda _: None)
    row = {"id": "20260101/1/1", "url": "https://www.hira.or.kr/item"}
    monkeypatch.setattr(benefit, "portal_inventory", lambda: [row])
    monkeypatch.setattr(benefit, "http_get", lambda *args, **kwargs: body)

    manifest = tmp_path / "hira.json"
    rows = tmp_path / "hira.jsonl"
    write_manifest(manifest, value)
    write_jsonl(rows, [value], compact=True)
    assert json.loads(manifest.read_text()) == json.loads(rows.read_text()) == redacted

    for writer, name, data in ((write_checked_json, "benefit.json", value),
                               (partial(write_jsonl, escape_line_breaks=True), "benefit.jsonl", [value]),
                               (write_jsonl, "drug.jsonl", [value])):
        path = tmp_path / name
        if public:
            writer(path, data)
            assert json.loads(path.read_text()) == value
        else:
            with pytest.raises(ValueError, match="인증정보"):
                writer(path, data)
            assert not path.exists()

    cache = Cache(tmp_path)
    if public:
        assert cache.get(row["url"], "hira.html") == body
        benefit.fetch_portal()
        assert benefit.portal_path(row).read_bytes() == body
    else:
        with pytest.raises(ValueError, match="인증정보"):
            cache.get(row["url"], "hira.html")
        with pytest.raises(SystemExit, match="팝업 수집 실패"):
            benefit.fetch_portal()
        assert not (tmp_path / "hira.html").exists() and not benefit.portal_path(row).exists()


@pytest.mark.parametrize("body,charset", [
    ('<a href="detail?token=fixture">원문</a>'.encode("utf-16"), None),
    ('<a href="detail?token=fixture">원문</a>'.encode("utf-16-be"), "UTF-16BE"),
    ('<meta charset="euc-kr"><a href="detail?token=fixture">원문</a>'.encode("euc-kr"), None),
    (b"\xff<a href='/detail?pgmid=HI'>bad</a>", None),
    (b"<a href='/detail?pgmid=HI'>bad declaration</a>", "unknown-charset"),
])
def test_text_cache_refuses_credentials_or_undecodable_bytes(tmp_path, monkeypatch, body, charset):
    monkeypatch.setattr("drug_criteria.sources.hira.cache.http_get", lambda *_args, **_kwargs: (body, charset))
    with pytest.raises(ValueError, match="인증정보|인코딩"):
        Cache(tmp_path).get("https://www.hira.or.kr/item", "detail.html")
    assert not (tmp_path / "detail.html").exists()


def test_cache_retains_http_charset_when_reopened(tmp_path, monkeypatch):
    from email.message import Message
    from io import BytesIO

    class Response(BytesIO):
        headers = Message()

    Response.headers["Content-Type"] = "text/html; charset=euc-kr"
    page = '<a href="detail?pgmid=HI">공개 원문</a>'
    monkeypatch.setattr("drug_criteria.sources.hira.cache.urlopen", lambda *_args, **_kwargs: Response(page.encode("euc-kr")))
    address = "https://www.hira.or.kr/item"
    assert Cache(tmp_path).html(address, "detail.html") == page
    assert Cache(tmp_path).html(address, "detail.html") == page
    assert (tmp_path / "detail.html").read_bytes() == page.encode("euc-kr")
