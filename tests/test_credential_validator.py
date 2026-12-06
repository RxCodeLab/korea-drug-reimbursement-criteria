from pathlib import Path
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


@pytest.fixture(params=["pdf-annotation", "pdf-text", "pdf-split", "pdf-short", "hwpx", "xlsx", "hwp"])
def credential_attachment(request, monkeypatch):
    from io import BytesIO
    from zipfile import ZIP_DEFLATED, ZipFile

    from pypdf import PdfReader, PdfWriter
    from pypdf.annotations import Link

    fixture_value = "fixture-stage3a-0ff813"
    kind = request.param
    if kind == "pdf-short":
        fixture_value = "xml"
    monkeypatch.setenv("LAW_OC", fixture_value)
    url = "OC=xml&" if kind == "pdf-short" else f"https://example.test/document?token={fixture_value}"
    output = BytesIO()
    if kind == "hwp":
        payload = (Path(__file__).parent / "fixtures/stage3a/embedded-link.hwp").read_bytes()
        assert url.encode("utf-16-le") not in payload
        return kind, payload
    if kind == "pdf-annotation":
        writer = PdfWriter()
        writer.add_blank_page(width=200, height=200)
        writer.add_annotation(0, Link(rect=(10, 10, 100, 40), url=url))
        writer.write(output)
    elif kind.startswith("pdf"):
        from pypdf.generic import ArrayObject, DecodedStreamObject, DictionaryObject, NameObject

        writer = PdfWriter()
        page = writer.add_blank_page(width=200, height=200)
        page[NameObject("/Resources")] = DictionaryObject({NameObject("/Font"): DictionaryObject({
            NameObject("/F1"): DictionaryObject({
                NameObject("/Subtype"): NameObject("/Type1"),
                NameObject("/BaseFont"): NameObject("/Helvetica"),
            }),
        })})
        if kind == "pdf-split":
            boundary = len(url) - 7
            commands = [f"BT /F1 8 Tf 10 10 Td ({url[:boundary]}) Tj", f"({url[boundary:]}) Tj ET"]
        else:
            commands = [f"BT /F1 8 Tf 10 10 Td ({url}) Tj ET"]
        contents = ArrayObject()
        for command in commands:
            stream = DecodedStreamObject()
            stream.set_data(command.encode())
            contents.append(writer._add_object(stream.flate_encode()))
        page[NameObject("/Contents")] = contents
        writer.write(output)
        assert url in PdfReader(output).pages[0].extract_text()
    else:
        with ZipFile(output, "w", compression=ZIP_DEFLATED) as archive:
            if kind == "hwpx":
                archive.writestr("Contents/content.hpf", "<package/>")
                archive.writestr("Contents/section0.xml", f'<link href="{url}"/>')
            else:
                archive.writestr("xl/worksheets/_rels/sheet1.xml.rels",
                                 f'<Relationship Target="{url}" TargetMode="External"/>')
    payload = output.getvalue()
    if kind != "pdf-annotation":
        assert url.encode() not in payload
    return ("pdf" if kind.startswith("pdf") else kind), payload


def test_hira_cache_rejects_embedded_credential_before_write(tmp_path, monkeypatch, credential_attachment):
    from drug_criteria.sources.hira import cache

    _, payload = credential_attachment
    monkeypatch.setattr(cache, "http_get", lambda url: (payload, None))
    address = "https://www.hira.or.kr/bbs/bbsCDownLoad.do?apndNo=1"
    name = "onc/attachments/1-1.bin"
    with pytest.raises(ValueError, match="인증정보"):
        cache.Cache(tmp_path).get(address, name)
    assert not (tmp_path / name).exists()


def test_benefit_rejects_embedded_credential_before_promotion(tmp_path, monkeypatch, credential_attachment):
    from drug_criteria.sources.law import benefit, drug

    fmt, payload = credential_attachment
    version = {"행정규칙일련번호": "1234", "발령번호": "2024-1", "발령일자": "20240101",
               "시행일자": "20240101", "행정규칙명": benefit.RULE_NAME}
    detail = {"AdmRulService": {
        "행정규칙기본정보": {**version, "행정규칙ID": benefit.RULE_ID},
        "첨부파일": {
            "첨부파일링크": "https://www.law.go.kr/flDownload.do?flSeq=1",
            "첨부파일명": f"별지.{fmt}",
        },
    }}
    monkeypatch.setattr(benefit, "BENEFIT_RAW", tmp_path)
    monkeypatch.setattr(benefit, "api_json", lambda *args: detail)
    monkeypatch.setattr(benefit, "require_oc", lambda: "fixture")
    monkeypatch.setattr(drug, "http_get", lambda url, **options: (payload, {}))
    monkeypatch.setattr(benefit.time, "sleep", lambda seconds: None)
    with pytest.raises(ValueError, match="인증정보"):
        benefit.fetch_version(version)
    assert list(benefit.version_dir(version).iterdir()) == []


@pytest.mark.parametrize(("name", "encoding"), [
    ("LAW_OC", "utf-8"), ("DATA_GO_KEY", "url"), ("ACCESS_TOKEN", "utf-16-le"), ("TOKEN", "utf-16-be"),
])
def test_attachment_checks_configured_values_only(monkeypatch, name, encoding):
    from urllib.parse import quote

    from drug_criteria.infra.attachment_urls import validate_attachment_urls

    secret = "합성-fixture /+?#3c6d"
    public = b"public item?oc=ordinary&token=public"
    monkeypatch.setenv(name, secret)
    validate_attachment_urls(public)
    payload = quote(secret, safe="").encode() if encoding == "url" else secret.encode(encoding)
    with pytest.raises(ValueError, match="인증정보"):
        validate_attachment_urls(public + payload)


@pytest.mark.parametrize("encoding", ["utf-8", "utf-16-le", "utf-16-be"])
def test_short_configured_credential_requires_assignment_context(monkeypatch, encoding):
    from drug_criteria.infra.attachment_urls import validate_attachment_urls
    from drug_criteria.infra.common import CREDENTIAL_QUERY_KEYS

    monkeypatch.setenv("LAW_OC", "xml")
    validate_attachment_urls("version.xml not_oc=xml oc=xmlx oc=XML".encode(encoding))
    for key in CREDENTIAL_QUERY_KEYS:
        for assignment in ("=", "%3d"):
            for delimiter in ("&", '"', "'", " ", "<", "#", ""):
                payload = f"?{key.upper()}{assignment}xml{delimiter}".encode(encoding)
                with pytest.raises(ValueError, match="인증정보"):
                    validate_attachment_urls(payload)


@pytest.mark.parametrize("outer_format", ["zip", "ole"])
def test_attachment_checks_nested_containers_to_depth_three(monkeypatch, outer_format):
    from io import BytesIO
    from unittest.mock import MagicMock
    from zipfile import ZIP_DEFLATED, ZipFile

    import olefile

    from drug_criteria.infra.attachment_urls import OLE_SIGNATURE, validate_attachment_urls

    def archived(data):
        output = BytesIO()
        with ZipFile(output, "w", compression=ZIP_DEFLATED) as archive:
            archive.writestr("member", data)
        return output.getvalue()

    secret = "nested-fixture-800c5a"
    monkeypatch.setenv("LAW_OC", secret)
    nested = archived(archived(archived(secret.encode())))
    if outer_format == "ole":
        document = MagicMock()
        document.exists.return_value = False
        document.listdir.return_value = [["embedded"]]
        document.get_size.return_value = len(nested)
        document.openstream.return_value = BytesIO(nested)
        monkeypatch.setattr(olefile, "OleFileIO", lambda *args, **kwargs: document)
        document.__enter__.return_value = document
        payload = OLE_SIGNATURE
    else:
        payload = archived(nested)
        validate_attachment_urls(archived(payload))
    with pytest.raises(ValueError, match="인증정보"):
        validate_attachment_urls(payload)


def test_attachment_refuses_ole_stream_read_error(monkeypatch):
    import olefile

    from drug_criteria.infra.attachment_urls import validate_attachment_urls

    path = Path(__file__).parent / "fixtures/stage3a/embedded-link.hwp"
    original_open = olefile.OleFileIO.openstream

    def fail_on_docinfo(document, name):
        if name == "DocInfo":
            raise OSError("fixture")
        return original_open(document, name)

    monkeypatch.setattr(olefile.OleFileIO, "openstream", fail_on_docinfo)
    with pytest.raises(ValueError, match="OLE 첨부파일을 읽거나 압축 해제할 수 없습니다"):
        validate_attachment_urls(path.read_bytes())


def test_attachment_refuses_corrupt_pdf_stream():
    from io import BytesIO
    from zlib import compress

    from pypdf import PdfWriter
    from pypdf.generic import EncodedStreamObject, NameObject

    from drug_criteria.infra.attachment_urls import validate_attachment_urls

    output = BytesIO()
    writer = PdfWriter()
    writer.add_blank_page(100, 100)
    stream = EncodedStreamObject()
    stream[NameObject("/Filter")] = NameObject("/FlateDecode")
    stream._data = compress(b"public payload")[:-2]
    writer._add_object(stream)
    writer.write(output)
    with pytest.raises(ValueError, match="PDF 첨부파일을 읽거나 압축 해제할 수 없습니다"):
        validate_attachment_urls(output.getvalue())


def test_attachment_rescan_checks_both_roots_and_existing_cache(tmp_path, monkeypatch, capsys):
    import sys

    from drug_criteria.cli import audit_attachment_cache
    from drug_criteria.sources.hira import cache

    benefit = tmp_path / "raw_benefit"
    hira = tmp_path / "raw_hira"
    benefit.mkdir()
    hira.mkdir()
    secret = "rescan-fixture-51a0dc2e"
    monkeypatch.setenv("DATA_GO_KEY", secret)
    (benefit / "existing.bin").write_bytes(secret.encode())
    html = '<a href="/open?%73erviceKey=other">기준</a>'
    monkeypatch.setattr(cache, "http_get", lambda url: (html.encode(), None))
    with pytest.raises(ValueError, match="인증정보"):
        cache.Cache(hira).get("https://www.hira.or.kr/item", "detail.bin")
    assert not (hira / "detail.bin").exists()
    (hira / "detail.bin").write_text(html)
    monkeypatch.setattr(sys, "argv", ["audit_attachment_cache", "--rescan", "--data-dir", str(tmp_path)])

    assert audit_attachment_cache.main() == 1
    output = capsys.readouterr().out
    for root in ("raw_benefit", "raw_hira"):
        assert f"{root} 검사 1건, 통과 0건, 거부 1건" in output
    assert "raw_benefit/existing.bin" in output
    assert "raw_hira/detail.bin" in output
    assert secret not in output

    (benefit / "existing.bin").write_bytes(b"public attachment")
    (hira / "detail.bin").write_text('<a href="/open?item=1">기준</a>')
    assert audit_attachment_cache.main() == 0


@pytest.mark.parametrize("secret", ["path-fixture-51a0dc2e", "xml"])
@pytest.mark.parametrize("in_payload", [False, True])
def test_attachment_rescan_masks_and_rejects_configured_value_in_filename(
    tmp_path, monkeypatch, capsys, secret, in_payload
):
    import sys

    from drug_criteria.cli import audit_attachment_cache

    (tmp_path / "raw_benefit").mkdir()
    hira = tmp_path / "raw_hira"
    hira.mkdir()
    (hira / f"detail-{secret}.bin").write_text(secret if in_payload else "공개 원문")
    monkeypatch.setenv("LAW_OC", secret)
    monkeypatch.setattr(sys, "argv", ["audit_attachment_cache", "--rescan", "--data-dir", str(tmp_path)])

    assert audit_attachment_cache.main() == 1
    output = capsys.readouterr()
    assert "raw_hira/detail-***.bin: 거부됨" in output.out
    assert secret not in output.out + output.err


def test_attachment_rescan_masks_parser_log(tmp_path, monkeypatch, capsys):
    import logging
    import sys

    from drug_criteria.cli import audit_attachment_cache

    benefit = tmp_path / "raw_benefit"
    benefit.mkdir()
    (tmp_path / "raw_hira").mkdir()
    (benefit / "detail.bin").write_text("공개 원문")
    secret = "parser-fixture-51a0dc2e"
    monkeypatch.setenv("LAW_OC", secret)
    monkeypatch.setattr(sys, "argv", ["audit_attachment_cache", "--rescan", "--data-dir", str(tmp_path)])
    monkeypatch.setattr(audit_attachment_cache, "scan_file",
                        lambda *_: logging.getLogger("pypdf._cmap").error("첨부 해석 기록 %s", secret))

    assert audit_attachment_cache.main() == 0
    output = capsys.readouterr()
    assert "첨부 해석 기록 ***" in output.err
    assert secret not in output.out + output.err


def test_attachment_refuses_secret_in_older_pdf_revision(monkeypatch):
    from io import BytesIO

    from pypdf import PdfReader, PdfWriter
    from pypdf.generic import DecodedStreamObject, IndirectObject, NameObject

    from drug_criteria.infra.attachment_urls import validate_attachment_urls

    secret = "pdf-prior-revision-fixture-6ef7f"
    monkeypatch.setenv("DATA_GO_KEY", secret)
    original = BytesIO()
    writer = PdfWriter()
    page = writer.add_blank_page(100, 100)
    stream = DecodedStreamObject()
    stream.set_data(secret.encode())
    reference = writer._add_object(stream.flate_encode())
    page[NameObject("/Contents")] = reference
    writer.write(original)

    rewritten = BytesIO()
    writer = PdfWriter(BytesIO(original.getvalue()), incremental=True)
    clean = DecodedStreamObject()
    clean.set_data(b"updated public data")
    writer._replace_object(reference.idnum, clean.flate_encode())
    writer.write(rewritten)
    payload = rewritten.getvalue()
    assert secret.encode() not in payload
    reader = PdfReader(BytesIO(payload))
    assert IndirectObject(reference.idnum, 0, reader).get_object().get_data() == b"updated public data"
    with pytest.raises(ValueError, match="인증정보"):
        validate_attachment_urls(payload)



@pytest.mark.parametrize("tail", [b"", b"9 0 obj\n<<>>\nendobj\n"])
def test_pdf_audit_skips_only_the_linearized_first_page_xref(monkeypatch, tail):
    from drug_criteria.infra import attachment_urls

    payload = (
        b"%PDF-1.4\r%\xe2\xe3\xcf\xd3\r\n9 0 obj\r<</Linearized 1/L SIZE/E 90>>\rendobj\r"
        b"xref\n9 1\n0000000016 00000 n\ntrailer\n<</Size 10>>\n"
        + tail + b"startxref\n0\n%%EOF\nstartxref\n116\n%%EOF\n"
    )
    payload = payload.replace(b"SIZE", f"{len(payload):04d}".encode())
    monkeypatch.setattr(attachment_urls, "pdf_revision_chunks", lambda data: iter([data]))

    revisions = list(attachment_urls.pdf_chunks(payload))
    assert revisions[0] == payload
    assert len(revisions) == (2 if tail else 1)
