from collections import Counter, defaultdict
from difflib import SequenceMatcher
from functools import lru_cache
from hashlib import sha256
import json
from pathlib import Path
import random
import re
import unicodedata

from pypdf import PdfReader

from drug_criteria.contracts.relations import RelationError, finish, validate
from drug_criteria.parsing.documents import ExtractionError, checked_hwp_tables, extract_document
from drug_criteria.parsing.hira_drug import Popup


RAW_ROOTS = ("raw", "raw_benefit", "raw_law_pre2018")
CONFIRMED = {"confirmed"}


def folded(text):
    text = unicodedata.normalize("NFKC", text or "").replace("​", "")
    text = re.sub(r"[\s·ㆍ‧∙・‘’“”'\"`]+", "", text)
    return text.casefold()


def cell_texts(cell):
    yield cell.get("text") or ""
    for table in cell.get("nested") or ():
        for inner in table.get("cells", ()):
            yield from cell_texts(inner)


class Sources:
    def __init__(self, data, root=None):
        self.data = Path(data)
        self.root = Path(root) if root else None
        self.attachments = {}
        for root in RAW_ROOTS:
            for meta in sorted((self.data / root).glob("*/meta.json")):
                manifest = json.loads(meta.read_text(encoding="utf-8"))
                sequence = manifest["version"]["행정규칙일련번호"]
                for entry in manifest["attachments"]:
                    if entry.get("stored_name"):
                        self.attachments[sequence, entry["ordinal"]] = (meta.parent / entry["stored_name"],
                                                                        entry["sha256"], entry.get("format", ""))
        self.popups = {}
        for folder in ("hira_portal/raw_benefit", "hira_portal/raw"):
            for path in sorted((self.data / folder).glob("popup-*-*-*.html")):
                date, registration, number = path.stem.split("-")[1:4]
                self.popups.setdefault(f"{date}/{registration}/{str(int(number))}", path)
        self.instructions = {}
        for document in sorted((self.data / "normalized_benefit").glob("*.json")):
            payload = json.loads(document.read_text(encoding="utf-8"))
            for instruction in payload.get("instructions", ()):
                self.instructions[payload["version"]["행정규칙일련번호"], str(instruction["attachment_ordinal"]),
                                  str(instruction["ordinal"])] = instruction["text"]
        self.normalized = {}
        for document in sorted((self.data / "normalized").glob("*.json")):
            payload = json.loads(document.read_text(encoding="utf-8"))
            for entry in payload["entries"]:
                if entry.get("action") != "notice":
                    self.normalized[payload["version"]["행정규칙일련번호"], entry["attachment_ordinal"],
                                    entry["block_identity"]] = entry

    @lru_cache(maxsize=None)
    def digest(self, path):
        return sha256(Path(path).read_bytes()).hexdigest()

    def mohw_file(self, sequence, ordinal, expected):
        found = self.attachments.get((sequence, ordinal))
        if not found:
            return None, "원문 첨부 없음"
        path, listed, form = found
        if listed != expected:
            return None, "첨부 목록 해시 불일치"
        if not path.is_file() or self.digest(path) != expected:
            return None, "첨부 파일 해시 불일치"
        return (path, form), None

    @lru_cache(maxsize=256)
    def tables(self, path, expected):
        try:
            return checked_hwp_tables(Path(path), expected)
        except (ExtractionError, ValueError, OSError):
            return None

    @lru_cache(maxsize=128)
    def document_text(self, path, form):
        try:
            return str(extract_document(Path(path), form or Path(path).suffix.lstrip(".")))
        except (ExtractionError, ValueError, OSError):
            return ""

    @lru_cache(maxsize=64)
    def pdf_pages(self, path):
        return [page.extract_text() or "" for page in PdfReader(str(path)).pages]

    @lru_cache(maxsize=None)
    def popup(self, path):
        parser = Popup()
        parser.feed(Path(path).read_bytes().decode("utf-8"))
        return parser.text("title"), parser.text("view")

    def popup_file(self, popup_id):
        path = self.popups.get(popup_id)
        if path:
            return {"artifact": str(path.relative_to(self.data)), "sha256": self.digest(path), "path": path}
        return None

    def located_text(self, evidence):
        attachment = evidence.get("attachment", {})
        locator = evidence.get("locator", {})
        expected = attachment.get("sha256")
        if evidence["publisher"] == "보건복지부":
            found, problem = self.mohw_file(evidence["sequence"], attachment["ordinal"], expected)
            if problem:
                return None, None, problem
            path, form = found
            if "cells" in locator:
                tables = self.tables(str(path), expected)
                if tables is None:
                    return None, None, "표 추출 실패"
                if not 0 <= locator["table"] < len(tables):
                    return None, None, "표 번호 범위 밖"
                wanted = {tuple(cell) for cell in locator["cells"]}
                cells = sorted((cell["row"], cell["col"], "\n".join(cell_texts(cell)))
                               for cell in tables[locator["table"]]["cells"] if (cell["row"], cell["col"]) in wanted)
                return "\n".join(text for _, _, text in cells), "cell", None
            if "block" in locator:
                entry = self.normalized.get((evidence["sequence"], attachment["ordinal"], locator["block"]))
                if not entry or entry.get("attachment_sha256") != expected:
                    return None, None, "블록 식별자 없음"
                document = self.document_text(str(path), form)
                if evidence.get("field") == "class_header":
                    header = block_header(document, entry, evidence["quote"])
                    if header is None:
                        return None, None, "해시된 첨부에서 블록을 찾지 못함"
                    return header, "block_header", None
                span = block_span(document, entry)
                if span is None:
                    return None, None, "해시된 첨부에서 블록을 찾지 못함"
                return span, "block_span", None
            if "instruction" in locator:
                text = self.instructions.get((evidence["sequence"], str(attachment["ordinal"]),
                                              str(locator["instruction"])))
                if not text:
                    return None, None, "개정 지시문 번호 없음"
                document = self.document_text(str(path), form)
                if not all(found_in(line, document) for line in text.splitlines() if line.strip()):
                    return None, None, "개정 지시문이 해시된 첨부에 없음"
                return text, "instruction", None
            return None, None, "지원하지 않는 위치"
        artifact = attachment.get("artifact") or locator.get("artifact")
        if locator.get("popup_id") and not artifact:
            info = self.popup_file(locator["popup_id"])
            if not info:
                return None, None, "팝업 원문 없음"
            artifact = info["artifact"]
        if not artifact:
            return None, None, "심평원 원문 위치 없음"
        roots = [self.data / artifact, self.data / "raw_hira" / artifact]
        path = next((candidate for candidate in roots if candidate.is_file()), None)
        if path is None:
            return None, None, "심평원 원문 없음"
        if self.digest(path) != expected:
            return None, None, "심평원 원문 해시 불일치"
        if path.suffix == ".html":
            title, view = self.popup(path)
            return f"{title}\n{view}", "posting", None
        if path.suffix == ".pdf":
            pages = self.pdf_pages(path)
            page = locator.get("page")
            if type(page) is int and 1 <= page <= len(pages):
                return pages[page - 1], "page", None
            return "\n".join(pages), "attachment", None
        tables = self.tables(str(path), expected)
        if tables is None:
            return None, None, "표 추출 실패"
        cells = onc_row(tables, locator)
        if cells is None:
            return None, None, "표 위치의 요법 행 없음"
        return "\n".join(text for cell in cells for text in cell_texts(cell)), "row", None

    def decision_pair(self, evidence, rows=None):
        if self.root is None:
            return "결정 문서 위치 없음"
        path = self.root / evidence["decision"]
        if not path.is_file():
            return "결정 문서 없음"
        if self.digest(path) != evidence.get("sha256"):
            return "결정 문서 해시 불일치"
        claims = json.loads(path.read_text(encoding="utf-8"))
        pair = list(evidence.get("pair") or ())
        wanted = evidence.get("claim")
        for claim in claims:
            if "treatment" in claim:
                if wanted and claim["treatment"] == "rename" and [
                        claim["predecessor"]["item_id"], claim["successor"]["item_id"], claim["end"]] == [
                        wanted.get("predecessor"), wanted.get("successor"), wanted.get("end")]:
                    return claimed_pair(claim, pair, rows)
                continue
            if "revision_ids" in claim:
                if list(claim["revision_ids"]) == pair:
                    return None
                continue
            if claim.get("excluded") or claim.get("decision", "succession") != "succession":
                continue
            left, right = claim["from"], claim["to"]
            if isinstance(left, list):
                left, right = left[1], right[1]
            if [left, right] == pair:
                return None
        return "결정 문서에 이 쌍이 없음"


CLASS_NUMBER = re.compile(r"\[(\d{3}|일반원칙)\]")


def block_start(text, entry, fold=folded):
    title = fold(entry.get("title") or "")
    body = fold(entry.get("source_body") or entry.get("body") or "")
    head = body[:60]
    for size in sorted({len(title), 60, 40, 30, 20}, reverse=True):
        if size > len(title) or size == 0:
            continue
        start = text.find(title[:size])
        while start != -1:
            at = text.find(head, start) if head else start + size
            if 0 <= at - start <= size + 200:
                return start, at, at + len(body)
            start = text.find(title[:size], start + 1)
    return None


def block_parts(document, entry):
    for fold in (folded, loose):
        text = fold(document)
        found = block_start(text, entry, fold)
        if found is not None:
            start, body, end = found
            return (text[start:end], fold), (text[body:end], fold)
    return None


def block_span(document, entry):
    parts = block_parts(document, entry)
    return parts and parts[0][0]


def header_anchor(document, entry):
    text = folded(document)
    found = block_start(text, entry)
    if found is not None:
        return text, found[0]
    text = folded(TABLE_MARK.sub("", CHANGE_MARK.sub("", document or "")))
    removed = set()
    for match in LAYOUT.finditer(text):
        removed.update(range(match.start(), match.end()))
    kept = [index for index in range(len(text)) if index not in removed]
    found = block_start("".join(text[index] for index in kept), entry, loose)
    if found is None or found[0] >= len(kept):
        return None
    return text, kept[found[0]]


def block_header(document, entry, quote):
    anchored = header_anchor(document, entry)
    if anchored is None:
        return None
    text, start = anchored
    found = (start,)
    wanted = folded(quote)
    before = text[:found[0] + len(wanted)]
    at = before.rfind(wanted)
    if at == -1:
        return text[max(0, found[0] - 200):found[0]]
    number = CLASS_NUMBER.match(wanted)
    between = text[at + len(wanted):found[0]]
    if number and any(other != number[1] for other in CLASS_NUMBER.findall(between)):
        return between[-200:]
    return text[at:max(found[0], at + len(wanted))]


def onc_row(tables, locator):
    outer = next((table for table in tables if table.get("section") == locator.get("section")
                  and table.get("index") == locator.get("table")), None)
    if outer is None or "outer_row" not in locator:
        return None
    if "child" not in locator:
        cells = [cell for cell in outer["cells"] if cell["row"] == locator["outer_row"]]
        return cells or None
    if locator.get("container"):
        position = locator["container"][0]["cell"]
        host = outer["cells"][position] if 0 <= position < len(outer["cells"]) else None
        if host is not None and host["row"] != locator["outer_row"]:
            host = None
    else:
        host = next((cell for cell in outer["cells"] if cell["row"] == locator["outer_row"]
                     and cell["col"] == locator.get("column", cell["col"])), None)
    if host is None:
        return None
    child = next((table for table in host.get("nested") or () if table.get("index") == locator["child"]), None)
    if child is None or "row" not in locator:
        return None
    wanted = {(cell["row"], cell["col"]) if isinstance(cell, dict) else tuple(cell)
              for part in [locator, *locator.get("continuations", ())] for cell in part.get("cells", ())}
    rows = {part["row"] for part in [locator, *locator.get("continuations", ())]}
    cells = [cell for cell in child["cells"] if (cell["row"], cell["col"]) in wanted
             or not wanted and cell["row"] in rows]
    return cells or None


CHANGE_MARK = re.compile(r"<\s*(?:변\s*경|신\s*설|추\s*가)\s*>")
LAYOUT = re.compile(r"[;()\[\]{}「」『』〈〉《》–—―‐_※*●○■□◆◇▶►•∘|!?…]|(?<!\d)[,.:\-](?!\d)")
TABLE_MARK = re.compile(r"\[\s*표\s*\]")


def loose(text):
    return LAYOUT.sub("", folded(TABLE_MARK.sub("", CHANGE_MARK.sub("", text or ""))))


def found_in(quote, text):
    if folded(quote) in folded(text):
        return "exact"
    parts = [part for part in quote.split(" | ") if part.strip()]
    if len(parts) > 1 and all(folded(part) in folded(text) for part in parts):
        return "cells"
    if len(loose(quote)) >= 4 and loose(quote) in loose(text):
        return "loose"
    return None


def claimed_pair(claim, pair, rows):
    if rows is None:
        return "원장 없이 결정 문서의 쌍을 확인할 수 없음"
    if len(pair) != 2:
        return "결정 문서의 주장과 이 쌍이 맞지 않음"
    old, new = (rows.get((claim["series"], revision)) for revision in pair)
    predecessor = claim["predecessor"]
    if old is None or new is None or [old["item_id"], old["valid_from"], old["source"].get("notice_no"),
                                      new["item_id"], new["valid_from"]] != [
            predecessor["item_id"], predecessor["valid_from"], predecessor["notice_no"],
            claim["successor"]["item_id"], claim["end"]]:
        return "결정 문서의 주장과 이 쌍이 맞지 않음"
    return None


def check_evidence(sources, evidence, rows=None):
    if evidence.get("decision"):
        problem = sources.decision_pair(evidence, rows)
        return {"role": evidence["role"], "level": "decision", "ok": problem is None, "reason": problem,
                "decision": Path(evidence["decision"]).name}
    text, level, problem = sources.located_text(evidence)
    result = {"role": evidence["role"], "level": level, "ok": False, "reason": problem}
    if problem:
        return result
    quote = evidence["quote"]
    match = found_in(quote, text)
    result.update(ok=bool(match), match=match, reason=None if match else "인용문이 위치에 없음")
    return result


NOTE_MARK = re.compile(r"\s*주\s*\d+(?:\s*,\s*\d+)*")
TRAILING_NOTICE = re.compile(r"\s*\(?\s*(?:개정\s*)?제\s*\d{4}-\s*\d+호\s*:.*$")


def repeated_half(quote):
    for match in re.finditer(r"\s+", quote):
        left, right = quote[:match.start()], quote[match.end():]
        if loose(left) and loose(left) == loose(right):
            return left.strip()
    return None


def quote_repairs(quote, *, body=False):
    trimmed = TRAILING_NOTICE.sub("", quote).strip()
    if trimmed and trimmed != quote:
        yield "trailing_notice", trimmed
    unmarked = NOTE_MARK.sub("", quote).strip()
    for text in dict.fromkeys((quote, unmarked)):
        if half := repeated_half(text):
            yield "repeated_title", half
    if unmarked and unmarked != quote:
        yield "note_marks", unmarked
    if not body:
        return
    sentences = [piece for piece in re.split(r"(?<=[.다함])\s+", quote) if piece.strip()]
    for size in range(len(sentences) - 1, 0, -1):
        prefix = " ".join(sentences[:size])
        if len(loose(prefix)) >= 40:
            yield "sentence_prefix", prefix


def repaired_evidence(sources, evidence):
    body = evidence["role"] in {"target", "comparison_old", "comparison_new"}
    for mode, quote in quote_repairs(evidence["quote"], body=body):
        candidate = dict(evidence, quote=quote, quote_repair=mode)
        if check_evidence(sources, candidate)["ok"]:
            return candidate
    return None


def regimen_number(item_id):
    return unicodedata.normalize("NFKC", item_id.rsplit("/", 1)[-1]).strip()


ROW_START = re.compile(r"^\s*(\d{1,3})(?:\s+(?=\D)|$)")
WORD = "0-9a-z가-힣"


def standalone(title, text, *, anchored=False):
    letters = loose(title)
    if not letters:
        return False
    body = unicodedata.normalize("NFKC", CHANGE_MARK.sub("", text)).casefold()
    body = re.sub(r"[·ㆍ‧∙・‘’“”'\"`\u200b]+", "", body)
    pattern = f"[^{WORD}]*".join(re.escape(letter) for letter in letters)
    for match in re.finditer((f"^[^{WORD}]*" if anchored else "") + pattern, body):
        before = body[:match.start()]
        after = re.sub(r"^(?:\s*주\s*\d+(?:\s*,\s*\d+)*)+", "", body[match.end():])
        if before.rstrip().endswith(("+", "±")) or re.match(r"\s*[+±]", after):
            continue
        if not anchored and (re.match(r"[가-힣]", after) or re.search(f"[{WORD}]\\Z", before)):
            continue
        return True
    return False


def regimen_line(page, item_id, quote):
    number = regimen_number(item_id)
    if not number.isdigit():
        return False
    lines = [unicodedata.normalize("NFKC", line) for line in page.split("\n")]
    found = 0
    for position, line in enumerate(lines):
        start = ROW_START.match(line)
        if not start or start[1] != number:
            continue
        window = [line[start.end():]]
        for following in lines[position + 1:position + 5]:
            if ROW_START.match(following):
                break
            window.append(following)
        found += standalone(quote, "\n".join(window))
    return found == 1


def regimen_row(sources, evidence, item_id):
    attachment = evidence.get("attachment", {})
    artifact = attachment.get("artifact") or evidence.get("locator", {}).get("artifact")
    if not artifact:
        return False
    path = sources.data / "raw_hira" / artifact
    if not path.is_file() or sources.digest(path) != attachment.get("sha256"):
        return False
    if path.suffix == ".pdf":
        page = evidence.get("locator", {}).get("page")
        pages = sources.pdf_pages(path)
        return type(page) is int and 1 <= page <= len(pages) and regimen_line(pages[page - 1], item_id,
                                                                                  evidence["quote"])
    number = regimen_number(item_id)
    found = onc_row(sources.tables(str(path), attachment["sha256"]) or [], evidence.get("locator", {}))
    cells = [cell.get("text") or "" for cell in found or ()]
    return any(loose(cell) == number for cell in cells) and any(
        standalone(evidence["quote"], cell, anchored=True) for cell in cells if loose(cell) != number)


def repair(records, report, sources):
    failing = {row["id"]: row for row in report if not row["ok"]}
    out, counts = [], Counter()
    for record in records:
        row = failing.get(record["id"])
        if row is None or row["interval_problems"]:
            out.append(record)
            continue
        evidence = []
        for item, check in zip(record["evidence"], row["evidence"]):
            if check["ok"]:
                evidence.append(item)
                continue
            fixed = repaired_evidence(sources, item)
            evidence.append(fixed or item)
            counts[record["kind"], (fixed or {}).get("quote_repair") or "unrepaired"] += 1
        out.append(finish(dict(record, evidence=evidence)) if evidence != record["evidence"] else record)
    return out, counts


def single_regimens(records, sources):
    out, counts = [], Counter()
    for record in records:
        if record["method"] != "regimen_title" or record["attributes"].get("regimen_components") != 1:
            out.append(record)
            continue
        if regimen_row(sources, record["evidence"][0], record["subject"]["id"]):
            counts["row_identified"] += 1
            out.append(record)
            continue
        counts["candidate"] += 1
        attributes = dict(record["attributes"], reason="단일 약제 요법명의 행을 쪽 안에서 특정하지 못함")
        out.append(finish(dict(record, kind="candidate", review={"status": "candidate"}, attributes=attributes)))
    return out, counts


def demote(records, report):
    failing = {row["id"]: row for row in report if not row["ok"]}
    out, demoted = [], 0
    for record in records:
        row = failing.get(record["id"])
        if row is None or record["review"]["status"] != "confirmed":
            out.append(record)
            continue
        reasons = sorted({*row["interval_problems"], *(check["reason"] for check in row["evidence"]
                                                        if not check["ok"] and check["reason"])})
        demoted += 1
        out.append(finish(dict(record, review={"status": "verification_failed", "reason": "; ".join(reasons)})))
    return out, demoted


def interval_findings(record, rows):
    anchor = record["attributes"].get("anchor")
    if not anchor:
        node = record["subject"]
        if node["type"] == "revision":
            anchor = [node["series"], node["id"]]
    if not anchor:
        return [], []
    row = rows.get(tuple(anchor))
    if row is None:
        return ["원장 개정 없음"], []
    interval = record["interval"]
    problems, ledger = [], []
    if record["kind"] == "succeeds":
        if interval.get("start") != row["valid_from"]:
            problems.append("승계 시작일이 후속 개정 시행일과 다름")
        target = rows.get((record["target"]["series"], record["target"].get("revision_id")))
        if target is None:
            problems.append("선행 개정 없음")
        elif target["valid_to"] is None:
            ledger.append("선행 항목이 승계일 뒤에도 열려 있음")
        elif target["valid_to"] != interval.get("start"):
            ledger.append(f"선행 개정 종료일 {target['valid_to']}가 승계일과 다름")
        return problems, ledger
    if record["attributes"].get("ended_by") == "deletion":
        if row["status"] != "deleted" or (interval.get("start"), interval.get("end")) != (None, row["valid_from"]):
            problems.append("삭제 개정 이전 구간이 삭제일과 다름")
        return problems, ledger
    if (interval.get("start"), interval.get("end")) != (row["valid_from"], row["valid_to"]):
        problems.append("유효 구간이 원장 개정 구간과 다름")
    return problems, ledger


def verify(records, rows, sources, *, kinds_status=CONFIRMED):
    report = []
    totals = Counter()
    for record in records:
        if record["review"]["status"] not in kinds_status and record["kind"] != "succeeds":
            continue
        checks = [check_evidence(sources, evidence, rows) for evidence in record["evidence"]]
        problems, ledger = interval_findings(record, rows)
        ok = all(check["ok"] for check in checks) and not problems
        totals[record["kind"], record["review"]["status"], "ok" if ok else "fail"] += 1
        report.append({"id": record["id"], "kind": record["kind"], "status": record["review"]["status"],
                       "ok": ok, "evidence": checks, "interval_problems": problems, "ledger_findings": ledger})
    return report, totals


def mohw_parts(sources, evidence):
    text, level, problem = sources.located_text(evidence)
    if problem:
        return None
    locator = evidence["locator"]
    if "block" in locator:
        entry = sources.normalized.get((evidence["sequence"], evidence["attachment"]["ordinal"], locator["block"]))
        found, _ = sources.mohw_file(evidence["sequence"], evidence["attachment"]["ordinal"],
                                     evidence["attachment"]["sha256"])
        parts = block_parts(sources.document_text(str(found[0]), found[1]), entry)
        return list(parts[::-1]) if parts else None
    if "cells" not in locator:
        return [text]
    found, _ = sources.mohw_file(evidence["sequence"], evidence["attachment"]["ordinal"],
                                 evidence["attachment"]["sha256"])
    tables = sources.tables(str(found[0]), evidence["attachment"]["sha256"])
    wanted = {tuple(cell) for cell in locator["cells"]}
    parts = ["\n".join(cell_texts(cell)) for cell in tables[locator["table"]]["cells"]
             if (cell["row"], cell["col"]) in wanted]
    return sorted(parts, key=lambda part: -len(folded(part)))[:1]


def best_match(parts, view, threshold):
    best = ("different", 0.0)
    for part in parts:
        part, fold = part if isinstance(part, tuple) else (part, folded)
        right = fold(view)
        left = TABLE_MARK.sub("", fold(part))
        if len(left) < 20:
            continue
        if left in right:
            return "contained", 1.0
        ratio = SequenceMatcher(None, left[:5000], right[:5000], autojunk=False).ratio()
        if ratio > best[1]:
            best = ("similar" if ratio >= threshold else "different", ratio)
    return best


def settle(pending, sources, *, threshold=0.9):
    settled, counts = [], Counter()
    for record in pending:
        posting, target = record["evidence"]
        info = sources.popup_file(posting["locator"]["popup_id"])
        parts = mohw_parts(sources, target)
        if info is None or parts is None:
            counts["source_missing"] += 1
            continue
        title, view = sources.popup(info["path"])
        match, ratio = best_match(parts, view, threshold)
        quote = " ".join(title.split())[:200] or posting["quote"]
        posting = dict(posting, attachment={"sha256": info["sha256"], "artifact": info["artifact"]}, quote=quote)
        attributes = dict(record["attributes"], text_match=match, ratio=round(ratio, 3))
        if match == "different":
            changed = dict(record, kind="candidate", method="popup_text_mismatch", review={"status": "candidate"},
                           evidence=[posting, target], attributes=attributes)
        else:
            changed = dict(record, review={"status": "confirmed"}, evidence=[posting, target], attributes=attributes)
        try:
            settled.append(finish(changed))
            counts[changed["kind"], record["target"]["series"], match] += 1
        except RelationError as error:
            counts["invalid", str(error)] += 1
    return settled, counts


def quotas(groups, limit, total):
    if total is None:
        return {kind: limit for kind in groups}
    share = dict.fromkeys(groups, 0)
    remaining = total
    while remaining and any(share[kind] < len(groups[kind]) for kind in groups):
        for kind in sorted(groups):
            if remaining and share[kind] < len(groups[kind]):
                share[kind] += 1
                remaining -= 1
    return share


def stratum(record, by):
    if by == "method":
        return f"/{record['method']}"
    if by == "target":
        return "/" + ("procedure_code" if record["target"].get("type") == "procedure_code" else "ingredient")
    return ""


def sample(records, seed, limit, total=None, by="kind"):
    chosen = {}
    groups = defaultdict(list)
    for record in records:
        if record["review"]["status"] == "confirmed":
            groups[f"{record['kind']}{stratum(record, by)}"].append(record)
    share = quotas(groups, limit, total)
    for kind, members in sorted(groups.items()):
        members = sorted(members, key=lambda record: record["id"])
        rng = random.Random(f"{seed}:{kind}")
        chosen[kind] = members if len(members) <= share[kind] else rng.sample(members, share[kind])
    return chosen


def context(sources, evidence, width=180):
    if evidence.get("decision"):
        return "검토 결정 문서"
    text, level, problem = sources.located_text(evidence)
    if problem:
        return f"[{problem}]"
    if isinstance(text, dict):
        text = text["block"]
    quote = folded(evidence["quote"])
    flat = re.sub(r"\s+", " ", text)
    mapping = [index for index, character in enumerate(flat) if folded(character)]
    folded_flat = "".join(folded(character) for character in flat)
    at = folded_flat.find(quote[:40])
    if at == -1:
        return flat[:width * 2]
    start = mapping[min(at, len(mapping) - 1)]
    return flat[max(0, start - width):start + width + len(evidence["quote"])]


def finalize(records):
    for record in records:
        validate(record)
    return records
