import fcntl
import os
import shutil
import tempfile
from collections.abc import Callable
from pathlib import Path
from typing import TypeVar


BuildResult = TypeVar("BuildResult")


def recover_output(public: Path) -> None:
    backups = sorted(public.parent.glob(f".{public.name}-*/previous"))
    if public.is_symlink() or public.is_file():
        return
    if public.is_dir():
        for backup in backups:
            shutil.rmtree(backup.parent)
        return
    if len(backups) > 1:
        raise RuntimeError(f"복구할 게시물 백업이 여러 개입니다: {', '.join(map(str, backups))}")
    if backups:
        backup = backups[0]
        backup.rename(public)
        shutil.rmtree(backup.parent)


def publish_output(public: Path, prepare: Callable[[Path], BuildResult],
                   finalize: Callable[[BuildResult], None], *, replace_output: bool) -> BuildResult:
    parent_fd = os.open(public.parent, os.O_RDONLY)
    try:
        fcntl.flock(parent_fd, fcntl.LOCK_EX)
        if replace_output:
            recover_output(public)
        if public.is_symlink() or (public.exists() and (not replace_output or not public.is_dir())):
            raise FileExistsError(f"출력 디렉터리를 바꿀 수 없습니다: {public}")
        staging = Path(tempfile.mkdtemp(prefix=f".{public.name}-", dir=public.parent))
        staged = staging / "site"
        previous = staging / "previous"
        published = False
        try:
            result = prepare(staged)
            try:
                if public.exists():
                    public.rename(previous)
                staged.rename(public)
                finalize(result)
                published = True
            except BaseException as error:
                try:
                    if not staged.exists():
                        public.rename(staged)
                    if previous.exists():
                        previous.rename(public)
                except BaseException as restore_error:
                    raise RuntimeError(f"게시 실패: {error}. 백업 복원 실패: {restore_error}. 백업: {previous}") from error
                raise
        finally:
            if published or not previous.exists():
                shutil.rmtree(staging)
    finally:
        os.close(parent_fd)
    return result
