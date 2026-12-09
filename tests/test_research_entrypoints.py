import hashlib
import json
import shutil
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pytest

from drug_criteria.cli.fetch_hira import collect
from drug_criteria.l1 import hira_guideline, hira_onc
from drug_criteria.parsing.hira_onc_history import COMPILATION, COMPILATION_URL
from drug_criteria.sources.hira import cache


FIXTURES = Path(__file__).parent / "fixtures/stage3a"


def records(path):
    return [json.loads(line) for line in path.read_text().splitlines()]


def test_oncology_pdf_baseline_and_bulletin_replay(tmp_path):
    raw = tmp_path / "raw"
    handbook = raw / COMPILATION
    handbook.parent.mkdir(parents=True)
    shutil.copyfile(FIXTURES / "onc.pdf", handbook)
    drafts, _, source, effective = hira_onc.pdf_baseline(handbook)
    draft, = drafts
    assert (draft["regimen"], draft["locator"]["page"], effective) == ("예시 요법", 2, "20251001")
    assert source["issued"] == "20250925"
    bulletin = {"id": "1", "notice_no": "2025-210", "posted": "20250925", "url": COMPILATION_URL}
    (raw / "listings.json").write_text(json.dumps({"onc": [bulletin]}))
    (raw / "onc.json").write_text(json.dumps([bulletin]))

    output = tmp_path / "items"
    hira_onc.run(raw, output)

    row, = records(output / "hira_onc.jsonl")
    assert row["valid_from"] == "20251001"
    assert row["title"] == "예시 요법"
    assert row["source"]["attachment_sha256"] == hashlib.sha256(handbook.read_bytes()).hexdigest()
    assert row["source"]["locator"]["row"] == 1


@pytest.mark.parametrize("missing_ordinals", [(), (2, 3)])
def test_hira_lists_fetch_manifests_and_replay_guideline_attachment(tmp_path, monkeypatch, missing_ordinals):
    bulletin = '<p class="total-txt">1건 [1/1페이지]</p>'
    onc = bulletin + """
        <tr><td class="col-tit"><a href="?brdBltNo=1">항암 공고</a></td>
        <td class="col-num2">공고 제2025-210호</td><td class="col-date">2025-09-25</td></tr>
    """
    guideline = """
        <a href="javascript:goTabMove('09')"><em>(1건)</em></a>
        <tr><td class="col-gubun">심사지침</td><td class="col-num2">공고 제2025-211호</td>
        <td class="col-tit"><a onclick="viewInsuAdtCrtr(1, '20251101', '5', '0003', '1')">예시 지침</a></td>
        <td class="col-date">2025-10-24</td></tr>
    """
    amendment = bulletin + """
        <tr><td class="col-tit"><a onclick="bbsView('menu','2')">심사지침 공고</a></td>
        <td class="col-gubun">심사지침</td><td class="col-date">2025-10-24</td></tr>
    """
    def attachment_link(ordinal):
        return f"""<li><i class="icon-file-pdf"></i>개정 안내
            <a onclick="downLoadBbs('{ordinal}','2','4','2')">다운로드</a></li>"""

    amendment_body = "공고 제2025-211호"
    missing_reply = '<script type="text/javascript">alert("등록된 파일이 없습니다"); history.go(-1);</script>'.encode()
    good_attachment = True

    def detail(title, body, writer, board_id=None, files=""):
        share = f"<script>share({{ furl : 'https://www.hira.or.kr/?brdBltNo={board_id}' }});</script>" if board_id else ""
        box = f'<div class="fileBox"><ul>{files}</ul></div>' if files else ""
        return (f'<html><body>{share}<div class="title">{title}</div><ul class="writer"><li>{writer}</li></ul>'
                f'{box}<div class="content"><div class="view">{body}</div></div></body></html>')

    attachment = (FIXTURES / "guideline.pdf").read_bytes()
    book = (FIXTURES / "onc.pdf").read_bytes()
    requests = []

    def response(address, **_options):
        requests.append(address)
        parts = urlsplit(address)
        query = parse_qs(parts.query)
        if address == COMPILATION_URL:
            return book, None
        if parts.path.endswith("/bbsCDownLoad.do"):
            ordinal = int(query["apndNo"][0])
            return (attachment if good_attachment and ordinal == 1 else missing_reply), None
        if parts.path.endswith("InsuAdtCrtrPopup.do"):
            html = detail("예시 지침", "<p>예시 기준 본문</p>", "관련근거 공고 제2025-211호 게시일 2025-10-24")
        elif parts.path.endswith("InsuAdtCrtrList.do"):
            html = amendment if query["tabGbn"] == ["99"] else guideline
        elif parts.path.endswith("/bbsView.do"):
            posted = "2025-10-25" if "2025-10-25" in amendment else "2025-10-24"
            links = "".join(attachment_link(ordinal) for ordinal in (1, *missing_ordinals))
            html = detail("심사지침 공고", amendment_body, f"게시일 {posted}", "2", links)
        elif query.get("brdBltNo") == ["1"]:
            html = detail("항암 공고", "공고 제2025-210호", "2025-09-25", "1")
        else:
            html = onc
        return html.encode(), "utf-8"

    from drug_criteria.cli import fetch_hira

    monkeypatch.setattr(fetch_hira, "ONC_DIGEST", hashlib.sha256(book).hexdigest())
    monkeypatch.setattr(cache.AttachmentRefresh, "reason", lambda *args: None)
    monkeypatch.setattr(cache, "today_kst", lambda: "20261206")
    monkeypatch.setattr(fetch_hira, "today_kst", lambda: "20261206")
    monkeypatch.setattr(cache, "http_get", response)
    monkeypatch.setattr(cache.time, "sleep", lambda seconds: None)
    raw = tmp_path / "raw_hira"
    collect(cache.Cache(raw, publication=True))

    listings = json.loads((raw / "listings.json").read_text())
    assert listings["onc_board_checked_on"] == "20261206"
    assert [row["id"] for row in listings["onc"]] == ["1"]
    assert [row["id"] for row in listings["guideline"]] == ["20251101-5-0003"]
    assert [row["id"] for row in listings["guideline_search"]] == ["2"]
    assert [row["id"] for row in listings["faq"]] == ["1"]
    assert len(requests) == 10 + len(missing_ordinals)
    entry, = json.loads((raw / "guideline_amendment.json").read_text())
    file, *missing = entry["attachments"]
    assert [int(item["ordinal"]) for item in missing if item.get("missing")] == list(missing_ordinals)
    assert (entry["notice_no"], entry["effective_dates"]) == ("2025-211", [])
    assert (raw / file["file"]).read_bytes() == attachment
    assert file["sha256"] == hashlib.sha256(attachment).hexdigest()

    *lists, faq_list = [address for address in requests if "pageIndex=" in address]
    assert len(lists) == 3
    requests.clear()
    collect(cache.Cache(raw, publication=True))
    onc_address = listings["onc"][0]["url"]
    faq_address = listings["faq"][0]["url"]
    popup = listings["guideline"][0]
    assert requests == [*lists, onc_address, popup["url"], entry["url"], faq_list, faq_address]

    from drug_criteria.verify.series import hira_origins

    assert (entry["url"], file["sha256"], None) in hira_origins(raw.parent, "hira_guideline")

    popup_file = raw / f"guideline/{popup['id']}.html"
    popup_file.write_bytes(popup_file.read_bytes()[:-1])
    amendment = amendment.replace("2025-10-24", "2025-10-25")
    amendment_body += " 본문 개정"
    book += b"\n"
    monkeypatch.setattr(fetch_hira, "ONC_DIGEST", hashlib.sha256(book).hexdigest())
    requests.clear()
    collect(cache.Cache(raw, publication=True))
    assert requests == [COMPILATION_URL, *lists, onc_address, popup["url"], entry["url"],
                        *[item["url"] for item in entry["attachments"]], faq_list, faq_address]
    requests.clear()
    monkeypatch.setattr(fetch_hira, "today_kst", lambda: "20261207")
    collect(cache.Cache(raw, offline=True, publication=True))
    assert requests == []
    assert json.loads((raw / "listings.json").read_text())["onc_board_checked_on"] == "20261206"
    monkeypatch.setattr(fetch_hira, "today_kst", lambda: "20261208")
    collect(cache.Cache(raw))
    assert requests == []
    assert json.loads((raw / "listings.json").read_text())["onc_board_checked_on"] == "20261206"
    monkeypatch.setattr(cache, "http_get", lambda address, **options: None if options.get("conditional") else response(
        address, **options))
    collect(cache.Cache(raw, publication=True))
    assert json.loads((raw / "listings.json").read_text())["onc_board_checked_on"] == "20261208"

    output = tmp_path / "items"
    hira_guideline.run(raw, output)
    row, = records(output / "hira_guideline.jsonl")
    assert (row["text"], row["valid_from"]) == ("예시 기준 본문", "20251101")
    locator = row["source"]["locator"]
    assert locator["date_basis"] == "관련 공고의 단일 시행일"
    assert locator["effective_date_source"] == file["file"]

    good_attachment = False
    amendment_body += " 본문 추가 개정"
    with pytest.raises(ValueError, match="필수 첨부"):
        collect(cache.Cache(raw, publication=True))
