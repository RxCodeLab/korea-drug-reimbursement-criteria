import contextlib
import io
import json

import pytest

from drug_criteria.cli import fetch_mfds as mfds_cli
from drug_criteria.sources.mfds import client
from drug_criteria.sources.mfds import collector as fetch_mfds
from tests.mfds_test_support import (
    FakeApi,
    SERVICE_KEY,
    api_item,
    envelope,
    history_link,
    history_page,
    no_sleep,
    save_sync,
    write_normalized,
)


def test_parse_history_keeps_clinical_inequalities_inside_cdata():
    """`<[^>]+>` 태그 제거를 XML 파싱 뒤에 또 걸면 'CrCl < 30 또는 CrCl > 60'이 'CrCl 60'이 된다."""
    source = history_page(history_link("7", "2024-01-01", "CrCl &lt; 30 mL/min 또는 CrCl &gt; 60 mL/min인 환자"))
    (revision,) = fetch_mfds.parse_history(source, "1", "2026-08-21T00:00:00Z")
    assert revision["ee_text"] == "CrCl < 30 mL/min 또는 CrCl > 60 mL/min인 환자"


@pytest.mark.parametrize("page", [b"<html></html>", "<html><body>점검 중입니다</body></html>".encode("utf-8"), b""])
def test_parse_history_rejects_pages_without_history_table(page):
    """차단·점검 페이지나 바뀜 마크업을 '이력 없음'으로 취급하면 history_fetched_at이 기록돼 영원히 재시도하지 않는다."""
    with pytest.raises(RuntimeError, match="변경이력 표 없음"):
        fetch_mfds.parse_history(page, "1", "2026-08-21T00:00:00Z")


def test_parse_history_accepts_explicit_empty_table():
    assert fetch_mfds.parse_history(history_page(), "1", "2026-08-21T00:00:00Z") == []


@pytest.mark.parametrize("html", [
    '<table id="hist_list">',
    '<table id="hist_list"><tbody></tbody></table>',
    '<table id="hist_list"><tr><td>조회 결과가 없습니다.</td></tr>',
    '<table id="hist_list"><tr><td>조회 결과가 없습니다.</td>'
    '<td><a onclick="detailHist(\'3\', \'2024-01-01\')">누락 본문</a></td></tr></table>',
])
def test_history_needs_complete_table_and_confirmed_contents(html):
    with pytest.raises(RuntimeError, match="불완전"):
        fetch_mfds.parse_history(html.encode(), "1", "2026-08-21T00:00:00Z")


def test_search_terms_drop_class_words_filenames_and_duplicates(tmp_path):
    titles = [
        "Clonazepam 경구제 (품명: 리보트릴정 등)",
        "clonazepam 경구제 (품명: 리보트릴정)",
        "[일반원칙] 향정신성약물",
        "당뇨병 용제",
        "고시개정문 1부(약제).hwp",
        "Quetiapine fumarate 경구제 (품명∶쎄로켈정 등)",
        "Fluvoxamine maleate (품명: 듀미록스정), Imipramine HCl (품명: 이미프라민정 등)",
    ]
    groups = fetch_mfds.term_groups_from_titles(fetch_mfds.load_titles(write_normalized(tmp_path, titles)))
    assert groups == [
        ("Clonazepam", ["리보트릴정"]),
        ("Quetiapine fumarate", ["쎄로켈정"]),
        ("Fluvoxamine maleate", ["듀미록스정", "이미프라민정"]),
    ]


def test_universe_request_carries_service_key_and_no_search_param(monkeypatch):
    fake = FakeApi(lambda params: envelope({"totalCount": "0"}))
    monkeypatch.setattr(client, "http_get", fake)
    fetch_mfds.collect_universe(SERVICE_KEY, page_size=100)
    (url, params), = fake.calls
    assert url == fetch_mfds.API_URL
    assert params["serviceKey"] == SERVICE_KEY
    assert params["type"] == "json"
    assert params["numOfRows"] == "100"
    assert "main_item_ingr" not in params
    assert "item_name" not in params


@pytest.mark.parametrize(
    "items",
    [
        {"ITEM_SEQ": "1"},
        [{"ITEM_SEQ": "1"}, {"ITEM_SEQ": "2"}],
        {"item": [{"ITEM_SEQ": "1"}, {"ITEM_SEQ": "2"}]},
    ],
)
def test_body_items_accepts_common_json_envelopes(items):
    assert fetch_mfds.body_items({"items": items})[0]["ITEM_SEQ"] == "1"


def test_universe_pagination_follows_total_count_and_stops(monkeypatch):
    rows = [api_item(i) for i in range(5)]

    def respond(params):
        page, size = int(params["pageNo"]), int(params["numOfRows"])
        chunk = rows[(page - 1) * size: page * size]
        return envelope({"pageNo": page, "numOfRows": size, "totalCount": str(len(rows)), "items": chunk})

    fake = FakeApi(respond)
    monkeypatch.setattr(client, "http_get", fake)
    collected = fetch_mfds.collect_universe(SERVICE_KEY, page_size=2)
    assert [item["ITEM_SEQ"] for item in collected] == [str(i) for i in range(5)]
    assert [params["pageNo"] for _, params in fake.calls] == ["1", "2", "3"]


def test_universe_single_dict_items_become_a_one_element_list(monkeypatch):
    fake = FakeApi(lambda params: envelope({"totalCount": "1", "items": api_item(7)}))
    monkeypatch.setattr(client, "http_get", fake)
    collected = fetch_mfds.collect_universe(SERVICE_KEY, page_size=100)
    assert [item["ITEM_SEQ"] for item in collected] == ["7"]
    assert len(fake.calls) == 1


def test_universe_missing_items_means_no_results(monkeypatch):
    fake = FakeApi(lambda params: envelope({"totalCount": "0"}))
    monkeypatch.setattr(client, "http_get", fake)
    assert fetch_mfds.collect_universe(SERVICE_KEY, page_size=100) == []
    assert len(fake.calls) == 1


def test_universe_count_mismatch_raises(monkeypatch):
    """첫 응답의 totalCount와 수집한 고유 ITEM_SEQ 수가 다르면 조용히 넘어가지 않고 실패한다."""
    def respond(params):
        page = int(params["pageNo"])
        items = [api_item(1)] if page == 1 else []
        return envelope({"totalCount": "5", "items": items})

    monkeypatch.setattr(client, "http_get", FakeApi(respond))
    with pytest.raises(RuntimeError, match="불일치"):
        fetch_mfds.collect_universe(SERVICE_KEY, page_size=2)


def test_universe_exact_multiple_of_page_size_stops_normally(monkeypatch):
    """totalCount가 page_size의 정확한 배수면 헛호출 1회(빈 마지막 페이지)가 붙는데,
    그게 페이지 상한 오판으로 실패하면 안 된다."""
    rows = [api_item(i) for i in range(4)]

    def respond(params):
        page, size = int(params["pageNo"]), int(params["numOfRows"])
        chunk = rows[(page - 1) * size: page * size]
        return envelope({"pageNo": page, "numOfRows": size, "totalCount": str(len(rows)), "items": chunk})

    fake = FakeApi(respond)
    monkeypatch.setattr(client, "http_get", fake)
    collected = fetch_mfds.collect_universe(SERVICE_KEY, page_size=2)
    assert [item["ITEM_SEQ"] for item in collected] == [str(i) for i in range(4)]
    assert [params["pageNo"] for _, params in fake.calls] == ["1", "2", "3"]


def test_universe_unbounded_full_pages_raises_page_cap_error(monkeypatch):
    """범위 밖 페이지에서 API가 작은 totalCount를 유지한 채 매 페이지마다 새 ITEM_SEQ를 계속 만들어
    꽉 찬 페이지를 준다면(진전 없음 감지에는 걸리지 않지만 종료도 안 되므로) 페이지 상한으로
    무한 루프를 막아야 한다."""
    def respond(params):
        page, size = int(params["pageNo"]), int(params["numOfRows"])
        chunk = [api_item(f"p{page}-{i}") for i in range(size)]
        return envelope({"pageNo": page, "numOfRows": size, "totalCount": "5", "items": chunk})

    fake = FakeApi(respond)
    monkeypatch.setattr(client, "http_get", fake)
    with pytest.raises(RuntimeError, match="페이지 상한"):
        fetch_mfds.collect_universe(SERVICE_KEY, page_size=2)
    # 무한 루프가 아니라 상한 근처에서 멈췄는지 확인한다.
    assert len(fake.calls) < 100


def test_universe_repeated_page_raises_no_progress_error(monkeypatch):
    """같은 꽉 찬 페이지가 그대로 반복되면(순환) 새 ITEM_SEQ가 늘지 않아 즉시 실패한다."""
    same_chunk = [api_item(1), api_item(2)]

    def respond(params):
        page, size = int(params["pageNo"]), int(params["numOfRows"])
        return envelope({"pageNo": page, "numOfRows": size, "totalCount": "999999", "items": same_chunk})

    fake = FakeApi(respond)
    monkeypatch.setattr(client, "http_get", fake)
    with pytest.raises(RuntimeError, match="진전 없음"):
        fetch_mfds.collect_universe(SERVICE_KEY, page_size=2)
    assert len(fake.calls) == 2


def test_universe_flat_envelope_without_response_wrapper(monkeypatch):
    """실제 DrugPrdtPrmsnInfoService07은 response 래퍼 없이 {header, body}를 반환한다."""
    flat = json.dumps({
        "header": {"resultCode": "00", "resultMsg": "NORMAL SERVICE."},
        "body": {"totalCount": "1", "items": [api_item(8)]},
    }, ensure_ascii=False).encode("utf-8")
    monkeypatch.setattr(client, "http_get", FakeApi(lambda params: flat))
    collected = fetch_mfds.collect_universe(SERVICE_KEY, page_size=100)
    assert [item["ITEM_SEQ"] for item in collected] == ["8"]


def test_skip_without_data_go_key(monkeypatch):
    monkeypatch.delenv("DATA_GO_KEY", raising=False)

    def bomb(url, params=None, retries=3):
        raise AssertionError("API를 호출하면 안 됩니다")

    monkeypatch.setattr(client, "http_get", bomb)
    buffer = io.StringIO()
    with contextlib.redirect_stdout(buffer):
        code = mfds_cli.main([])
    assert code == 0
    lines = [line for line in buffer.getvalue().splitlines() if line.strip()]
    assert len(lines) == 1
    assert "DATA_GO_KEY" in lines[0]


@pytest.mark.parametrize("value", ["202601", "20260230", "99991231"])
def test_changes_since_validation_precedes_missing_key(monkeypatch, value):
    monkeypatch.delenv("DATA_GO_KEY", raising=False)
    with pytest.raises(SystemExit) as exc:
        mfds_cli.main(["--changes-since", value])
    assert exc.value.code == 2


def test_valid_changes_since_still_skips_without_key(monkeypatch):
    monkeypatch.delenv("DATA_GO_KEY", raising=False)
    buffer = io.StringIO()
    with contextlib.redirect_stdout(buffer):
        assert mfds_cli.main(["--changes-since", "20000101"]) == 0
    assert "DATA_GO_KEY" in buffer.getvalue()


def test_main_persists_items_without_service_key(monkeypatch, tmp_path):
    """--full은 전량 열거(검색어 없는 질의)로 받은 품목을 매칭 필터 없이 전부 저장한다."""
    monkeypatch.setenv("DATA_GO_KEY", SERVICE_KEY)
    monkeypatch.setattr(fetch_mfds, "NORMALIZED_DIR", write_normalized(
        tmp_path / "normalized", ["Clonazepam 경구제 (품명: 리보트릴정 등)"],
    ))
    monkeypatch.setattr(fetch_mfds, "ITEMS_DIR", tmp_path / "items")
    fake = FakeApi(lambda params: envelope({"totalCount": "2", "items": [api_item(21), api_item(22)]}))
    monkeypatch.setattr(client, "http_get", fake)
    buffer = io.StringIO()
    with contextlib.redirect_stdout(buffer):
        assert mfds_cli.main(["--full"]) == 0
    assert fake.calls and fake.calls[0][1]["serviceKey"] == SERVICE_KEY
    assert "main_item_ingr" not in fake.calls[0][1]
    assert "item_name" not in fake.calls[0][1]
    files = sorted((tmp_path / "items").glob("*.json"))
    assert [path.name for path in files] == ["21.json", "22.json"]
    for path in files:
        content = path.read_text(encoding="utf-8")
        assert SERVICE_KEY not in content
        document = json.loads(content)
        assert document["schema_version"] == 1
        assert len(document["revisions"]) == 1
    assert "수집 항목=2건" in buffer.getvalue()
    assert "신규 개정=2건" in buffer.getvalue()
    assert "변동 없음=0건" in buffer.getvalue()
    sync = json.loads(mfds_cli.SYNC_PATH.read_text(encoding="utf-8"))
    assert sync["last_full_run"]
    assert "seen_heads" not in sync


def test_full_saves_universe_without_notice_matching(monkeypatch, tmp_path):
    """--full은 mfds_match 필터가 사라졌다: 고시 제목과 전혀 연결되지 않는 성분도 그대로 저장된다
    (슈글렛정 사례: ipragliflozin이 고시 제목이 아니라 본문에만 등장해 검색어가 안 만들어지던 문제)."""
    monkeypatch.setenv("DATA_GO_KEY", SERVICE_KEY)
    # 고시 제목을 따로 깔지 않는다 — main()은 더 이상 NORMALIZED_DIR를 읽지 않으므로
    # 이 품목을 가리킬 검색어가 아예 없는 상태 그대로 전량 열거만으로 저장돼야 한다.
    monkeypatch.setattr(fetch_mfds, "ITEMS_DIR", tmp_path / "items")
    universe = [api_item(51, ITEM_NAME="슈글렛정", MAIN_INGR_ENG="Ipragliflozin")]
    fake = FakeApi(lambda params: envelope({"totalCount": "1", "items": universe}))
    monkeypatch.setattr(client, "http_get", fake)
    with contextlib.redirect_stdout(io.StringIO()):
        assert mfds_cli.main(["--full", "--skip-history"]) == 0
    assert [path.stem for path in sorted((tmp_path / "items").glob("*.json"))] == ["51"]


def test_main_respects_max_items(monkeypatch, tmp_path):
    monkeypatch.setenv("DATA_GO_KEY", SERVICE_KEY)
    monkeypatch.setattr(fetch_mfds, "NORMALIZED_DIR", write_normalized(tmp_path / "normalized", ["Clonazepam 경구제"]))
    monkeypatch.setattr(fetch_mfds, "ITEMS_DIR", tmp_path / "items")
    fake = FakeApi(lambda params: envelope({"totalCount": "2", "items": [api_item(31), api_item(32)]}))
    monkeypatch.setattr(client, "http_get", fake)
    with contextlib.redirect_stdout(io.StringIO()):
        assert mfds_cli.main(["--full", "--max-items", "1"]) == 0
    assert [path.name for path in sorted((tmp_path / "items").glob("*.json"))] == ["31.json"]


def test_api_error_fails_closed_with_redacted_message(monkeypatch):
    monkeypatch.setenv("DATA_GO_KEY", SERVICE_KEY)

    def respond(params):
        return json.dumps({"response": {"header": {
            "resultCode": "30",
            "resultMsg": f"SERVICE KEY IS INVALID {SERVICE_KEY}",
        }}}, ensure_ascii=False).encode("utf-8")

    monkeypatch.setattr(client, "http_get", FakeApi(respond))
    with pytest.raises(RuntimeError) as excinfo:
        fetch_mfds.fetch_page(SERVICE_KEY, {"main_item_ingr": "Clonazepam"}, 1, 100)
    assert SERVICE_KEY not in str(excinfo.value)
    assert "[REDACTED]" in str(excinfo.value)


def test_non_json_response_fails_closed_with_redacted_message(monkeypatch):
    monkeypatch.setenv("DATA_GO_KEY", SERVICE_KEY)
    monkeypatch.setattr(client, "http_get",
        lambda url, params=None, retries=3: f"<html>error {SERVICE_KEY}</html>".encode("utf-8"),
    )
    with pytest.raises(RuntimeError) as excinfo:
        fetch_mfds.fetch_page(SERVICE_KEY, {"main_item_ingr": "Clonazepam"}, 1, 100)
    assert SERVICE_KEY not in str(excinfo.value)


def test_full_no_longer_reports_notice_match_failures(monkeypatch, tmp_path, capsys):
    """mfds_match 필터가 없어졌으므로 고시 연결 없는 성분도 그대로 저장되고, 요약에 더 이상 "매칭 실패"가 나오지 않는다."""
    monkeypatch.setenv("DATA_GO_KEY", SERVICE_KEY)
    monkeypatch.setattr(fetch_mfds, "NORMALIZED_DIR", write_normalized(
        tmp_path / "normalized",
        ["Alpha 경구제", "Beta 경구제", "Gamma 경구제"],
    ))
    items = tmp_path / "items"
    monkeypatch.setattr(fetch_mfds, "ITEMS_DIR", items)
    universe = [
        api_item(71, MAIN_INGR_ENG="Alpha"),
        api_item(72, MAIN_INGR_ENG="Gamma"),
        api_item(73, MAIN_INGR_ENG="Delta"),  # 고시 제목 어느 검색어와도 연결되지 않지만 이제 저장된다.
    ]

    def respond(url, params=None, retries=3):
        return envelope({"totalCount": str(len(universe)), "items": universe})

    monkeypatch.setattr(client, "http_get", respond)
    assert mfds_cli.main(["--full", "--skip-history"]) == 0

    out = capsys.readouterr().out
    assert "매칭 실패" not in out
    assert sorted(p.stem for p in items.glob("*.json")) == ["71", "72", "73"]


def test_full_enumeration_api_failure_exits_nonzero(monkeypatch, tmp_path):
    """전량 열거 자체가 실패하면 조용한 빈 수집을 막기 위해 크게 실패한다."""
    monkeypatch.setenv("DATA_GO_KEY", SERVICE_KEY)
    monkeypatch.setattr(fetch_mfds, "NORMALIZED_DIR", write_normalized(
        tmp_path / "normalized", ["Alpha 경구제"],
    ))
    monkeypatch.setattr(fetch_mfds, "ITEMS_DIR", tmp_path / "items")

    def respond(url, params=None, retries=3):
        raise RuntimeError("MFDS API 오류: 코드=01, 메시지=System Error!!")

    monkeypatch.setattr(client, "http_get", respond)
    with contextlib.redirect_stdout(io.StringIO()):
        assert mfds_cli.main(["--full", "--skip-history"]) == 1


def test_incremental_mode_uses_change_feed(monkeypatch, tmp_path, capsys):
    """동기화 상태가 있으면 전량 열거 대신 변경분 질의로 갱신하고, 변경분은 고시 연결과 상관없이 전부 저장한다."""
    real_executor = fetch_mfds.ThreadPoolExecutor
    worker_counts = []

    def recording_executor(*args, **kwargs):
        worker_counts.append(kwargs.get("max_workers"))
        return real_executor(*args, **kwargs)

    monkeypatch.setattr(fetch_mfds, "ThreadPoolExecutor", recording_executor)
    monkeypatch.setattr(fetch_mfds, "today_kst", lambda: "20200131")
    monkeypatch.setenv("DATA_GO_KEY", SERVICE_KEY)
    monkeypatch.setattr(fetch_mfds, "NORMALIZED_DIR", write_normalized(
        tmp_path / "normalized", ["Clonazepam 경구제"],
    ))
    items = tmp_path / "items"
    items.mkdir()
    monkeypatch.setattr(fetch_mfds, "ITEMS_DIR", items)
    # 기존 저장 품목(클로나제팔)과 동기화 상태를 준비한다
    fetch_mfds.merge_item(
        api_item(61, MAIN_INGR_ENG="Clonazepam"), items, "2026-08-01T00:00:00Z",
    )
    save_sync("20260820", None)

    changed_rows = [
        api_item(61, ee="<p>개정된 적응증</p>", MAIN_INGR_ENG="Clonazepam"),  # 기존 품목의 갱신
        api_item(62, ITEM_NAME="새클로정", MAIN_INGR_ENG="Clonazepam Hydrochloride"),   # 신규
        api_item(63, ITEM_NAME="무관정", MAIN_INGR_ENG="Metformin Hydrochloride"),     # 고시와 무관해도 이제 저장된다
    ]

    def respond(url, params=None, retries=3):
        params = params or {}
        if url == fetch_mfds.HISTORY_URL:
            raise RuntimeError("이번 테스트는 이력 없음")
        if "start_change_date" in params:
            assert params["start_change_date"] == "20200101"
            return envelope({"totalCount": str(len(changed_rows)), "items": changed_rows})
        return envelope({"totalCount": "0"})

    monkeypatch.setattr(client, "http_get", respond)
    assert mfds_cli.main([
        "--skip-history", "--incremental-workers", "2", "--changes-since", "20200101",
    ]) == 0

    assert worker_counts == [2]
    assert sorted(p.stem for p in items.glob("*.json")) == ["61", "62", "63"]
    updated = json.loads((items / "61.json").read_text(encoding="utf-8"))
    assert updated["revisions"][0]["ee_text"] == "개정된 적응증"
    sync = json.loads(mfds_cli.SYNC_PATH.read_text(encoding="utf-8"))
    assert sync["last_change_date"] == "20260820"
    assert "변동 없음=0건" in capsys.readouterr().out


def test_incremental_change_feed_failure_exits_nonzero(monkeypatch, tmp_path):
    monkeypatch.setenv("DATA_GO_KEY", SERVICE_KEY)
    monkeypatch.setattr(fetch_mfds, "NORMALIZED_DIR", write_normalized(
        tmp_path / "normalized", ["Clonazepam 경구제"],
    ))
    items = tmp_path / "items"
    items.mkdir()
    monkeypatch.setattr(fetch_mfds, "ITEMS_DIR", items)
    fetch_mfds.merge_item(api_item(61), items, "2026-08-01T00:00:00Z")
    save_sync("20260820", None)

    def respond(url, params=None, retries=3):
        if "start_change_date" in (params or {}):
            raise RuntimeError("MFDS API 오류: 코드=01, 메시지=System Error!!")
        return envelope({"totalCount": "0"})

    monkeypatch.setattr(client, "http_get", respond)
    import contextlib, io
    with contextlib.redirect_stdout(io.StringIO()):
        assert mfds_cli.main(["--skip-history"]) == 1


def test_change_feed_saves_all_rows_without_notice_matching(monkeypatch, tmp_path):
    """평일 증분도 고시 검색어와 연결되는지와 무관하게 변경분 전부를 저장한다(mfds_match 필터 제거)."""
    monkeypatch.setattr(fetch_mfds, "today_kst", lambda: "20260901")
    monkeypatch.setenv("DATA_GO_KEY", SERVICE_KEY)
    monkeypatch.setattr(fetch_mfds, "NORMALIZED_DIR", write_normalized(tmp_path / "normalized", ["Alpha 경구제"]))
    items = tmp_path / "items"
    items.mkdir()
    monkeypatch.setattr(fetch_mfds, "ITEMS_DIR", items)
    fetch_mfds.merge_item(api_item(1, MAIN_INGR_ENG="Alpha"), items, "2026-08-01T00:00:00Z")
    save_sync("20260820", None)
    changed_rows = [
        api_item(3, MAIN_INGR_ENG="Alpha Hydrochloride"),   # 기존 검색어와 연결됨
        api_item(4, MAIN_INGR_ENG="Gamma"),                 # 연결 없는 성분이어도 이제 함께 저장된다
    ]

    def respond(url, params=None, retries=3):
        params = params or {}
        if "start_change_date" in params:
            return envelope({"totalCount": str(len(changed_rows)), "items": changed_rows})
        return envelope({"totalCount": "0"})

    monkeypatch.setattr(client, "http_get", respond)
    with contextlib.redirect_stdout(io.StringIO()):
        assert mfds_cli.main(["--skip-history"]) == 0
    assert sorted(p.stem for p in items.glob("*.json")) == ["1", "3", "4"]


def test_incremental_run_writes_no_cautions_file(monkeypatch, tmp_path):
    monkeypatch.setattr(fetch_mfds, "today_kst", lambda: "20261003")
    monkeypatch.setenv("DATA_GO_KEY", SERVICE_KEY)
    items = tmp_path / "items"
    items.mkdir()
    monkeypatch.setattr(fetch_mfds, "ITEMS_DIR", items)
    fetch_mfds.merge_item(api_item(1), items, "2026-09-01T00:00:00Z")
    save_sync("20261001", None)
    monkeypatch.setattr(client, "http_get", FakeApi(lambda params: envelope({"totalCount": "0"})))
    with contextlib.redirect_stdout(io.StringIO()):
        assert mfds_cli.main(["--skip-history"]) == 0
    assert not fetch_mfds.CAUTIONS_PATH.exists()


def test_incremental_counts_distinct_sequences_across_overlapping_pages(monkeypatch):
    pages = [[api_item(1), api_item(2)], [api_item(2), api_item(3)], [api_item(4)]]
    monkeypatch.setattr(client, "http_get", FakeApi(
        lambda params: envelope({"totalCount": "4", "items": pages[int(params["pageNo"]) - 1]}),
    ))

    rows = fetch_mfds.collect_changed(SERVICE_KEY, "20261203", "20261204", 2)

    assert [row["ITEM_SEQ"] for row in rows] == ["1", "2", "3", "4"]


@pytest.mark.parametrize("spec", [fetch_mfds.EE, fetch_mfds.UD], ids=["efficacy", "usage"])
@pytest.mark.parametrize("same_second", [False, True], ids=["later-completion", "all-same-second"])
def test_legacy_reactivation_retries_history_when_first_observations_tie(tmp_path, spec, same_second):
    first = "2026-12-04T00:00:00Z"
    completed = first if same_second else "2026-12-04T00:00:01Z"
    reactivated = first if same_second else "2026-12-04T00:00:02Z"
    doc_id_field = f"{spec.doc_type}_DOC_ID"
    doc_data_field = f"{spec.doc_type}_DOC_DATA"
    original = api_item(1, **{doc_id_field: "A", doc_data_field: "A"})
    replacement = {**original, doc_id_field: "B", doc_data_field: "B"}
    fetch_mfds.merge_item_docs(original, tmp_path, first)
    fetch_mfds.merge_item_docs(replacement, tmp_path, first)
    fetch_mfds.merge_history("1", [], tmp_path, completed, spec)
    fetch_mfds.merge_item_docs(original, tmp_path, reactivated)
    path = tmp_path / "1.json"
    legacy = json.loads(path.read_bytes())
    assert [revision["first_observed_at"] for revision in legacy[spec.revisions]] == [first, first]
    assert legacy[spec.revisions][0]["last_observed_at"] == reactivated
    assert spec.history_revision not in legacy
    legacy[spec.fetched_at] = completed
    path.write_text(json.dumps(legacy), encoding="utf-8")

    assert fetch_mfds.history_pending("1", tmp_path, spec)
    fetch_mfds.merge_history("1", [], tmp_path, reactivated, spec)
    linked = json.loads(path.read_bytes())
    assert linked[spec.history_revision] == [linked[spec.revisions][0]["content_sha256"], "A"]
    assert not fetch_mfds.history_pending("1", tmp_path, spec)


def test_history_migration_keeps_current_with_changed_hash(tmp_path):
    observed = "2026-12-03T00:00:00Z"
    fetch_mfds.merge_item(api_item(61, "A"), tmp_path, observed)
    path = tmp_path / "61.json"
    item = json.loads(path.read_bytes())
    del item["revisions"][0]["normalizer_version"]
    path.write_text(json.dumps(item), encoding="utf-8")
    official = fetch_mfds.parse_history(history_page(
        history_link("EE-61", "2026-01-01", "B"),
        history_link("older", "2026-01-02", "C"),
    ), "61", observed)

    assert fetch_mfds.merge_history("61", official, tmp_path, observed) == 1
    assert [revision["ee_doc_id"] for revision in json.loads(path.read_bytes())["revisions"]] == ["EE-61", "older"]


def test_full_sweep_logs_elapsed_time_for_each_phase(monkeypatch, tmp_path, capsys):
    monkeypatch.setenv("DATA_GO_KEY", SERVICE_KEY)
    monkeypatch.setattr(fetch_mfds, "ITEMS_DIR", tmp_path / "items")
    monkeypatch.setattr(fetch_mfds, "collect_universe", lambda service_key: [api_item(61)])
    ticks = iter([0, 1.5, 4, 10, 11, 14])
    monkeypatch.setattr(fetch_mfds, "perf_counter", lambda: next(ticks), raising=False)

    assert mfds_cli.main(["--full", "--skip-history"]) == 0

    output = capsys.readouterr().out
    assert "전량 열거 소요 시간 1.50초" in output
    assert "품목 처리 소요 시간 6.00초" in output
    assert "이력 백필 소요 시간 3.00초" in output


def test_full_sweep_preserves_current_data_and_retries_deferred_history(monkeypatch, tmp_path):
    monkeypatch.setenv("DATA_GO_KEY", SERVICE_KEY)
    items = tmp_path / "items"
    monkeypatch.setattr(fetch_mfds, "ITEMS_DIR", items)
    rows = [api_item(i, UD_DOC_ID=f"UD-{i}", UD_DOC_DATA="용법") for i in (61, 62)]
    monkeypatch.setattr(fetch_mfds, "collect_universe", lambda service_key: rows)
    monkeypatch.setattr(fetch_mfds, "collect_changed", lambda *args: [])
    tick = 0
    calls = []

    def history(seq, observed_at, spec):
        nonlocal tick
        assert len(list(items.glob("*.json"))) == len(rows)
        calls.append((seq, spec.doc_type))
        tick += fetch_mfds.FULL_HISTORY_SECONDS_PER_TYPE
        return []

    monkeypatch.setattr(fetch_mfds, "fetch_history", history)
    monkeypatch.setattr(fetch_mfds, "perf_counter", lambda: tick)
    assert mfds_cli.main(["--full"]) == 0
    assert calls == [("61", "EE"), ("61", "UD")]
    assert len(fetch_mfds.CAUTIONS_PATH.read_text().splitlines()) == len(rows)
    assert json.loads(mfds_cli.SYNC_PATH.read_text())["last_full_run"]

    assert mfds_cli.main([]) == 0
    assert calls == [("61", "EE"), ("61", "UD"), ("62", "EE"), ("62", "UD")]
