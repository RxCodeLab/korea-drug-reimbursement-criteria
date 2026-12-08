
SERIES_LABELS = {
    "mohw_benefit": "보험급여",
    "hira_onc": "HIRA 항암요법",
    "hira_guideline": "HIRA 심사지침",
}
SERIES_FIELDS = (
    "series", "series_label", "source_url", "notice_label", "valid_to", "end_unknown",
    "unverified_from", "partial", "status", "page_path", "baseline_date", "attribution",
    "link_only", "book_pages", "attachment_name", "attachment_ordinal", "source_locator",
    "notice_url", "notice_history", "notice_checked_through", "notice_earlier_unknown", "notice_deleted",
    "notice_intervals",
    "date_note",
)
HIRA_TERMS = "공공누리 제4유형 (출처 표시 · 상업적 이용금지 · 변경금지)"


def notice_heading(record):
    if record.get("series") and not record["notice_number"]:
        return ""
    return f"{record.get('notice_label', '고시')} 제{record['notice_number']}호"


def hira_attribution(year, title, url):
    return {"credit": f"{year}년 · 건강보험심사평가원 · {title}", "url": url, "terms": HIRA_TERMS}


def notice_attribution(notice_number, url):
    return {"credit": f"건강보험심사평가원 보험인정기준 · 관련근거 보건복지부 고시 제{notice_number}호(약제)", "url": url, "terms": ""}


def series_revision_date(record, date_label):
    if record["effective_date"]:
        effective = f'{date_label(record["effective_date"])} 시행'
    elif record.get("notice_deleted"):
        effective = f'{date_label(record["notice_deleted"])} 삭제'
    else:
        effective = "해당일 확인 불가" if record.get("date_note") else "시행일 미상"
    baseline = record.get("baseline_date")
    return f"{date_label(baseline)} 기준 수록 · {effective}" if baseline and not record.get("notice_url") else effective


def notice_member(record):
    if record.get("notice_deleted") and not record.get("effective_date"):
        return {"kind": "deletion", "valid_from": record["notice_deleted"], "valid_to": None,
                "unverified_from": None,
                "proof": [{"checked_through": record["notice_checked_through"]}]
                if record.get("notice_checked_through") else []}
    if not record.get("notice_checked_through") or not record.get("effective_date"):
        return None
    return {"kind": "operative", "valid_from": record["effective_date"], "valid_to": record.get("valid_to") or None,
            "unverified_from": None, "proof": [{"checked_through": record["notice_checked_through"]}],
            **({"earlier_unknown": True} if record.get("notice_earlier_unknown") else {}),
            **({"intervals": record["notice_intervals"]} if record.get("notice_intervals") else {}),
            **({"steps": notice_steps(record), "notice_label": record.get("notice_label", "공고")}
               if notice_steps(record) else {})}


WORDING_STEPS = frozenset({"최초 수록", "문구 시행", "전부개정 문구 시행", "변경", "삭제"})


def notice_steps(record):
    return [{"effective_date": step["effective_date"], "notice": step["notice"], "url": step["url"],
             **({"kind": "삭제"} if step["kind"] == "삭제" else {})}
            for step in record.get("notice_history") or () if step["kind"] in WORDING_STEPS]


def notice_history_lines(record, date_label, *, successor=True):
    return [f'{date_label(step["effective_date"])} {step["kind"]} · 공고 제{step["notice"]}호'
            + (f' · {step["disposition"]}' if step.get("disposition") else "")
            + (f' ({successor_label(step)})' if successor and step.get("successor_title") else "")
            for step in record.get("notice_history") or ()]


def successor_label(step):
    scope = f' · {step["successor_scope"]}' if step.get("successor_scope") else ""
    return f'대체 요법: {step["successor_title"]}{scope}'


def series_evidence(record, date_label):
    evidence = []
    if record.get("valid_to"):
        evidence.append(f'{date_label(record["valid_to"])} 종료 (해당일 제외)')
    if record.get("end_unknown"):
        evidence.append("종료일 미확인")
    if record.get("unverified_from"):
        evidence.append(f'{date_label(record["unverified_from"])} 이후 적용 미확인')
    if record.get("partial"):
        evidence.append("본문 일부만 확인")
    if record.get("date_note"):
        evidence.append(record["date_note"])
    return evidence


BOOK_PAGE_OFFSETS = {"hira_onc": 33, "hira_guideline": 8}


def printed_pages(series, page, last_page=None):
    offset = BOOK_PAGE_OFFSETS[series]
    return [page - offset, (last_page or page) - offset]


def book_page_label(record):
    first, last = record["book_pages"]
    return f"책자 {first}쪽" if last == first else f"책자 {first}~{last}쪽"


def attachment_label(record):
    locator = record["source_locator"]
    span = locator.get("comparison", locator)
    rows = span.get("rows", [])
    parts = [f'첨부 {record["attachment_ordinal"]}번 · {record["attachment_name"]}']
    if "table" in span:
        parts.append(f'표 {span["table"]}')
    if rows:
        parts.append(f"행 {rows[0]}" if rows[0] == rows[-1] else f"행 {rows[0]}~{rows[-1]}")
    return " · ".join(parts)
