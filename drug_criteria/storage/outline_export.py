import json
from pathlib import Path
from tempfile import NamedTemporaryFile
from urllib.parse import quote

from drug_criteria.infra.common import DATA, atomic_json
from drug_criteria.parsing.outline import entry_trees, render_markdown
from drug_criteria.parsing.tables import fact_text, llm_view, tables_with_paths


def _entry_markdown(tree):
    metadata = "\n".join(
        f"{key}: {json.dumps(value, ensure_ascii=False)}"
        for key, value in tree["front_matter"].items()
    )
    return f"---\n{metadata}\n---\n\n{render_markdown(tree)}"


def _form_cell_fact(cell):
    row, column = cell["row"] + 1, cell["col"] + 1
    last_row, last_column = row + cell["rowSpan"] - 1, column + cell["colSpan"] - 1
    row_label = str(row) if last_row == row else f"{row}–{last_row}"
    column_label = str(column) if last_column == column else f"{column}–{last_column}"
    return f'행 {row_label}, 열 {column_label}: {fact_text(cell["text"]) or "(빈칸)"}'


def _table_fact_records(document, sequence):
    notice = document["version"]["발령번호"]
    source_url = "https://www.law.go.kr/LSW/admRulLsInfoP.do?admRulSeq=" + quote(str(sequence), safe="")
    for entry in document["entries"]:
        if entry["class_no"]:
            kind = "급여기준"
        elif entry["action"] == "annex":
            kind = "서식"
        else:
            continue
        for table, path in tables_with_paths(entry.get("tables", ())):
            view = table.get("view")
            if not view or view["inline"] or table.get("layout"):
                continue
            title = entry["title"]
            if kind == "서식":
                if view["heading"]:
                    title += f' · {view["heading"]}'
                shape = f'서식표 ({table["rows"]}행 × {table["cols"]}열)'
                cells = [
                    {key: cell[key] for key in ("row", "col", "rowSpan", "colSpan", "isHeader", "text")}
                    for cell in sorted(table["cells"], key=lambda cell: (cell["row"], cell["col"]))
                ]
                content = {"rows": table["rows"], "cols": table["cols"], "cells": cells}
            else:
                title, shape, *facts = llm_view(table, title, view["heading"]).split("\n")
                title = title.removeprefix("[표] ")
                shape = shape.removeprefix("형태: ")
                content = {"facts": facts}
            yield {
                "sequence": sequence,
                "notice_number": notice,
                "source_url": source_url,
                "attachment_ordinal": entry["attachment_ordinal"],
                "attachment_sha256": entry["attachment_sha256"],
                "block_identity": entry["block_identity"],
                "row_ordinal": entry.get("row_ordinal", 1),
                "table_path": list(path),
                "kind": kind,
                "title": title,
                "shape": shape,
                **content,
            }


def _table_fact_markdown(records):
    lines = ["", "## 별도 기준표 및 서식"]
    for record in records:
        root, *children = record["table_path"]
        path = [f'표 {root["table_index"]}']
        path.extend(f'셀 ({child["row"]}, {child["column"]})의 표 {child["table_index"]}' for child in children)
        lines.extend([
            "", f'### {record["title"]} ({record["kind"]})', "",
            f'[고시 {record["notice_number"]}호]({record["source_url"]}) · 첨부 {record["attachment_ordinal"]} · '
            + " → ".join(path),
            "", record["shape"], "",
        ])
        facts = (_form_cell_fact(cell) for cell in record["cells"]) if "cells" in record else record["facts"]
        lines.extend("- " + fact for fact in facts)
    return "\n".join(lines) + "\n"


def export(normalized_dir: Path, output_dir: Path) -> tuple[int, int]:
    document_count = entry_count = 0
    for path in sorted(normalized_dir.glob("*.json")):
        document = json.loads(path.read_text(encoding="utf-8"))
        sequence = document["version"]["행정규칙일련번호"]
        if sequence != path.stem:
            raise ValueError(f"파일명과 행정규칙일련번호가 다릅니다: {path}")
        trees = [tree for _, tree in entry_trees(document)]
        markdown = "\n".join(_entry_markdown(tree) for tree in trees)
        table_facts = list(_table_fact_records(document, sequence))
        if table_facts:
            markdown += _table_fact_markdown(table_facts)
        atomic_json(output_dir / path.name, {"schema_version": 1, "sequence": sequence, "entries": trees,
                                            "table_facts": table_facts})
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
