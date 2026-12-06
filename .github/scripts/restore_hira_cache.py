import gzip
import sys
import tarfile
from pathlib import Path


def restore(archive_path, staging):
    with gzip.open(archive_path, "rb") as payload:
        with tarfile.open(fileobj=payload, mode="r|") as archive:
            names = set()
            for item in archive:
                path = Path(item.name)
                if (not path.is_relative_to("raw_hira") or ".." in path.parts or path in names
                        or not (item.isdir() or item.isfile())
                        or (path == Path("raw_hira") and not item.isdir())):
                    raise ValueError
                names.add(path)
                archive.extract(item, staging, filter="data")
        while payload.read(1024 * 1024):
            pass


try:
    restore(sys.argv[1], sys.argv[2])
except (OSError, ValueError, EOFError, tarfile.TarError):
    raise SystemExit("심평원 캐시 아카이브 검증 실패") from None
