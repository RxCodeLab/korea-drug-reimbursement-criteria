import argparse
import json
import os
import re
import shutil
import subprocess
import tempfile
from datetime import datetime
from pathlib import Path
from urllib.parse import quote, quote_plus, unquote
from zipfile import ZIP_DEFLATED, BadZipFile, ZipFile

from drug_criteria.infra.common import validate_credential_fields
from drug_criteria.storage.mfds import read_mfds_cautions, read_mfds_item
from drug_criteria.storage.mfds_state import validate_history_queue


CAUTIONS = "data/cautions/cautions.jsonl"
SYNC = "data/mfds/sync.json"
BACKFILL = "data/mfds/backfill.json"
QUEUE = "data/mfds/history-queue.json"
STATE_PATHS = (SYNC, BACKFILL, QUEUE)
ITEM_PATH = re.compile(r"data/mfds/items/[0-9]+\.json")
MAX_CHECKPOINT_BYTES = 1024 ** 3


def secret_forms():
    keys = [os.environ.get(name, "") for name in ("DATA_GO_KEY", "LAW_OC")]
    decoded = {form for value in keys if value for form in (value, unquote(value))}
    return {form.encode() for value in decoded for form in (value, quote(value, safe=""), quote_plus(value))}


def allowed(name):
    return name in (*STATE_PATHS, CAUTIONS) or bool(ITEM_PATH.fullmatch(name))


def validate(root, name, secrets):
    path = root / name
    if not path.is_file() or path.is_symlink() or not path.resolve().is_relative_to(root.resolve()):
        raise ValueError
    payload = path.read_bytes()
    if any(value in payload for value in secrets):
        raise ValueError
    if name == CAUTIONS:
        for _ in read_mfds_cautions(path):
            pass
    elif ITEM_PATH.fullmatch(name):
        read_mfds_item(path)
    else:
        state = validate_credential_fields(json.loads(payload))
        if name == QUEUE:
            validate_history_queue(state)
        elif name == SYNC and set(state) == {"last_change_date", "last_full_run"}:
            datetime.strptime(state["last_change_date"], "%Y%m%d")
            if state["last_full_run"] is not None:
                datetime.strptime(state["last_full_run"], "%Y-%m-%dT%H:%M:%SZ")
        elif name == BACKFILL and set(state) == {"start_date", "next_date", "end_date"}:
            start, cursor, end = (datetime.strptime(state[key], "%Y%m%d")
                                  for key in ("start_date", "next_date", "end_date"))
            if not start <= cursor or not start <= end or (cursor - end).days > 1:
                raise ValueError
        else:
            raise ValueError


def save(archive):
    git_paths = [
        subprocess.check_output(["git", "diff", "--name-only", "--no-renames", "-z", "HEAD", "--", "data/mfds"]),
        subprocess.check_output(["git", "ls-files", "--others", "--exclude-standard", "-z", "--", "data/mfds"]),
    ]
    names = {os.fsdecode(name) for paths in git_paths for name in paths.split(b"\0") if name}
    if Path(CAUTIONS).exists():
        names.add(CAUTIONS)
    paths = sorted(name for name in names if allowed(name) and Path(name).exists())
    if not paths:
        return
    secrets = secret_forms()
    if sum(Path(name).stat().st_size for name in paths) > MAX_CHECKPOINT_BYTES:
        raise ValueError
    with ZipFile(archive, "w", compression=ZIP_DEFLATED, compresslevel=3) as output:
        for name in paths:
            validate(Path.cwd(), name, secrets)
            output.write(name)


def restore(archive):
    if not archive.is_file():
        return
    secrets = secret_forms()
    with tempfile.TemporaryDirectory(dir=Path("data")) as staging:
        root = Path(staging)
        try:
            with ZipFile(archive) as source:
                members = source.infolist()
                names = [entry.filename for entry in members]
                if (len(set(names)) != len(names) or any(not allowed(name) for name in names)
                        or sum(entry.file_size for entry in members) > MAX_CHECKPOINT_BYTES):
                    raise ValueError
                for entry in members:
                    path = root / entry.filename
                    path.parent.mkdir(parents=True, exist_ok=True)
                    with source.open(entry) as incoming, path.open("xb") as output:
                        shutil.copyfileobj(incoming, output)
                    validate(root, entry.filename, secrets)
        except (BadZipFile, EOFError, KeyError, OSError, RuntimeError, TypeError, ValueError):
            print("식약처 수집 체크포인트 검증 실패. 기존 자료에서 다시 수집합니다.")
            return
        for name in sorted(names, key=lambda name: name in STATE_PATHS):
            path = Path(name)
            path.parent.mkdir(parents=True, exist_ok=True)
            if not path.parent.resolve().is_relative_to(Path.cwd()):
                raise OSError("식약처 수집 체크포인트 경로가 올바르지 않습니다")
            os.replace(root / name, path)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("mode", choices=("save", "restore"))
    parser.add_argument("archive", type=Path)
    args = parser.parse_args()
    if args.mode == "restore":
        restore(args.archive)
        return
    args.archive.unlink(missing_ok=True)
    try:
        save(args.archive)
    except (OSError, KeyError, TypeError, ValueError, subprocess.SubprocessError):
        args.archive.unlink(missing_ok=True)
        raise SystemExit("식약처 수집 체크포인트를 검증하거나 저장할 수 없습니다") from None


if __name__ == "__main__":
    main()
