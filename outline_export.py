import json
from pathlib import Path
from tempfile import NamedTemporaryFile

from common import DATA, atomic_json
from outline import entry_trees, render_markdown


def _entry_markdown(tree):
    metadata = "\n".join(
        f"{key}: {json.dumps(value, ensure_ascii=False)}"
        for key, value in tree["front_matter"].items()
    )
    return f"---\n{metadata}\n---\n\n{render_markdown(tree)}"


def export(normalized_dir: Path, output_dir: Path) -> tuple[int, int]:
    document_count = entry_count = 0
    for path in sorted(normalized_dir.glob("*.json")):
        document = json.loads(path.read_text(encoding="utf-8"))
        sequence = document["version"]["행정규칙일련번호"]
        if sequence != path.stem:
            raise ValueError(f"파일명과 행정규칙일련번호가 다릅니다: {path}")
        trees = [tree for _, tree in entry_trees(document)]
        markdown = "\n".join(_entry_markdown(tree) for tree in trees)
        atomic_json(output_dir / path.name, {"schema_version": 1, "sequence": sequence, "entries": trees})
        output = NamedTemporaryFile(
            "w", encoding="utf-8", dir=output_dir, prefix=".md-", suffix=".tmp", delete=False,
        )
        temporary = Path(output.name)
        try:
            with output:
                output.write(markdown)
            temporary.replace(output_dir / f"{sequence}.md")
        finally:
            temporary.unlink(missing_ok=True)
        document_count += 1
        entry_count += len(trees)
    return document_count, entry_count


def main() -> None:
    documents, entries = export(DATA / "normalized", DATA / "outline")
    print(f"고시 {documents}건, 항목 {entries}건의 JSON·Markdown을 저장했습니다")


if __name__ == "__main__":
    main()
