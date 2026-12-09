import hashlib
import json

import pytest

from drug_criteria.search.hira_faq import faq_links
from drug_criteria.sources.hira.boards import faq_rows, notice_detail_hash
from drug_criteria.site.targets import FAQ_CLASS, block, faq_row
from drug_criteria.verify.hira_faq import faq_posts


def target(label, *, products=(), permits=(), korean=()):
    return {"label": label, "parts": [], "forms": [], "korean_names": set(korean), "label_names": [],
            "products": set(products), "permits": set(permits)}


def post(number, title, body="", posted="20260101"):
    return {"id": str(45000 + number), "number": str(number), "category": "항암제", "title": title,
            "department": "약제기준부", "posted": posted, "url": f"https://www.hira.or.kr/?brdBltNo={45000 + number}",
            "body": body}


TARGETS = {
    "tisagenlecleucel": target("tisagenlecleucel", products=("A1",)),
    "albumin": target("albumin"),
    "paclitaxel": target("paclitaxel", korean=("파클리탁셀",)),
    "bortezomib": target("bortezomib", products=("B1",)),
    "levoleucovorin": target("levoleucovorin", products=("C1",)),
}
PRODUCTS = {"A1": {"name": "킴리아주(티사젠렉류셀)_(1백)"}, "B1": {"name": "로이드주_(3.5mg)"},
            "C1": {"name": "코보린주_(50mg)"}}


def test_faq_board_rows_keep_the_listing_fields():
    html = ('<table><tbody><tr><td class="col-num">119</td><td class="col-num2">항암제</td>'
            '<td  class="col-tit"><a href="?pgmid=HIRAA030023080000&brdScnBltNo=4&brdBltNo=45667&amp;pageIndex=1">'
            'CAR-T세포 치료제 관련 질의 응답</a></td><td class="col-depart">약제기준부</td>'
            '<td class="col-date">2026-11-25</td><td class="col-views">240</td></tr></tbody></table>')
    assert list(faq_rows(html)) == [{
        "id": "45667", "number": "119", "category": "항암제", "title": "CAR-T세포 치료제 관련 질의 응답",
        "department": "약제기준부", "posted": "20261125",
        "url": "https://www.hira.or.kr/bbsDummy.do?pgmid=HIRAA030023080000&brdScnBltNo=4&brdBltNo=45667",
    }]


def test_title_names_attach_and_body_is_only_a_fallback():
    posts = [
        post(117, "Tisagenlecleucel(품명: 킴리아주) 관련 질의 응답", body="bortezomib 언급"),
        post(116, "킴리아주 사후관리 안내"),
        post(118, "면역관문억제제 급여인정 기간 관련 질의 응답", body="paclitaxel 병용 시"),
        post(1, "투여시기란 무엇인가요?"),
    ]
    links = faq_links(posts, TARGETS, PRODUCTS, {})
    assert [row["number"] for row in links["tisagenlecleucel"]] == ["117", "116"]
    assert {row["basis"] for row in links["tisagenlecleucel"]} == {"title"}
    assert [(row["number"], row["basis"]) for row in links["paclitaxel"]] == [("118", "body")]
    assert "bortezomib" not in links
    assert all("body" not in row for rows in links.values() for row in rows)


def test_body_matches_naming_more_than_ten_targets_attach_nowhere_but_titles_are_uncapped():
    names = [f"testdrug{letter}" for letter in "abcdefghijk"]
    targets = {name: target(name) for name in names}
    posts = [post(71, "용어정비 전부개정 관련 질의 응답", body=" ".join(names)),
             post(70, "선별급여 안내", body=" ".join(names[:10])),
             post(69, " ".join(names) + " 질의 응답")]
    links = faq_links(posts, targets, {}, {})
    assert all("71" not in [row["number"] for row in rows] for rows in links.values())
    assert [(row["number"], row["basis"]) for row in links["testdrugj"]] == [("70", "body"), ("69", "title")]
    assert [(row["number"], row["basis"]) for row in links["testdrugk"]] == [("69", "title")]


def test_names_inside_longer_words_do_not_attach():
    posts = [
        post(114, "AL 아밀로이드증에 VCD요법 용법·용량 관련 질의응답"),
        post(53, "류코보린 이성체(levoleucovorin) 보험급여 기준 관련 질의응답"),
        post(77, "albumin-bound paclitaxel(품명:아브락산주) 췌장암 질의 응답"),
    ]
    links = faq_links(posts, TARGETS, PRODUCTS, {})
    assert "bortezomib" not in links
    assert [row["number"] for row in links["levoleucovorin"]] == ["53"]
    assert "albumin" not in links
    assert [row["number"] for row in links["paclitaxel"]] == ["77"]


def test_faq_rows_count_as_a_class_not_as_dated_rows():
    rows = [faq_row({**post(119, "CAR-T세포 치료제 관련 질의 응답", posted="20261125"), "basis": "title"}),
            faq_row({**post(97, "선별급여 약제 관련 안내", posted="20190517"), "basis": "body"})]
    markup = block("target-faq", "⑤ 심평원 항암제 FAQ", rows, day="20261209")
    assert f"{FAQ_CLASS} 2건" in markup
    assert markup.count(f'data-coverage-class="{FAQ_CLASS}"') == 2
    assert "본문에서 언급" in markup
    assert 'href="https://www.hira.or.kr/?brdBltNo=45119"' in markup


def detail(number, title, body):
    return (f"<html><body><script>share({{furl : 'https://www.hira.or.kr/?brdBltNo={45000 + number}'}});</script>"
            f'<div class="title">{title}</div><ul class="writer"><li>2026-01-01</li></ul>'
            f'<div class="content"><div class="view">{body}</div></div></body></html>')


def write_collection(tmp_path, listed, details):
    root = tmp_path / "raw_hira"
    root.mkdir()
    rows = []
    for row in listed:
        number = int(row["number"])
        html = detail(number, row["title"], details[number])
        (root / f"{row['id']}.html").write_text(html)
        rows.append({**{key: value for key, value in row.items() if key != "body"}, "html": f"{row['id']}.html",
                     "detail_sha256": notice_detail_hash(html, "faq")})
    (root / "listings.json").write_text(json.dumps({"faq": [{k: v for k, v in row.items() if k != "body"}
                                                            for row in listed]}))
    (root / "faq.json").write_text(json.dumps(rows))
    return root


def test_faq_posts_read_the_verified_collection(tmp_path):
    listed = [post(119, "CAR-T세포 치료제 관련 질의 응답")]
    write_collection(tmp_path, listed, {119: "<p>본문 내용</p>"})
    assert faq_posts(tmp_path) == [{**listed[0], "body": "본문 내용"}]


def test_faq_posts_are_absent_without_a_listing_and_skip_changed_details(tmp_path, capsys):
    assert faq_posts(tmp_path) is None
    root = tmp_path / "raw_hira"
    root.mkdir()
    (root / "listings.json").write_text(json.dumps({"onc": []}))
    assert faq_posts(tmp_path) is None
    other = tmp_path / "other"
    other.mkdir()
    listed = [post(119, "CAR-T세포 치료제 관련 질의 응답"), post(118, "면역관문억제제 급여인정 기간 관련 질의 응답")]
    collection = write_collection(other, listed, {119: "<p>본문</p>", 118: "<p>본문</p>"})
    (collection / f"{listed[0]['id']}.html").write_text(detail(119, listed[0]["title"], "<p>바뀐 본문</p>"))
    assert [row["id"] for row in faq_posts(other)] == [listed[1]["id"]]
    assert "faq/45119" in capsys.readouterr().err


def test_faq_attachment_text_joins_the_body_in_rendition_order(tmp_path):
    listed = [post(119, "CAR-T세포 치료제 관련 질의 응답")]
    root = write_collection(tmp_path, listed, {119: "<p>본문</p>"})
    files = []
    for ordinal, fmt in (("1", "hwp"), ("2", "hwpx"), ("3", "pdf")):
        data = f"{fmt} 첨부".encode()
        (root / f"a{ordinal}.bin").write_bytes(data)
        files.append({"ordinal": ordinal, "name": "질의 응답", "file": f"a{ordinal}.bin", "format": fmt,
                      "sha256": hashlib.sha256(data).hexdigest()})
    rows = json.loads((root / "faq.json").read_text())
    rows[0]["attachments"] = files
    (root / "faq.json").write_text(json.dumps(rows))
    read = []

    def extract(path, fmt, *, annex):
        read.append(fmt)
        return "tisagenlecleucel 투여 대상"

    posts = faq_posts(tmp_path, extract=extract)
    assert read == ["hwpx"]
    assert posts[0]["body"] == "본문\ntisagenlecleucel 투여 대상"
    links = faq_links(posts, TARGETS, PRODUCTS, {})
    assert [(row["number"], row["basis"]) for row in links["tisagenlecleucel"]] == [("119", "body")]


def test_faq_cache_revision_ignores_the_shifting_list_number(monkeypatch):
    from drug_criteria.cli import fetch_hira

    seen, files = [], []
    item = {"ordinal": "1", "name": "질의응답.hwp", "hint": "hwp", "url": "https://www.hira.or.kr/bbs/bbsCDownLoad.do?apndNo=1"}
    monkeypatch.setattr(fetch_hira, "attachments", lambda html: [item])

    class FakeCache:
        publication = False

        def html(self, address, name, *, revision, **options):
            seen.append(revision)
            return detail(119, "CAR-T세포 치료제 관련 질의 응답", "<p>본문</p>")

        def get(self, address, name, *, revision, **options):
            files.append(revision)
            return b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + b"\0" * 64

    row = {key: value for key, value in post(119, "CAR-T세포 치료제 관련 질의 응답").items() if key != "body"}
    fetch_hira.faq_entry(FakeCache(), row)
    fetch_hira.faq_entry(FakeCache(), {**row, "number": "120"})
    assert seen[0] == seen[1] and "number" not in seen[0]
    assert files[0] == files[1] and "number" not in files[0]["row"]


def board_page(numbers, shown=None):
    rows = "".join(
        f'<tr><td class="col-num">{shown(n) if shown else n}</td><td class="col-num2">항암제</td><td class="col-tit">'
        f'<a href="?pgmid=HIRAA030023080000&brdScnBltNo=4&brdBltNo={45000 + n}">게시물 {n}</a></td>'
        f'<td class="col-depart">약제기준부</td><td class="col-date">2026-01-01</td></tr>' for n in numbers)
    return f'<p class="total-txt">{len(numbers)}건 [1/1페이지]</p><table>{rows}</table>'


def fake_board(monkeypatch, numbers, *, fail=False, fail_detail=None):
    from urllib.parse import parse_qs, urlsplit

    from drug_criteria.infra.common import TransportError
    from drug_criteria.sources.hira import cache

    def response(address, **options):
        if fail:
            raise TransportError("연결 실패", "timeout")
        query = parse_qs(urlsplit(address).query)
        if "brdBltNo" in query:
            number = int(query["brdBltNo"][0]) - 45000
            if number == fail_detail:
                raise TransportError("연결 실패", "timeout")
            return detail(number, f"게시물 {number}", "<p>본문</p>").encode(), "utf-8"
        return board_page(numbers()).encode(), "utf-8"

    monkeypatch.setattr(cache, "http_get", response)
    monkeypatch.setattr(cache.time, "sleep", lambda seconds: None)
    monkeypatch.setattr(cache.AttachmentRefresh, "reason", lambda *args: None)


def test_deleted_faq_posts_drop_out_without_review(tmp_path, monkeypatch):
    from drug_criteria.cli.fetch_hira import update_faq
    from drug_criteria.sources.hira.cache import Cache

    numbers = [2, 1]
    fake_board(monkeypatch, lambda: numbers)
    raw = tmp_path / "raw_hira"
    listings = update_faq(Cache(raw, publication=True), {})
    (raw / "listings.json").write_text(json.dumps(listings))
    assert [row["number"] for row in listings["faq"]] == ["2", "1"]
    numbers = [2]
    listings = update_faq(Cache(raw, publication=True), {})
    assert [row["number"] for row in listings["faq"]] == ["2"]
    assert [row["id"] for row in json.loads((raw / "faq.json").read_text())] == ["45002"]


def test_failed_faq_collection_keeps_the_last_list_and_warns(tmp_path, monkeypatch, capsys):
    from drug_criteria.cli.fetch_hira import update_faq
    from drug_criteria.sources.hira.cache import Cache

    fake_board(monkeypatch, lambda: [1])
    raw = tmp_path / "raw_hira"
    listings = update_faq(Cache(raw, publication=True), {"onc": []})
    (raw / "listings.json").write_text(json.dumps(listings))
    saved = (raw / "faq.json").read_text()
    fake_board(monkeypatch, lambda: [1], fail=True)
    assert update_faq(Cache(raw, publication=True), {"onc": []}) == listings
    assert (raw / "faq.json").read_text() == saved
    assert "항암제 FAQ 수집 실패" in capsys.readouterr().err


def test_first_faq_collection_failure_publishes_without_faq(tmp_path, monkeypatch, capsys):
    from drug_criteria.cli.fetch_hira import update_faq
    from drug_criteria.sources.hira.cache import Cache

    fake_board(monkeypatch, lambda: [1], fail=True)
    raw = tmp_path / "raw_hira"
    listings = update_faq(Cache(raw, publication=True), {"onc": []})
    assert listings == {"onc": []}
    assert not (raw / "faq.json").exists()
    assert "항암제 FAQ 수집 실패" in capsys.readouterr().err
    raw.mkdir(exist_ok=True)
    (raw / "listings.json").write_text(json.dumps(listings))
    assert faq_posts(tmp_path) is None


def test_faq_detail_failure_midway_keeps_a_readable_last_list(tmp_path, monkeypatch, capsys):
    from drug_criteria.cli.fetch_hira import update_faq
    from drug_criteria.sources.hira.cache import Cache

    fake_board(monkeypatch, lambda: [2, 1])
    raw = tmp_path / "raw_hira"
    listings = update_faq(Cache(raw), {})
    (raw / "listings.json").write_text(json.dumps(listings))
    fake_board(monkeypatch, lambda: [3, 2, 1], fail_detail=3)
    kept = update_faq(Cache(raw, publication=True), {})
    assert kept == listings
    assert "항암제 FAQ 수집 실패" in capsys.readouterr().err
    assert [post["number"] for post in faq_posts(tmp_path)] == ["2", "1"]


def test_faq_guard_ignores_published_titles_but_keeps_faq_prose():
    from drug_criteria.cli.build_site import faq_guard
    from drug_criteria.verify.book_text import matching_shingles, normalized

    title = "cyclophosphamide + vincristine + prednisolone + daunorubicin"
    prose = "투여 대상은 이전 치료에 실패한 환자로 한정하며 투여 기간은 최대 이 년으로 인정합니다 다만 예외적인 경우"
    documents = [{"entries": [{"title": title}]}]
    guard, owners = faq_guard([{"id": "45001", "title": "질의 응답", "body": f"{title} high-risk 환자 {prose}"}], documents)
    page = normalized(f"{title} · HIRA 항암요법")
    assert next(matching_shingles(page, guard.prefixes, guard.fingerprints), None) is None
    assert next(matching_shingles(normalized(f"high-risk 환자 {prose}"), guard.prefixes, guard.fingerprints), None) is not None
    assert all(owners[digest] == {"45001"} for digest in guard.fingerprints)


def test_faq_prose_found_in_published_files_drops_the_post_instead_of_stopping(tmp_path, capsys):
    from drug_criteria.cli.build_site import drop_faq_posts, faq_guard
    from drug_criteria.site.inputs import SiteInputs
    from drug_criteria.verify.book_text import BookText

    shared = "투여 대상은 이전 치료에 실패한 환자로 한정하며 투여 기간은 최대 이 년으로 인정합니다 다만 예외적인 경우에는 사례별로 인정"
    own = "이 게시물에만 있는 설명으로 다른 곳에는 실리지 않는 문장이며 길이를 충분히 채우기 위해 덧붙인 내용입니다 끝"
    posts = [{"id": "45001", "title": "가", "body": shared}, {"id": "45002", "title": "나", "body": own}]
    book = BookText()
    book.add("심평원 책자 본문으로만 존재하는 문장이어서 게시 파일에 나오면 빌드를 멈춰야 하는 내용을 길게 적어 둡니다 이것으로 끝입니다")
    published = set(book.fingerprints)
    guard, owners = faq_guard(posts, [])
    book.include(guard)
    (tmp_path / "page.html").write_text(f"<p>{shared}</p>", encoding="utf-8")
    tolerated = {digest for digest in book.fingerprints if owners.get(digest) and digest not in published}
    hits = book.validate(tmp_path, {"page.html"}, tolerated)
    assert hits and all(owners[digest] == {"45001"} for digest in hits)
    inputs = SiteInputs(documents=[], hira_documents=[], class_headings={}, redirects={}, last_success_date="",
                        mfds_items=None, hira_faq=posts)
    inputs = drop_faq_posts(inputs, book, owners, hits)
    assert [post["id"] for post in inputs.hira_faq] == ["45002"]
    assert "faq/45001" in capsys.readouterr().err
    assert book.validate(tmp_path, {"page.html"}, tolerated) == set()
    (tmp_path / "page.html").write_text("<p>심평원 책자 본문으로만 존재하는 문장이어서 게시 파일에 나오면 빌드를 멈춰야 하는 내용을 길게 적어 둡니다 이것으로 끝입니다</p>",
                                        encoding="utf-8")
    with pytest.raises(ValueError):
        book.validate(tmp_path, {"page.html"}, tolerated)



def test_faq_attachment_keeps_its_cached_copy_when_a_new_post_shifts_the_numbers(tmp_path, monkeypatch):
    from drug_criteria.cli import fetch_hira
    from drug_criteria.infra.common import TransportError
    from drug_criteria.sources.hira import cache

    from io import BytesIO

    from pypdf import PdfWriter

    writer, buffer = PdfWriter(), BytesIO()
    writer.add_blank_page(width=72, height=72)
    writer.write(buffer)
    pdf, numbers, down = buffer.getvalue(), [1], []
    item = {"ordinal": "1", "name": "질의응답.pdf", "hint": "pdf",
            "url": "https://www.hira.or.kr/bbs/bbsCDownLoad.do?apndNo=1&brdBltNo=45001"}
    fake_board(monkeypatch, lambda: numbers)
    board = cache.http_get

    def response(address, **options):
        if "bbsCDownLoad" in address:
            if down:
                raise TransportError("연결 실패", "timeout")
            return pdf, None
        if "brdBltNo" not in address and down:
            return board_page([9, 1], {9: 3, 1: 2}.get).encode(), "utf-8"
        return board(address, **options)

    monkeypatch.setattr(cache, "http_get", response)
    monkeypatch.setattr(cache.AttachmentRefresh, "reason", lambda *args: "scheduled")
    monkeypatch.setattr(fetch_hira, "attachments", lambda html: [item] if "brdBltNo=45001" in html else [])
    raw = tmp_path / "raw_hira"
    listings = fetch_hira.update_faq(cache.Cache(raw, publication=True), {})
    (raw / "listings.json").write_text(json.dumps(listings))
    down.append(True)
    shifted = fetch_hira.update_faq(cache.Cache(raw, publication=True), {})
    assert [(row["id"], row["number"]) for row in listings["faq"]] == [("45001", "1")]
    assert [(row["id"], row["number"]) for row in shifted["faq"]] == [("45009", "3"), ("45001", "2")]
    saved = {post["id"]: post for post in json.loads((raw / "faq.json").read_text())}
    assert "error" not in saved["45001"]["attachments"][0]
    assert saved["45001"]["attachments"][0]["sha256"] == hashlib.sha256(pdf).hexdigest()
