import hashlib
import json
import re
from datetime import date, timedelta
from collections import Counter, defaultdict

from drug_criteria.contracts.ledger import ledger_from_json
from drug_criteria.contracts.onc_scope import (
    BASELINE_NOTICE, DISEASE, additions, item_caps, previous_day, resolutions, resolved_ref,
)
from drug_criteria.contracts.onc_titles import (
    item_parts, regimen_field, regimen_head, regimen_title, title_names, title_pieces,
)
from drug_criteria.l1.hira_records import notice_order
from drug_criteria.parsing.documents import PARSER_VERSION as DOCUMENTS_VERSION, extract_document
from drug_criteria.parsing.hira_dates import first_date
from drug_criteria.parsing.hira_onc import comparison_identity, compact, disease_heading, section_name
from drug_criteria.parsing.hira_onc_notices import (
    ANNOTATION, FORMATTING_RULES, LEVEL, PARSER_VERSION, cell_ordinal, cells_signature, clean_value, formatting_key,
    header_label,
    read_notice,
)
from drug_criteria.sources.hira.onc import ledger_renditions
from drug_criteria.storage.l1 import read_json


FEED_ID = "hira:onc:notices"
REGIME = "knhi"
SCHEME = "onc_regimen"
SCOPE_TEXT = "Ⅰ. 항암요법"
ENACTMENT = "2006-1"
RESTATEMENT = "2014-238"
ITEM_NOTICE = re.compile(r"제\s*(\d{4})\s*-\s*(\d+)\s*호")
OPERATIVE = frozenset({"new", "body"})
LEDGER_SCOPE = (
    "HIRA 항암요법 notices (암환자에게 처방·투여하는 약제에 대한 요양급여의 적용기준 및 방법에 관한 세부사항) "
    "by regimen row of 주요 암종별 항암요법. An item enters replay at the earliest notice of an unbroken run of "
    "notices whose operative row prints its text, exactly or after the row-break, field-label, footnote, "
    "reference-mark, quote and punctuation rules recorded per item; earlier dates are not proved. Rows set after the "
    "2025-210 booklet come from the notice ledger. Notices with no attachment on the board: 2012-66, 2013-139; "
    "a run never crosses them, and a first listing ends at the first of them after it. A row split into "
    "numbered alternatives takes each alternative's own listing and deletion history. A notice that reprints an "
    "unchanged regimen text is corroboration, not the wording source."
)


def sha256_bytes(data):
    return hashlib.sha256(data).hexdigest()


def text_digest(text):
    return sha256_bytes(compact(text).encode())


def regimen_key(item_id):
    return {"regime": REGIME, "issuer": "hira", "scheme": SCHEME, "level": "regimen", "value": item_id,
            "scope": SCOPE_TEXT}


def notice_chain(notices):
    ordered = sorted(notices, key=lambda notice: (
        notice["effective_dates"][0] if notice["effective_dates"] else "", notice_order(notice["notice_no"]),
        notice["id"]))
    chain, seen = [], set()
    for notice in ordered:
        if notice["id"] not in seen:
            seen.add(notice["id"])
            chain.append(notice)
    return chain


def checked_file(raw_dir, attachment):
    data = (raw_dir / attachment["file"]).read_bytes()
    if sha256_bytes(data) != attachment["sha256"]:
        raise ValueError(f"항암 공고 첨부 SHA-256이 일치하지 않습니다 ({attachment['file']})")
    return attachment


def notice_text_files(raw_dir, notice):
    chosen = []
    for url in ledger_renditions(notice["attachments"]):
        file = next((item for item in notice["attachments"] if item["url"] == url), None)
        if file is None or not file.get("file") or file.get("format") not in {"hwp", "hwpx", "pdf"}:
            return []
        chosen.append(checked_file(raw_dir, file))
    return chosen


def item_signature(item):
    return cells_signature(item_cells(item))


def item_cells(item):
    text = item["text"]
    for note in item.get("footnotes") or []:
        position = text.find(note["text"])
        if position >= 0:
            text = text[:position]
    lines = text.split("\n")
    while lines and (LEVEL.match(lines[-1]) or not lines[-1].strip()):
        lines.pop()
    headers = {header_label(name) for name in item.get("table_fields", {})} | {"연번"}
    groups, current = [], []
    for line in lines:
        match = re.match(r"^([^:\n]{1,20}):\s?(.*)$", line)
        if match and header_label(match[1]) == "연번" and current:
            groups.append(current)
            current = []
        current.append(line)
    groups.append(current)
    parts = []
    for group in groups:
        fields = []
        for line in group:
            match = re.match(r"^([^:\n]{1,20}):\s?(.*)$", line)
            if match and header_label(match[1]) in headers:
                fields.append([header_label(match[1]), match[2]])
            elif fields:
                fields[-1][1] += "\n" + line
        parts.append(tuple((name, clean_value(value)) for name, value in fields
                           if name not in {"연번", "구연번"} and clean_value(value)))
    return tuple(parts)


def item_regimen(item):
    for header, value in item.get("table_fields", {}).items():
        if header_label(header) == "항암요법" or compact(header) == "항암제병용요법":
            return comparison_identity(ANNOTATION.sub("", value))
    return None


def item_stage(item):
    fields = {header_label(name): value for name, value in item.get("table_fields", {}).items()}
    if "투여단계" in fields:
        return compact(fields["투여단계"])
    for heading in item["path"][3:]:
        if "투여단계" in compact(heading):
            return section_name(heading).split(":", 1)[-1]
    return None


def formatting_needed(left, right):
    if formatting_key(left, frozenset()) == formatting_key(right, frozenset()):
        return []
    rules = set(FORMATTING_RULES)
    for rule in sorted(FORMATTING_RULES):
        if formatting_key(left, rules - {rule}) == formatting_key(right, rules - {rule}):
            rules.discard(rule)
    return sorted(rules)


def compatible(item, row):
    sections = [section_name(heading) for heading in item["path"][3:]]
    return all(any(section == known for known in sections) for section in row.sections)


def family_named(family, text):
    return re.search(r"(?<!비)" + re.escape(family.split("/")[0]), text) is not None


class NoticeCorpus:
    def __init__(self, raw_dir, families):
        self.raw_dir = raw_dir
        self.notices = read_json(raw_dir / "onc.json")
        self.chain = notice_chain(self.notices)
        self.families = families
        self.files, self.readings, self.summaries = {}, {}, defaultdict(str)
        self.extra, self.grids, self.sentences, self.grid_texts = {}, {}, {}, {}
        for notice in self.chain:
            for attachment in notice["attachments"]:
                if attachment["role"] == "amendment" and attachment.get("file") and attachment.get("format") in {"hwp", "hwpx", "pdf"}:
                    checked_file(raw_dir, attachment)
                    self.summaries[notice["id"]] += compact(extract_document(raw_dir / attachment["file"], attachment["format"]))
            chosen = notice_text_files(raw_dir, notice)
            if not chosen:
                continue
            self.files[notice["id"]] = {int(file["ordinal"]): file for file in chosen}
            self.readings[notice["id"]] = read_notice(
                [(raw_dir / file["file"], file["format"], int(file["ordinal"])) for file in chosen], families,
                enactment=notice["notice_no"] == ENACTMENT)
        self.gaps = [index for index, notice in enumerate(self.chain)
                     if not any(file.get("file") for file in notice["attachments"])]

    def attachment_rows(self, notice_id, ordinal):
        if ordinal in self.files.get(notice_id, {}):
            return [row for row in self.readings[notice_id].rows if row.attachment == ordinal]
        if (notice_id, ordinal) not in self.extra:
            notice = next(item for item in self.notices if item["id"] == notice_id)
            file = next(item for item in notice["attachments"] if int(item["ordinal"]) == ordinal)
            checked_file(self.raw_dir, file)
            reading = read_notice([(self.raw_dir / file["file"], file["format"], ordinal)], self.families,
                                  enactment=notice["notice_no"] == ENACTMENT)
            self.extra[notice_id, ordinal] = reading.rows
        return self.extra[notice_id, ordinal]

    def table_rows(self, notice_id, ordinal):
        if (notice_id, ordinal) not in self.grids:
            notice = next(item for item in self.notices if item["id"] == notice_id)
            file = next(item for item in notice["attachments"] if int(item["ordinal"]) == ordinal)
            text = extract_document(self.raw_dir / checked_file(self.raw_dir, file)["file"], file["format"])
            grids, texts = {}, defaultdict(list)
            serials = self.__dict__.setdefault("grid_serials", {})

            def visit(table, path):
                grids[path] = table["rows"]
                columns = {cell["col"] for cell in table["cells"] if compact(cell.get("text") or "") == "연번"}
                for cell in table["cells"]:
                    for row in range(cell["row"], cell["row"] + max(1, cell.get("rowSpan") or 1)):
                        texts[path, row].append(cell.get("text") or "")
                        if cell["col"] in columns and re.fullmatch(r"\d+", compact(cell.get("text") or "")):
                            serials[notice_id, ordinal, path, row] = compact(cell["text"])
                    for child in cell.get("nested", []):
                        visit(child, f"{path}/{cell_ordinal(child)}/{child['index']}")

            for item in getattr(text, "tables", ()):
                visit(item.table, f"table-{item.table['index']}")
            self.grids[notice_id, ordinal] = grids
            self.grid_texts[notice_id, ordinal] = {key: " ".join(value) for key, value in texts.items()}
        return self.grids[notice_id, ordinal]

    def locator_count(self, locator):
        table, row = locator["table"], locator["row"]
        count = sum(found.table == table and found.row == row
                    for found in self.attachment_rows(locator["edition_id"], locator["attachment"]))
        if count == 0 and row < self.table_rows(locator["edition_id"], locator["attachment"]).get(table, 0):
            return 1
        return count

    def located(self, locator):
        rows = [found for found in self.attachment_rows(locator["edition_id"], locator["attachment"])
                if found.table == locator["table"] and found.row == locator["row"]]
        if rows:
            return rows, " ".join(value for row in rows for cells in row.cells for _, value in cells)
        self.table_rows(locator["edition_id"], locator["attachment"])
        return [], self.grid_texts[locator["edition_id"], locator["attachment"]].get(
            (locator["table"], locator["row"]), "")

    def serial(self, locator):
        self.table_rows(locator["edition_id"], locator["attachment"])
        return self.__dict__.setdefault("grid_serials", {}).get(
            (locator["edition_id"], locator["attachment"], locator["table"], locator["row"]))

    def index_of(self, notice_no):
        return next(index for index, notice in enumerate(self.chain) if notice["notice_no"] == notice_no)

    def effective(self, notice):
        reading = self.readings.get(notice["id"])
        dates = reading.addenda if reading else []
        return dates

    def mentions(self, index, family, regimen):
        notice = self.chain[index]
        reading = self.readings.get(notice["id"])
        if reading and reading.rows:
            hit = regimen in reading.segments.get(family, "") or bool(
                reading.unread and family_named(family, reading.text) and regimen in reading.text)
        else:
            text = reading.text if reading else ""
            hit = family_named(family, text) and regimen in text
        summary = self.summaries.get(notice["id"], "")
        return hit or (family_named(family, summary) and regimen in summary)


def backward_match(corpus, item, limit):
    result = backward_match_with(corpus, item, limit, frozenset())
    if result.get("reason") != "regimen_text_differs":
        return result
    return {**backward_match_with(corpus, item, limit, FORMATTING_RULES), "formatting": True}


def backward_match_with(corpus, item, limit, rules):
    family = disease_heading(item["path"][2])
    regimen = item_regimen(item)
    signature = formatting_key(item_cells(item), rules)
    keyed, exact = [], []
    for index, notice in enumerate(corpus.chain[:limit + 1]):
        reading = corpus.readings.get(notice["id"])
        for position, row in enumerate(reading.rows if reading else ()):
            if family not in row.families or row.regimen != regimen or not compatible(item, row):
                continue
            keyed.append((index, row, position))
            if (row.side in OPERATIVE | {"commentary"} and not row.partial and not row.deleted
                    and formatting_key(row.cells, rules) == signature):
                exact.append((index, row, position))
    result = {"family": family, "regimen": regimen, "keyed": keyed, "exact": exact}
    if not exact:
        result["reason"] = "regimen_text_differs" if keyed else "regimen_not_found"
        return result
    latest, row, position = exact[-1]
    exact_indexes = {index for index, *_ in exact}
    keyed_indexes = {index for index, *_ in keyed}
    conflicts = sorted({corpus.chain[index]["notice_no"] for index, other, _ in keyed if index > latest and (
        formatting_key(other.cells, rules) != signature or other.side in {"deleted", "old"} or other.deleted)})
    later = [corpus.chain[index]["notice_no"] for index in range(latest + 1, limit + 1)
             if index not in keyed_indexes and corpus.mentions(index, family, regimen)]
    start = latest
    for index in range(latest - 1, -1, -1):
        if index in corpus.gaps:
            break
        if index in exact_indexes:
            start = index
            continue
        if index in keyed_indexes or corpus.mentions(index, family, regimen):
            break
    restated = {index for index, other, _ in keyed
                if other.side == "old" and not other.partial and formatting_key(other.cells, rules) == signature}
    operative = sorted(index for index, other, _ in exact
                       if other.side in OPERATIVE and start <= index <= latest and index not in restated)
    result.update(latest=latest, latest_row=(row, position), conflicts=conflicts, later_mentions=later,
                  since=operative[0] if operative else None)
    if operative:
        result["since_row"] = next((other, pos) for index, other, pos in exact
                                   if index == operative[0] and other.side in OPERATIVE)
        if rules:
            result["formatting_rules"] = formatting_needed(item_cells(item), result["since_row"][0].cells)
    if conflicts:
        result["reason"] = "later_notice_conflict"
    elif later:
        result["reason"] = "later_notice_mention"
    elif not operative:
        result["reason"] = "restated_only"
    return result


def disease_fits(row, wanted):
    values = [identity_disease(value) for group in row.cells for header, value in group
              if header in DISEASE_HEADERS and value]
    return not wanted or not values or any(value in wanted or wanted in value for value in values)


def introduction(corpus, item, matched):
    stage = item_stage(item)
    wanted = field_identity(item.get("table_fields"))["row_disease"]
    staged = [(index, row, position) for index, row, position in matched["keyed"]
              if (row.stage is None or stage is None or row.stage == stage) and disease_fits(row, wanted)]
    for number, (index, row, position) in enumerate(staged):
        notice = corpus.chain[index]
        if row.side in OPERATIVE:
            if number or not (row.added or row.block == "신설" or notice["notice_no"] == ENACTMENT):
                return None
            return index, row, position
    return None


def earlier_introduction(corpus, item, matched, notice, revision, used):
    if not matched or matched.get("reason") != "regimen_text_differs":
        return None
    intro = introduction(corpus, item, matched)
    if intro is None:
        return None
    index, row, _ = intro
    dates = corpus.effective(corpus.chain[index])
    target = next(number for number, entry in enumerate(corpus.chain) if entry["id"] == notice["id"])
    between = [number for number in range(index + 1, target)
               if corpus.chain[number]["notice_no"] != BASELINE_NOTICE]
    if (len(dates) != 1 or dates[0] >= revision["valid_from"]
            or {number for number, *_ in matched["keyed"]} != {index}
            or sum(other.side in OPERATIVE and disease_fits(other, field_identity(item.get("table_fields"))["row_disease"])
                   for _, other, _ in matched["keyed"]) != 1
            or any(number in corpus.gaps or corpus.mentions(number, matched["family"], matched["regimen"])
                   for number in between)):
        return None
    attachment, locator = row_locator(corpus, index, row)
    used[corpus.chain[index]["id"]][int(attachment["ordinal"])] = attachment
    return {"date": dates[0], "evidence": locator}


def day_before(value):
    day = date(int(value[:4]), int(value[4:6]), int(value[6:])) - timedelta(days=1)
    return day.strftime("%Y%m%d")


def deletion_only(by_no, used, revision, corpus):
    notice = by_no[revision["source"]["notice_no"]]
    attachment, locator = l1_locator(notice, revision["source"]["locator"], corpus)
    used[notice["id"]][int(attachment["ordinal"])] = attachment
    identity = field_identity(revision.get("table_fields"))
    return [
        {"notice": notice["id"], "operation": "new", "effective": revision["valid_from"], "row_date": True,
         "locator": locator, "text": None, "first_listing": None, "listed": True, "order": 1, **identity},
        {"notice": notice["id"], "operation": "delete", "effective": revision["valid_from"], "row_date": True,
         "locator": locator, "text": None, "first_listing": None, "order": 2},
    ]


ALTERNATIVE = re.compile(r"(?<![0-9])[1-9]\)|[①-⑨]")
PART_ALIASES = {"5-fu": "fluorouracil", "5fu": "fluorouracil", "fluorouracil-5": "fluorouracil",
                "vincristin": "vincristine", "vincristinee": "vincristine", "methorexate": "methotrexate"}
NON_DRUG = frozenset({"rt", "radiotherapy", "iv", "po", "sc", "it", "im", "ip"})
REGIMEN_LEAD = re.compile(r"[-·∙▪\uf09f]?투여(?:대상|단계|요법|기간)")


def part_drugs(text):
    text = re.sub(r"[a-z0-9][a-z0-9/-]*\s*\(([^()]*\+[^()]*)\)", r"\1", text.casefold())
    drugs = set()
    for piece in re.split(r"[+±→,]", text):
        piece = re.sub(r"\([^()]*\)|주\d+|[가-힣]+|[()\[\]\s]", "", piece)
        piece = PART_ALIASES.get(piece, TITLE_SPELLINGS.get(piece, piece))
        if piece and piece not in NON_DRUG:
            drugs.add(piece)
    return frozenset(drugs)


def alternatives(lead):
    pieces = [piece for piece in ALTERNATIVE.split(lead) if piece.strip()]
    return pieces if len(pieces) > 1 else [lead]


def part_named(drugs, regimen):
    lead = REGIMEN_LEAD.split(regimen, maxsplit=1)[0]
    return any(part_drugs(piece) == drugs for piece in alternatives(lead))


def trigrams(text):
    text = re.sub(r"[^가-힣]", "", text)
    return {text[start:start + 3] for start in range(len(text) - 2)}


def disease_matches(row, disease):
    values = [compact(value) for cells in row.cells for header, value in cells if header == "대상질환"]
    wanted = trigrams(disease)
    return not wanted or not values or any(
        value and (value in disease or disease in value or len(wanted & trigrams(value)) * 2 >= len(wanted))
        for value in values)


def text_deleted(reading, drugs):
    text = re.sub(r"\s+", "", (reading.text if reading else "").casefold())
    for wrong, right in TITLE_SPELLINGS.items():
        text = text.replace(wrong, right)
    anchor = max(drugs, key=len, default="")
    for match in re.finditer(re.escape(anchor), text) if anchor else ():
        window = text[max(0, match.start() - 150):match.end() + 150]
        if "삭제" in window and all(drug in window for drug in drugs):
            return True
    return False


def deletes_part(reading, rows, drugs):
    return (any(row.deleted or row.side == "deleted" for row in rows)
            or bool(reading) and not reading.rows and text_deleted(reading, drugs))


def part_listing(corpus, family, disease, title, used, limit=None):
    drugs = part_drugs(title)
    listing, deletion = None, None
    for index, notice in enumerate(corpus.chain[:None if limit is None else limit + 1]):
        reading = corpus.readings.get(notice["id"])
        rows = [row for row in (reading.rows if reading else ()) if family in row.families
                and part_named(drugs, row.regimen) and disease_matches(row, disease)]
        if listing is not None:
            if index != listing[0] and deletes_part(reading, rows, drugs):
                listing, deletion = None, index
            continue
        operative = [row for row in rows if row.side in OPERATIVE and not row.deleted]
        if not operative:
            continue
        row, dates = operative[0], corpus.effective(notice)
        if not (row.added or row.block == "신설" or notice["notice_no"] == ENACTMENT) or len(dates) != 1:
            return None, deletion
        listing = (index, row, dates[0])
    if listing is None:
        return None, deletion
    index, row, effective = listing
    attachment, locator = row_locator(corpus, index, row)
    used[corpus.chain[index]["id"]][int(attachment["ordinal"])] = attachment
    return {"date": effective, "evidence": locator, "index": index}, deletion


DELETED_BEFORE = re.compile(r"((?:‘[^’]+’\s*,?\s*)+)[^○]*?\(\s*(\d{4})\.\s*(\d{1,2})\.\s*(\d{1,2})\.?\s*\)"
                            r"\s*으로\s*삭제되었던")


def deletion_sentences(corpus, notice):
    cache = corpus.__dict__.setdefault("deletions", {})
    if notice["id"] in cache:
        return cache[notice["id"]]
    found = []
    for attachment in notice["attachments"]:
        if not attachment.get("file") or attachment.get("format") not in {"hwp", "hwpx"}:
            continue
        text = extract_document(corpus.raw_dir / checked_file(corpus.raw_dir, attachment)["file"], attachment["format"])

        def visit(table, path):
            for cell in table["cells"]:
                for sentence in DELETED_BEFORE.finditer(re.sub(r"\s+", " ", cell["text"] or "")):
                    locator = {"edition_id": notice["id"], "attachment": int(attachment["ordinal"]),
                               "sha256": attachment["sha256"], "table": path, "row": cell["row"],
                               "column": cell["col"]}
                    day = f"{sentence.group(2)}{int(sentence.group(3)):02d}{int(sentence.group(4)):02d}"
                    found.extend((regimen, day, locator) for regimen in QUOTED.findall(sentence.group(1)))
                for child in cell.get("nested", []):
                    visit(child, f"{path}/{cell_ordinal(child)}/{child['index']}")

        for item in getattr(text, "tables", ()):
            visit(item.table, f"table-{item.table['index']}")
    cache[notice["id"]] = found
    return found


def part_deletion(corpus, listing, family, drugs, used):
    if listing is None:
        return []
    notice = corpus.chain[listing["index"]]
    matches = [(day, locator) for regimen, day, locator in deletion_sentences(corpus, notice)
               if part_drugs(regimen) == drugs and day < listing["date"]]
    if not matches:
        return []
    if len(matches) != 1:
        return None
    (day, locator), = matches
    deleting = [entry for entry in corpus.chain[:listing["index"]]
                if (corpus.effective(entry) or entry["effective_dates"]) == [day] and deletes_part(
                    corpus.readings.get(entry["id"]),
                    [row for row in (corpus.readings[entry["id"]].rows if entry["id"] in corpus.readings else ())
                     if family in row.families and part_named(drugs, row.regimen)], drugs)]
    if len(deleting) != 1:
        return None
    deleting, = deleting
    dates = [day]
    attachment = next(item for item in notice["attachments"] if int(item["ordinal"]) == locator["attachment"])
    used[notice["id"]][locator["attachment"]] = attachment
    locator = {key: value for key, value in locator.items() if key != "column"}
    return [
        {"notice": notice["id"], "operation": "new", "effective": dates[0], "row_date": True, "locator": locator,
         "text": None, "first_listing": None, "listed": True, "order": 1, "deleted_by": deleting["notice_no"]},
        {"notice": notice["id"], "operation": "delete", "effective": dates[0], "row_date": True, "locator": locator,
         "text": None, "first_listing": None, "order": 2},
    ]


def restated_part(corpus, event, drugs):
    locator = event["locator"]
    rows = corpus.attachment_rows(locator["edition_id"], locator["attachment"])
    current = [row for row in rows if row.table == locator["table"] and row.row == locator["row"]]
    groups = [group for row in current for group in row.cells
              if any(header in {"항암요법", "항암제병용요법"} and part_named(drugs, value) for header, value in group)]
    if len(groups) != 1:
        return None
    families = {family for row in current for family in row.families}
    for row in rows:
        if row.side == "old" and families & set(row.families) and groups[0] in row.cells:
            file = corpus.files.get(locator["edition_id"], {}).get(row.attachment) or {}
            return {"edition_id": locator["edition_id"], "attachment": row.attachment,
                    "sha256": locator["sha256"] if row.attachment == locator["attachment"] else file.get("sha256"),
                    "table": row.table, "row": row.row}
    return None


def split_parts(corpus, item_id, rows, events, outcomes, used):
    parts = item_parts(item_id, rows[-1]["text"])
    if not parts:
        return False
    family = disease_heading(rows[0]["path"][2])
    disease = next((compact(ANNOTATION.sub("", value)) for value in DISEASE.findall(rows[-1]["text"])
                    if compact(ANNOTATION.sub("", value))), "")
    planned = events.pop(item_id, None)
    outcome = outcomes.get(item_id, {})
    for key, head, title in parts:
        outcomes[key] = {**{name: value for name, value in outcome.items()
                            if key == item_id or name != "formatting_rules"}, "part_of": item_id, "title": title}
        if not planned:
            continue
        cloned = [dict(event) for event in planned]
        first = cloned[0]
        drugs = part_drugs(title)
        prefix = []
        if first["operation"] == "new" and first.get("text") is not None:
            limit = next(index for index, notice in enumerate(corpus.chain) if notice["id"] == first["notice"])
            listing, deletion = part_listing(corpus, family, disease, title, used, limit)
            own = listing if listing and listing["date"] <= first["effective"] else None
            prefix = part_deletion(corpus, own, family, drugs, used)
            if prefix is None:
                own, prefix = None, []
            if own:
                own = {"date": own["date"], "evidence": own["evidence"]}
            first["first_listing"] = own if own or key != item_id else first["first_listing"]
            first["part_head"] = head
            restated = restated_part(corpus, first, drugs) if own and own["date"] < first["effective"] else None
            if restated and restated["sha256"]:
                first["restated"] = restated
        events[key] = prefix + cloned
    return True


def attachment_ordinal(notice, artifact):
    for attachment in notice["attachments"]:
        if attachment.get("file") == artifact:
            return attachment
    raise ValueError(f"항암 공고 첨부를 찾을 수 없습니다 ({artifact})")


def l1_locator(notice, locator, corpus=None):
    attachment = attachment_ordinal(notice, locator["artifact"])
    table = f"table-{locator['table']}"
    row = locator.get("row") or locator.get("outer_row") or 1
    if locator.get("child") is not None:
        if locator.get("container"):
            table += f"/{locator['container'][-1]['cell']}/{locator['child']}"
        else:
            pattern = re.compile(rf"{re.escape(table)}/[0-9]+/{locator['child']}")
            rows = corpus.attachment_rows(notice["id"], int(attachment["ordinal"])) if corpus else ()
            tables = {found.table for found in rows if found.row == int(row) and pattern.fullmatch(found.table)}
            if len(tables) != 1:
                raise ValueError(f"항암 공고의 중첩 표 위치를 하나로 정하지 못했습니다 ({notice['notice_no']})")
            table, = tables
    return attachment, {"edition_id": notice["id"], "attachment": int(attachment["ordinal"]),
                        "sha256": attachment["sha256"], "table": table, "row": int(row)}


def row_locator(corpus, index, row):
    notice = corpus.chain[index]
    attachment = corpus.files[notice["id"]][row.attachment]
    return attachment, {"edition_id": notice["id"], "attachment": int(attachment["ordinal"]),
                        "sha256": attachment["sha256"], "table": row.table, "row": row.row}


REVIEWED_SUCCESSORS = {("2026-232", "Ⅰ/40/28"): "Ⅰ/10/4.유지요법(maintenance)/3"}
REPLACED = re.compile(r"○([^○]*?)급여기준으로\s*신설됨에\s*따라[^○]*?중복되는\s*기존\s*요법을\s*삭제함")
REPLACED_PAIR = re.compile(r"([가-힣]+)에\s*((?:‘[^’]+’\s*,?\s*)+)")
QUOTED = re.compile(r"‘([^’]+)’")
DRUG_ALIASES = {"5-fu": "fluorouracil"}
TITLE_SPELLINGS = {wrong.casefold(): right.casefold() for wrong, right in title_names()[3].items()}


def drug_set(text):
    drugs = set()
    for piece in re.split(r"[+±→,]", text):
        piece = re.sub(r"주\d+|\((?:비급여|tablet|sc|gp)\)|[가-힣]+|\s+", "", piece.casefold())
        if piece:
            drugs.add(DRUG_ALIASES.get(piece, piece))
    return frozenset(drugs)


def replacement_sentences(corpus, notice):
    if notice["id"] in corpus.sentences:
        return corpus.sentences[notice["id"]]
    chosen = set(corpus.files.get(notice["id"], {}))
    found = []
    for attachment in sorted(notice["attachments"], key=lambda item: (int(item["ordinal"]) not in chosen,
                                                                      int(item["ordinal"]))):
        if not attachment.get("file") or attachment.get("format") not in {"hwp", "hwpx"} or found:
            continue
        text = extract_document(corpus.raw_dir / checked_file(corpus.raw_dir, attachment)["file"], attachment["format"])

        def visit(table, path):
            for cell in table["cells"]:
                for sentence in REPLACED.finditer(cell["text"]):
                    locator = {"edition_id": notice["id"], "attachment": int(attachment["ordinal"]),
                               "sha256": attachment["sha256"], "table": path, "row": cell["row"],
                               "column": cell["col"]}
                    for disease, quoted in REPLACED_PAIR.findall(re.sub(r"\s+", " ", sentence.group(1))):
                        found.extend((disease, regimen, locator) for regimen in QUOTED.findall(quoted))
                for child in cell.get("nested", []):
                    visit(child, f"{path}/{cell_ordinal(child)}/{child['index']}")

        for item in getattr(text, "tables", ()):
            visit(item.table, f"table-{item.table['index']}")
    corpus.sentences[notice["id"]] = found
    return found


def disposition_for(corpus, notice, title, added):
    matches = [(disease, regimen, locator) for disease, regimen, locator in replacement_sentences(corpus, notice)
               if drug_set(regimen) == drug_set(title)]
    if len(matches) != 1:
        return None
    (disease, regimen, locator), = matches
    successors = [item for item, (path, name) in added.items()
                  if disease in compact(path) and drug_set(name) == drug_set(regimen)]
    disposition = {"value": "급여 전환", "evidence": locator}
    if len(successors) == 1:
        disposition["successor"] = successors[0]
    return disposition


def event_locators(event):
    yield event["evidence"]
    if event.get("first_listing"):
        yield event["first_listing"]["evidence"]
    if event.get("effective_evidence"):
        yield event["effective_evidence"]
    if event.get("disposition"):
        yield event["disposition"]["evidence"]


def located_text(text):
    text = re.sub(r"\s+", "", text.replace("\u00ad", "")).casefold()
    for wrong, right in TITLE_SPELLINGS.items():
        text = text.replace(wrong, right)
    return re.sub(r"[-·‐–]", "", re.sub(r"5[-·‐]?fu", "fluorouracil", text))


def regimen_named(name, text):
    pieces = title_pieces(name)
    found = located_text(text)
    return bool(pieces) and all(located_text(piece) in found for piece in pieces)


def footnote_quoted(located, wording):
    text, wording = located_text(re.sub(r"[‘’'\"]", "", located)), located_text(re.sub(r"[‘’'\"]", "", wording or ""))
    return len(text) >= 40 and any(text[start:start + 40] in wording for start in range(0, len(text) - 39, 20))


def patch_value(event, name):
    return next((field["value"] for field in event.get("patch") or () if field["name"] == name), None)


REGIMEN_HEADERS = frozenset({"항암요법", "항암제병용요법"})
DISEASE_HEADERS = frozenset({"대상질환", "주요암종"})


def identity_disease(value):
    return re.sub(r"\s+", "", ANNOTATION.sub("", value or "")).casefold()


def field_identity(fields):
    fields = {header_label(name): value for name, value in (fields or {}).items()}
    serial = compact(fields.get("연번") or "")
    disease = next((identity_disease(fields[name]) for name in DISEASE_HEADERS if fields.get(name)), "")
    return {"row_serial": serial if serial.isdigit() else None, "row_disease": disease or None}


def added_identity(text, title):
    lines = [line.strip() for line in text.split("\n")]
    serial = lines[0] if lines and lines[0].isdigit() else None
    first = title_pieces(title)[0].casefold() if title_pieces(title) else ""
    disease = []
    for line in lines[1:]:
        if not line or (first and first[:6] in line.casefold()):
            break
        disease.append(line)
    return {"row_serial": serial, "row_disease": identity_disease("".join(disease)) or None}


def regimen_leads(rows):
    return [located_text(REGIMEN_LEAD.split(value, maxsplit=1)[0]) for row in rows for group in row.cells
            for header, value in group if header in REGIMEN_HEADERS]


def lead_named(rows, name):
    drugs = part_drugs(name)
    return bool(drugs) and any(part_named(drugs, value) for row in rows for group in row.cells
                               for header, value in group if header in REGIMEN_HEADERS)


def section_of(item_id):
    return tuple(item_id.split("/")[:2])


def row_identity_issue(corpus, locator, rows, name, serial, disease, section=None):
    pieces = [located_text(piece) for piece in title_pieces(name)]
    leads = regimen_leads(rows)
    if leads and pieces and not any(all(piece in lead for piece in pieces) for lead in leads) \
            and not lead_named(rows, name):
        return "regimen"
    found = corpus.serial(locator)
    if serial and found and found != serial:
        return "serial"
    values = [identity_disease(value) for row in rows for group in row.cells for header, value in group
              if header in DISEASE_HEADERS and value]
    if disease and values and not any(value in disease or disease in value for value in values):
        return "disease"
    if section and not (disease and values) and not all(row.block == "신설" for row in rows) \
            and not any(section in row.families for row in rows):
        return "section"
    return None


def unresolved_locators(corpus, editions, wordings=None):
    names = {event["key"]["value"]: patch_value(event, "regimen") for edition in editions for event in edition["events"]
             if patch_value(event, "regimen")}
    found = []
    for edition in editions:
        for event in edition["events"]:
            sentence = (event.get("disposition") or {}).get("evidence")
            listing = (event.get("first_listing") or {}).get("evidence")
            if listing:
                cited = next((notice for notice in corpus.notices if notice["id"] == listing["edition_id"]), None)
                if cited is None or (corpus.effective(cited) or cited["effective_dates"]) != [
                        event["first_listing"]["date"]]:
                    found.append((listing["edition_id"], listing["attachment"], listing["table"], listing["row"],
                                  "listing_date", event["id"]))
            for locator in event_locators(event):
                count = corpus.locator_count(locator)
                if count != 1:
                    found.append((locator["edition_id"], locator["attachment"], locator["table"], locator["row"],
                                  count, event["id"]))
                    continue
                if locator is sentence:
                    continue
                rows, text = corpus.located(locator)
                deleting = event["operation"] == "delete" or patch_value(event, "listed") is not None
                sides = {row.side for row in rows}
                wrong_side = bool(rows) and locator is not listing and (
                    not sides & {"old", "deleted"} and not any(row.deleted for row in rows) if deleting
                    else sides <= {"old"})
                named = regimen_named(names.get(event["key"]["value"]) or "", text) or lead_named(
                    rows, names.get(event["key"]["value"]) or "") or (
                    not rows and locator is not listing and footnote_quoted(text, (wordings or {}).get(event["id"])))
                identity = None
                if rows and not wrong_side and named:
                    identity = row_identity_issue(
                        corpus, locator, rows, names.get(event["key"]["value"]) or "",
                        patch_value(event, "row_serial") if locator == event["evidence"] else None,
                        patch_value(event, "row_disease") if locator == event["evidence"] else None,
                        patch_value(event, "row_section"))
                if wrong_side or not named or identity:
                    found.append((locator["edition_id"], locator["attachment"], locator["table"], locator["row"],
                                  "operation" if wrong_side else identity or "regimen", event["id"]))
    return found


def build(raw_dir, items_path, *, as_of):
    revisions = [json.loads(line) for line in items_path.read_text(encoding="utf-8").splitlines() if line]
    history = defaultdict(list)
    for revision in revisions:
        history[revision["item_id"]].append(revision)
    reconciliation = items_path.with_name("hira_onc.reconciliation.jsonl")
    records = ([json.loads(line) for line in reconciliation.read_text(encoding="utf-8").splitlines() if line]
               if reconciliation.is_file() else [])
    texts = {item_id: rows[-1]["text"] for item_id, rows in history.items()}
    by_scope, _ = resolutions(records, texts)

    caps = item_caps(records, by_scope, texts, item_parts)

    def open_refs(item_id, row):
        return [ref for ref in row.get("unresolved_scope_refs") or () if not resolved_ref(ref, by_scope)]

    def capped(item_id, row):
        warnings = row.get("validity_warnings") or ()
        return bool(warnings) and item_id in caps and all(
            warning.get("kind") == "unapplied_amendment" and warning.get("effective")
            and caps[item_id] <= previous_day(warning["effective"]) for warning in warnings)

    def warned(item_id, row):
        return bool(row.get("validity_warnings") or row["source"].get("end_unknown")) and not capped(item_id, row)

    families = {disease_heading(rows[0]["path"][2]) for rows in history.values()}
    corpus = NoticeCorpus(raw_dir, families)
    by_no = {notice["notice_no"]: notice for notice in corpus.chain}
    baseline_index = corpus.index_of(BASELINE_NOTICE)
    used = defaultdict(dict)
    events = defaultdict(list)
    outcomes = {}
    claims = defaultdict(list)
    matches = {}
    for item_id, rows in history.items():
        first = rows[0]
        if first["action"] == "baseline" and not first["source"].get("partial") and not open_refs(item_id, first):
            matched = backward_match(corpus, first, baseline_index)
            matches[item_id] = matched
            if "latest_row" in matched:
                row, position = matched["latest_row"]
                claims[(matched["latest"], position)].append(item_id)
    for item_id, rows in sorted(history.items()):
        first = rows[0]
        flags = [index for index, row in enumerate(rows)
                 if row["source"].get("partial") or warned(item_id, row) or open_refs(item_id, row)]
        tail = None
        if flags and flags[-1] + 1 < len(rows) and rows[flags[-1] + 1]["action"] == "변경" and all(
                rows[index]["source"].get("partial") and not warned(item_id, rows[index])
                and not open_refs(item_id, rows[index]) for index in flags):
            tail = rows[flags[-1] + 1:]
        flagged = bool(flags) and tail is None
        if flagged:
            outcomes[item_id] = {"status": "unverified", "reason": "ledger_flags", "events": 0}
            if rows[-1]["action"] == "삭제":
                events[item_id] = deletion_only(by_no, used, rows[-1], corpus)
                outcomes[item_id].update(status="deleted_only", events=2)
            continue
        planned, formatted = [], []
        if first["action"] == "baseline" and tail is None:
            matched = matches.get(item_id)
            if matched is None:
                outcomes[item_id] = {"status": "unverified", "reason": "ledger_flags"}
                continue
            reason = matched.get("reason")
            if not reason and len(claims[(matched["latest"], matched["latest_row"][1])]) > 1:
                reason = "shared_row"
            if not reason:
                since = matched["since"]
                notice = corpus.chain[since]
                dates = corpus.effective(notice)
                row, position = matched["since_row"]
                annotated = sorted({value for note in row.annotations for value in re.findall(
                    r"\d{4}\.\s*\d{1,2}\.\s*\d{1,2}", note)})
                row_dates = sorted({value for value in map(first_date, annotated) if value})
                cited = {f"{year}-{int(number)}" for year, number in ITEM_NOTICE.findall(first["text"])}
                later = [number for number in cited if number in by_no and min(
                    corpus.effective(by_no[number]) or by_no[number]["effective_dates"] or ["0"]) > min(dates or ["9"])]
                if later or (notice["notice_no"] != RESTATEMENT and cited and notice["notice_no"] not in cited):
                    effective, row_date = None, False
                    reason = "annotation_conflict"
                elif len(dates) == 1:
                    effective, row_date = dates[0], False
                elif len(dates) > 1 and len(set(row_dates) & set(dates)) == 1:
                    effective, row_date = (set(row_dates) & set(dates)).pop(), True
                else:
                    effective, row_date = None, False
                    reason = "notice_date_unproved"
                if not reason:
                    attachment, locator = row_locator(corpus, since, row)
                    used[notice["id"]][int(attachment["ordinal"])] = attachment
                    intro = introduction(corpus, first, matched)
                    listing = None
                    if intro is not None:
                        index, intro_row, _ = intro
                        intro_notice = corpus.chain[index]
                        intro_dates = corpus.effective(intro_notice)
                        if len(intro_dates) == 1 and intro_dates[0] <= effective:
                            intro_attachment, intro_locator = row_locator(corpus, index, intro_row)
                            used[intro_notice["id"]][int(intro_attachment["ordinal"])] = intro_attachment
                            listing = {"date": intro_dates[0], "evidence": intro_locator}
                    event = {"notice": notice["id"], "operation": "new", "effective": effective, "row_date": row_date,
                             "locator": locator, "text": first["text"], "first_listing": listing,
                             "row_disease": field_identity(first.get("table_fields"))["row_disease"]}
                    planned.append(event)
                    formatted = matched.get("formatting_rules") or []
            if reason:
                outcomes[item_id] = {"status": "unproved", "reason": reason}
        for revision in tail if tail is not None else rows[1:] if first["action"] == "baseline" else rows:
            notice = by_no[revision["source"]["notice_no"]]
            attachment, locator = l1_locator(notice, revision["source"]["locator"], corpus)
            used[notice["id"]][int(attachment["ordinal"])] = attachment
            operation = {"신설": "new", "변경": "change", "삭제": "delete"}[revision["action"]]
            listing = None
            if operation == "change" and not planned:
                operation = "new"
                listing = earlier_introduction(corpus, first, matches.get(item_id), notice, revision, used)
            if operation == "new" and revision["action"] == "신설":
                listing = {"date": revision["valid_from"], "evidence": locator}
            opened = (earlier_introduction(corpus, first, matches.get(item_id), notice, revision, used)
                      if operation == "delete" and not planned and first["action"] == "baseline" else None)
            if opened is not None:
                planned.append({"notice": opened["evidence"]["edition_id"], "operation": "new",
                                "effective": opened["date"], "row_date": False, "locator": opened["evidence"],
                                "text": first["text"], "first_listing": opened,
                                "row_disease": field_identity(first.get("table_fields"))["row_disease"]})
            if operation == "delete" and not planned:
                planned = deletion_only(by_no, used, revision, corpus)
                outcomes.setdefault(item_id, {})["deleted_only"] = True
                break
            planned.append({"notice": notice["id"], "operation": operation, "effective": revision["valid_from"],
                            "row_date": False, "locator": locator, "text": revision["text"], "first_listing": listing,
                            **field_identity(revision.get("table_fields"))})
        outcome = outcomes.setdefault(item_id, {})
        if outcome.pop("deleted_only", False):
            outcome["status"] = "deleted_only"
        else:
            outcome["status"] = "dated" if planned else outcome.get("status", "unproved")
        outcome["events"] = len(planned)
        if formatted:
            outcome["formatting_rules"] = formatted
        if planned:
            events[item_id] = planned

    established = defaultdict(dict)
    for item_id, rows in history.items():
        for revision in rows:
            if revision["action"] == "신설":
                established[by_no[revision["source"]["notice_no"]]["id"]][item_id] = (revision["path"][2], revision["title"])
    for item_id, planned in events.items():
        for event in planned:
            if event["operation"] == "delete":
                notice = next(entry for entry in corpus.chain if entry["id"] == event["notice"])
                disposition = disposition_for(corpus, notice, history[item_id][0]["title"], established[notice["id"]])
                reviewed = REVIEWED_SUCCESSORS.get((notice["notice_no"], item_id))
                if disposition is not None and "successor" not in disposition and reviewed in history:
                    disposition["successor"] = reviewed
                if disposition is not None:
                    event["disposition"] = disposition
                    outcomes[item_id]["disposition"] = disposition["value"]
                    if "successor" in disposition:
                        outcomes[item_id]["successor"] = disposition["successor"]

    names = {}
    split = 0
    for item_id, rows in sorted(history.items()):
        names[item_id] = regimen_title(regimen_head(regimen_field(rows[-1]["text"]))) or regimen_title(
            regimen_head(rows[-1]["title"]))
        if split_parts(corpus, item_id, rows, events, outcomes, used):
            split += 1
            for key, _, title in item_parts(item_id, rows[-1]["text"]):
                names[key] = title

    placed = {(locator["edition_id"], locator["attachment"], locator["table"], locator["row"])
              for planned in events.values() for event in planned for locator in [event["locator"]]}
    for item_id, added in additions(records, texts).items():
        if item_id in history:
            raise ValueError(f"항암 공고 신설 요법의 식별자가 L1 항목과 겹칩니다 ({item_id})")
        notice = next(entry for entry in corpus.chain if entry["id"] == added["notice_id"])
        attachment, locator = l1_locator(notice, added["locator"], corpus)
        if (locator["edition_id"], locator["attachment"], locator["table"], locator["row"]) in placed:
            raise ValueError(f"항암 공고 신설 요법이 이미 L1 항목으로 수록되어 있습니다 ({item_id})")
        used[notice["id"]][int(attachment["ordinal"])] = attachment
        names[item_id] = regimen_title(added["title"])
        events[item_id] = [{"notice": notice["id"], "operation": "new", "effective": added["effective"],
                            "row_date": False, "locator": locator, "text": added["text"],
                            "first_listing": {"date": added["effective"], "evidence": locator},
                            **added_identity(added["text"], added["title"])}]
        outcomes[item_id] = {"status": "dated", "events": 1, "notice_addition": added["scope_id"]}

    sections = {section_of(item_id): disease_heading(rows[0]["path"][2]) for item_id, rows in history.items()}
    by_edition = defaultdict(list)
    wordings = {}
    gap_dates = sorted(day for index in corpus.gaps for day in corpus.chain[index]["effective_dates"][:1])
    for item_id, planned in events.items():
        if not names.get(item_id):
            raise ValueError(f"항암 공고 원장 요법의 약제명을 읽지 못했습니다 ({item_id})")
        for number, event in enumerate(planned):
            entry = {"id": f"{event['notice']}:{item_id}:{event['operation']}:{number}", "key": regimen_key(item_id),
                     "operation": event["operation"], "evidence": event["locator"]}
            regimen = {"name": "regimen", "value": names[item_id], "evidence": event["locator"]}
            printed = corpus.serial(event["locator"]) if "table" in event["locator"] else None
            if not event.get("row_serial") and printed and printed.isdigit():
                event["row_serial"] = printed
            identity = [{"name": name, "value": event[name], "evidence": event["locator"]}
                        for name in ("row_serial", "row_disease") if event.get(name)]
            identity.append({"name": "row_section", "value": sections[section_of(item_id)],
                             "evidence": event["locator"]})
            if event.get("listed"):
                entry["patch"] = [{"name": "listed", "value": "true", "evidence": event["locator"]}, regimen,
                                  *identity]
                if event.get("deleted_by"):
                    entry["patch"].append({"name": "deleted_by", "value": event["deleted_by"],
                                           "evidence": event["locator"]})
            elif event["operation"] != "delete":
                entry["patch"] = [regimen, {"name": "text_sha256", "value": text_digest(event["text"]),
                                            "evidence": event["locator"]}, *identity]
                if event.get("restated"):
                    entry["patch"].append({"name": "wording", "value": "restated", "evidence": event["restated"]})
                wordings[entry["id"]] = event["text"]
            if event["operation"] == "new":
                entry["replay_introduction"] = True
                if event["first_listing"] is not None:
                    listing = dict(event["first_listing"])
                    until = min((day for day in gap_dates if listing["date"] < day <= event["effective"]),
                                default=None)
                    if until:
                        listing["until"] = until
                    entry["first_listing"] = listing
            if event.get("disposition"):
                entry["disposition"] = event["disposition"]
            if event["row_date"]:
                entry["effective_date"] = event["effective"]
                entry["effective_evidence"] = event["locator"]
            if event.get("order"):
                entry["order"] = event["order"]
            by_edition[event["notice"]].append((event["effective"], item_id, entry))

    editions = []
    eligible = [notice for notice in corpus.chain if any(file.get("file") for file in notice["attachments"])]
    eligible.sort(key=lambda notice: (notice.get("issued") or notice.get("posted") or "", notice_order(notice["notice_no"]), notice["id"]))
    for sequence, notice in enumerate(eligible, 1):
        dates = corpus.effective(notice) or notice["effective_dates"]
        files = dict(used[notice["id"]])
        for ordinal, chosen in corpus.files.get(notice["id"], {}).items():
            files.setdefault(ordinal, chosen)
        if not files:
            for attachment in notice["attachments"]:
                if attachment.get("file"):
                    files[int(attachment["ordinal"])] = checked_file(raw_dir, attachment)
        attachments = [{"ordinal": ordinal, "sha256": files[ordinal]["sha256"], "url": files[ordinal]["url"]}
                       for ordinal in sorted(files)]
        edition_events = [entry for _, _, entry in sorted(by_edition.get(notice["id"], []), key=lambda item: item[:2])]
        editions.append({
            "id": notice["id"], "notice": notice["notice_no"], "publisher": "hira", "url": notice["url"],
            "issued_date": notice.get("issued") or notice.get("posted"), "effective_date": min(dates),
            "kind": "full" if notice["notice_no"] == ENACTMENT else "delta", "sequence": sequence,
            "parser_version": f"{PARSER_VERSION}-{DOCUMENTS_VERSION}",
            "input_sha256": sha256_bytes("".join(item["sha256"] for item in attachments).encode()),
            "attachments": attachments, "events": edition_events,
        })
    unresolved = unresolved_locators(corpus, editions, wordings)
    if unresolved:
        raise ValueError(f"항암 공고 원장의 행 위치가 한 행을 가리키지 않습니다 ({unresolved[0]})")
    ledger = {"schema_version": 1, "feed_id": FEED_ID, "regime": REGIME, "scheme": SCHEME, "scope": LEDGER_SCOPE,
              "covered_until": as_of, "editions": editions}
    ledger_from_json(**ledger)
    report = {"outcomes": outcomes, "counts": dict(Counter(value["status"] for value in outcomes.values())),
              "reasons": dict(Counter(value.get("reason") for value in outcomes.values() if value.get("reason"))),
              "notices": len(corpus.chain), "readable": len(corpus.readings), "gaps": [corpus.chain[i]["notice_no"] for i in corpus.gaps],
              "split_rows": split, "split_records": sum(bool(value.get("part_of")) for value in outcomes.values())}
    return ledger, report
