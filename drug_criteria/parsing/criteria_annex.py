from __future__ import annotations

from collections import Counter

from drug_criteria.contracts.criteria_constants import norm_title
from drug_criteria.contracts.text_normalization import normalize_punctuation
from drug_criteria.parsing.annex_boundaries import _existing_annex_text, split_annex, split_blocks
from drug_criteria.parsing.documents import ExtractionError, align_line_cells
from drug_criteria.parsing.outline import heading_path
from drug_criteria.parsing.shared_qa import copy_blocks, plan_blocks
from drug_criteria.parsing.table_placement import entry_views
from drug_criteria.contracts.table_records import view_ranges


_PUBLISHED_IDENTITIES = {
    ("528cc6985d40def09b8f95334ed64ccd0ed7c00895dd457c1b25f84f2289dcf2",
     "[245]budesonide(micronized)2.3mg제제"): "[245]budesonide(micronized)",
    ("2ee882ce05403cf26a8e21653a2a3ae2b732dd54e781bd9aeafe4ff879f2b484",
     "[634]humanimmunoglobuling"): "[634]humanimmunoglobuling주사제",
    ("f4aa9a79cd5df367cb5ab383f09bd5f4af4f1809340a458dbb1201089a923b2e",
     "[339]recombinantbloodcoagulationfactorix-fcfusionproteineftrenonacogα주사제"):
        "[339]recombinantbloodoagulationfactorix-fcfusionproteineftrenonacogα주사제",
    ("b9487adefadfeee13cc8e3f520d0abee55b6907d60c76dd64932d29603ea31ee",
     "[일반원칙]일회용인공누액제sodiumhyaluronate"): "[일반원칙]일회용인공누액제",
}


def _rendered_line_cells(entry, cells):
    if "source_body" not in entry:
        return cells
    source = entry["source_body"]
    origins = [cell for line, cell in zip(source.split("\n"), cells) for _ in range(len(line) + 1)]
    rendered = []
    offset = 0
    for table in view_ranges(entry["tables"]):
        view = table["view"]
        rendered.extend(origins[offset:view["source_start"]])
        rendered.extend([-1] * (view["end"] - view["start"]))
        offset = view["source_end"]
    rendered.extend(origins[offset:])
    positions = []
    offset = 0
    for line in entry["body"].split("\n"):
        matches = set(rendered[offset:offset + max(len(line), 1)])
        positions.append(next(iter(matches)) if len(matches) == 1 else -1)
        offset += len(line) + 1
    return positions


def parse_annex_entries(text: str, attachment: dict, qa_records=(), *, notice="", inspect=False):
    record, ownership, warnings = {}, {}, []
    ownership_positions = {} if inspect else None
    ranges = {} if qa_records else None
    page_ranges = {}
    parsed, sections = split_annex(text, include_matching_title=True, source_ownership=ownership_positions,
                                   source_ranges=ranges)
    replacements = {}
    structural_entries = {(entry["title"], entry["body"]) for entry in [*parsed, *sections]}
    if page_text := getattr(text, "page_text", ""):
        parsed, old_sections = _existing_annex_text(
            parsed, normalize_punctuation(page_text), replacements, page_ranges, margin_lines=text.page_margin_lines,
        )
        for section in sections:
            if not section.get("tables"):
                continue
            previous = next((item for item in old_sections if item["title"] == section["title"]), None)
            if previous is None:
                old_sections.append(section)
            else:
                previous["tables"] = section["tables"]
                replacements[id(section)] = previous
        sections = old_sections
    blocks = [*parsed, *sections]
    if ownership_positions is not None:
        indices = {id(entry): i for i, entry in enumerate(blocks)}

        def source_index(entry):
            return indices.get(id(replacements.get(id(entry), entry)))

        for table_index, (rows, footer, position_owner) in ownership_positions.items():
            ownership[table_index] = (
                {row: source_index(owner) for row, owner in rows.items()},
                {row: {source_index(owner) for owner in owners} for row, owners in footer.items()},
                source_index(position_owner),
            )
    placements = getattr(text, "tables", ())
    if placements:
        attached = {table["index"] for entry in blocks for table in entry.get("tables", ())}
        record["table_count"] = len(placements)
        record["unattached_tables"] = [
            item.table for item in placements if item.table["index"] not in attached
        ]
    if not parsed:
        raise ExtractionError("별지에서 유효한 기준 블록을 찾지 못했습니다")
    ranges = {id(replacements[key]) if key in replacements else key: span for key, span in (ranges or {}).items()}
    plans = plan_blocks(text, blocks, qa_records, ranges, page_ranges, notice, attachment, warnings if inspect else None)
    views = {id(owner): (resolved, paths) for owner, _, _, _, resolved, paths in plans}
    for entry in blocks:
        if tables := entry.get("tables"):
            source_body = entry["body"]
            resolved, paths = views.get(id(entry), (None, None))
            entry["body"], entry["tables"] = entry_views(
                source_body, entry["title"], tables, heading_path, paths=paths, resolved=resolved,
            )
            if entry["body"] != source_body:
                entry["source_body"] = source_body
    if getattr(text, "line_cells", None) is not None:
        record["cell_tables"] = text.cell_tables
        sources = [entry.get("source_body", entry["body"]) for entry in blocks]
        body = "\n".join(sources)
        positioned = list(zip(text.split("\n"), text.line_cells))
        projected = align_line_cells(positioned, body, ordered=True)
        page_projection = None
        if text.page_line_cells is not None:
            pages = list(zip(text.page_text.split("\n"), text.page_line_cells))
            page_projection = align_line_cells(pages, body, ordered=True)
        start = 0
        for entry, source in zip(blocks, sources):
            end = start + source.count("\n") + 1
            positions = projected[start:end]
            if page_projection is not None:
                preferred, fallback = page_projection[start:end], positions
                if (entry["title"], source) in structural_entries:
                    preferred, fallback = fallback, preferred
                elif (span := page_ranges.get(id(entry))) is not None:
                    local = align_line_cells(pages[span[0]:span[1]], source, ordered=True)
                    fallback = [cell if cell != -1 else page for cell, page in zip(positions, preferred)]
                    preferred = local
                positions = [primary if primary != -1 else secondary for primary, secondary in zip(preferred, fallback)]
            entry["line_cells"] = _rendered_line_cells(entry, positions) if source else []
            start = end
    row_counts: Counter[tuple[str, str]] = Counter()
    for block in parsed:
        key = norm_title(block["class_no"], block["title"])
        identity = _PUBLISHED_IDENTITIES.get((attachment["sha256"], key), key)
        block_key = identity, block["action"]
        row_counts[block_key] += 1
        row = row_counts[block_key]
        block.update(attachment_ordinal=attachment["ordinal"], attachment_sha256=attachment["sha256"],
                     block_identity=identity)
        if row > 1:
            block["row_ordinal"] = row
    for number, section in enumerate(sections, 1):
        section.update(action="annex", class_no="", class_header="", attachment_ordinal=attachment["ordinal"],
                       attachment_sha256=attachment["sha256"],
                       block_identity=f"__annex__{attachment['sha256']}__{number}")
    copy_blocks(plans)
    return blocks, record, ownership, warnings
