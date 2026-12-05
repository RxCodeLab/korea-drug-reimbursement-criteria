import json
import re
from urllib.parse import parse_qs, urlsplit

from drug_criteria.contracts.criteria_constants import CRITERIA_SCHEMA_VERSION
from drug_criteria.infra.checked_files import write_checked_json
from drug_criteria.infra.common import attachment_role, is_official_https_url, validate_notice_dates

PUBLISHERS = {"mohw.go.kr": "보건복지부", "hira.or.kr": "건강보험심사평가원"}
LICENSES = {
    "kogl-1": "공공누리 제1유형 (출처표시)",
    "kogl-2": "공공누리 제2유형 (출처표시, 상업적 이용금지)",
    "article-24-2": "저작권법 제24조의2",
}
FIELDS = {
    "sequence", "ordinal", "publisher", "source_page", "source_url", "source_ordinal",
    "original_name", "size", "sha256", "license", "evidence", "published_year",
}
HIRA_DETAIL_PATHS = {
    "/rc/drug/insuadtcrtr/bbsView.do", "/bbsDummy.do", "/rc/insu/insuadtcrtr/InsuAdtCrtrPopup.do",
}


def hira_detail_url(address):
    if not is_official_https_url(address, "hira.or.kr"):
        return False
    parts = urlsplit(address)
    fields = parse_qs(parts.query)
    keys = (("mtgHmeDd", "sno", "mtgMtrRegSno") if parts.path.endswith("InsuAdtCrtrPopup.do")
            else ("brdScnBltNo", "brdBltNo"))
    return (parts.path in HIRA_DETAIL_PATHS and not parts.fragment
            and all(re.fullmatch(r"[0-9]+", fields.get(key, [""])[0]) and len(fields[key]) == 1 for key in keys))


def _source_urls_valid(row):
    domain = row["publisher"]
    if not all(is_official_https_url(row[key], domain) for key in ("source_page", "source_url")):
        return False
    source, page = (urlsplit(row[key]) for key in ("source_url", "source_page"))
    query = parse_qs(source.query, keep_blank_values=True)
    ordinal = str(row["source_ordinal"])
    if domain == "mohw.go.kr":
        page_query = parse_qs(page.query)
        post = page_query.get("list_no", [""])
        return (page.path == "/board.es" and page_query.get("bid") == ["0026"]
                and page_query.get("act") == ["view"] and len(post) == 1 and post[0].isdecimal()
                and source.path == "/boardDownload.es" and not source.fragment
                and query == {"bid": ["0026"], "list_no": post, "seq": [ordinal]})
    if not hira_detail_url(row["source_page"]) or source.fragment:
        return False
    if source.path == "/bbs/bbsCDownLoad.do":
        return (query.keys() == {"apndNo", "apndBrdBltNo", "apndBrdTyNo", "apndBltNo"}
                and query["apndNo"] == [ordinal]
                and query["apndBrdBltNo"] == parse_qs(page.query).get("brdBltNo")
                and all(len(value) == 1 and value[0].isdecimal() for value in query.values()))
    if source.path == "/download.do":
        return (page.path.endswith("InsuAdtCrtrPopup.do") and query.keys() == {"src", "fnm"}
                and query["fnm"] == [row["original_name"]] and len(query["src"]) == 1
                and re.fullmatch(r"/share/intranet/simsabank/paystd/[0-9/]+/RV[0-9]+", query["src"][0]))
    return False


def _standalone_version_valid(row):
    version = row.get("standalone_version")
    if "standalone_version" not in row:
        return re.fullmatch(r"[0-9]+", row["sequence"]) is not None
    post = parse_qs(urlsplit(row["source_page"]).query).get("list_no", [""])[0]
    if (row["publisher"] != "mohw.go.kr" or row["sequence"] != f"mohw-{post}"
            or not isinstance(version, dict)
            or version.keys() != {"행정규칙명", "발령번호", "발령일자", "시행일자"}
            or not all(isinstance(value, str) and value.strip() for value in version.values())
            or not re.fullmatch(r"[0-9]{4}-[0-9]+", version["발령번호"])
            or version["발령일자"][:4] != row["published_year"]):
        return False
    validate_notice_dates(version)
    return True


def load_qa_reviews(data):
    path = data / "qa_publication.json"
    if not path.exists():
        return {}
    rows = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(rows, list):
        raise ValueError("질의응답 이용 검토 목록은 배열이어야 합니다")
    reviews = {}
    seen = set()
    for row in rows:
        if (not isinstance(row, dict) or not FIELDS <= row.keys() or row.keys() - FIELDS - {"author", "standalone_version", "has_source_figure"}
                or not all(isinstance(row[key], str) and row[key].strip()
                           for key in FIELDS - {"ordinal", "size", "source_ordinal"})
                or ("author" in row and (not isinstance(row["author"], str) or not row["author"].strip()))
                or row["publisher"] not in PUBLISHERS or row["license"] not in LICENSES
                or not _source_urls_valid(row)
                or (row["license"] == "article-24-2" and row["publisher"] != "mohw.go.kr")
                or any(type(row[key]) is not int or row[key] < 1 for key in ("ordinal", "size", "source_ordinal"))
                or not _standalone_version_valid(row)
                or ("has_source_figure" in row and type(row["has_source_figure"]) is not bool)
                or not re.fullmatch(r"(?:19|20)[0-9]{2}", row["published_year"])
                or not re.fullmatch(r"[0-9a-f]{64}", row["sha256"])
                or not re.search(r"\.(?:hwp|hwpx|pdf)$", row["original_name"], re.I)
                or re.search(r'[\\/:*?"<>|\x00-\x1f]', row["original_name"])
                or attachment_role(row["original_name"]) in {"annex", "notice"}):
            raise ValueError("질의응답 이용 검토 기록의 출처·이용 근거 또는 파일 정보가 잘못되었습니다")
        identity = row["sequence"], row["ordinal"]
        source = row["sequence"], row["sha256"]
        if identity in seen or source in seen:
            raise ValueError("질의응답 이용 검토 기록이 중복되었습니다")
        seen.update((identity, source))
        group = reviews.setdefault(row["sequence"], [])
        if group and "standalone_version" in row and any(
            row[field] != group[0][field] for field in ("source_page", "standalone_version")
        ):
            raise ValueError("독립 질의응답의 공식 게시물 또는 고시 정보가 일치하지 않습니다")
        group.append(row)
    return reviews


def update_qa_pending(data, candidates, reviewed):
    path = data / "qa_pending.json"
    previous = json.loads(path.read_text(encoding="utf-8")) if path.exists() else []
    pending = {}
    for row in [*previous, *candidates]:
        identity = row["source_url"], row["sha256"]
        if identity not in reviewed:
            pending[identity] = row
    write_checked_json(path, list(pending.values()))
    return len(pending)


def qa_role(name, publisher):
    if publisher == "hira.or.kr" or re.search(r"faq|qna", name, re.I):
        return "qa"
    return attachment_role(name)


def qa_attachment(row):
    name = row["original_name"]
    attribution = f'{PUBLISHERS[row["publisher"]]} · {row["published_year"]}년 · {LICENSES[row["license"]]}'
    if "author" in row:
        attribution += f' · 작성자 {row["author"]}'
    return {
        **{key: row[key] for key in ("ordinal", "source_url", "original_name", "size", "sha256")},
        "stored_name": f'.{row["ordinal"]:03d}_qa-{row["sha256"]}.{name.rsplit(".", 1)[1].lower()}',
        "role": qa_role(name, row["publisher"]),
        "format": name.rsplit(".", 1)[1].lower(),
        "status": "complete",
        "qa_source": {
            "source_page": row["source_page"], "source_ordinal": row["source_ordinal"],
            "attribution": attribution, "publisher": row["publisher"],
            **({"has_source_figure": True} if row.get("has_source_figure") else {}),
        },
    }


def with_qa_attachments(meta, reviews):
    approved = reviews.get(meta["version"]["행정규칙일련번호"], ())
    originals = meta["attachments"]
    if any("qa_source" in item for item in originals):
        raise ValueError("별도 이용 검토 없이 보충 첨부 출처가 등록되었습니다")
    occupied = {item["ordinal"] for item in originals}
    law_digests = {item["sha256"] for item in originals}
    extra = []
    for row in approved:
        if row["ordinal"] in occupied or row["sha256"] in law_digests:
            raise ValueError("검토한 질의응답 첨부가 법제처 첨부와 중복됩니다")
        extra.append(qa_attachment(row))
    return {**meta, "attachments": originals + extra} if extra else meta


def standalone_qa_metadata(raw, reviews):
    return {
        sequence: (raw / sequence, {
            "schema_version": CRITERIA_SCHEMA_VERSION,
            "complete": True,
            "version": {"행정규칙일련번호": sequence, **rows[0]["standalone_version"]},
            "attachments": [],
        })
        for sequence, rows in reviews.items() if "standalone_version" in rows[0]
    }


def validate_public_qa(data, documents):
    reviews = load_qa_reviews(data)
    standalone = standalone_qa_metadata(data / "raw", reviews)
    expected = {
        (sequence, row["ordinal"]): qa_attachment(row)
        for sequence, rows in reviews.items() for row in rows
    }
    for document in documents:
        sequence = document["version"]["행정규칙일련번호"]
        if sequence.startswith("mohw-"):
            if (sequence not in standalone or document["version"] != standalone[sequence][1]["version"]
                    or not all("qa_source" in item for item in document["attachments"])):
                raise ValueError("독립 질의응답 문서가 게시 이용 검토 기록과 일치하지 않습니다")
        for item in document["attachments"]:
            if "qa_source" not in item:
                continue
            approved = expected.pop((sequence, item["ordinal"]), None)
            if not approved or any(item.get(key) != value for key, value in approved.items()):
                raise ValueError("정규화 보충 첨부가 공개 이용 검토 기록과 일치하지 않습니다")
    if expected:
        raise ValueError("검토한 보충 첨부가 정규화 자료에 없습니다")
