import re

from drug_criteria.infra.pagination import checked_pages
from drug_criteria.parsing.hira_dates import first_date
from drug_criteria.sources.hira.boards import CELLS, PORTAL, PORTAL_MENU, ROWS, plain, url


def guideline_rows(html):
    for row in ROWS.findall(html):
        cells = dict(CELLS.findall(row))
        title = cells.get("col-tit", "")
        link = re.search(r"viewInsuAdtCrtr\(\d+,\s*'(\d{8})',\s*'(\d+)',\s*'(\d+)'", title)
        if link and plain(cells.get("col-gubun", "")) == "심사지침":
            meeting, serial, registration = link.groups()
            address = url(PORTAL + "InsuAdtCrtrPopup.do", mtgHmeDd=meeting, sno=serial, mtgMtrRegSno=registration)
            yield {"id": "-".join(link.groups()), "title": plain(title), "url": address,
                   "category": "심사지침", "reference": plain(cells["col-num2"]),
                   "posted": first_date(plain(cells["col-date"])), "portal_date": meeting}


def guideline_address(**params):
    return url(PORTAL + "InsuAdtCrtrList.do", pgmid=PORTAL_MENU, **params)


def collect_guideline_list(cache, *, required_ids=()):
    def fetch(page, retry):
        path = "guideline/list.html" if page == 1 else f"guideline/list-{page:02}.html"
        listing = cache.html(guideline_address(tabGbn="09", decIteTpCd="09", searchYn="Y",
                                              recordCountPerPage=200, pageIndex=page), path, refresh=True, force=retry)
        expected = re.search(r"goTabMove\('09'\).*?<em>\(([\d,]+)건\)</em>", listing, re.S)
        if not expected or not (total := int(expected[1].replace(",", ""))):
            raise ValueError("심사지침 항목 표시 건수를 확인할 수 없습니다")
        rows = [(row["id"], row) for row in guideline_rows(listing)]
        return total, page, None, rows

    return checked_pages(fetch, 200, "심사지침 목록", required_ids=required_ids)[1]
