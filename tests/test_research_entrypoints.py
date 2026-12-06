import hashlib
import json
import shutil
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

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


def test_hira_lists_fetch_manifests_and_replay_guideline_attachment(tmp_path, monkeypatch):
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
    amendment_detail = """
        <div class="view">공고 제2025-211호</div></div>
        <li><i class="icon-file-pdf"></i>개정 안내<a onclick="downLoadBbs('1','2','4','2')">다운로드</a></li>
    """
    attachment = (FIXTURES / "guideline.pdf").read_bytes()
    requests = []

    def response(address):
        requests.append(address)
        parts = urlsplit(address)
        query = parse_qs(parts.query)
        if address == COMPILATION_URL:
            return (FIXTURES / "onc.pdf").read_bytes(), None
        if parts.path.endswith("/bbsCDownLoad.do"):
            assert query["apndNo"] == ["1"]
            return attachment, None
        if parts.path.endswith("InsuAdtCrtrPopup.do"):
            html = '<div class="view"><p>예시 기준 본문</p></div>'
        elif parts.path.endswith("InsuAdtCrtrList.do"):
            html = amendment if query["tabGbn"] == ["99"] else guideline
        elif parts.path.endswith("/bbsView.do"):
            html = amendment_detail
        elif query.get("brdBltNo") == ["1"]:
            html = '<div class="view">공고 제2025-210호</div></div>'
        else:
            html = onc
        return html.encode(), "utf-8"

    monkeypatch.setattr(cache, "http_get", response)
    monkeypatch.setattr(cache.time, "sleep", lambda seconds: None)
    raw = tmp_path / "raw"
    collect(cache.Cache(raw, publication=True))

    listings = json.loads((raw / "listings.json").read_text())
    assert [row["id"] for row in listings["onc"]] == ["1"]
    assert [row["id"] for row in listings["guideline"]] == ["20251101-5-0003"]
    assert [row["id"] for row in listings["guideline_search"]] == ["2"]
    assert len(requests) == 8
    entry, = json.loads((raw / "guideline_amendment.json").read_text())
    file, = entry["attachments"]
    assert (entry["notice_no"], entry["effective_dates"]) == ("2025-211", [])
    assert (raw / file["file"]).read_bytes() == attachment
    assert file["sha256"] == hashlib.sha256(attachment).hexdigest()

    lists = [address for address in requests if "pageIndex=" in address]
    assert len(lists) == 3
    requests.clear()
    collect(cache.Cache(raw, publication=True))
    assert requests == lists

    popup = listings["guideline"][0]
    popup_file = raw / f"guideline/{popup['id']}.html"
    popup_file.write_bytes(popup_file.read_bytes()[:-1])
    amendment = amendment.replace("2025-10-24", "2025-10-25")
    monkeypatch.setattr("drug_criteria.cli.fetch_hira.ONC_DIGEST", "new-reviewed-checksum")
    requests.clear()
    collect(cache.Cache(raw, publication=True))
    assert requests == [COMPILATION_URL, *lists, popup["url"], entry["url"], file["url"]]
    requests.clear()
    collect(cache.Cache(raw, offline=True, publication=True))
    assert requests == []

    output = tmp_path / "items"
    hira_guideline.run(raw, output)
    row, = records(output / "hira_guideline.jsonl")
    assert (row["text"], row["valid_from"]) == ("예시 기준 본문", "20251101")
    locator = row["source"]["locator"]
    assert locator["date_basis"] == "관련 공고의 단일 시행일"
    assert locator["effective_date_source"] == file["file"]
