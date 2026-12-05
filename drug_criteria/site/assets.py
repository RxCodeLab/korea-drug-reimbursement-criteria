import shutil
from pathlib import Path


ASSETS = Path(__file__).resolve().parent / "assets"
SITE_FILES = Path(__file__).resolve().parent / "static"
OG_IMAGE = "og.png"


def compact_css(name: str) -> str:
    return "".join((ASSETS / name).read_text(encoding="utf-8").splitlines())


def copy_static_files(site_files: Path, *, public: Path) -> None:
    if (ASSETS / OG_IMAGE).is_file():
        shutil.copyfile(ASSETS / OG_IMAGE, public / OG_IMAGE)
    if not site_files.is_dir():
        return
    for source in site_files.rglob("*"):
        if source.is_file() and source.name != "README.txt":
            target = public / source.relative_to(site_files)
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(source, target)


def search_script(*, semantic: bool = False) -> str:
    files = (ASSETS / "search-ui" / "order.txt").read_text(encoding="utf-8").splitlines()
    return "".join((ASSETS / name).read_text(encoding="utf-8") for name in files
                   if semantic or name != "search-ui/semantic.js").strip()
