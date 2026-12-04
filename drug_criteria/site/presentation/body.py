import re
from html import escape as html_escape

from drug_criteria.contracts.criteria_constants import KOREAN_MARKERS
from drug_criteria.contracts.table_records import walk_tables
from drug_criteria.site.presentation.criterion import criterion_wrapper
from drug_criteria.site.presentation.tables import body_views, human_view


NOTICE_HEADING = rf"(?:^|(?<=[\r\n]))([ \t]{{0,2}}(?:[{KOREAN_MARKERS}]|[1-9][0-9]?)\.)[ \t]+\S[^\r\n]*"
NOTICE_LINE_BREAK = r"(?:\r\n|\r(?!\n)|\n)"
HIRA_BODY_PARTS = rf"{NOTICE_HEADING}|{NOTICE_LINE_BREAK}(?:[ \t]*{NOTICE_LINE_BREAK})+"
SENTENCE_END = r"(?:[.!?。！？]|함|됨|임|있음|없음|한다|된다|있다|없다)[ \t]*$"


def notice_body_html(body: str, hira: bool, has_sections: bool | None = None) -> tuple[str, bool]:
    matches = list(re.finditer(HIRA_BODY_PARTS if hira else NOTICE_HEADING, body))
    if has_sections is None:
        has_sections = sum(match[1] is not None for match in matches) >= 2
    parts = []
    start = 0
    for match in matches:
        part, marker = match[0], match[1]
        if marker and not hira and not has_sections:
            continue
        styled = marker if marker and hira and re.search(SENTENCE_END, part) else part
        css_class = "notice-heading" if marker else "notice-paragraph-gap"
        parts.append(html_escape(body[start:match.start()]))
        parts.append(f'<span class="{css_class}">{html_escape(styled)}</span>')
        start = match.start() + len(styled)
    parts.append(html_escape(body[start:]))
    return "".join(parts).replace("\r", "&#13;"), has_sections


def table_html(view: dict, anchor: str) -> str:
    rows = view["rows"]
    columns = sum(cell["colSpan"] for cell in rows[0])
    matrix = any(cell["check"] for row in rows for cell in row)
    grouped_matrix = matrix and columns > 2 and rows[0][0]["colSpan"] == 2
    layout = {1: ' data-single', 2: ' data-pair'}.get(columns, '')
    if grouped_matrix:
        layout = ' data-matrix'
    parts = [f'<div class="notice-table" id="{anchor}"{layout}>']
    style = f' style="--drug-columns:{columns - 2}"' if grouped_matrix else ''
    parts.extend([
        f'<div class="table-scroll" tabindex="0" role="region" aria-labelledby="{anchor}-caption">',
        f'<table{style}><caption id="{anchor}-caption"><span>{html_escape(view["caption"])}</span></caption>',
    ])
    if grouped_matrix:
        parts.append(f'<colgroup><col class="table-matrix-group"><col class="table-matrix-row">'
                     f'<col span="{columns - 2}"></colgroup>')
    for tag, rows in (("thead", view["rows"][:view["headers"]]), ("tbody", view["rows"][view["headers"]:])):
        if not rows:
            continue
        parts.append(f"<{tag}>")
        for row in rows:
            parts.append("<tr>")
            for cell in row:
                element = "th" if cell["scope"] else "td"
                attributes = ""
                if cell["scope"]:
                    attributes = f' id="{anchor}-h{cell["header_id"]}"'
                    if cell["scope"] in {"col", "row"}:
                        attributes += f' scope="{cell["scope"]}"'
                elif cell.get("headers"):
                    ids = " ".join(f"{anchor}-h{index}" for index in cell["headers"])
                    attributes = f' headers="{ids}"'
                first = " data-first" if cell["first"] else ""
                check = '<span class="table-check" aria-hidden="true">✓ </span>' if cell["check"] else ""
                parts.append(f'<{element}{attributes}{first} rowspan="{cell["rowSpan"]}" colspan="{cell["colSpan"]}">'
                             f'{check}{html_escape(cell["text"]).replace(chr(13), "&#13;")}</{element}>')
            parts.append("</tr>")
        parts.append(f"</{tag}>")
    parts.append("</table></div></div>")
    return "".join(parts)


def criterion_body_html(record: dict, hira: bool, revision_id: str, visible_title: str = "") -> tuple[str, bool]:
    if not record.get("tables"):
        body, has_sections = notice_body_html(record["body"], hira)
        return f'<pre class="notice-body">\n{body}</pre>', has_sections
    sections = body_views(record["body"], record["tables"], record["title"])
    has_sections = sum(len(re.findall(NOTICE_HEADING, part)) for part in sections if isinstance(part, str)) >= 2
    html = []
    number = 0
    for part in sections:
        if isinstance(part, str):
            if part:
                prose, _ = notice_body_html(part, hira, has_sections)
                html.append(f'<pre class="notice-body">\n{prose}</pre>')
        else:
            number += 1
            html.append(table_html(part, f"{revision_id}-table-{number}"))
    visible_body = "\n".join(
        part if isinstance(part, str) else "\n".join(
            [part["caption"], *(cell["text"] for row in part["rows"] for cell in row)])
        for part in sections
    )
    class_no = record.get("class_no")
    original_tables = []
    omitted_wrapper = False
    for table in walk_tables(record["tables"]):
        if "view" not in table or table["view"]["inline"]:
            continue
        if visible_title and criterion_wrapper(table, visible_title, class_no, visible_body):
            omitted_wrapper = True
        else:
            original_tables.append(human_view(table, record["title"]))
    if omitted_wrapper:
        html.insert(0, f'<p class="meta">구분 [{html_escape(class_no)}] · 세부인정기준 및 방법</p>')
    if original_tables:
        html.append('<details class="table-source"><summary>고시 원문 표</summary>')
        html.extend(table_html(view, f"{revision_id}-table-{index}")
                    for index, view in enumerate(original_tables, number + 1))
        html.append("</details>")
    return f'<div class="notice-content">{"".join(html)}</div>', has_sections
