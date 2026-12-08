from collections import Counter, defaultdict
import json
import re
import unicodedata

from drug_criteria.contracts.coverage_display import benefit_path
from drug_criteria.contracts.ingredient_keys import FACTOR_INN, STRENGTH, ingredient_id, ingredient_key
from drug_criteria.contracts.onc_titles import acronym, known, title_names
from drug_criteria.contracts.relations import RelationError, code_node, finish, validate


SERIES = ("mohw_drug", "mohw_benefit", "hira_onc", "hira_guideline")
PUBLISHERS = {"MOHW": "보건복지부", "보건복지부": "보건복지부", "HIRA": "건강보험심사평가원",
              "건강보험심사평가원": "건강보험심사평가원"}
CHAPTER = "가나누다라마바사아자차카타파하너더러머버서어저처커터퍼허완응요찬"
NOTE_QUOTE = "‘’'\""
SUB_ITEM = "가나다라마바사아자차카타파하"
NOTE = (rf"(?:\.?\s?[{NOTE_QUOTE}]?주\s?\d+[{NOTE_QUOTE}]?(?:\.?\(\d{{2}}\))?|\.?\s?[{NOTE_QUOTE}]주[{NOTE_QUOTE}]|"
        rf"\(주\)|\.?주(?![가-힣0-9])|\s주(?=[.)]))")
GROUP_ITEM = r"\s[가-힣A-Za-z0-9-]*그룹\d*-?\s?\(\d{2}\)"
CODE = (rf"(?<![가-힣0-9])(?:[{CHAPTER}]|(?!요)[{CHAPTER}]-)\d{{1,4}}(?:-\d+)?(?:[ ][{SUB_ITEM}](?=[ .(]|$))?"
        rf"(?:(?:-[{SUB_ITEM}]|[{CHAPTER}거])(?:(?![가-힣])|(?=\s?[{NOTE_QUOTE}]?주\s?\d)|(?=[와과를을은는의로](?![가-힣])))|[ .]?\(\d+\)|"
        rf"\([{SUB_ITEM}]\)(?:\d\)(?=\s|$))?)*"
        rf"(?:{GROUP_ITEM})?(?:{NOTE})?")
LEADING_CODE = re.compile(rf"^\s*({CODE})(?=[\s(]|$)")
MUTATIS = re.compile(rf"(?P<code>{CODE})(?![0-9])[^\n.]{{0,80}}?준용")
MUTATIS_CUE = re.compile(r"준용")
CODE_ONLY = re.compile(rf"(?P<code>{CODE})(?![0-9])")
LEADING_TEXT_CODE = re.compile(rf"^\s*(?:(?:\d{{1,2}}|[가-하])[.)]\s*)?(?P<code>{CODE})(?![0-9])\s*\S")
QUOTED = re.compile(r"[「｢]([^」｣\n]{2,120})[」｣]")
DOCUMENT_NAME = re.compile(r"(?:기준|세부사항|규칙|법|법률|시행령|시행규칙|규정|지침|고시|목록표|상대가치점수|작성요령|방법|"
                           r"급여목록|상한금액표|운영규정|가이드라인|분류)(?:\s*\[별표\s*\d+\])?$")
NOTICE_CITE = re.compile(r"(?:보건복지부\s*)?고시\s*제\s*(\d{4})\s*-\s*(\d+)\s*호")
CODE_REFERENCE = re.compile(
    rf"(?P<code>{CODE})(?![0-9])\s*(?:(?!{CODE})[^\n.]){{0,40}}?(?P<anchor>세부인정사항|급여기준|인정기준|산정기준|산정방법)"
    r"(?P<clause>\s*[가-하0-9]{1,3}\s*[.)][^\n.]{0,20}?)?\s*(?:을|를|에)?\s*(?P<cue>참조|따름|따라|따른|의함|의거|준하여)")
ENUMERATOR = re.compile(r"^\s*(?:(?P<l1>\d{1,2})\.|(?P<l2>[가-하])\.|(?P<l3>\d{1,2})\)|(?P<l4>[가-하])\)|"
                        r"\((?P<l5>\d{1,2})\)|\((?P<l6>[가-하])\)|(?P<l7>[①-⑳]))(?=\s|$|[^\d.,)~\-])")
ARTICLE = re.compile(r"^\s*(제\d+조(?:의\d+)?)\s*\(")
ROUTE_UNIT = r"(?:서방형|일반형|속방형|복합)?\s*(?:경구|시럽|주사|외용|흡입|점안|좌|비강분무|패취|경피흡수|이식)"
ROUTES = re.compile(rf"\s*(?:(?:{ROUTE_UNIT}\s*[ㆍ·/,]\s*)*{ROUTE_UNIT}\s*제|복합제|제제)\s*$")
ROUTE_WORD = re.compile(rf"{ROUTE_UNIT}\s*제")
OPERATIVE = {"operative_annex", "operative_instruction", "same_notice_old_cell"}
EXCEPTION = re.compile(r"제외|다만|단,|불구하고")


def code_value(text):
    text = re.sub(r"\s[가-힣A-Za-z0-9-]*그룹\d*-?\s?(?=\(\d{2}\))", "", text).replace("(주)", "주")
    text = re.sub(rf"[\s{NOTE_QUOTE}.]+", "", text)
    return re.sub(rf"^([{CHAPTER}])-|-(?=[가-힣])", r"\1", text)


def key(text):
    text = unicodedata.normalize("NFKC", text or "")
    text = re.sub(r"\([^()]*\)", "", text)
    return re.sub(r"[\s·ㆍ‧∙・,.'\"‘’“”]+", "", text).casefold()


def body_key(text):
    return re.sub(r"[\s·ㆍ‧∙・]+", "", unicodedata.normalize("NFKC", text or ""))


def load_ledgers(items, provided=None):
    ledgers = {}
    for series in SERIES:
        if provided and series in provided:
            ledgers[series] = list(provided[series])
            continue
        path = items / f"{series}.jsonl"
        if not path.is_file():
            raise ValueError(f"L1 원장이 없습니다: {path.name}")
        rows = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]
        if any(row["series"] != series for row in rows):
            raise ValueError(f"L1 계열 표시가 다릅니다: {path.name}")
        ledgers[series] = rows
    return ledgers


def interval_of(row):
    interval = {"start": row["valid_from"], "end": row["valid_to"]}
    if row["valid_from"] is None:
        interval["start_unknown"] = True
    if row["source"].get("end_unknown"):
        interval["end_unknown"] = True
    return interval


def criterion_node(row):
    node = {"type": "criterion", "series": row["series"], "id": row["item_id"], "revision_id": row["revision_id"],
            "notice_no": row["source"].get("notice_no") or "", "label": " ".join(row["title"].split())}
    if row["valid_from"]:
        node["valid_from"] = row["valid_from"]
    return node


def revision_node(row):
    node = {"type": "revision", "series": row["series"], "id": row["revision_id"], "item_id": row["item_id"],
            "notice_no": row["source"].get("notice_no") or "미상", "label": " ".join(row["title"].split())}
    if row["valid_from"]:
        node["valid_from"] = row["valid_from"]
    return node


def drug_locator(source):
    sequence, ordinal, block = source["locator"].split(":", 2)
    return sequence, int(ordinal), block


def cell_pairs(cells, row=None):
    return [[cell.get("row", cell.get("anchor_row", row)), cell["col"]] if isinstance(cell, dict) else list(cell)
            for cell in cells]


def source_evidence(row, role, quote, *, side=None, field="text", artifacts=None):
    source = row["source"]
    publisher = PUBLISHERS[source["publisher"]]
    series = row["series"]
    item = {"role": role, "publisher": publisher, "notice_no": source.get("notice_no"), "quote": quote,
            "field": field, "series": series, "revision_id": row["revision_id"]}
    if series == "mohw_drug" and publisher == "보건복지부":
        sequence, ordinal, block = drug_locator(source)
        item.update(sequence=sequence, attachment={"ordinal": ordinal, "sha256": source["attachment_sha256"]},
                    locator={"block": block})
    elif series == "mohw_benefit" and publisher == "보건복지부":
        clause = source.get("clause_evidence")
        if clause and field == "text" and source.get("patch_method") in OPERATIVE:
            item.update(notice_no=clause["notice_no"], sequence=clause["sequence"],
                        attachment={"ordinal": clause["attachment_ordinal"], "sha256": clause["attachment_sha256"]},
                        locator=dict(clause["locator"]), side="new")
        else:
            locator = source["locator"]
            if "comparison" in locator:
                chosen = side or ("old" if row["action"] == "삭제" else "new")
                span = locator["comparison"] if field == "item" else locator[chosen]
                item["side"] = chosen
            else:
                span = locator
                item["side"] = "old" if source.get("observation_kind") == "comparison_prior" else "new"
            item.update(sequence=source["sequence"],
                        attachment={"ordinal": source["attachment_ordinal"], "sha256": source["attachment_sha256"]},
                        locator={name: span[name] for name in ("table", "rows", "cells")})
    elif publisher == "건강보험심사평가원":
        locator = source["locator"]
        if isinstance(locator, str):
            popup = locator.split("#", 1)[0]
            item.update(attachment={"sha256": source["attachment_sha256"]}, locator={"popup_id": popup})
        else:
            attachment = {"sha256": source["attachment_sha256"]}
            if locator.get("artifact"):
                attachment["artifact"] = locator["artifact"]
            names = ("artifact", "page", "popup_id", "table", "row", "section", "paragraph", "outer_row", "child",
                     "column", "container", "cells", "continuations")
            previous = locator.get("previous_row")
            if field == "title" and isinstance(previous, dict) and artifacts:
                if previous.get("artifact") not in artifacts:
                    raise RelationError(f"이전 판 위치의 해시를 찾을 수 없습니다: {row['revision_id']}")
                digest, notice = artifacts[previous["artifact"]]
                kept = names if not str(previous["artifact"]).endswith(".pdf") else ("artifact", "page", "table", "row")
                projected = {name: previous[name] for name in kept if name in previous}
                if "cells" in projected:
                    projected["cells"] = cell_pairs(projected["cells"], projected.get("row"))
                item.update(notice_no=notice, edition_role="previous_row",
                            attachment={"sha256": digest, "artifact": previous["artifact"]}, locator=projected)
                return item
            projected = {name: locator[name] for name in names if name in locator}
            if "cells" in projected:
                projected["cells"] = cell_pairs(projected["cells"], projected.get("row"))
            if "continuations" in projected:
                projected["continuations"] = [{"row": part["row"], "cells": cell_pairs(part.get("cells", ()), part["row"])}
                                              for part in projected["continuations"]]
            item.update(attachment=attachment, locator=projected)
    else:
        raise RelationError(f"근거를 만들 수 없는 출처입니다: {row['revision_id']}")
    if item["notice_no"] is None:
        item.pop("notice_no")
    return item


def head(text, size=200):
    return " ".join(text.split())[:size] if text.strip() else text


def build(kind, subject, target, evidence, interval, method, status, *, reason=None, attributes=None):
    review = {"status": status}
    if reason:
        review["reason"] = reason
    return finish({"kind": kind, "subject": subject, "target": target, "evidence": evidence, "interval": interval,
                   "method": method, "review": review, "attributes": attributes or {}})


def text_sentence(text, start, end):
    left = max(text.rfind("\n", 0, start), text.rfind(". ", 0, start))
    right_candidates = [index for index in (text.find("\n", end), text.find(". ", end)) if index != -1]
    right = min(right_candidates) if right_candidates else len(text)
    sentence = text[left + 1:right + (1 if right < len(text) and text[right] == "." else 0)].strip()
    if len(sentence) > 300:
        low, high = max(0, start - 120), min(len(text), end + 80)
        sentence = text[low:high].strip()
    return sentence


COMPOSITE = re.compile(r"(?:^|\s)(\d{1,2}\))-(\(\d{1,2}\))")


def clause_branch(text, position):
    branch = {}
    lines = text[:position].split("\n")
    if any(ARTICLE.match(line) for line in lines):
        order = ["article", "l7", "l1", "l2", "l3", "l4", "l5", "l6"]
    else:
        order = ["l1", "l2", "l3", "l4", "l5", "l6", "l7"]

    def place(level, label):
        branch[level] = label
        for deeper in order[order.index(level) + 1:]:
            branch.pop(deeper, None)

    for line in lines:
        if match := ARTICLE.match(line):
            place("article", match[1])
        elif match := ENUMERATOR.match(line):
            place(next(name for name in order if name != "article" and match[name]), match[0].strip())
        for match in COMPOSITE.finditer(line):
            place("l3", match[1])
            branch["l5"] = match[2]
    return [branch[name] for name in order if name in branch]


class Index:
    def __init__(self, ledgers, registry):
        self.ledgers = ledgers
        self.rows = {(row["series"], row["revision_id"]): row for rows in ledgers.values() for row in rows}
        self.items = defaultdict(list)
        for rows in ledgers.values():
            for row in rows:
                self.items[row["series"], row["item_id"]].append(row)
        self.titles = defaultdict(set)
        self.codes = defaultdict(set)
        for (series, item), rows in self.items.items():
            for row in rows:
                if row["source"].get("observation_kind"):
                    continue
                self.titles[key(row["title"])].add((series, item))
                if series in {"mohw_benefit", "hira_guideline"} and row["status"] == "in_force":
                    for code, *_, effect in benefit_codes(row):
                        if not effect:
                            self.codes[code].add((series, item))
        self.artifacts = {}
        for row in ledgers.get("hira_onc", ()):
            locator = row["source"].get("locator")
            if isinstance(locator, dict) and locator.get("artifact") and row["source"].get("attachment_sha256"):
                self.artifacts.setdefault(locator["artifact"], (row["source"]["attachment_sha256"],
                                                                row["source"].get("notice_no")))
        self.notices = {row["source"].get("notice_no") for row in self.rows.values() if row["source"].get("notice_no")}
        self.registry = {}
        for source in registry:
            label = re.sub(r"\s*(?:및 별표.*|제\d+조.*)$", "", source["label"])
            self.registry[key(label)] = source

    def in_force(self, series, item, day):
        if not day:
            return None
        rows = [row for row in self.items[series, item] if row["status"] == "in_force" and row["valid_from"]
                and row["valid_from"] <= day and (row["valid_to"] is None or day < row["valid_to"])
                and not row["source"].get("observation_kind")]
        return rows[0] if len(rows) == 1 else None


def resolved_target(index, matches, day, label):
    if len(matches) != 1:
        return None
    (series, item), = matches
    edition = index.in_force(series, item, day)
    node = {"type": "criterion", "series": series, "id": item, "label": label}
    if edition:
        node.update(revision_id=edition["revision_id"], notice_no=edition["source"].get("notice_no") or "",
                    valid_from=edition["valid_from"], resolution="resolved")
    else:
        node["resolution"] = "item_only"
    return node


def document_target(index, name):
    cited = key(name)
    source = index.registry.get(cited)
    if source:
        return {"type": "document", "id": source["id"], "label": name, "resolution": "external"}
    return {"type": "document", "id": cited, "label": name, "resolution": "unresolved"}


def hira_text(row):
    source = row["source"]
    clause = source.get("clause_evidence") or {}
    return (row["series"].startswith("mohw") and (source.get("baseline_origin") == "hira"
            or source.get("patch_method") in {"same_notice_portal", "prior_clauses"}
            or clause.get("publisher") == "건강보험심사평가원"))


def live_rows(ledgers):
    for series in SERIES:
        for row in ledgers[series]:
            if row["status"] == "in_force" and not row["source"].get("observation_kind") \
                    and not hira_text(row) and PUBLISHERS[row["source"]["publisher"]] == ("건강보험심사평가원" if series.startswith("hira")
                                                                    else "보건복지부"):
                yield row


NOTE_LINE = re.compile(r"(?:개정|신설|삭제)\s*사유|공고\s*제\s*\d{4}-\d+호|다음과\s*같이\s*(?:개정|공고)")
BARE_ITEM = re.compile(r"\s*(?:[-○·•]|\d+\.|[가-하]\.|\d+\)|[가-하]\)|\(\d+\)|\([가-하]\))?\s*$")

ITEM_START = re.compile(r"\s*(?:[-○·•※■◈]|\d+\.|[가-하]\.|\d+\)|[가-하]\)|\(\d+\)|\([가-하]\))")


def mention_only(text, start, end):
    line_start = text.rfind("\n", 0, start) + 1
    line_end = text.find("\n", end)
    line_end = len(text) if line_end == -1 else line_end
    if NOTE_LINE.search(text[line_start:line_end]):
        return True
    rest = re.sub(r"^[\s.,;:)]*", "", text[end:line_end])
    following = text[line_end:].lstrip("\n").split("\n", 1)[0]
    ends_item = not following.strip() or bool(ITEM_START.match(following))
    return bool(BARE_ITEM.fullmatch(text[line_start:start])) and not rest and ends_item


PRIOR_VERSION = re.compile(r"(?m)^\s*(?:={10,}|■?\s*변경\s*전\s)")
REASON_HEADER = re.compile(r"(?m)^[ \t]*[☞◈■※▶]?[ \t]*(?:변경|개정|신설|삭제)[ \t]*사유")
SECTION_HEADER = re.compile(r"(?m)^[ \t]*(?:[◈■▶]|={10,}|-{10,})")
METADATA_LINE = re.compile(r"(?m)^[ \t]*[■☞◈]?[ \t]*(?:(?:건강보험심사평가원[ \t]*)?공고[ \t]*제|(?:개정|신설)?[ \t]*공고[ \t]*번호|"
                           r"(?:보건복지부[ \t]*)?고시[ \t]*제[ \t]*\d{4}-[ \t]*\d+호[ \t]*\([^)\n]*\)[ \t]*$).*$")
PURPOSE = re.compile(r"(?m)^[ \t]*제[ \t]*1[ \t]*조[ \t]*\([ \t]*목적[ \t]*\)")
DELETED_TEXT = re.compile(r"\s*☞\s*삭제")
PREAMBLE_END = re.compile(r"다음과\s*같이\s*\S{0,8}(?:개정|제정|공고)|공고합니다")


def current_text(row):
    text = row["text"]
    if row["series"] == "hira_guideline":
        for match in PRIOR_VERSION.finditer(text):
            if text[:match.start()].strip():
                return text[:match.start()]
    return text


def note_zones(text):
    if DELETED_TEXT.match(text):
        return [(0, len(text))]
    zones = [match.span() for match in METADATA_LINE.finditer(text)]
    for match in PURPOSE.finditer(text):
        line_end = text.find("\n", match.end())
        following = re.compile(r"(?m)^\s*제\s*\d+\s*조(?:의\d+)?\s*\(").search(text, len(text) if line_end == -1 else line_end + 1)
        zones.append((match.start(), following.start() if following else len(text)))
    if (match := PREAMBLE_END.search(text[:1500])):
        line_end = text.find("\n", match.end())
        zones.append((0, len(text) if line_end == -1 else line_end))
    for match in REASON_HEADER.finditer(text):
        line_end = text.find("\n", match.end())
        following = SECTION_HEADER.search(text, len(text) if line_end == -1 else line_end + 1)
        zones.append((match.start(), following.start() if following else len(text)))
    return zones


def mutatis_codes(text):
    found = []
    for cue in MUTATIS_CUE.finditer(text):
        line_start = text.rfind("\n", 0, cue.start()) + 1
        segment_start = max(line_start, cue.start() - 200)
        segment = text[segment_start:cue.start()]
        codes = [match for match in CODE_ONLY.finditer(segment)]
        if not codes:
            continue
        nearest = codes[-1]
        if re.search(r"각각\s*$", segment):
            topic = max(segment.rfind("는 "), segment.rfind("은 "))
            chosen = [match for match in codes if match.start() > topic] or [nearest]
        else:
            if cue.start() - (segment_start + nearest.start()) > 80 + len(nearest[0]):
                continue
            chosen = [nearest]
        for match in chosen:
            found.append((code_value(match["code"]), segment_start + match.start(), cue.end()))
    return found


def text_relations(index, counts):
    out = []
    for row in live_rows(index.ledgers):
        text = current_text(row)
        zones = note_zones(text) if row["series"] == "hira_guideline" else []
        day = row["valid_from"]
        subject = revision_node(row)
        seen = set()

        def add(kind, target, start, end, attributes):
            status = "confirmed"
            if kind == "references" and (any(low <= start < high for low, high in zones) or (
                    attributes["cue"] in {"「」", "고시 번호"} and mention_only(text, start, end))):
                kind, status = "mentions", "extracted"
            sentence = text_sentence(text, start, end)
            signature = (kind, target["type"], target["id"], sentence)
            if signature in seen:
                return
            seen.add(signature)
            attributes = dict(attributes, branch=clause_branch(text, start), offset=start)
            if target.get("revision_id"):
                attributes["edition"] = {"pinned_revision": target["revision_id"], "pinned_on": day,
                                         "query_rule": "인용일에 시행 중인 판을 고정해 기록함. 조회일에는 같은 항목에서 "
                                                       "그날 시행 중인 판을 따름"}
            if EXCEPTION.search(sentence):
                attributes["exception_wording"] = True
            try:
                evidence = [source_evidence(row, "subject", sentence)]
                out.append(build(kind, subject, target, evidence, interval_of(row), "text_pattern", status,
                                 attributes=attributes))
                counts[kind, row["series"], target.get("resolution", "resolved")] += 1
            except RelationError:
                counts[kind, row["series"], "invalid_evidence"] += 1

        for code, start, end in mutatis_codes(text):
            add("applies_mutatis_mutandis", code_node(code), start, end,
                {"cue": "준용", "schedule": "건강보험 행위 급여·비급여 목록표 및 급여 상대가치점수"})
        for match in QUOTED.finditer(text):
            name = " ".join(match[1].split())
            stripped = re.sub(r"\s*\((?:보건복지부\s*)?고시[^)]*\)\s*$", "", name).strip()
            stripped = re.sub(r"\s*\(고시\s*제[^)]*\)", "", stripped).strip()
            after = text[match.end():match.end() + 30]
            matches = {pair for pair in index.titles.get(key(stripped), set())
                       if pair != (row["series"], row["item_id"])}
            target = resolved_target(index, matches, day, stripped) if matches else None
            if target is None:
                if not DOCUMENT_NAME.search(stripped):
                    counts["references", row["series"], "quoted_term_skipped"] += 1
                    continue
                target = document_target(index, stripped)
            kind = "applies_mutatis_mutandis" if re.match(r"\s*(?:을|를)?\s*준용", after) else "references"
            add(kind, target, match.start(), match.end(), {"cue": "「」"})
        for match in CODE_REFERENCE.finditer(text):
            code = code_value(match["code"])
            items = {pair for pair in index.codes.get(code, set()) if pair != (row["series"], row["item_id"])}
            target = resolved_target(index, items, day, code) if items else None
            if target is None:
                target = code_node(code, "unresolved")
            attributes = {"cue": match["cue"]}
            if match["clause"]:
                attributes["target_clause"] = " ".join(match["clause"].split())
            add("references", target, match.start(), match.end(), attributes)
        for match in NOTICE_CITE.finditer(text):
            number = f"{match[1]}-{int(match[2])}"
            if number == row["source"].get("notice_no"):
                continue
            target = {"type": "notice", "id": number, "label": f"고시 제{number}호",
                      "resolution": "resolved" if number in index.notices else "external"}
            add("references", target, match.start(), match.end(), {"cue": "고시 번호"})
    return out


PRODUCT_NAME = re.compile(r"\(\s*품\s*명[^()]*(?:\([^()]*\)[^()]*)*\)")
GROUP_SPLIT = re.compile(r"(?<=제)\s*,\s*(?=[A-Za-z])")
LATIN_NAME = re.compile(r"(?:\d-|[αβγ]-)?[A-Za-z][A-Za-z0-9 ,.'\-+/αβγ]*")
LOCANT = re.compile(r"\((\d+)\)(?=-)")
UNIT_STRENGTH = re.compile(r"\s+\d+(?:\.\d+)?\s*(?:U|단위)(?![A-Za-z가-힣])")
FORM_TAIL = re.compile(r"^(?P<latin>[A-Za-z][A-Za-z0-9 ,.'\-+/αβγ]*?)\s+(?P<tail>[가-힣]+(?:\s+[가-힣]+)*)$")
LIST_TAIL = re.compile(r"외|등|및")
CLASS_PREFIX = re.compile(r"^(?P<prefix>.*[가-힣]제)\s+(?P<name>[A-Za-z][^가-힣]*)$")
DRUG_CLASS = re.compile(r"(?i)\b(?:agonists?|antagonists?|inhibitors?|blockers?|analogu?es?|analogs?|modulators?|"
                        r"surfactants?)\s*(?:\+|$)")


def drug_groups(title):
    marked = PRODUCT_NAME.sub("\x00", " ".join(title.split()))
    pieces = [piece.strip(" ,") for chunk in marked.split("\x00") for piece in GROUP_SPLIT.split(chunk)]
    groups = []
    for group in filter(None, pieces):
        head = re.split(r"\s*\((?!\d+\)-)", group, maxsplit=1)[0].strip(" ,")
        name = ROUTES.sub("", head).strip(" ,")
        normal = UNIT_STRENGTH.sub("", unicodedata.normalize("NFKC", name))
        prefixed = CLASS_PREFIX.match(normal)
        if prefixed:
            normal = prefixed["name"].strip(" ,")
        tail = FORM_TAIL.match(" ".join(STRENGTH.sub(" ", normal).split()))
        if tail and not LIST_TAIL.search(tail["tail"]) and re.search(r"[A-Za-z]{4,}", tail["latin"]):
            normal = tail["latin"]
        normal = re.sub(r"(?<=[A-Za-z])\s*[·ㆍ]\s*(?=[A-Za-z])", " + ", normal)
        if "복합" in head:
            normal = re.sub(r"\s+및\s+", " + ", normal)
        if not name or not LATIN_NAME.fullmatch(LOCANT.sub(r"\1", " ".join(STRENGTH.sub(" ", normal).split())) or "-"):
            groups.append((head, None))
            continue
        if DRUG_CLASS.search(normal):
            groups.append((head, "class"))
            continue
        components = []
        for piece in [normal] if FACTOR_INN.search(normal) else re.split(r"\s*\+\s*", normal):
            current = ""
            for chunk in piece.split(",") if not FACTOR_INN.search(piece) else [piece]:
                if current and (re.search(rf"(?:{STRENGTH.pattern})\s*$", current) and re.match(r"\s*[A-Za-z]", chunk)
                                or re.match(r"\s*[A-Z][a-z]", chunk)):
                    components.append(current)
                    current = chunk
                else:
                    current = f"{current},{chunk}" if current else chunk
            components.append(current)
        names = []
        for component in components:
            label = " ".join(STRENGTH.sub(" ", component).split()).strip(" ,")
            if label:
                names.append(label)
        groups.append((head, names or None))
    return groups


def title_targets(rows):
    targets = {}
    for row in rows:
        found = []
        for _, names in drug_groups(row["title"]):
            if names and names != "class":
                target = drug_target(names)
                if target["id"] not in {node["id"] for node in found}:
                    found.append(target)
        if found:
            targets[row["item_id"]] = found
    return dict(sorted(targets.items()))


def drug_route(head):
    found = ROUTES.search(head) or ROUTE_WORD.search(head)
    return " ".join(found[0].split()) if found else ""


def drug_target(names):
    if len(names) == 1:
        return {"type": "ingredient", "id": ingredient_id(names[0]), "label": names[0]}
    parts = [ingredient_id(name) for name in names]
    return {"type": "ingredient_combination", "id": " + ".join(parts), "label": " + ".join(names), "parts": parts}


LISTED_CODE = re.compile(rf"(?:,|，|·|및|와|과)\s*(?P<code>{CODE})(?![0-9])")
TOPIC = re.compile(r"(?:은|는)\s")
SCORING = re.compile(r"소정\s*점수(?:로|를)\s*(?:산정|적용)")
FEE_LINE = re.compile(r"소정\s*점수에\s*포함|별도\s*(?:로\s*)?(?:산정|인정)\s*하지\s*(?:아니|않)|"
                      r"산정\s*하지\s*(?:아니|않)|별도\s*산정\s*(?:불가|할\s*수\s*없)")
ABSORB = re.compile(r"소정\s*점수(?P<absorb>에\s*포함|(?:로|를)\s*(?:산정|적용))")
SUBJECT_MARK = re.compile(r"(?<![하되있없않또])는\s|(?<![같받높넣적많않없있])은\s")
CLAUSE = re.compile(r"\s시\s|경우|(?:[가-힣][가이을를]|으로|에서|하여|하고|하며|되어|되는|하는)\s")
CASE_CLAUSE = re.compile(r"경우(?:에는|에도|에|는)?\s*$")
CHAIN = re.compile(r"(?:,|，|·|\s및|\s또는|(?<!결)[와과])\s*$")
FEE_ROLES = {"scoring": "다른 행위의 소정점수를 빌려 씀", "absorber": "이 행위의 소정점수에 포함됨",
             "fee": "산정 제한 문장에서 함께 언급됨"}
EFFECTS = {"included": "다른 행위의 소정점수에 포함됨", "separate": "별도로 산정하지 않음"}


def chained(matches, last, floor=0):
    picked = [last]
    while last > 0 and matches[last - 1].start() >= floor:
        between = matches[last - 1].string[matches[last - 1].end():matches[last].start()]
        if not CHAIN.search(between) or ". " in between or SUBJECT_MARK.search(between):
            break
        last -= 1
        picked.append(last)
    return picked


def fee_roles(line, role):
    matches = list(CODE_ONLY.finditer(line))
    roles = {}
    bounds = [0, *(item.end() for item in re.finditer(r"(?<=[함됨음임])\.\s", line)), len(line)]
    for begin, end in zip(bounds, bounds[1:]):
        for absorb in ABSORB.finditer(line, begin, end):
            topics = [item.end() for item in SUBJECT_MARK.finditer(line, begin, absorb.start())]
            floor = topics[-1] if topics else begin
            inside = [index for index, item in enumerate(matches)
                      if floor <= item.start() and item.end() <= absorb.start()]
            if inside:
                for index in chained(matches, inside[-1], floor):
                    roles.setdefault(index, "absorber" if absorb["absorb"].startswith("에") else "scoring")
        for negative in FEE_LINE.finditer(line, begin, end):
            topics = list(SUBJECT_MARK.finditer(line, begin, negative.start()))
            if not topics:
                continue
            before = [index for index, item in enumerate(matches)
                      if begin <= item.start() and item.end() <= topics[-1].start()]
            if not before or CLAUSE.search(line, matches[before[-1]].end(), topics[-1].start()):
                continue
            effect = ("subject" if CASE_CLAUSE.search(line[topics[-1].end():negative.start()])
                      else "included" if negative[0].startswith("소정") else "separate")
            for index in chained(matches, before[-1], begin):
                roles.setdefault(index, effect)
    return [(code_value(item["code"]), roles.get(index, role)) for index, item in enumerate(matches)]


CONTINUED_ITEM = re.compile(r"(?:,|및)\s*\((\d{2})\)")


def title_codes(title):
    matches = list(CODE_ONLY.finditer(title))
    codes = []
    for index, match in enumerate(matches):
        code = code_value(match["code"])
        codes.append((code, match.start()))
        base = re.match(r"(.*)\(\d{2}\)$", code)
        if base:
            end = matches[index + 1].start() if index + 1 < len(matches) else len(title)
            codes.extend((f"{base[1]}({item[1]})", item.start()) for item in CONTINUED_ITEM.finditer(title, match.end(), end))
    return codes


def within(longer, shorter):
    return longer.startswith(shorter) and not (shorter[-1:].isdigit() and re.match(r"[-0-9]", longer[len(shorter):]))


def same_family(code, titled):
    return any(within(code, named) or within(named, code) for named in titled)


def benefit_codes(row, counts=None, fees=None):
    found = []
    title = " ".join(row["title"].split())
    titled = []
    for code, start in title_codes(title):
        titled.append(code)
        found.append((code, title, "title_code", "title", "title_start" if start == 0 else "title", None))
    for line in current_text(row).split("\n"):
        match = LEADING_TEXT_CODE.match(line)
        if not match or "준용" in line:
            continue
        topic = TOPIC.search(line, match.end("code"))
        scoring = SCORING.search(line)
        quote = " ".join(line.split())[:300]
        role = "fee" if FEE_LINE.search(line) else "scoring" if scoring and not titled else None
        if role:
            if counts is not None:
                counts["applies_to", row["series"], f"{role}_code_line"] += 1
            for code, part in fee_roles(line, role):
                if part in EFFECTS or part == "subject":
                    if counts is not None and titled and not same_family(code, titled):
                        counts["applies_to", row["series"], "fee_subject_outside_title_codes"] += 1
                    found.append((code, quote, "text_code", "text", "fee_line_subject", part))
                    if part == "subject" and counts is not None:
                        counts["applies_to", row["series"], "fee_subject_effect_unclear"] += 1
                elif fees is not None:
                    fees.append((code, quote, part))
            continue
        head = line[:topic.start()] if topic else line
        listed = [] if scoring else [item["code"] for item in LISTED_CODE.finditer(head, match.end("code"))]
        codes = [code_value(code) for code in (match["code"], *listed)]
        for code in codes:
            if titled and not same_family(code, titled):
                if counts is not None:
                    counts["applies_to", row["series"], "text_code_outside_title_codes"] += 1
                continue
            found.append((code, quote, "text_code", "text",
                          "line_start" if code == code_value(match["code"]) else "line_list", None))
    return found


def applies_to_relations(index, counts):
    out = []
    for row in live_rows(index.ledgers):
        series = row["series"]
        subject = revision_node(row)
        if series in {"mohw_benefit", "hira_guideline"}:
            done = set()
            fees = []
            found = benefit_codes(row, counts, fees)
            effects = {}
            for code, quote, method, field, position, effect in found:
                if effect in EFFECTS:
                    effects.setdefault(code, (effect, quote))
            for code, quote, method, field, position, effect in found:
                if code in done:
                    continue
                done.add(code)
                try:
                    evidence = [source_evidence(row, "subject", quote, field=field)]
                    attributes = {"named_at": position}
                    if code in effects:
                        effect, line = effects[code]
                        attributes["effect"] = EFFECTS[effect]
                        if line != quote:
                            evidence.append(source_evidence(row, "subject", line))
                        counts["applies_to", series, f"effect_{effect}"] += 1
                    out.append(build("applies_to", subject, code_node(code), evidence, interval_of(row), method,
                                     "confirmed", attributes=attributes))
                    counts["applies_to", series, method] += 1
                except RelationError:
                    counts["applies_to", series, "invalid_evidence"] += 1
            if not done:
                counts["applies_to", series, "no_named_code"] += 1
            named = set()
            for code, quote, role in fees:
                if code in done or (code, role) in named:
                    continue
                named.add((code, role))
                try:
                    out.append(build("mentions", subject, code_node(code), [source_evidence(row, "subject", quote)],
                                     interval_of(row), "text_pattern", "extracted",
                                     attributes={"fee_line": FEE_ROLES[role]}))
                    counts["mentions", series, f"{role}_code"] += 1
                except RelationError:
                    counts["mentions", series, "invalid_evidence"] += 1
        elif series == "mohw_drug":
            out += drug_title_relations(row, interval_of(row), {}, counts)
        else:
            counts["applies_to", series, "not_extracted"] += 1
    for row in deleted_only(index.ledgers["mohw_drug"]):
        interval = {"start": None, "start_unknown": True, "end": row["valid_from"]}
        out += drug_title_relations(row, interval, {"ended_by": "deletion"}, counts)
    return out


def deleted_only(rows):
    live = {row["item_id"] for row in rows if row["status"] == "in_force"}
    for row in rows:
        if row["status"] == "deleted" and row["item_id"] not in live and row["valid_from"] \
                and PUBLISHERS[row["source"]["publisher"]] == "보건복지부" and not row["source"].get("observation_kind"):
            yield row


def drug_title_relations(row, interval, extra, counts):
    out, series, subject = [], row["series"], revision_node(row)
    seen = set()
    for head, names in drug_groups(row["title"]):
        if names == "class":
            counts["applies_to", series, "drug_class_not_ingredient"] += 1
            continue
        if not names:
            counts["applies_to", series, "title_not_ingredient"] += 1
            continue
        target = drug_target(names)
        if target["id"] in seen:
            counts["applies_to", series, "same_ingredient_again"] += 1
            continue
        seen.add(target["id"])
        try:
            evidence = [source_evidence(row, "subject", head, field="title")]
            out.append(build("applies_to", subject, target, evidence, interval, "title_ingredient",
                             "confirmed", attributes={"route": drug_route(head), **extra}))
            counts["applies_to", series, target["type"]] += 1
        except RelationError:
            counts["applies_to", series, "invalid_evidence"] += 1
    return out


def regimen_components(title):
    text = re.sub(r"주\s*\d+", "", title)
    text = re.sub(r"\([^()]*\)", " ", text)
    pieces = [piece.strip(" .,:") for piece in re.split(r"\s*[+±→/]\s*", text) if piece.strip(" .,:")]
    return pieces


def regimen_size(title):
    text = re.sub(r"주\s*\d+", "", title)
    depth, pieces, current = 0, [], ""
    for char in text:
        depth = depth + 1 if char == "(" else max(depth - (char == ")"), 0)
        if depth == 0 and char in "+±→/":
            pieces.append(current)
            current = ""
        else:
            current += char
    return sum(1 for piece in [*pieces, current] if piece.strip(" .,:"))


HEADING_NUMBER = re.compile(r"^\s*(?:[0-9]{1,2}|[가-하]|[IVXⅠ-Ⅻ]+)\s*[.)]\s*")


def regimen_indication(path):
    parts = [" ".join(HEADING_NUMBER.sub("", part).split()) for part in path[2:]]
    return " · ".join(part for part in parts if part)


COMPONENT_NAMES = {"5 fu": ("ingredient", "fluorouracil"), "platinum": ("ingredient_group", "platinum")}


def parent_relations(index, counts, normalized, groups, digests):
    out = []
    for row in index.ledgers["hira_onc"]:
        if row["status"] != "in_force" or not row["item_id"].startswith("Ⅰ/"):
            continue
        subject = {"type": "regimen", "series": "hira_onc", "id": row["item_id"], "revision_id": row["revision_id"],
                   "notice_no": row["source"].get("notice_no") or "", "label": row["title"]}
        if indication := regimen_indication(row.get("path") or ()):
            subject["indication"] = indication
        for piece in regimen_components(row["title"]):
            if not known(piece):
                counts["parent_of", "hira_onc", "unknown_component"] += 1
                continue
            if acronym(piece):
                counts["parent_of", "hira_onc", "regimen_acronym_skipped"] += 1
                continue
            spelled = ingredient_key(title_names()[3].get(piece.casefold(), piece))
            kind, spelled = COMPONENT_NAMES.get(spelled, ("ingredient_group" if spelled in groups else "ingredient",
                                                          spelled))
            target = {"type": kind, "id": spelled, "label": piece}
            try:
                evidence = [source_evidence(row, "subject", " ".join(row["title"].split()), field="title",
                                            artifacts=index.artifacts)]
                out.append(build("parent_of", subject, target, evidence, interval_of(row), "regimen_title",
                                 "confirmed", attributes={"anchor": [row["series"], row["revision_id"]],
                                                          "regimen_components": regimen_size(row["title"])}))
                counts["parent_of", "hira_onc", "regimen_component"] += 1
            except RelationError:
                counts["parent_of", "hira_onc", "invalid_evidence"] += 1
    entries = {}
    for document in normalized.get("mohw_drug", ()):
        for entry in document["entries"]:
            if entry.get("action") != "notice":
                entries[document["version"]["행정규칙일련번호"], entry["attachment_ordinal"],
                        entry["block_identity"]] = entry
    for row in index.ledgers["mohw_drug"]:
        if row["status"] != "in_force" or PUBLISHERS[row["source"]["publisher"]] != "보건복지부":
            continue
        entry = entries.get(drug_locator(row["source"]))
        if not entry or not entry.get("class_no") or not entry.get("class_header"):
            counts["parent_of", "mohw_drug", "no_class_header"] += 1
            continue
        header = entry["class_header"]
        code = entry["class_no"]
        if not header.startswith(f"[{code}]") and not header.replace(" ", "").startswith(f"[{code}]"):
            counts["parent_of", "mohw_drug", "header_without_code"] += 1
            continue
        label = row["path"][-1] if row["path"] and row["path"][-1].startswith("[") else f"[{code}]"
        subject = {"type": "classification", "series": "mohw_drug", "id": f"[{code}]", "label": label}
        target = criterion_node(row)
        evidence = [source_evidence(row, "subject", header.split("\n")[0][:200], field="class_header")]
        out.append(build("parent_of", subject, target, evidence, interval_of(row), "ledger_path", "confirmed",
                         attributes={"anchor": [row["series"], row["revision_id"]]}))
        counts["parent_of", "mohw_drug", "class_header"] += 1
    by_locator = {}
    for document in normalized.get("mohw_benefit", ()):
        number = document["version"]["발령번호"]
        for position, entry in enumerate(document["entries"]):
            by_locator[number, json.dumps(entry["locator"], sort_keys=True)] = (document, position)
    for row in index.ledgers["mohw_benefit"]:
        if row["status"] != "in_force" or row["source"].get("observation_kind") \
                or PUBLISHERS[row["source"]["publisher"]] != "보건복지부" or "comparison" not in row["source"]["locator"]:
            continue
        found = by_locator.get((row["source"]["notice_no"], json.dumps(row["source"]["locator"], sort_keys=True)))
        if not found:
            counts["parent_of", "mohw_benefit", "no_entry"] += 1
            continue
        document, position = found
        instructions = [instruction for instruction in document.get("instructions", ())
                        if position in instruction.get("target_entries", ())]
        domain, path = benefit_path("mohw_benefit", tuple(row["path"]))
        if len(path) < 2 or domain == "미분류":
            counts["parent_of", "mohw_benefit", "no_chapter"] += 1
            continue
        chapter = row["path"][-1]
        quote = None
        for instruction in instructions:
            body = instruction["text"]
            at = body_key(body).find(body_key(chapter))
            if at != -1 and body_key(chapter):
                quote = chapter_quote(body, chapter)
                break
        if not quote:
            counts["parent_of", "mohw_benefit", "chapter_not_in_instruction"] += 1
            continue
        attachment_sha = digests.get((row["source"]["sequence"], instruction["attachment_ordinal"]))
        if not attachment_sha:
            counts["parent_of", "mohw_benefit", "instruction_attachment_unknown"] += 1
            continue
        evidence = [{"role": "instruction", "publisher": "보건복지부", "notice_no": row["source"]["notice_no"],
                     "sequence": row["source"]["sequence"], "series": "mohw_benefit",
                     "revision_id": row["revision_id"], "field": "instruction",
                     "attachment": {"ordinal": instruction["attachment_ordinal"], "sha256": attachment_sha},
                     "locator": {"instruction": instruction["ordinal"]}, "quote": quote}]
        subject = {"type": "classification", "series": "mohw_benefit", "id": "/".join(path[:2]),
                   "label": " › ".join(path[:2])}
        out.append(build("parent_of", subject, criterion_node(row), evidence, interval_of(row), "ledger_path",
                         "confirmed", attributes={"anchor": [row["series"], row["revision_id"]]}))
        counts["parent_of", "mohw_benefit", "instruction_chapter"] += 1
    return out


def chapter_quote(body, chapter):
    pattern = r"\s*".join(re.escape(character) for character in re.sub(r"\s+", "", chapter))
    match = re.search(pattern, body)
    if not match:
        return None
    return match[0]


def comparison_successions(index, counts):
    found = {}
    rows = index.ledgers["mohw_benefit"]
    bodies = defaultdict(list)
    for row in rows:
        if row["status"] == "in_force" and not row["source"].get("observation_kind") and row["valid_from"]:
            bodies[body_key(row["text"])].append(row)
    for prior in rows:
        if prior["source"].get("observation_kind") != "comparison_prior":
            continue
        boundary = prior["valid_to"]
        if len(body_key(prior["text"])) < 30 or not boundary:
            continue
        holders = [row for row in bodies.get(body_key(prior["text"]), ())
                   if row["valid_from"] < boundary and (row["valid_to"] is None or row["valid_to"] >= boundary)]
        successors = [row for row in index.items["mohw_benefit", prior["item_id"]]
                      if row.get("supersedes") == prior["revision_id"] and row["valid_from"] == boundary
                      and row["status"] == "in_force"]
        if not holders:
            continue
        if len(successors) != 1:
            counts["succeeds", "mohw_benefit", "no_successor_revision"] += len(holders)
            continue
        successor, = successors
        for holder in holders:
            if holder["item_id"] == successor["item_id"]:
                counts["succeeds", "mohw_benefit", "comparison_same_item"] += 1
                continue
            found[holder["revision_id"], successor["revision_id"]] = (holder, successor, [
                source_evidence(prior, "comparison_old", head(prior["text"]), side="old"),
                source_evidence(successor, "comparison_new", head(successor["text"]), side="new"),
                source_evidence(holder, "target", head(holder["text"])),
            ])
    return found


OPEN_PREDECESSOR = "선행 항목이 승계일 뒤에도 원장에서 열려 있음"
REVIEWED_CONFLICT = "검토된 이력 상충: 두 기준이 함께 시행 중으로 남음({end}까지 검토)"


def predecessor_open(index, holder, start):
    return any(row["status"] == "in_force" and not row["source"].get("observation_kind") and row["valid_from"]
               and row["valid_from"] < start and (row["valid_to"] is None or row["valid_to"] > start)
               for row in index.items[holder["series"], holder["item_id"]])


def decision_evidence(decision_file, reviewed_on, pair, claim=None):
    evidence = {"role": "decision", "decision": decision_file["path"], "sha256": decision_file["sha256"],
                "reviewed_on": reviewed_on, "pair": pair}
    if claim is not None:
        evidence["claim"] = claim
    return evidence


def operative(rows):
    return [row for row in rows if not row["source"].get("observation_kind") and row["valid_from"]]


def claim_rows(index, claim):
    series = claim["series"]
    old = [row for row in operative(index.items.get((series, claim["predecessor"]["item_id"]), ()))
           if row["valid_from"] == claim["predecessor"]["valid_from"]
           and row["source"].get("notice_no") == claim["predecessor"]["notice_no"]]
    new = [row for row in operative(index.items.get((series, claim["successor"]["item_id"]), ()))
           if row["valid_from"] == claim["end"] and row["status"] == "in_force"]
    return (old[0] if len(old) == 1 else None), (new[0] if len(new) == 1 else None)


def title_evidence(new, old):
    return [source_evidence(new, "subject", new["title"].split("\n")[0], field="title"),
            source_evidence(old, "target", old["title"].split("\n")[0], field="title")]


def succession_record(index, old, new, evidence, start, method, reasons, attributes, conflict=False):
    old_domain = benefit_path(old["series"], tuple(old["path"]))[0] if old["series"] == "mohw_benefit" else None
    new_domain = benefit_path(new["series"], tuple(new["path"]))[0] if new["series"] == "mohw_benefit" else None
    attributes = dict(attributes, predecessor_valid_to=old["valid_to"], anchor=[new["series"], new["revision_id"]])
    if old_domain:
        attributes.update(old_domain=old_domain, new_domain=new_domain)
    reasons = list(reasons)
    if predecessor_open(index, old, start) and not conflict:
        reasons.append(OPEN_PREDECESSOR)
    status = "history_conflict" if reasons else "confirmed"
    return build("succeeds", criterion_node(new), criterion_node(old), evidence, {"start": start, "end": None},
                 method, status, reason="; ".join(reasons) or None, attributes=attributes)


def tracked_successions(index, counts, claims, conflicts, decision_files):
    out = []
    found = comparison_successions(index, counts)
    used = set()
    for claim in claims:
        series = claim["series"]
        if claim["treatment"] == "merge":
            moved = not index.items.get((series, claim["predecessor"]["item_id"]))
            counts["succeeds", series, "merge/one_item" if moved else "merge/predecessor_still_present"] += 1
            continue
        old, new = claim_rows(index, claim)
        if old is None or new is None:
            counts["succeeds", series, "rename/revision_not_found"] += 1
            continue
        pair = [old["revision_id"], new["revision_id"]]
        key_fields = {"predecessor": claim["predecessor"]["item_id"], "successor": claim["successor"]["item_id"],
                      "end": claim["end"]}
        decision = decision_evidence(decision_files["ledger"], claim["reviewed_on"], pair, key_fields)
        comparison = found.get(tuple(pair))
        used.add(tuple(pair))
        evidence = (comparison[2] if comparison else title_evidence(new, old)) + [decision]
        method = "comparison_old_cell" if comparison else "reviewed_decision"
        attributes = {"treatment": "rename", "finding": claim["finding"]}
        record = succession_record(index, old, new, evidence, claim["end"], method, [], attributes)
        counts["succeeds", series, f"rename/{record['review']['status']}"] += 1
        out.append(record)
    for conflict in conflicts:
        old = index.rows.get(("mohw_benefit", conflict["revision_ids"][0]))
        new = index.rows.get(("mohw_benefit", conflict["revision_ids"][1]))
        if old is None or new is None:
            counts["succeeds", "mohw_benefit", "conflict/revision_not_found"] += 1
            continue
        pair = list(conflict["revision_ids"])
        comparison = found.get(tuple(pair))
        used.add(tuple(pair))
        evidence = (comparison[2] if comparison else title_evidence(new, old)) + [
            decision_evidence(decision_files["conflicts"], conflict["reviewed_on"], pair)]
        attributes = {"conflict_until": conflict["end"]}
        try:
            record = succession_record(index, old, new, evidence, conflict["start"],
                                       "comparison_old_cell" if comparison else "reviewed_decision",
                                       [REVIEWED_CONFLICT.format(end=conflict["end"])], attributes, conflict=True)
        except RelationError:
            counts["succeeds", "mohw_benefit", "conflict/invalid"] += 1
            continue
        counts["succeeds", "mohw_benefit", "conflict/history_conflict"] += 1
        out.append(record)
    for pair, (holder, successor, evidence) in sorted(found.items()):
        if pair in used:
            continue
        out.append(build("candidate", criterion_node(successor), criterion_node(holder), evidence,
                         {"start": successor["valid_from"], "end": None}, "comparison_not_tracked", "candidate",
                         attributes={"proposed_kind": "succeeds",
                                     "note": "대비표 현행 칸이 다른 항목 본문과 같지만 승계 검토 기록에 없음"}))
        counts["candidate", "mohw_benefit", "comparison_not_tracked"] += 1
    return out


def republish_proposals(index, counts, audit, drug_popups, popup_files):
    out = []
    rows = index.rows
    for event in audit.get("portal_reconciliation", ()):
        revision = rows.get(("mohw_benefit", event.get("revision_id")))
        if not revision or event.get("successor_banner"):
            counts["republishes", "mohw_benefit", "no_revision_or_banner"] += 1
            continue
        source = revision["source"]
        if revision["status"] != "in_force" or not revision["text"].strip():
            counts["republishes", "mohw_benefit", "deleted_or_empty"] += 1
            continue
        if (PUBLISHERS[source["publisher"]] != "보건복지부" or hira_text(revision)
                or event.get("outcome") == "applied_portal" or source.get("observation_kind")):
            counts["republishes", "mohw_benefit", "circular_excluded"] += 1
            continue
        path = popup_files.get(event["id"])
        if not path:
            counts["republishes", "mohw_benefit", "popup_missing"] += 1
            continue
        grade = event["evidence_grade"]
        out.append(proposal(revision, event["id"], path, event["notice_no"], grade))
        counts["republishes", "mohw_benefit", grade] += 1
    by_notice = defaultdict(list)
    for row in index.ledgers["mohw_drug"]:
        if PUBLISHERS[row["source"]["publisher"]] == "보건복지부" and row["status"] == "in_force":
            by_notice[row["source"]["notice_no"]].append(row)
    for popup in drug_popups:
        number = re.search(r"(\d{4}-\d+)", popup.get("basis") or "")
        if not number:
            counts["republishes", "mohw_drug", "no_basis_notice"] += 1
            continue
        title = key(re.sub(r"\s*\(\s*품\s*명.*$", "", popup["title"]))
        matches = [row for row in by_notice.get(number[1], ())
                   if key(re.sub(r"\s*\(\s*품\s*명.*$", "", row["title"])) == title]
        path = popup_files.get(popup["id"])
        if not path:
            counts["republishes", "mohw_drug", "popup_missing"] += 1
            continue
        if len(matches) != 1:
            counts["republishes", "mohw_drug", "no_unique_revision"] += 1
            continue
        out.append(proposal(matches[0], popup["id"], path, number[1], "notice_title"))
        counts["republishes", "mohw_drug", "notice_title"] += 1
    return out


def proposal(revision, popup_id, path, notice, grade):
    subject = {"type": "hira_posting", "id": popup_id, "label": popup_id}
    target = revision_node(revision)
    posting = {"role": "posting", "publisher": "건강보험심사평가원", "notice_no": notice,
               "attachment": {"sha256": path["sha256"], "artifact": path["artifact"]},
               "locator": {"popup_id": popup_id, "field": "view"}, "quote": revision["title"].split("\n")[0][:200]}
    evidence = [posting, source_evidence(revision, "target", head(revision["text"]))]
    kind, method, status = (("candidate", "popup_title_category", "candidate") if grade == "title_category_candidate"
                            else ("republishes", "popup_text_match", "pending"))
    record = {"kind": kind, "subject": subject, "target": target, "evidence": evidence,
              "interval": interval_of(revision), "method": method, "review": {"status": status},
              "attributes": {"grade": grade, "anchor": [revision["series"], revision["revision_id"]],
                             "proposed_kind": "republishes"}}
    if status == "pending":
        return record
    return finish(record)


def title_candidates(index, counts, linked):
    out = []
    groups = defaultdict(list)
    for (series, item), rows in index.items.items():
        if series == "hira_onc":
            continue
        live = [row for row in rows if not row["source"].get("observation_kind") and row["status"] == "in_force"]
        if not live:
            continue
        title = live[-1]["title"]
        if series == "mohw_drug":
            title = re.sub(r"\s*\(\s*품\s*명.*$", "", title)
        groups[series, key(title)].append(live)
    for (series, _), members in groups.items():
        if len(members) < 2:
            continue
        members.sort(key=lambda rows: rows[0]["valid_from"] or "")
        for left in range(len(members)):
            for right in range(left + 1, len(members)):
                older, newer = members[left][-1], members[right][0]
                pair = frozenset((older["item_id"], newer["item_id"]))
                if pair in linked:
                    counts["candidate", series, "already_linked"] += 1
                    continue
                attributes = {"proposed_kind": "succeeds"}
                if series == "mohw_benefit":
                    old_domain = benefit_path(series, tuple(older["path"]))[0]
                    new_domain = benefit_path(series, tuple(newer["path"]))[0]
                    attributes.update(old_domain=old_domain, new_domain=new_domain,
                                      class_move=old_domain != new_domain)
                elif series == "mohw_drug":
                    attributes["class_move"] = older["path"][-1:] != newer["path"][-1:]
                try:
                    evidence = [source_evidence(newer, "subject", newer["title"].split("\n")[0], field="title"),
                                source_evidence(older, "target", older["title"].split("\n")[0], field="title")]
                    interval = interval_of(newer)
                    interval["end"] = None
                    interval.pop("end_unknown", None)
                    out.append(build("candidate", criterion_node(newer), criterion_node(older), evidence, interval,
                                     "title_match", "candidate", attributes=attributes))
                    counts["candidate", series, "title_match"] += 1
                except RelationError:
                    counts["candidate", series, "invalid_evidence"] += 1
    return out


def extract(ledgers, *, registry, normalized, claims, conflicts, audit, drug_popups, popup_files,
            groups, decision_files, digests):
    counts = Counter()
    index = Index(ledgers, registry)
    relations = []
    relations += tracked_successions(index, counts, claims, conflicts, decision_files)
    linked = {frozenset((record["subject"]["id"], record["target"]["id"])) for record in relations}
    relations += text_relations(index, counts)
    relations += applies_to_relations(index, counts)
    relations += parent_relations(index, counts, normalized, groups, digests)
    proposals = republish_proposals(index, counts, audit, drug_popups, popup_files)
    pending = [record for record in proposals if record["review"]["status"] == "pending"]
    relations += [record for record in proposals if record["review"]["status"] != "pending"]
    relations += title_candidates(index, counts, linked)
    unique = {}
    for record in relations:
        validate(record)
        if record["id"] in unique:
            counts[record["kind"], record["subject"].get("series") or record["target"].get("series", "-"),
                   "duplicate_dropped"] += 1
            continue
        unique[record["id"]] = record
    return list(unique.values()), pending, counts, index
