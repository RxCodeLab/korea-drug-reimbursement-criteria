from drug_criteria.parsing.outline import entry_trees, render_text, walk_nodes


def outline_checks(
    document: dict, *, trees=entry_trees, infos: list[str] | None = None,
) -> tuple[list[str], list[str]]:
    errors, warnings = [], []
    seen = set()
    notice = document["version"]["발령번호"]
    for entry, tree in trees(document):
        label = f"{notice}호 {entry['title']} (첨부 {entry['attachment_ordinal']})"
        if render_text(tree) != entry["body"]:
            errors.append(f"{label} 트리에서 본문을 줄 단위로 복원할 수 없습니다")
        for node in (tree, *walk_nodes(tree)):
            if node["id"] in seen:
                errors.append(f"{label} 트리 노드 ID가 중복됩니다: {node['id']}")
            seen.add(node["id"])
        for key, diagnostics in (("warnings", warnings), ("infos", infos)):
            if diagnostics is None:
                continue
            for diagnostic in tree.get(key, ()):
                reason = ("항목 번호 명시 생략" if diagnostic["type"] == "marker_omission"
                          else "항목 번호 건너뜀")
                diagnostics.append(
                    f"{label} {diagnostic['previous_line']}→{diagnostic['line']}행 "
                    f"{reason} ({diagnostic['type']}): "
                    f"{diagnostic['previous_marker']} → {diagnostic['marker']}"
                )
    return errors, warnings
