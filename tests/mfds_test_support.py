import json

import pytest

from drug_criteria.cli import fetch_mfds as mfds_cli
from drug_criteria.sources.mfds import client
from drug_criteria.storage.mfds_state import MfdsState
from drug_criteria.sources.mfds import collector as fetch_mfds


SERVICE_KEY = "TEST-SERVICE-KEY/abc=="


class FakeApi:
    def __init__(self, responder):
        self.calls = []
        self.responder = responder

    def __call__(self, url, params=None, retries=3):
        self.calls.append((url, dict(params or {})))
        return self.responder(params or {})


def api_item(seq, ee="<p>이 약은</p>\n두통에 사용", **overrides):
    item = {
        "ITEM_SEQ": str(seq),
        "ITEM_NAME": f"제품{seq}",
        "ENTP_NAME": "제약사",
        "ITEM_PERMIT_DATE": "20200101",
        "CANCEL_DATE": "",
        "CANCEL_NAME": "정상",
        "MAIN_ITEM_INGR": "성분",
        "MAIN_INGR_ENG": "Clonazepam",  # mfds_match가 이 필드로 색인한다. 기본값은 대부분의 테스트 검색어(Clonazepam)와 맞추었다.
        "EDI_CODE": "642101470",
        "ATC_CODE": "N02BA01",
        "EE_DOC_ID": f"EE-{seq}",
        "EE_DOC_DATA": ee,
    }
    item.update(overrides)
    return item


def envelope(body):
    return json.dumps({
        "response": {
            "header": {"resultCode": "00", "resultMsg": "NORMAL SERVICE."},
            "body": body,
        },
    }, ensure_ascii=False).encode("utf-8")


def write_normalized(directory, titles):
    directory.mkdir(parents=True, exist_ok=True)
    (directory / "version.json").write_text(
        json.dumps({"entries": [{"title": title} for title in titles]}, ensure_ascii=False),
        encoding="utf-8",
    )
    return directory


@pytest.fixture(autouse=True)
def no_sleep(monkeypatch, tmp_path):
    monkeypatch.setattr(client, "REQUEST_SLEEP", 0)
    monkeypatch.setattr(mfds_cli, "SYNC_PATH", tmp_path / "sync-state.json")
    monkeypatch.setattr(fetch_mfds, "CAUTIONS_PATH", tmp_path / "cautions" / "cautions.jsonl")
    monkeypatch.setattr(mfds_cli, "BACKFILL_PATH", tmp_path / "backfill-state.json")


def history_page(*rows: str) -> bytes:
    """의약품안전나라 변경이력 페이지의 실제 구조(hist_list 표 안의 detailHist 링크)."""
    body = "".join(f'<tr><td class="pc-tr"><span>★</span></td><td>{row}</td></tr>' for row in rows)
    if not rows:
        body = '<tr><td colspan="3">조회 결과가 없습니다.</td></tr>'
    return (
        '<div id="list"><h2 class="title-t">변경이력</h2>'
        '<table id="hist_list" class="tb_list type2"><thead><tr><th>선택</th><th>순번</th><th>변경일자</th></tr></thead>'
        f"<tbody>{body}</tbody></table></div>"
    ).encode("utf-8")


def history_link(doc_id: str, date: str, cdata: str) -> str:
    return (
        f'<a href="#" data-docdata="&lt;DOC title=&quot;효능효과&quot;&gt;&lt;PARAGRAPH&gt;&lt;![CDATA[{cdata}]]&gt;'
        f'&lt;/PARAGRAPH&gt;&lt;/DOC&gt;" onclick="detailHist(&#39;{doc_id}&#39;, &#39;{date}&#39;, this); return false;">'
        f"<span>{date}</span></a>"
    )


HISTORY_PAGE = history_page(history_link("7", "2023-06-16", "과거 적응증"))


def save_sync(*args):
    MfdsState(mfds_cli.SYNC_PATH, mfds_cli.BACKFILL_PATH).save_sync(*args)
