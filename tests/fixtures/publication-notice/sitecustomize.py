import os
import sys
from contextvars import ContextVar
from pathlib import Path
from urllib.parse import unquote, urlsplit


FORBIDDEN = tuple(Path("data", name).resolve() for name in ("rules", "embeddings"))
EVENTS = {"open", "os.listdir", "os.scandir", "sqlite3.connect"}
DIRECTORY_FD = ContextVar("directory_fd", default=None)
OPEN = os.open


def fd_path(fd):
    if sys.platform == "darwin":
        import fcntl

        return Path(os.fsdecode(fcntl.fcntl(fd, fcntl.F_GETPATH, bytes(1024)).split(b"\0", 1)[0]))
    return Path(os.readlink(f"/proc/self/fd/{fd}"))


def audit(event, args):
    if event not in EVENTS:
        return
    path = args[0]
    if isinstance(path, int):
        try:
            resolved = fd_path(path).resolve()
        except OSError:
            return
    else:
        value = os.fsdecode(path) if path is not None else "."
        if event == "sqlite3.connect" and value.startswith("file:"):
            value = unquote(urlsplit(value).path)
        relative = Path(value)
        directory_fd = DIRECTORY_FD.get() if event == "open" else None
        if directory_fd is not None and not relative.is_absolute():
            relative = fd_path(directory_fd) / relative
        resolved = relative.resolve()
    if any(resolved.is_relative_to(root) for root in FORBIDDEN):
        os.write(2, f"게시 경로가 로컬 연구 경로에 접근했습니다. {event} {resolved}\n".encode())
        os._exit(90)


def open_with_directory(path, flags, mode=0o777, *, dir_fd=None):
    token = DIRECTORY_FD.set(dir_fd)
    try:
        return OPEN(path, flags, mode, dir_fd=dir_fd)
    finally:
        DIRECTORY_FD.reset(token)


sys.addaudithook(audit)
os.open = open_with_directory

from drug_criteria.storage.hira_snapshot import read_snapshot
from drug_criteria.verify import hira_snapshot

rows, manifest = read_snapshot(Path("data"), required=True)
hira_snapshot.REVIEWED_AS_OF = manifest["as_of"]
hira_snapshot.REVIEWED_MEMBERSHIP = hira_snapshot.membership_claims(rows, manifest)
print("게시 경로 감사 훅을 설치했습니다.", file=sys.stderr)
