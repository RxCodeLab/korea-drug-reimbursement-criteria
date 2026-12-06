import hashlib

import pytest

from drug_criteria.cli import fetch_qa_sources as qa
from drug_criteria.infra.common import TransportError

PAYLOAD = b"reviewed supplement"


def record():
    return {"size": len(PAYLOAD), "sha256": hashlib.sha256(PAYLOAD).hexdigest(), "format": "pdf"}


ROW = {"ordinal": 1, "source_url": "https://www.mohw.go.kr/board.es?act=download", "original_name": "보충.pdf"}


@pytest.fixture
def fake_io(monkeypatch, tmp_path):
    calls = []

    def payload_check(path, fmt):
        data = path.read_bytes()
        return len(data), hashlib.sha256(data).hexdigest()

    def download(folder, ordinal, url, name, outcomes=calls):
        outcome = outcomes.pop(0) if outcomes else PAYLOAD
        if isinstance(outcome, Exception):
            raise outcome
        path = folder / ".download-test.tmp"
        path.write_bytes(outcome)
        return {}, path

    monkeypatch.setattr(qa, "validate_payload", payload_check)
    monkeypatch.setattr(qa, "download_attachment", download)
    folder = tmp_path / "raw"
    folder.mkdir()
    return folder, tmp_path / "cache", calls


@pytest.mark.parametrize("offline", [False, True])
def test_verified_cache_copy_is_used_without_downloading(fake_io, offline):
    folder, cache, calls = fake_io
    cache.mkdir()
    (cache / f"{record()['sha256']}.pdf").write_bytes(PAYLOAD)
    calls.append(AssertionError("download must not run"))
    assert qa._reviewed_payload(folder, ROW, record(), cache, offline=offline) == PAYLOAD
    assert len(calls) == 1


@pytest.mark.parametrize("invalid", [False, True])
def test_offline_restore_fails_closed_for_missing_or_invalid_cache(fake_io, invalid):
    folder, cache, calls = fake_io
    cached = cache / f"{record()['sha256']}.pdf"
    if invalid:
        cache.mkdir()
        cached.write_bytes(b"tampered")
    calls.append(AssertionError("download must not run"))
    with pytest.raises(ValueError, match="보충 첨부 캐시"):
        qa._reviewed_payload(folder, ROW, record(), cache, offline=True)
    assert len(calls) == 1
    assert cached.exists() == invalid


def test_mismatched_cache_copy_is_replaced_by_verified_download(fake_io):
    folder, cache, _ = fake_io
    cache.mkdir()
    stale = cache / f"{record()['sha256']}.pdf"
    stale.write_bytes(b"tampered")
    assert qa._reviewed_payload(folder, ROW, record(), cache) == PAYLOAD
    assert stale.read_bytes() == PAYLOAD
    assert not list(folder.iterdir())


def test_transport_failures_wait_then_retry_and_fill_the_cache(fake_io):
    folder, cache, calls = fake_io
    calls.extend([TransportError("GET 요청 실패", "응답 시간 초과")] * 2)
    waits = []
    assert qa._reviewed_payload(folder, ROW, record(), cache, wait=waits.append) == PAYLOAD
    assert waits == [qa.RESTORE_WAIT_SECONDS, 2 * qa.RESTORE_WAIT_SECONDS]
    assert (cache / f"{record()['sha256']}.pdf").read_bytes() == PAYLOAD


def test_persistent_transport_failure_and_wrong_content_stop_the_restore(fake_io):
    folder, cache, calls = fake_io
    calls.extend([TransportError("GET 요청 실패", "응답 시간 초과")] * qa.RESTORE_ROUNDS)
    with pytest.raises(TransportError):
        qa._reviewed_payload(folder, ROW, record(), cache, wait=lambda _: None)
    calls.append(b"different body")
    with pytest.raises(ValueError, match="이용 검토 기록"):
        qa._reviewed_payload(folder, ROW, record(), cache, wait=lambda _: None)
    assert not cache.exists() and not list(folder.iterdir())
