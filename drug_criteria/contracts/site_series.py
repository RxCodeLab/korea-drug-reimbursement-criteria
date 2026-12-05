SERIES_LABELS = {
    "mohw_benefit": "보험급여",
    "hira_onc": "HIRA 항암요법",
    "hira_guideline": "HIRA 심사지침",
}
SERIES_FIELDS = (
    "series", "series_label", "source_url", "notice_label", "valid_to", "end_unknown",
    "unverified_from", "partial", "status", "page_path", "baseline_date", "attribution",
    "link_only", "book_pages", "attachment_name", "attachment_ordinal", "source_locator",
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
    effective = f'{date_label(record["effective_date"])} 시행' if record["effective_date"] else "시행일 미상"
    baseline = record.get("baseline_date")
    return f"{date_label(baseline)} 기준 수록 · {effective}" if baseline else effective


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
    return evidence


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
