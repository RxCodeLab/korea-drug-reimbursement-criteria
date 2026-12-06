import contextlib
import io
import json

import pytest

from drug_criteria.cli import fetch_mfds as mfds_cli
from drug_criteria.sources.mfds import client
from drug_criteria.sources.mfds import collector as fetch_mfds
from tests.mfds_test_support import (
    FakeApi,
    HISTORY_PAGE,
    SERVICE_KEY,
    api_item,
    envelope,
    no_sleep,
    save_sync,
    write_normalized,
)


def test_main_backfills_history_for_unchanged_item_missing_it(monkeypatch, tmp_path):
    """허가이력 없이 저장된 기존 품목은 내용이 그대로여도 한 번은 백필한다."""
    monkeypatch.setenv("DATA_GO_KEY", SERVICE_KEY)
    monkeypatch.setattr(fetch_mfds, "NORMALIZED_DIR", write_normalized(
        tmp_path / "normalized", ["Clonazepam 경구제"],
    ))
    items = tmp_path / "items"
    items.mkdir()
    monkeypatch.setattr(fetch_mfds, "ITEMS_DIR", items)
    fetch_mfds.merge_item(api_item(61), items, "2026-08-01T00:00:00Z")
    history_calls: list[str] = []

    def respond(url, params=None, retries=3):
        if url == fetch_mfds.HISTORY_URL:
            history_calls.append((params or {})["itemSeq"])
            return HISTORY_PAGE
        return envelope({"totalCount": "1", "items": [api_item(61)]})

    monkeypatch.setattr(client, "http_get", respond)
    buffer = io.StringIO()
    with contextlib.redirect_stdout(buffer):
        assert mfds_cli.main(["--full"]) == 0

    assert history_calls == ["61"]
    assert "변동 없음=1건" in buffer.getvalue()
    assert "과거 허가이력=1건" in buffer.getvalue()
    item = json.loads((items / "61.json").read_text(encoding="utf-8"))
    assert [revision["ee_text"] for revision in item["revisions"]] == [
        "이 약은 두통에 사용", "과거 적응증",
    ]

    history_calls.clear()
    with contextlib.redirect_stdout(io.StringIO()):
        assert mfds_cli.main(["--full"]) == 0
    assert history_calls == []


def test_history_failures_do_not_block_other_items_or_types(monkeypatch, tmp_path):
    monkeypatch.setenv("DATA_GO_KEY", SERVICE_KEY)
    items = tmp_path / "items"
    monkeypatch.setattr(fetch_mfds, "ITEMS_DIR", items)
    monkeypatch.setattr(fetch_mfds, "now_utc", lambda: "2026-12-06T00:00:00Z")
    rows = [api_item(seq, UD_DOC_DATA=f"용법 {seq}") for seq in range(80, 85)]
    calls = []

    def respond(seq, observed_at, spec):
        calls.append((seq, spec.doc_type))
        if seq in {"80", "81"} and spec is fetch_mfds.EE:
            raise RuntimeError("이력 수집 실패")
        return []

    monkeypatch.setattr(fetch_mfds, "collect_universe", lambda _key: rows)
    monkeypatch.setattr(fetch_mfds, "fetch_history", respond)
    args = ["--full", "--history-backfill-limit", "2", "--usage-history-backfill-limit", "2"]
    assert mfds_cli.main(args) == 0
    assert calls == [("80", "EE"), ("81", "EE"), ("80", "UD"), ("81", "UD")]

    queue = json.loads(mfds_cli.SYNC_PATH.with_name("history-queue.json").read_text())
    assert queue == {
        "EE": {"cursor": "81", "retry_after": {"80": "2026-12-08T00:00:00Z", "81": "2026-12-08T00:00:00Z"}},
        "UD": {"cursor": "81", "retry_after": {}},
    }
    calls.clear()
    assert mfds_cli.main(args) == 0
    assert calls == [("82", "EE"), ("83", "EE"), ("82", "UD"), ("83", "UD")]
    calls.clear()
    assert mfds_cli.main(args) == 0
    assert calls == [("84", "EE"), ("84", "UD")]


def test_main_skip_history_leaves_item_pending_backfill(monkeypatch, tmp_path):
    monkeypatch.setenv("DATA_GO_KEY", SERVICE_KEY)
    monkeypatch.setattr(fetch_mfds, "NORMALIZED_DIR", write_normalized(
        tmp_path / "normalized", ["Clonazepam 경구제"],
    ))
    items = tmp_path / "items"
    monkeypatch.setattr(fetch_mfds, "ITEMS_DIR", items)

    def bomb(url, params=None, retries=3):
        assert url != fetch_mfds.HISTORY_URL, "--skip-history에서는 허가이력을 받지 않습니다"
        return envelope({"totalCount": "1", "items": [api_item(71)]})

    monkeypatch.setattr(client, "http_get", bomb)
    with contextlib.redirect_stdout(io.StringIO()):
        assert mfds_cli.main(["--full", "--skip-history"]) == 0

    assert fetch_mfds.history_pending("71", items) is True


def test_backfill_resumes_after_last_completed_month(monkeypatch, tmp_path):
    monkeypatch.setenv("DATA_GO_KEY", SERVICE_KEY)
    monkeypatch.setattr(fetch_mfds, "today_kst", lambda: "20200229")
    monkeypatch.setattr(fetch_mfds, "NORMALIZED_DIR", write_normalized(
        tmp_path / "normalized", ["Clonazepam 경구제"],
    ))
    items = tmp_path / "items"
    items.mkdir()
    monkeypatch.setattr(fetch_mfds, "ITEMS_DIR", items)
    fetch_mfds.merge_item(
        api_item(81, MAIN_INGR_ENG="Clonazepam"), items, "2020-01-01T00:00:00Z",
    )
    save_sync("20200229", None)
    calls = []

    def fail_february(url, params=None, retries=3):
        params = params or {}
        if "start_change_date" not in params:
            return envelope({"totalCount": "0"})
        calls.append(params["start_change_date"])
        if params["start_change_date"] == "20200201":
            raise RuntimeError("temporary")
        return envelope({"totalCount": "0", "items": []})

    monkeypatch.setattr(client, "http_get", fail_february)
    assert mfds_cli.main(["--changes-since", "20200101", "--skip-history"]) == 1
    state = json.loads(mfds_cli.BACKFILL_PATH.read_text(encoding="utf-8"))
    assert calls == ["20200101", "20200201"]
    assert state["next_date"] == "20200201"

    calls.clear()
    monkeypatch.setattr(client, "http_get",
        lambda url, params=None, retries=3: (
            calls.append(params["start_change_date"])
            or envelope({"totalCount": "0", "items": []})
        ),
    )
    assert mfds_cli.main(["--changes-since", "20200101", "--skip-history"]) == 0
    assert calls == ["20200201"]
    state = json.loads(mfds_cli.BACKFILL_PATH.read_text(encoding="utf-8"))
    assert state["next_date"] > state["end_date"]


def test_pending_history_is_backfilled_after_change_feed(monkeypatch, tmp_path, capsys):
    """변경분에 다시 나타나지 않는 이력 미수집 품목도 실행 끝에 상한 안에서 백필한다."""
    monkeypatch.setattr(fetch_mfds, "today_kst", lambda: "20260901")
    monkeypatch.setenv("DATA_GO_KEY", SERVICE_KEY)
    monkeypatch.setattr(fetch_mfds, "NORMALIZED_DIR", write_normalized(tmp_path / "normalized", ["Alpha 경구제"]))
    items = tmp_path / "items"
    items.mkdir()
    monkeypatch.setattr(fetch_mfds, "ITEMS_DIR", items)
    for seq in (1, 2, 3):
        fetch_mfds.merge_item(api_item(seq, MAIN_INGR_ENG="Alpha"), items, "2026-08-01T00:00:00Z")
    save_sync("20260820", None)
    history_calls: list[str] = []

    def respond(url, params=None, retries=3):
        params = params or {}
        if url == fetch_mfds.HISTORY_URL:
            history_calls.append(params["itemSeq"])
            return HISTORY_PAGE
        return envelope({"totalCount": "0"})

    monkeypatch.setattr(client, "http_get", respond)
    assert mfds_cli.main(["--history-backfill-limit", "2"]) == 0
    assert history_calls == ["1", "2"]
    assert fetch_mfds.history_pending("3", items) is True
    assert "과거 허가이력=2건" in capsys.readouterr().out

    history_calls.clear()
    with contextlib.redirect_stdout(io.StringIO()):
        assert mfds_cli.main(["--history-backfill-limit", "2"]) == 0
    assert history_calls == ["3"]


def test_max_items_truncation_does_not_advance_sync(monkeypatch, tmp_path):
    """상한으로 잘린 실행이 전량 열거를 완료로 기록하면 미처리 품목이 영원히 빠진다."""
    monkeypatch.setenv("DATA_GO_KEY", SERVICE_KEY)
    monkeypatch.setattr(fetch_mfds, "NORMALIZED_DIR", write_normalized(tmp_path / "normalized", ["Clonazepam 경구제"]))
    monkeypatch.setattr(fetch_mfds, "ITEMS_DIR", tmp_path / "items")
    fake = FakeApi(lambda params: envelope({"totalCount": "2", "items": [api_item(31), api_item(32)]}))
    monkeypatch.setattr(client, "http_get", fake)
    cautions = fetch_mfds.CAUTIONS_PATH
    cautions.parent.mkdir()
    cautions.write_bytes(b"previous")
    buffer = io.StringIO()
    with contextlib.redirect_stdout(buffer):
        assert mfds_cli.main(["--full", "--max-items", "1", "--skip-history"]) == 0
    assert not mfds_cli.SYNC_PATH.exists()
    assert cautions.read_bytes() == b"previous"
    assert not list(cautions.parent.glob("*.tmp"))
    assert "동기화 상태를 갱신하지 않습니다" in buffer.getvalue()


def test_usage_history_is_backfilled_not_fetched_on_first_capture(monkeypatch, tmp_path):
    monkeypatch.setattr(fetch_mfds, "today_kst", lambda: "20261003")
    monkeypatch.setenv("DATA_GO_KEY", SERVICE_KEY)
    items = tmp_path / "items"
    items.mkdir()
    monkeypatch.setattr(fetch_mfds, "ITEMS_DIR", items)
    for seq in (1, 2, 3):
        fetch_mfds.merge_item(api_item(seq), items, "2026-09-01T00:00:00Z")
        fetch_mfds.merge_history(str(seq), [], items, "2026-09-01T00:00:00Z")
    universe = [api_item(seq, UD_DOC_DATA=f"<p>용법 {seq}</p>", NB_DOC_ID=f"NB-{seq}", NB_DOC_DATA="<p>주의</p>")
                for seq in (1, 2, 3)]
    history_calls: list[tuple[str, str]] = []

    def respond(url, params=None, retries=3):
        params = params or {}
        if url == fetch_mfds.HISTORY_URL:
            history_calls.append((params["itemSeq"], params["docType"]))
            return HISTORY_PAGE
        return envelope({"totalCount": "3", "items": universe})

    monkeypatch.setattr(client, "http_get", respond)
    with contextlib.redirect_stdout(io.StringIO()):
        assert mfds_cli.main(["--full", "--usage-history-backfill-limit", "2"]) == 0
    assert history_calls == [("1", "UD"), ("2", "UD")]
    assert fetch_mfds.history_pending("3", items, fetch_mfds.UD)
    lines = [json.loads(line) for line in fetch_mfds.CAUTIONS_PATH.read_text(encoding="utf-8").splitlines()]
    assert [(line["item_seq"], line["text"], line["doc_id"]) for line in lines] == [
        ("1", "주의", "NB-1"), ("2", "주의", "NB-2"), ("3", "주의", "NB-3")]


@pytest.mark.parametrize(("page_size", "response"), [
    pytest.param("1", envelope({"totalCount": "2", "items": [api_item(61)]}), id="repeated-page"),
    pytest.param("2", envelope({"totalCount": "2", "items": [api_item(61)]}), id="short-page"),
    pytest.param("2", envelope({"totalCount": "3", "items": [api_item(61), api_item(62)]}), id="repeated-full-page"),
    pytest.param("2", b'{"response":{"header":{"resultCode":"00"}}}', id="missing-body"),
])
def test_incomplete_incremental_pages_keep_sync(monkeypatch, tmp_path, page_size, response):
    items = tmp_path / "items"
    fetch_mfds.merge_item(api_item(61), items, "2026-12-03T00:00:00Z")
    save_sync("20261203", None)
    before = mfds_cli.SYNC_PATH.read_bytes()
    monkeypatch.setattr(fetch_mfds, "ITEMS_DIR", items)
    monkeypatch.setattr(fetch_mfds, "today_kst", lambda: "20261204")
    monkeypatch.setenv("DATA_GO_KEY", SERVICE_KEY)
    fake = FakeApi(lambda params: response)
    monkeypatch.setattr(client, "http_get", fake)

    status = mfds_cli.main(["--skip-history", "--page-size", page_size])
    assert (status, mfds_cli.SYNC_PATH.read_bytes()) == (1, before)


def test_conflicting_incremental_overlap_keeps_sync_and_items(monkeypatch, tmp_path):
    items = tmp_path / "items"
    earlier = "2026-12-03T00:00:00Z"
    fetch_mfds.merge_item(api_item(1, "A", EE_DOC_ID="A"), items, earlier)
    save_sync("20261203", None)
    sync_before = mfds_cli.SYNC_PATH.read_bytes()
    item_before = (items / "1.json").read_bytes()
    pages = [[api_item(1, "A", EE_DOC_ID="A"), api_item(2)],
             [api_item(1, "B", EE_DOC_ID="B"), api_item(3)]]
    monkeypatch.setattr(fetch_mfds, "ITEMS_DIR", items)
    monkeypatch.setattr(fetch_mfds, "today_kst", lambda: "20261204")
    monkeypatch.setenv("DATA_GO_KEY", SERVICE_KEY)
    monkeypatch.setattr(client, "http_get", FakeApi(
        lambda params: envelope({"totalCount": "3", "items": pages[int(params["pageNo"]) - 1]}),
    ))

    assert mfds_cli.main(["--skip-history", "--page-size", "2"]) == 1
    assert mfds_cli.SYNC_PATH.read_bytes() == sync_before
    assert {path.name: path.read_bytes() for path in items.glob("*.json")} == {"1.json": item_before}


@pytest.mark.parametrize("changes", [
    {"EE_DOC_ID": "B", "EE_DOC_DATA": "B"},
    {"NB_DOC_ID": "B", "NB_DOC_DATA": "B"},
    {"NB_DOC_ID": "B"},
    {"NB_DOC_DATA": "B"},
], ids=["efficacy", "caution", "caution-id", "caution-text"])
def test_conflicting_universe_overlap_keeps_items_cautions_and_sync(monkeypatch, tmp_path, changes):
    items = tmp_path / "items"
    first = api_item(1, "A", EE_DOC_ID="A", NB_DOC_ID="A", NB_DOC_DATA="A")
    fetch_mfds.merge_item(first, items, "2026-12-03T00:00:00Z")
    save_sync("20261203", None)
    cautions = fetch_mfds.CAUTIONS_PATH
    cautions.parent.mkdir()
    cautions.write_text('{"item_seq":"1","text":"A","doc_id":"A","observed_at":"2026-12-03T00:00:00Z"}\n')
    saved_paths = [items / "1.json", cautions, mfds_cli.SYNC_PATH]
    before = [path.read_bytes() for path in saved_paths]
    pages = [[first, api_item(2)], [{**first, **changes}, api_item(3)], []]
    fake = FakeApi(lambda params: envelope({"totalCount": "3", "items": pages[int(params["pageNo"]) - 1]}))
    collect_universe = fetch_mfds.collect_universe
    monkeypatch.setattr(fetch_mfds, "collect_universe", lambda key: collect_universe(key, page_size=2))
    monkeypatch.setattr(client, "http_get", fake)
    monkeypatch.setattr(fetch_mfds, "ITEMS_DIR", items)
    monkeypatch.setattr(fetch_mfds, "today_kst", lambda: "20261204")
    monkeypatch.setenv("DATA_GO_KEY", SERVICE_KEY)

    assert mfds_cli.main(["--full", "--skip-history"]) == 1
    assert [params["pageNo"] for _, params in fake.calls] == ["1", "2"]
    assert sorted(path.name for path in items.glob("*.json")) == ["1.json"]
    assert [path.read_bytes() for path in saved_paths] == before


@pytest.mark.parametrize("pages", [
    [("3", [api_item(1), api_item(2)]), ("4", [api_item(3)])],
    [("invalid", [])],
    [("0", [])],
    [("3", [api_item(1), api_item(2)]), ("3", [])],
], ids=["changed-count", "invalid-count", "zero-count", "incomplete"])
def test_full_sweep_with_invalid_or_empty_results_preserves_state(monkeypatch, tmp_path, pages):
    items = tmp_path / "items"
    observed = "2026-12-03T00:00:00Z"
    fetch_mfds.merge_item(api_item(1), items, observed)
    save_sync("20261203", observed)
    cautions = fetch_mfds.CAUTIONS_PATH
    cautions.parent.mkdir()
    cautions.write_text('{"item_seq":"1","text":"A","doc_id":"A","observed_at":"2026-12-03T00:00:00Z"}\n')
    saved_paths = [items / "1.json", cautions, mfds_cli.SYNC_PATH]
    before = [path.read_bytes() for path in saved_paths]

    def respond(params):
        count, rows = pages[int(params["pageNo"]) - 1]
        return envelope({"totalCount": count, "items": rows})

    fake = FakeApi(respond)
    collect_universe = fetch_mfds.collect_universe
    monkeypatch.setattr(fetch_mfds, "collect_universe", lambda key: collect_universe(key, page_size=2))
    monkeypatch.setattr(client, "http_get", fake)
    monkeypatch.setattr(fetch_mfds, "ITEMS_DIR", items)
    monkeypatch.setattr(fetch_mfds, "today_kst", lambda: "20261204")
    monkeypatch.setenv("DATA_GO_KEY", SERVICE_KEY)

    result = mfds_cli.main(["--full", "--skip-history"])
    assert (result, cautions.read_bytes() == before[1], mfds_cli.SYNC_PATH.read_bytes() == before[2]) == (
        1, True, True,
    )
    assert sorted(path.name for path in items.glob("*.json")) == ["1.json"]
    assert [path.read_bytes() for path in saved_paths] == before


def test_failed_history_after_change_is_retried_without_change_feed(monkeypatch, tmp_path):
    items = tmp_path / "items"
    observed = "2026-12-03T00:00:00Z"
    fetch_mfds.merge_item(api_item(61, "A"), items, observed)
    fetch_mfds.merge_history("61", [], items, observed)
    save_sync("20261203", None)
    monkeypatch.setattr(fetch_mfds, "ITEMS_DIR", items)
    monkeypatch.setattr(fetch_mfds, "today_kst", lambda: "20261204")
    monkeypatch.setattr(fetch_mfds, "now_utc", lambda: observed)
    monkeypatch.setenv("DATA_GO_KEY", SERVICE_KEY)
    calls = []

    def fetch_history(seq, observed_at, spec):
        calls.append(seq)
        if len(calls) == 1:
            raise RuntimeError("일시적인 허가이력 조회 실패")
        return []

    monkeypatch.setattr(fetch_mfds, "fetch_history", fetch_history)
    monkeypatch.setattr(fetch_mfds, "collect_changed", lambda *args: [api_item(61, "B")])
    assert mfds_cli.main([]) == 0
    assert fetch_mfds.history_pending("61", items)
    monkeypatch.setattr(fetch_mfds, "collect_changed", lambda *args: [])

    assert mfds_cli.main([]) == 0
    assert calls == ["61"]
    monkeypatch.setattr(fetch_mfds, "now_utc", lambda: "2026-12-05T00:00:00Z")
    assert mfds_cli.main([]) == 0
    assert calls == ["61", "61"]
    assert not fetch_mfds.history_pending("61", items)


def test_truncated_history_response_never_sets_completion_marker(monkeypatch, tmp_path):
    items = tmp_path / "items"
    monkeypatch.setattr(fetch_mfds, "ITEMS_DIR", items)
    monkeypatch.setenv("DATA_GO_KEY", SERVICE_KEY)
    monkeypatch.setattr(fetch_mfds, "collect_universe", lambda key: [api_item(77, "A")])

    def response(address, params=None, retries=3):
        assert address == client.HISTORY_URL
        return b'<table id="hist_list"><tbody>'

    monkeypatch.setattr(client, "http_get", response)
    assert mfds_cli.main(["--full"]) == 0
    item = json.loads((items / "77.json").read_text())
    assert "history_fetched_at" not in item and "history_fetched_at_verified" not in item
