from drug_criteria.contracts.criterion_text import compact_text


def criterion_wrapper(table, title, class_no, visible_body):
    if not class_no or not table.get("layout") or table["cols"] != 2 or table.get("view", {}).get("inline"):
        return False
    headings = {compact_text(cell["text"]) for cell in table["cells"]}
    if "구분" not in headings or "세부인정기준및방법" not in headings:
        return False
    metadata = compact_text(f"[{class_no}] {title}")
    prose = compact_text(visible_body)
    has_body = False
    for cell in table["cells"]:
        text = compact_text(cell["text"])
        if text in {"", "구분", "세부인정기준및방법"} or text in metadata:
            continue
        offset = 0
        for line in cell["text"].splitlines():
            paragraph = compact_text(line)
            if not paragraph:
                continue
            start = prose.find(paragraph, offset)
            if start < 0:
                return False
            offset = start + len(paragraph)
        has_body = True
    return has_body
