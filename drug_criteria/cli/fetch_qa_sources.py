import argparse
import json
import re
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from drug_criteria.contracts.paths import BASE, DATA, RAW
from drug_criteria.infra.attachment_urls import validate_attachment_urls
from drug_criteria.infra.checked_files import write_bytes, write_checked_json
from drug_criteria.infra.common import TransportError, redact_text
from drug_criteria.sources.hira import qa
from drug_criteria.sources.law import mohw
from drug_criteria.sources.law.drug import download_attachment, validate_payload
from drug_criteria.sources.law.renditions import _attachment_path
from drug_criteria.storage.qa_sources import (
    hira_detail_url, load_qa_reviews, qa_attachment, qa_role, standalone_qa_metadata,
    update_qa_pending, with_qa_attachments,
)


def _raw_versions():
    versions = {}
    for path in sorted(RAW.glob("*/meta.json")):
        meta = json.loads(path.read_text(encoding="utf-8"))
        seq = meta["version"]["행정규칙일련번호"]
        if seq in versions:
            raise ValueError(f"고시 일련번호가 중복되었습니다: {seq}")
        versions[seq] = path.parent, meta
    return versions


def _targets(versions, args):
    known = json.loads((DATA / "versions.json").read_text(encoding="utf-8"))
    for version in known:
        seq = version["행정규칙일련번호"]
        if args.notice and version["발령번호"] not in args.notice:
            continue
        if args.new and (DATA / "normalized" / f"{seq}.json").is_file():
            continue
        if seq not in versions or versions[seq][1]["version"] != version:
            raise ValueError(f"법제처 원본과 고시 목록이 일치하지 않습니다: {seq}")
        yield version, versions[seq], None
    if not args.new:
        for seq, (_, meta) in standalone_qa_metadata(RAW, load_qa_reviews(DATA)).items():
            version = meta["version"]
            if not args.notice or version["발령번호"] in args.notice:
                yield version, None, seq.removeprefix("mohw-")


def _review_candidates(result, reviewed):
    candidates = []
    for item in result["attachments"]:
        if qa_role(item["original_name"], "mohw.go.kr") not in {"qa", "transition"}:
            continue
        duplicate_fields = ("law_duplicate_ordinals", "board_duplicate_ordinals")
        info = {field: item.get(field) for field in ("source_url", "original_name", "size", "sha256",
                                                     "body_sha256", "status", *duplicate_fields)}
        duplicate = any(info[field] for field in duplicate_fields)
        same_name = [other["ordinal"] for other in result["attachments"]
                     if other["ordinal"] < item["ordinal"]
                     and Path(other["original_name"]).stem == Path(item["original_name"]).stem]
        candidates.append({
            "sequence": result["version"]["행정규칙일련번호"],
            "notice_number": result["version"]["발령번호"],
            "source_page": result["source_page"],
            "source_ordinal": item["ordinal"],
            **info,
            "same_name_ordinals": same_name,
            "duplicate": True if duplicate else False if info["body_sha256"] and not same_name else None,
            "reviewed": (item["source_url"], info["sha256"]) in reviewed,
        })
    return candidates


def _collect_mohw(args):
    if args.post_id:
        if any(not re.fullmatch(r"[0-9]+", post) for post in args.post_id):
            raise ValueError("복지부 게시물 ID는 숫자로 지정해야 합니다")
        targets = [(None, None, post) for post in dict.fromkeys(args.post_id)]
    else:
        targets = list(_targets(_raw_versions(), args))
    if args.notice:
        missing = set(args.notice) - {version["발령번호"] for version, _, _ in targets}
        if missing:
            raise ValueError(f"약제 고시 계보에 없는 발령번호: {', '.join(sorted(missing))}")
    failed = []
    candidates = []
    reviewed = {(row["source_url"], row["sha256"])
                for rows in load_qa_reviews(DATA).values() for row in rows}
    with ThreadPoolExecutor(max_workers=3 if args.all else 1) as executor:
        jobs = [(f'제{version["발령번호"]}호' if version else f"게시물 {post}",
                 executor.submit(mohw.collect, version, args.output, law=raw, post=post))
                for version, raw, post in targets]
        for label, job in jobs:
            try:
                result = job.result()
                candidates.extend(_review_candidates(result, reviewed))
                number = result["version"]["발령번호"]
                label = f"제{number}호 " if number else ""
                print(f"복지부 {label}게시물 {result['post_id']} 첨부 {len(result['attachments'])}건", flush=True)
            except (OSError, ValueError, RuntimeError) as exc:
                failed.append(label)
                print(f"복지부 {label} · {redact_text(str(exc))}", file=sys.stderr, flush=True)
    args.output.mkdir(parents=True, exist_ok=True)
    write_checked_json(args.output / "qa-review.json", candidates)
    print(f"복지부 확인 {len(targets) - len(failed)}/{len(targets)}건", flush=True)
    if failed:
        raise ValueError(f"복지부 고시 게시물 {len(failed)}건을 확인하지 못했습니다")
    if args.new:
        pending_count = update_qa_pending(DATA, candidates, reviewed)
        print(f"미검토 후보 {pending_count}건", flush=True)


def _collect_hira(args):
    addresses = json.loads(args.sources.read_text(encoding="utf-8"))
    if not isinstance(addresses, list) or not addresses or not all(hira_detail_url(address) for address in addresses):
        raise ValueError("안전한 심평원 상세 주소 목록을 지정해야 합니다")
    failed = []
    with ThreadPoolExecutor(max_workers=3) as executor:
        jobs = [(address, executor.submit(qa.collect, address, args.output)) for address in dict.fromkeys(addresses)]
        for address, job in jobs:
            try:
                result = job.result()
                print(f"심평원 첨부 {len(result['attachments'])}건 · {address}", flush=True)
            except (OSError, ValueError, RuntimeError) as exc:
                failed.append(address)
                print(f"{address} · {redact_text(str(exc))}", file=sys.stderr, flush=True)
    if failed:
        raise ValueError(f"심평원 공식 게시물 {len(failed)}건을 확인하지 못했습니다")


RESTORE_ROUNDS = 3
RESTORE_WAIT_SECONDS = 30


def _verified_payload(path, fmt, expected):
    if validate_payload(path, fmt) != expected:
        raise ValueError("공식 원본이 이용 검토 기록과 일치하지 않습니다")
    payload = path.read_bytes()
    validate_attachment_urls(payload)
    return payload


def _reviewed_payload(folder, row, record, cache, *, offline=False, wait=time.sleep):
    expected = record["size"], record["sha256"]
    cached = cache / f'{record["sha256"]}.{record["format"]}' if cache is not None else None
    if cached is not None and cached.is_file():
        try:
            return _verified_payload(cached, record["format"], expected)
        except (OSError, ValueError):
            if not offline:
                cached.unlink(missing_ok=True)
    if offline:
        raise ValueError("검토한 보충 첨부 캐시가 없거나 검증에 실패했습니다. 예약 또는 수동 수집을 먼저 실행하세요.")
    for attempt in range(RESTORE_ROUNDS):
        try:
            _, temporary = download_attachment(folder, row["ordinal"], row["source_url"], row["original_name"])
            break
        except TransportError as error:
            if attempt + 1 == RESTORE_ROUNDS:
                raise
            print(f"경고: 검토한 보충 첨부 다운로드 재시도 ({error.reason})", file=sys.stderr, flush=True)
            wait(RESTORE_WAIT_SECONDS * (attempt + 1))
    try:
        payload = _verified_payload(temporary, record["format"], expected)
    finally:
        temporary.unlink(missing_ok=True)
    if cached is not None:
        cache.mkdir(parents=True, exist_ok=True)
        write_bytes(cached, payload)
    return payload


def _restore_reviewed(cache=None, *, offline=False):
    reviews = load_qa_reviews(DATA)
    if not reviews:
        return
    versions = _raw_versions()
    standalone = standalone_qa_metadata(RAW, reviews)
    if versions.keys() & standalone.keys():
        raise ValueError("독립 질의응답의 고시 식별자가 중복되었습니다")
    versions.update(standalone)
    for seq, rows in reviews.items():
        if seq not in versions:
            raise ValueError(f"질의응답의 연결 고시가 없습니다: {seq}")
        folder, meta = versions[seq]
        folder.mkdir(parents=True, exist_ok=True)
        with_qa_attachments(meta, reviews)
        original_bodies = {}
        for row in rows:
            record = qa_attachment(row)
            expected = record["size"], record["sha256"]
            target = folder / record["stored_name"]
            try:
                restored = validate_payload(target, record["format"]) == expected
            except (OSError, ValueError):
                restored = False
            if not restored:
                write_bytes(target, _reviewed_payload(folder, row, record, cache, offline=offline))
            body = mohw.body_hash(target, record["format"])
            if not body:
                raise ValueError(f"검토한 보충 첨부의 본문을 확인할 수 없습니다: {seq}")
            for original in meta["attachments"]:
                ordinal = original["ordinal"]
                if ordinal not in original_bodies:
                    original_bodies[ordinal] = mohw.body_hash(_attachment_path(folder, original), original["format"])
                if original_bodies[ordinal] == body:
                    raise ValueError(f"보충 첨부 본문이 법제처 첨부와 중복됩니다: {seq}, 첨부 {ordinal}")


def main():
    parser = argparse.ArgumentParser(prog="python -m drug_criteria.cli.fetch_qa_sources")
    modes = parser.add_subparsers(dest="mode", required=True)
    ministry = modes.add_parser("mohw", help="복지부 고시 게시판 보충 첨부 수집")
    scope = ministry.add_mutually_exclusive_group(required=True)
    scope.add_argument("--new", action="store_true", help="정규화 자료에 없는 개정판")
    scope.add_argument("--post-id", action="append", help="복지부 고시 게시판 게시물 ID 지정")
    scope.add_argument("--notice", action="append", help="발령번호 지정")
    scope.add_argument("--all", action="store_true", help="전체 개정판")
    ministry.add_argument("--output", type=Path, required=True)
    hira = modes.add_parser("hira", help="심평원 자료실·행정해석 원문 대조")
    hira.add_argument("--sources", type=Path, default=DATA / "qa_hira_sources.json")
    hira.add_argument("--output", type=Path, required=True)
    restore = modes.add_parser("restore", help="이용 검토가 끝난 첨부 원본 복원")
    restore.add_argument("--cache", type=Path, help="해시로 검증할 첨부 원본 캐시 디렉터리")
    restore.add_argument("--offline", action="store_true", help="검증된 로컬 원본과 캐시만 사용")
    args = parser.parse_args()
    try:
        if args.mode == "restore":
            _restore_reviewed(args.cache.resolve() if args.cache else None, offline=args.offline)
        else:
            args.output = args.output.resolve()
            if args.output.is_relative_to(BASE):
                raise ValueError("내부 대조 자료의 저장 경로는 저장소 밖에 지정해야 합니다")
            (_collect_mohw if args.mode == "mohw" else _collect_hira)(args)
    except (OSError, RuntimeError, ValueError) as exc:
        raise SystemExit(redact_text(str(exc))) from None


if __name__ == "__main__":
    main()
