import html
import re
import urllib.parse

from drug_criteria.contracts.criteria_constants import ACTION_LABELS
from drug_criteria.contracts.hira_products import PRODUCT_CARD_PREVIEW, SOURCE_CREDIT, SOURCE_PAGE
from drug_criteria.contracts.site_series import (
    attachment_label, book_page_label, notice_heading, notice_history_lines, series_evidence, series_revision_date,
)
from drug_criteria.search.local import (
    SIMILAR_NOTE, TIER_LABELS, CriterionGroup, date_label, group_documents, rank_criteria, role_rank, search_phrase,
)
from drug_criteria.site.urls import REPO_URL, SITE_URL


_TRUNCATED = "\n\n[검색 색인에는 본문 일부만 표시됩니다. 전체 내용은 DB에서 확인하세요.]"


def footer_html(latest: tuple[str, str] | None = None) -> str:
    """보고서 푸터. latest=(발령일자, 발령번호)가 있으면 최근 갱신 문구를 붙인다."""
    updated = ""
    if latest and latest[0]:
        date = f"{latest[0][:4]}-{latest[0][4:6]}-{latest[0][6:8]}"
        updated = f"최근 갱신: {date} · "
    return f'<footer>{updated}<a href="{REPO_URL}">데이터 수집·검증 과정 보기</a></footer>'


def notice_url(sequence: str) -> str:
    """국가법령정보센터의 행정규칙 상세(원문) 공개 링크."""
    return f"https://www.law.go.kr/LSW/admRulLsInfoP.do?admRulSeq={urllib.parse.quote(str(sequence))}"


def action_label(action: str) -> str:
    return ACTION_LABELS.get(action, action)


def revision_date(record: dict) -> str:
    return series_revision_date(record, date_label)


def revision_header(effective_date: str, notice_number: str) -> str:
    return f"{date_label(effective_date)} 시행 · 고시 제{notice_number}호"


def highlight(text: str, terms: list[str]) -> str:
    out = html.escape(text)
    for t in terms:
        out = re.sub(f"({re.escape(html.escape(t))})", r"<mark>\1</mark>", out, flags=re.I)
    return out


def report_body(record: dict, terms: list[str]) -> str:
    return highlight(record["body"], terms) + (_TRUNCATED if record.get("truncated") else "")


def product_facts(product: dict) -> list[str]:
    price = product["ceiling_price"]
    unit = f' / {product["unit"]}' if price and product["unit"] else ""
    amount = f"{int(price):,}원{unit}" if price.isdigit() else f"{price}원{unit}" if price else "자료 없음"
    effective = product["effective_date"]
    formatted = date_label(effective) if re.fullmatch(r"[0-9]{8}", effective) else effective
    applied = f" (적용일 {formatted})" if formatted else ""
    return [f'보험코드 {product["insurance_code"]}', f'급여구분 {product["coverage"] or "자료 없음"}',
            f'상한금액 {amount}{applied}',
            *([f'전문/일반 {product["prescription"]}'] if product["prescription"] else []),
            *([f'업체 {product["manufacturer"]}'] if product["manufacturer"] else [])]


def product_markup(groups: list[tuple[str, list[dict]]]) -> list[str]:
    def row(product):
        facts = html.escape(" · ".join(product_facts(product)))
        text = f'<h4>{html.escape(product["name"])}</h4><p>{facts}</p>'
        if product.get("criterion_path"):
            path = html.escape(SITE_URL + product["criterion_path"], quote=True)
            text += f'<p>급여기준 <a href="{path}">{html.escape(product["criterion_title"])}</a></p>'
        return text

    parts = []
    for ingredient, products in groups:
        label = products[0]["name"] if len(products) == 1 else ingredient
        parts.extend([f"<h2>{html.escape(label)} · {len(products):,}개 품목</h2>",
                      *(row(product) for product in products[:PRODUCT_CARD_PREVIEW])])
        remaining = products[PRODUCT_CARD_PREVIEW:]
        if remaining:
            parts.append(f"<details><summary>나머지 {len(remaining):,}개 품목 보기</summary>"
                         + "".join(map(row, remaining)) + "</details>")
    return parts


def build_html_report(terms: list[str], records: list[dict],
                      latest: tuple[str, str] | None = None, *,
                      criterion_groups: list[CriterionGroup] | None = None,
                      products: list[tuple[str, list[dict]]] | None = None, lead_products: bool = False) -> str:
    criteria = [record for record in records if not record.get("role")]
    documents = [record for record in records if record.get("role")]
    if criterion_groups is None:
        criterion_groups = rank_criteria(criteria, search_phrase(terms))
    parts = [f"""<!doctype html><meta charset="utf-8">
<title>급여기준 이력: {html.escape(' '.join(terms))}</title>
<style>
 body{{font-family:'Malgun Gothic',sans-serif;max-width:960px;margin:2em auto;line-height:1.6}}
 details{{border:1px solid #ccc;border-radius:6px;margin:.4em 0;padding:.3em .8em}}
 summary{{cursor:pointer;font-weight:600}}
 .ver{{color:#06c;font-weight:700}} .act{{color:#c30}}
 pre{{white-space:pre-wrap;background:#fafafa;padding:1em;border-radius:6px}}
 h2{{border-bottom:2px solid #333;padding-bottom:.2em}}
 .revision{{font-weight:700;margin:1em 0 .2em}}
 mark{{background:#ffe58f}}
 footer{{margin-top:2em;border-top:1px solid #ccc;padding-top:.6em;color:#555}}
 .live{{background:#f0f4fa;border:1px solid #ccd2dc;border-radius:6px;padding:.6em .8em;margin:1em 0}}
 .live input{{padding:.45em;font-size:1em;border:1px solid #8993a4;border-radius:4px;width:min(24em,60%)}}
 .tier{{font-size:.7em;font-weight:600;color:#555;border:1px solid #999;border-radius:999px;padding:0 .5em}}
 .similar{{color:#555}}
</style>
<h1>급여기준 이력: {html.escape(' '.join(terms))}</h1>
<div class="live"><form action="{SITE_URL}" method="get">
<input name="q" type="search" value="{html.escape(' '.join(terms))}">
<button>최신 데이터에서 검색</button></form>
<p style='margin:.4em 0 0'>이 보고서는 생성 시점의 자료입니다. <a href="{SITE_URL}?q={urllib.parse.quote(' '.join(terms))}">웹 검색 서비스에서 최신 이력 보기</a></p></div>"""]

    products = products or []
    if lead_products:
        parts.extend(product_markup(products[:1]))
    noted = False
    for group in criterion_groups:
        items = group.records
        newest = items[0]
        label = TIER_LABELS.get(group.tier)
        if label and not noted:
            parts.append(f"<p class='similar'>{html.escape(SIMILAR_NOTE)}</p>")
            noted = True
        tier = f" <span class='tier'>{html.escape(label)}</span>" if label else ""
        parts.append(f"<h2>{highlight(newest['title'], terms)}{tier}</h2>")
        if newest.get("class_header"):
            parts.append(f"<p><i>{html.escape(newest['class_header'])}</i></p>")
        if newest.get("series_label"):
            parts.append(f'<p>{html.escape(newest["series_label"])}</p>')
        for record in items:
            label = action_label(record["action"])
            effective = revision_date(record)
            notice = notice_heading(record)
            attribution = record.get("attribution")
            credit = ""
            if attribution:
                credit = (f'<p><a href="{html.escape(attribution["url"], quote=True)}">'
                          f'{html.escape(attribution["credit"])}</a>')
                if attribution["terms"]:
                    credit += f' · {html.escape(attribution["terms"])}'
                credit += "</p>"
            url = record.get("source_url") or record.get("hira_url") or notice_url(record["sequence"])
            heading = " · ".join(filter(None, (effective, notice, "" if record.get("book_pages") or record.get("notice_url") else label)))
            link_label = ("심평원 PDF 원문 보기" if record.get("book_pages")
                          else "건강보험심사평가원 원문 보기" if record.get("hira_url")
                          else "국가법령정보센터 원문 보기")
            if record.get("book_pages"):
                link_label = f"{book_page_label(record)} · {link_label}"
            link = f"<p><a href='{html.escape(url, quote=True)}' target='_blank' rel='noopener'>{link_label}</a></p>"
            if record.get("notice_url"):
                link = (f"<p><a href='{html.escape(record['notice_url'], quote=True)}' target='_blank' rel='noopener'>"
                        f"{html.escape(notice)} 원문 (심평원 게시판)</a></p>" + (link if record.get("book_pages") else ""))
            details = series_evidence(record, date_label) + notice_history_lines(record, date_label)
            if record.get("attachment_name"):
                details.append(attachment_label(record))
            facts = f'<p>{html.escape(" · ".join(details))}</p>' if details else ""
            summary = f"<span class='ver'>{html.escape(heading)}</span>"
            if record.get("link_only"):
                parts.append(f"<p>{summary}</p>{link}{facts}")
            else:
                parts.append(f"<details><summary>{summary}</summary>{link}{facts}{credit}"
                             f"<pre>{report_body(record, terms)}</pre></details>")

    parts.extend(product_markup(products[1:] if lead_products else products))
    if products:
        parts.append(f'<p>약가기준 출처 <a href="{SOURCE_PAGE}">{SOURCE_CREDIT}</a></p>')
    if documents:
        parts.append(f"<h2>관련 고시문 및 첨부자료 {len(documents)}건</h2>")
        for items in group_documents(documents):
            head = items[0]
            badges = "".join(
                f"<span class='act'>{html.escape(action_label(role))}</span>"
                for role in sorted({record["role"] for record in items}, key=role_rank))
            address = (head.get("source_page") if head["sequence"].startswith("mohw-") else None)
            address = html.escape(address or notice_url(head["sequence"]), quote=True)
            parts.append(
                f"<p class='revision'>{html.escape(revision_header(head['effective_date'], head['notice_number']))}"
                f" · {badges} · <a href='{address}' target='_blank' rel='noopener'>원문</a></p>")
            for record in items:
                attribution = ""
                if record.get("source_page") and record.get("attribution"):
                    source_page = html.escape(record["source_page"], quote=True)
                    credit = html.escape(record["attribution"])
                    source_ordinal = record.get("source_ordinal")
                    ordinal = f" · 첨부 {source_ordinal}번" if type(source_ordinal) is int else ""
                    attribution = f"<p>{credit} · <a href='{source_page}'>공식 게시물</a>{ordinal}</p>"
                parts.append(
                    f"<details><summary><span class='act'>{html.escape(action_label(record['role']))}</span> "
                    f"{html.escape(record.get('source_name') or record['title'])}</summary>"
                    f"{attribution}<pre>{report_body(record, terms)}</pre></details>")

    parts.append(footer_html(latest))
    return "\n".join(parts)
