import hashlib
import json
import re
from collections import defaultdict

from drug_criteria.contracts.criteria_constants import norm_title
from drug_criteria.contracts.text_normalization import normalize_punctuation
from drug_criteria.infra.common import DATA, today_kst, validate_credential_urls
from drug_criteria.l1.drug_evidence import (
    EXCLUSION_REASONS,
    NOTICE,
    baseline_documents,
    candidate_exclusion,
    exclusion_reason,
    matching_mohw_copies,
    mohw_copy_evidence,
    mohw_exclusion,
    mohw_index,
    notice_order,
    predecessor_links,
    successor_chain,
)
from drug_criteria.parsing.hira_drug import (
    CLASS_PREFIX,
    LIST_NOTICE,
    POPUP_ID,
    date_ok,
    parse_popup,
    popup_dates,
    popup_url,
    title_head,
)
from drug_criteria.sources.hira.cache import (
    HANDBOOK_CITATION,
    PORTAL,
    cached_handbooks,
    cached_inventory,
    cached_list_rows,
    cached_popup_history,
    candidate_ledger,
    popup_path,
)
from drug_criteria.storage.hira_snapshot import digest, read_snapshot


HANDBOOK_URLS = ("https://repository.hira.or.kr/bitstream/2019.oak/1277/2/",
                 "https://repository.hira.or.kr/bitstream/2019.oak/3428/2/")
SHA256 = re.compile(r"[a-f0-9]{64}")


def validate_urls(value):
    if isinstance(value, dict):
        for key, child in value.items():
            validate_credential_urls(key)
            validate_urls(child)
    elif isinstance(value, list):
        for child in value:
            validate_urls(child)
    elif isinstance(value, str):
        validate_credential_urls(value)


def validate_date(row, notices, as_of):
    evidence = row["date_evidence"]
    reference = evidence["reference"]
    date = row["effective"]
    if date_ok(date) and date <= as_of and row["valid_to"] is None and digest(reference) == evidence["sha256"]:
        if evidence["kind"] == "popup":
            if reference == {"notice_no": row["notice_no"], "effective": date}:
                return
        elif evidence["kind"] == "handbook":
            if handbook_date(reference, row) == date:
                return
        elif evidence["kind"] == "notice":
            if (reference["발령번호"] == row["notice_no"] and reference["시행일자"] == date
                    and reference == notices.get(reference["행정규칙일련번호"])):
                return
    raise ValueError(f"HIRA 시행일 근거가 일치하지 않습니다 [{row['popup_id']}]")


def validate_row(row, raw, notices, as_of):
    popup_id = row["popup_id"]
    if row["popup_url"] != popup_url(popup_id):
        raise ValueError(f"HIRA 팝업 URL이 올바르지 않습니다 [{popup_id}]")
    if (not row["title"].strip() or not row["text"].strip()
            or not NOTICE.fullmatch(row["notice_no"]) or not SHA256.fullmatch(row["popup_sha256"])
            or (row["issued"] is not None and not date_ok(row["issued"]))):
        raise ValueError(f"HIRA 원문 또는 고시 정보가 올바르지 않습니다 [{popup_id}]")
    class_no = row["class_no"]
    prefix = CLASS_PREFIX.match(normalize_punctuation(row["title"]))
    if (not re.fullmatch(r"일반원칙|미상|[0-9]{3}", class_no)
            or (prefix and re.sub(r"\s", "", prefix[1]) != class_no)
            or row["item_id"] != norm_title(class_no, title_head(row["title"]))):
        raise ValueError(f"HIRA 기준 식별자가 올바르지 않습니다 [{popup_id}]")
    validate_date(row, notices, as_of)
    if raw.is_dir():
        payload = popup_path(raw, popup_id).read_bytes()
        if hashlib.sha256(payload).hexdigest() != row["popup_sha256"]:
            raise ValueError(f"HIRA 팝업 SHA-256이 일치하지 않습니다 [{popup_id}]")
        return payload


def validate_cached_row(row, payload, metadata, handbook, issued_dates):
    popup_id = row["popup_id"]
    listed_notice = LIST_NOTICE.search(metadata["basis"]) if metadata else None
    if not listed_notice or listed_notice[1] != row["notice_no"]:
        raise ValueError(f"HIRA 팝업 목록의 고시번호가 일치하지 않습니다 [{popup_id}]")
    popup = parse_popup(payload, metadata)
    if (popup["title"] != row["title"] or normalize_punctuation(popup["text"]).strip() != row["text"]
            or popup["superseded"]):
        raise ValueError(f"HIRA 팝업 제목·본문 또는 시행 상태가 일치하지 않습니다 [{popup_id}]")
    kind = row["date_evidence"]["kind"]
    expected_dates = {row["effective"]} if kind == "popup" else set()
    known_issued = issued_dates.get(row["notice_no"], set())
    if (popup_dates(popup, row["notice_no"]) != expected_dates
            or any((ref["effective"] and ref["effective"] > row["effective"])
                   or notice_order(ref["notice_no"], "") > notice_order(row["notice_no"], "")
                   for ref in popup["current_references"])
            or (len(known_issued) == 1 and row["issued"] not in known_issued)):
        raise ValueError(f"HIRA 팝업 시행일·발령일 근거가 일치하지 않습니다 [{popup_id}]")
    citations, digests = handbook
    matches = citations.get((row["notice_no"], norm_title("", popup["head"])), set())
    classes = {class_no for class_no, _, _ in matches}
    expected_class = popup["class_no"] or (next(iter(classes)) if len(classes) == 1 else "미상")
    class_checkable = popup["class_no"] or len(digests) == len(HANDBOOK_URLS) or len(classes) == 1
    if class_checkable and row["class_no"] != expected_class:
        raise ValueError(f"HIRA 팝업·기준집 분류가 일치하지 않습니다 [{popup_id}]")
    if kind == "handbook":
        reference = row["date_evidence"]["reference"]
        url = reference["url"]
        pdf_url = url.split("#", 1)[0]
        if pdf_url in digests and (digests[pdf_url] != reference["pdf_sha256"]
                                  or not any((cited_url, line) == (url, reference["citation"])
                                             for _, cited_url, line in matches)):
            raise ValueError(f"HIRA 기준집 PDF 인용 또는 SHA-256이 일치하지 않습니다 [{popup_id}]")
        if pdf_url not in digests and any(url.startswith(prefix) and any(
                cached.startswith(prefix) for cached in digests) for prefix in HANDBOOK_URLS):
            raise ValueError(f"HIRA 기준집 PDF URL이 일치하지 않습니다 [{popup_id}]")


def validate_snapshot(rows, manifest, data, notices, as_of, index):
    validate_urls(rows)
    validate_urls(manifest)
    if not isinstance(rows, list) or not isinstance(manifest, dict):
        raise ValueError("HIRA 스냅샷 형식이 올바르지 않습니다")
    ids = {row["popup_id"] for row in rows}
    excluded = manifest["excluded"]
    excluded_ids = {item["popup_id"] for item in excluded}
    if (manifest["schema_version"] != 2 or not date_ok(manifest["as_of"]) or manifest["as_of"] > as_of
            or not rows or len(rows) != len(ids) or len(rows) != manifest["record_count"]
            or sorted(ids) != manifest["included_ids"] or ids & excluded_ids
            or len(excluded_ids) != len(excluded)
            or sorted(ids | excluded_ids) != manifest["candidate_ids"]
            or any(not POPUP_ID.fullmatch(item["popup_id"])
                   or not NOTICE.fullmatch(item["notice_no"])
                   or not item["item_id"]
                   or item["reason_code"] not in EXCLUSION_REASONS
                   or item["reason"] != exclusion_reason(item)
                   for item in excluded)):
        raise ValueError("HIRA 스냅샷의 후보·수록·제외 목록 또는 건수가 매니페스트와 다릅니다")
    if len({row["item_id"] for row in rows}) != len(rows):
        raise ValueError("HIRA 스냅샷에 중복된 기준 식별자가 있습니다")
    raw = data / PORTAL / "raw"
    listed, handbook, issued_dates = {}, ({}, {}), defaultdict(set)
    if raw.is_dir():
        listed, handbook = cached_list_rows(raw), cached_handbooks(raw)
        law_cache = raw.parent / "law_notice_dates.json"
        cached_notices = json.loads(law_cache.read_text(encoding="utf-8")) if law_cache.exists() else []
        for notice in [*notices.values(), *cached_notices]:
            issued_dates[notice["발령번호"]].add(notice["발령일자"])
    for row in rows:
        payload = validate_row(row, raw, notices, manifest["as_of"])
        if payload is not None:
            validate_cached_row(row, payload, listed.get(row["popup_id"]), handbook, issued_dates)
    if digest(rows) != manifest["records_sha256"]:
        raise ValueError("HIRA 스냅샷 원문·근거 SHA-256이 매니페스트와 다릅니다")
    validate_mohw_copies(excluded, index[0])
    validate_cached_membership(data, listed, rows, manifest, index)


def membership_claims(rows, manifest):
    claims = {row["popup_id"]: ("included", digest(row)) for row in rows}
    claims.update({item["popup_id"]: (item["reason_code"], digest(item)) for item in manifest["excluded"]})
    return claims


def validate_reviewed_membership(rows, manifest):
    if manifest["as_of"] != REVIEWED_AS_OF:
        raise ValueError("HIRA 스냅샷 기준일이 검토 기록과 다릅니다")
    claims = membership_claims(rows, manifest)
    changed = sorted(popup_id for popup_id in claims.keys() | REVIEWED_MEMBERSHIP.keys()
                     if claims.get(popup_id) != REVIEWED_MEMBERSHIP.get(popup_id))
    if changed:
        raise ValueError(f"HIRA 검토 기록의 수록·제외 또는 원문·근거 SHA-256과 다릅니다 [{', '.join(changed)}]")


def validate_mohw_copies(excluded, by_identity):
    for item in excluded:
        if item["reason_code"] != "mohw_copy":
            continue
        evidence = item.get("mohw_copy", {})
        if not any(mohw_copy_evidence(version, entry) == evidence
                   for version, entry in by_identity.get(evidence.get("item_id"), [])):
            raise ValueError(f"HIRA 제외의 동일 보건복지부 고시 근거가 현재 자료와 다릅니다 [{item['popup_id']}]")


def validate_cached_membership(data, listed, rows, manifest, index):
    as_of = manifest["as_of"]
    by_popup, by_key, unresolved = cached_inventory(data)
    history = cached_popup_history(data / PORTAL / "raw", listed, by_popup, as_of)
    links = predecessor_links(history.values())
    decisions = {row["popup_id"]: row for row in [*rows, *manifest["excluded"]]}
    for popup_id, decision in decisions.items():
        if by_popup:
            item = by_popup.get(popup_id, {})
            if (item.get("match") != "hira_only" or item.get("item_id") != decision["item_id"]
                    or item.get("notice_no") != decision["notice_no"]
                    or ("effective" in decision and item.get("effective") != decision["effective"])
                    or (decision.get("reason_code") == "unknown_effective" and date_ok(item.get("effective")))):
                raise ValueError(f"HIRA 후보·시행일 근거가 감사 인벤토리와 다릅니다 [{popup_id}]")
        if popup_id in history or popup_id in links:
            chain = successor_chain(popup_id, history, links, as_of)
            if (bool(chain) != (decision.get("reason_code") == "hira_successor")
                    or chain != decision.get("successor_chain", [])):
                raise ValueError(f"HIRA 수록·제외 상태가 팝업 후속 고시 이력과 다릅니다 [{popup_id}]")
    if not (data / "items/mohw_drug.jsonl").exists():
        return
    ledger_rows = list(candidate_ledger(data))
    if len(ledger_rows) != len(decisions) or {popup_id for popup_id, _ in ledger_rows} != decisions.keys():
        raise ValueError("HIRA 후보 목록이 약제 원장과 다릅니다")
    for popup_id, ledger in ledger_rows:
        decision = decisions[popup_id]
        source = ledger["source"]
        if decision["item_id"] != ledger["item_id"] or decision["notice_no"] != source["notice_no"]:
            raise ValueError(f"HIRA 후보 식별자·고시번호가 약제 원장과 다릅니다 [{popup_id}]")
        code = decision.get("reason_code")
        if code == "hira_successor":
            continue  # Independently checked against the graph when the popup cache exists.
        expected = candidate_exclusion(
            ledger, by_popup.get(popup_id), by_key.get(ledger["item_id"], []), unresolved, as_of,
        )
        if expected is None and code in {"mohw_copy", "mohw_successor"}:
            claim = {**decision, "effective": ledger["valid_from"], "title": ledger["title"], "text": ledger["text"]}
            if code == "mohw_copy":
                if decision["mohw_copy"] in matching_mohw_copies(claim, index[0]):
                    expected = code
            else:
                evidence = mohw_exclusion(claim, index, decision["successor_effective"], warn=lambda _: None)
                if evidence and all(decision.get(key) == value for key, value in evidence.items()):
                    expected = evidence["reason_code"]
        if expected != code and (by_popup or code not in {"unverified_history", "unverified_successor"}):
            raise ValueError(f"HIRA 수록·제외 사유가 약제 원장 및 고시 근거와 다릅니다 [{popup_id}]")


REVIEWED_AS_OF = "20261203"
REVIEWED_MEMBERSHIP = {
    "20020308/0016/2": ("unknown_effective", "f64af304d4348988a0bc26243e46b2ea416155f061f1ab5968b62452417150d2"),
    "20020308/0017/2": ("unknown_effective", "6c8771c29af71f169b188abc10af696808998dd49bafc59f32f28fa08e959494"),
    "20020308/0018/2": ("unknown_effective", "79faa04ea2f6c0c9107d7cc641a93ffc08e70bf6d8f08194965906b7db8df8ba"),
    "20020308/0019/2": ("unknown_effective", "8471769816103fbb7e721e87a6112d26bed4fb2226c7326104652bd7d6464afd"),
    "20020816/0001/7": ("unknown_effective", "3c05a8c7220eb10ad0bc01cd132587516dbaee0d091d79dec76393fda356032c"),
    "20020816/0002/7": ("unknown_effective", "678d1c3a72fdc559baabfc73b798b963dbbd90cb04788aa8969c3135cdb3d265"),
    "20131001/0008/1": ("included", "854d7c0ac8d74fc6e2a7a89b373e4667d5bf7aa3291f2d2e078118b6db719da9"),
    "20131001/0014/1": ("included", "90eaf08de8e2c9921b6860b5cb9cae280b8a26e611159d601a84f48eefbd8e45"),
    "20140701/0008/1": ("hira_successor", "944bd1223730645167a23d6c86917fff46875a05a992b960da007a90a4f09e2c"),
    "20141001/0013/1": ("included", "92062e246b152e413accd0e17ef9dd2a066cae082cf897d05cad020db807c40d"),
    "20141201/0001/1": ("included", "54034dc81b1f167387031530e688f78907f2eca2f197bf099c954d7e088745da"),
    "20150201/0011/1": ("included", "17baf5e451e992b09df6c9f69c16e8701d04a9dbd405fcd6788de66d28c373e5"),
    "20150701/0007/2": ("included", "e8afe5bdf77edd40073bdcf09ae1963640adfd1cdf1d781baa4316c08e92a1d5"),
    "20150801/0012/1": ("included", "bd575e57e39aa3c345708c837ebfc109f117551effa550454af039b59b308b77"),
    "20151101/0009/1": ("included", "8d7cb571fb45620f4392154f33ee1faf67a7c9656c62a3cecadf88a8b507b879"),
    "20151201/0002/1": ("included", "21c9ca6f5dcf7bfe3f1cf570941342b8cd1f1d37bcfc57a5679f15be626faecb"),
    "20151201/0005/1": ("included", "f22db3637dc08702c2caa56944b80ff048ed4bd9051e9cd881c6ca25932af7fd"),
    "20160101/0002/2": ("included", "6ad5fa59f68c8ef51bcf3ea05caa1994c687e7ac3ee898a8dc15b11f8bd32280"),
    "20160101/0005/2": ("included", "5879f8e2b0ba71872cba2075f7ff7c26806eb242f6f45952e09682adf7a56f35"),
    "20160201/0008/1": ("included", "d1aaeb4a57baddb21fd7738be3eb79d71850640cd157370f234095d600709907"),
    "20160301/0003/1": ("included", "ca26c9d36cdb972ac35a0c257bb5930c3b7ef9b4dabc262b7e896d4fd00b75ce"),
    "20160301/0009/1": ("included", "937b72123871e3c8b805911b326ddc03adea80478f456e53390349baecd38190"),
    "20160301/0010/1": ("included", "199ed6eeb7556ca3aefc41d4569d113bbe9ff9663efbe379b681619cc1a28297"),
    "20160301/0011/1": ("included", "ee996f2dd05dcde7008d4970acdd1a61b354f2e06dba6a2424b13cafb4bc4982"),
    "20160401/0007/1": ("included", "3706493a1d9652f3a049a5755baab87e94df8feef42899e2e945aa5da340f47d"),
    "20160501/0004/1": ("hira_successor", "567b5227d759430f1d6bd6862fa614182a8254077ee6d7b2bc19dafa8595b301"),
    "20160501/0008/1": ("included", "a8f433d6eee03b7c36cfc4129004cd1e867f5845da905341f5df86e7ff8128e1"),
    "20160501/0011/1": ("included", "c1f1099a1f16111ccee71081426492d446345401d169da5c8372304c959bff6a"),
    "20160501/0013/1": ("included", "656c3c1ab05cf65138ac70be7c9c5986d0f3d6c5ff9e867fb801d22df251d51e"),
    "20160601/0001/1": ("included", "d9d1b51aa173942709383f09c12a803d6a483f64832a70b893266dd3e2f0a38b"),
    "20160701/0009/12": ("included", "b7dad0020641b2fb39b7edb32788dd71d383e52433980d568893dc267cdbc2d2"),
    "20160801/0002/2": ("included", "830ce5dffe4386851e2f94ee2d9750d9a0f19b2dfdd16ac3109acceb0cc81915"),
    "20160801/0003/2": ("included", "956749dae43b220fdc3a1236f2982775ab9d5605447bbec20d109c584760b910"),
    "20161101/0003/1": ("included", "d20dae0c29136dd4cdc709d1ad7378f9135e3f48e1da5ba3d6abe03720e85f3e"),
    "20161101/0004/1": ("included", "a82932387f1f412aee9f32d52301032ff7e9daaffc8fd2dba547d2a01540ca4e"),
    "20161201/0004/1": ("included", "9d9dc1dfb7dd69efa837c4d3f48770172f4934849d3be6cc03e429ee4b7e70ee"),
    "20161201/0005/1": ("included", "b4af3cc76500ce7fc53e66ca835e69a00e3c765ed0f219e26a047bf9c2dffdea"),
    "20170101/0003/1": ("included", "60e81b75e10fe7cad515a03f266e7fa4a27deca87bad88ab6e879ebbec2815af"),
    "20170101/0004/1": ("included", "f21a4b01e85d7110513d95a24def47e2bc4198ce190940fe9ee4f8393a787817"),
    "20170101/0005/1": ("included", "debe2cb5083c0e2343b6de9b19026c74681c3a6de3fb1ade5856f2ddf7e74d2d"),
    "20170101/0006/1": ("included", "f9d3e71b467b1fe384f6b2295597f8301c33ed8778595488cacabfcd85d4bce5"),
    "20170201/0002/1": ("included", "684b116d1953aaa61a2b83d35b0e2943a2824f192e3cbfc77d364b2f41bf479d"),
    "20170301/0001/3": ("included", "1621dc9a37acba7b05b7f72a651b83e5f3dfa6350d93c0fa150679304b451e04"),
    "20170301/0004/3": ("included", "8e25c0efc9c9c926f91d61f86583c5cabe2448b9053874e66c8792352ead6553"),
    "20170401/0003/2": ("included", "0ccaaf524f3b2bbcb4ebcc27449f46b186fcac1eb6e71d5d280a2e739fa883b4"),
    "20170501/0001/1": ("included", "d4bafd1e4f21b45f69f384fcd6b6c1731ef81eca849baad79bc372cf6c16c3b0"),
    "20170501/0011/1": ("included", "924f19768a5e3e82ea6801d35c39dbf96af77bc021a829db98b5895d693da2b5"),
    "20170501/0012/1": ("included", "5f442727b110600720701a5edeea8f90f22cc7f088b6b80e1f33d5aa088d5a51"),
    "20170701/0001/1": ("included", "96973fe2e2abb720487e68a54d9f53e3a6196a4335d7e122e5e596cefe5a00e3"),
    "20170701/0004/1": ("included", "97cbad970f25e2204c0d7f2f14329c98cd349a5ba22d15bc2cdd220bcee4bf22"),
    "20170701/0005/1": ("included", "1b4245365b2f049f6c7b4233356ef3805a7263b08550c4e1e9f990025136633f"),
    "20170701/0009/1": ("included", "f805910bc2bc6cd9ae64225c5a71ef786b4e44cfbf4418934034ecf986c1bbd9"),
    "20170701/0013/1": ("included", "f52e9d09fb7ad2e73b217b179ae76d509fb9d046203abc3548e93f021bd6ae0f"),
    "20170701/0014/1": ("included", "ec6c153e6c2d7ef4d879f7c7fcffe141ea58ca41a91c9c11d24d2a2af2f20f2e"),
    "20170701/0015/1": ("included", "caf00361b5c8b7ec9b56db1f9bb92d55114e14b1830156f4c7facca5b54240cd"),
    "20170701/0016/1": ("included", "45b559ffcd1c1ba9377b1fe1d73e51011c683fe11f76d533d915019080eb4fd3"),
    "20170701/0017/1": ("included", "9d338cf1c79fab9354811c0b590fa482e89a8c08af1038294af7c98248ef6712"),
    "20170701/0018/1": ("included", "730556d9cbf908a0506a7256994470559f165246d513eda5cfe644e9cfe14d68"),
    "20170801/0002/1": ("included", "31e9015f78e1a1bbfafc702b3fda7f4c16bd835dd08c2a2b0c7dbafd7f0f211e"),
    "20170801/0015/1": ("included", "5f0aa0d6a14e34dc3878e9d8b5fdf30270fe496f771592ae7831d747369fc05a"),
    "20170901/0001/1": ("included", "e32c27412fc41d0cdbe7af4f1d970ce394da5e133559506a0fb9c27727c31334"),
    "20170901/0003/1": ("included", "0e7febdcb6240c6c5e7f6df98b33cb234335c90476a6f88eeb8f88fce6bc4389"),
    "20171001/0005/1": ("included", "9728548fe559f3a712d9f1f0fe1b21a97f933b62122700a01e39d2520260e455"),
    "20171001/0010/1": ("included", "ff0480ed0b05202c5a43d51d43492d60ccffe572be01192dca40476b8f51ff83"),
    "20171001/0011/1": ("included", "ddb97effd46a564f587b2730a9d312a53b63eaf2d3a6f41e8f56c236db8e14e5"),
    "20171001/0019/1": ("included", "f2ecddee998ec9b99f87a03c12369e5a27af1fcc1fa63cf13f0392355a40336f"),
    "20171001/0024/1": ("included", "8d3a187a67bf1b17a1e12591007a076cf97af46f7e9639f73ea60d02dc1e9f76"),
    "20171001/0025/1": ("included", "95f343a92ffba45a04bd8c35b98e107f08f2e372e4ef87a7cf624e17ca137e14"),
    "20171001/0039/1": ("included", "c3152b61bd1bb4655769e9222454a6ef4e21a4c54eb7594fb90d986eb2ed94b6"),
    "20171101/0002/1": ("included", "29c274af776d00273a9965ad3b44843d793dfe9ffa50ca9d062330d8fc948ee9"),
    "20171101/0004/1": ("included", "f24b6f8f7f1d2c002d471f9ba758eadc2d6ced4ed784b8f76aa71d746b83354b"),
    "20171101/0011/1": ("included", "684e79767b42de961d3051c6339447c3f1924a7ba9a99bb40189d6361e9d0c22"),
    "20171101/0012/1": ("included", "cf973cef8c05b6932cb92b0e810809d2a6af7bfd3893cdc8fd1e61ebc5470455"),
    "20171101/0014/1": ("included", "bf75acb5ebd04becaf3ce7948596f4e09bb4d2047bdc26ce34afc7feee26a11f"),
    "20171101/0017/1": ("included", "8f92674e999858abb489c94d0da9e310d1cde9eee9179683cdde9a6b5f4dc2a2"),
    "20171101/0019/1": ("included", "01307ee5998da69886a0cc0c7f98fb38fea8408c33413e0e061031e2f2b9e487"),
    "20171101/0022/1": ("included", "76ff07bbeff28e61c7e9289c9890106431ba297c415216b57e5d04690e332ea2"),
    "20171101/0023/1": ("included", "6ba40fda518ec431a228cc79fe26cfa0b3b602e37776847de79ae2b3fa5d3277"),
    "20171101/0025/1": ("included", "dd235dfb92dcd97514174d3050b3de435df3f7d48de6bc005476b96283a4dc28"),
    "20171101/0026/1": ("included", "1eda59fcf215366fa42a31bf6feb039a41d18555bfac78a27131aa882232bb4c"),
    "20171101/0027/1": ("included", "003a8c95db10f35789fcaba63dd65583c8dca257ce744cfa85597c0f5a0bc007"),
    "20171101/0028/1": ("included", "8afe97154d4076982965ba8fcb259721f64ca7846e00581fdfa0c9b44538440b"),
    "20171101/0029/1": ("included", "d2db76ccf644a126bb2fd7bbb984d7ad382342559546c7239901ee4fa393263f"),
    "20171101/0032/1": ("included", "c210825aa059df1d853fc2534b6c55ad7dc86441539df32369aef940418b7826"),
    "20171101/0033/1": ("included", "cb51625c205535e00e9f05f10ac82f463b2fbbd952c6626dd6269ae5aa3bd683"),
    "20171101/0034/1": ("included", "9765442bbc40fb1b05e34c152690316371bf12e8ff60af74184f7ce8ce4fc10d"),
    "20171101/0035/1": ("included", "1e270d0bcc407272b7ea42be10273dd5d0d4423c84fb247f05af051723910eae"),
    "20171101/0036/1": ("included", "e805ae088281222c6f41b66d866f8e9c88ec13a48ab8ed022e495ac5e2a7cdb2"),
    "20171101/0037/1": ("included", "3d52d5af0ac99a8f51e795abca0027afec169942ac06f3b5f853963ab1cc9074"),
    "20171101/0039/1": ("included", "32e0d980863e8cf6ac963aafcdf6acba4389add21619ff39c631d15a0dbb7a80"),
    "20171101/0042/1": ("included", "56f9ae5c85c19a8db9ca3403ca9b96ff0ebc62aeaf963c860b093f98d5e7373b"),
    "20171101/0044/1": ("included", "c59d688ca2eed7c8d348a76debe432ad09f1398048638f5f06e64792cd191791"),
    "20171101/0047/1": ("included", "a352f296df6bf358146272e91bcbc940141b204fbfba9c6494a539f01a58c033"),
    "20171101/0048/1": ("included", "51ebb271bda67027b60f7bd4300f324d57ba39945102558caa7d506fd7fbe08b"),
    "20171101/0049/1": ("included", "fdd2f3fdb951b7c5bfbbafc3be8812530d367cebedf1c10fa9450a9ca5ad1eee"),
    "20171201/0001/1": ("included", "dacbfe4938fb4a1f1e7ba9879d00dd9875a40b56333c31cd37863e160b58420f"),
    "20171201/0003/1": ("included", "f6f8d5e32f283f2f91db5f0cd0a211bdaa0786fa20ae44042a4de7efcb569e95"),
    "20171201/0007/1": ("included", "e71236f09c6121e69c76d76d518db208c25edb37fe40037046ae2be1067cbfd0"),
    "20171201/0014/1": ("included", "32b0a5b1e17452972a69ae4cd7e5b858b447320b5bd0c2880c6ef6b69f4e17cb"),
    "20180301/0001/1": ("included", "7a2a52b04f8f3d2d6d8e6e50b961974a4b0404601ee73c97957877d9d421ba85"),
    "20180301/0005/1": ("included", "37350b747636d095ebcd0dcbf6f630cf09a6859817da3876944615b7f00517b2"),
    "20180301/0007/1": ("included", "27883743e5a78b67535d72fcd8f54783811a46df31af3475392ae325707a5faf"),
    "20180401/0011/1": ("included", "7edb54e25a6ed424b6442491de536c1f7d2b1b14d6c94195bde702c04f1d790e"),
    "20180401/0013/1": ("included", "a7d7b3d6a5aa5ab64c26e7370c7930380cd7164d7f4f3d231a1995384004592b"),
    "20180501/0004/3": ("included", "d8a6651e86d0c36eb302ac55e69312d6b39fc4c4e3cd0e2f4e558403ac61e1df"),
    "20180801/0013/5": ("included", "61de52e3a9223cf4436495bd607ca1511d328884aac80dc8c3dd9725db9e700e"),
    "20180901/0001/4": ("included", "a531dafc9d87afe698ad09175e93effc4be2bdc40dee777801444c97339cade2"),
    "20180901/0005/4": ("included", "4a2743839c7151938f3a00fd5d85cdbc3e95182dabf886943ce62754f3392469"),
    "20180901/0006/4": ("included", "c69db62c66990faa4b365e5f74e6536f4e27506cb771e94dd92e0d8478ab9da1"),
    "20180901/0013/4": ("included", "165e912fe0f30668264a7d6014d09b87f86376c2847a4fd006e6e03e9a3e3d02"),
    "20180901/0016/4": ("included", "95f4388210841998fe2cb2d59a87c4d30409ea52650d67650dd4493d35637475"),
    "20180901/0017/4": ("included", "3854229baca7fed7e4a021b78d8f8511743a5957dccb61e4ecab95e366a6485f"),
    "20180901/0023/4": ("included", "01f43d03f155521d2f66184d2c13ac2a271d40d44405a0ba138911d3c42a4b07"),
    "20180901/0026/4": ("included", "9bd524fd3e9372f7d1ef16d317acb1cd243c1a42c36b01d1b03ff0b89b3410f2"),
    "20181001/0002/1": ("included", "46c91945e1cf5e42c85384ad9f47aa3ab0c98ccf8a56252bada68dd5034200e3"),
    "20181101/0003/2": ("included", "164c1f5eeeced118fb2884b66b6d3a582b0f781db5d82a8b6e0cce98c3e8a478"),
    "20181201/0007/1": ("included", "0f3708a4eedc14f694ef6160e584f0829ff8cfa6d31a19e4ae4535257c72a859"),
    "20181201/0012/1": ("included", "f415dd36fc9d2f301fd7bca97fe21f2501d51f5e7aadd8f92597426474914aa5"),
    "20181201/0013/1": ("included", "80cef6142c25ec7cf19ea7b90479dd5da8fd29b1731574ab73a9c9f70267f8a6"),
    "20181201/0020/1": ("included", "b5792457befcd6676c81f0fd66fd8e1dcf9c5e1b4765fc66975e43355ef1a48e"),
    "20181201/0022/1": ("included", "e325b48a7bb909b0a0868b82a394621653621e32ca5b2679ce927b4e2782d4fb"),
    "20181201/0023/1": ("included", "88eca8527643e8b4c065d8e65c4f0f5ede0af9e15a5569a071e0bc5e5a97827a"),
    "20181201/0025/1": ("included", "8b534531bb00ecbf1759196269f2c994132b1fcd04a3cc109cd1e1a16287c9a6"),
    "20181201/0026/1": ("included", "e74ba9f467e1507b9314753647f214375e33e87118593bd0a89bb552abb3b7a0"),
    "20181201/0027/1": ("included", "5464d1d4a923f780758f3e1aa708a1707fef73a9d61d9b46fb540dab471cf8a4"),
    "20181201/0028/1": ("included", "9b06ddebd5260bce5656aa28855d5ccd4aefba203ecacad51d278180226a87a5"),
    "20181201/0029/1": ("included", "726d7e28ae9ac98bf9b4f05b41a192717c166f5d0db25c7eea85dcc5311fb9f1"),
    "20181201/0030/1": ("included", "ff44a366f2f34a9c082829ee2cddd370318022ea5303b0d29d966a6528accd44"),
    "20181201/0031/1": ("included", "a41dc7bda0fa56926aa282262cb65ed480ae702d31ada9ea1bf03fe4451f3909"),
    "20181201/0033/1": ("included", "fb2d3759e83d385fa6c655de043363a4de4b09549c5c4c3b210c17037e0e0229"),
    "20181201/0035/1": ("included", "82dc1befbd3847363fb94acfd7b4fc70ebffd2d6d5c5488f4ac7133f71e501b6"),
    "20181201/0036/1": ("included", "f32ef3bec8f8c90cbd776b8788de1f1da824ffac64967176eb18fbdbcf330052"),
    "20181201/0038/1": ("included", "a2ea76a2db1e56c679125394ca9e5fedb403d4e377251b8b63b0d41de36aab33"),
    "20181201/0045/1": ("included", "d5d443279c69c457487222b733c3e7ac5b8f26a2cb586064a29aca9a10c83dc7"),
    "20181201/0047/1": ("included", "b1fe32807fefa0139d99dc2d49619253cb13c2100ef327967f761351fc2b4dfd"),
    "20181201/0048/1": ("included", "406463e10fb80f45c468ac619c52ad671a8a75365754b4a91aa481f1b3191588"),
    "20181201/0049/1": ("included", "081393e39f152797f90fe209ee25a2821fb3166dba994013267b5f0ad57f8b9d"),
    "20181201/0051/1": ("included", "f4648a746c4b8362ecba61f633111b7ba827e947c4699f5bc057c45cd81aaa7b"),
    "20181201/0053/1": ("included", "885a30000ac71a9a4d9c4790c3df66f1409e205be73137f36842dff8087935ea"),
    "20190101/0004/4": ("included", "018400dbc04416d1e4e78de4797c8537b684bc68e9574c7297d254f8aefc1afc"),
    "20190101/0007/4": ("included", "7342804b68d03f781e6acfdf6d1e51fda36914c6e8ee2217488aab72b69f80b8"),
    "20190101/0015/4": ("included", "6f1337cd6f4f64dfc53554a64ad2e55242a398fd4ee3d95d1ca1e8ecbcf0bddf"),
    "20190201/0001/1": ("included", "4ac1f8779da701e349d10908eec591f2bc8aa5a1882225ad822f194c1669ee2a"),
    "20190201/0003/1": ("included", "c345e3b48572a1b4a92b853b7d82a74022132377479570115f5aba568fc5d971"),
    "20190201/0005/1": ("included", "ac933687ef6cab9edc066c70da9dde20e57da328913ae6b2ee148acd06d4c789"),
    "20190201/0006/1": ("included", "66eb62361b2e05fe82d4daa363ff0b0d93b26ac020bb590d6d2e321582d7c018"),
    "20190201/0007/1": ("included", "240b6015330889cfb1afb31c0e0cb08689af1a704a2e51d62f6fc399abb4c38b"),
    "20190201/0019/1": ("included", "2865420c1b24dfffc33098d220df035ac5851ceb112f94c8ecf07f77f2394e79"),
    "20190201/0021/1": ("included", "bd67084779831d290d1944a25f8fabf8bb2f7ef65b97b29fe569c081290b92df"),
    "20190213/0001/1": ("included", "ee9e8460a2e84d6b22bdf640b7e1f9d0015ebe4b56078aa5119d2f9c24ab3588"),
    "20190301/0003/2": ("included", "913a3f035730bcedc123ceb35d7f01333bfc7e53a2dc3732ebfbc6089322e93e"),
    "20190301/0011/2": ("included", "09ba40e6a657bc4c1521beaa8b0254bb18a3db77a1b5dd7020577fe4725dbe98"),
    "20190401/0001/2": ("included", "b613459888dc5fa73e03776f736e4127fd74a3244d2ba6d2d3bf7dfa18f308c5"),
    "20190401/0002/2": ("included", "e5d4f19f8c768ad345e3602ce247abd9d479e5d366e1af55caf5b43b2b1df731"),
    "20190401/0005/2": ("included", "530bf16d7e6e99d360720bb436c997493340468a61cb6505dde686b34b022720"),
    "20190607/0002/1": ("included", "5214a5133ac6c7d617c8bd3c6413080069ae6fd31ebe6611d415a5d8b14850a1"),
    "20190607/0003/1": ("included", "1e78dc740fd2b3d3ab78476bbfa5f867be8af7cb1ee34fd1d647938437edb099"),
    "20190607/0004/1": ("included", "acdf0bb2ea5cf0342a78da890ed032015836aa061b926d4b98c4a63e21a89a4c"),
    "20190607/0006/1": ("included", "f5269757258ed4e85057eed883f3e2f8371b219a09e24ceb0e4bedc48632feec"),
    "20190607/0008/1": ("included", "1466893a28c53c6200ac031cf6f7e28b43d12cfb09af3114de4f2bc8b6fc60a3"),
    "20190607/0009/1": ("included", "d714a7cf72b422c23e27b49403d495e92eb8fb825ebb7d348529b7d93e3dce01"),
    "20190607/0011/1": ("included", "8e7ceae867677d9dd71be67a1694c909ffcee93dd7b8ac9b04003a6cfb10ff07"),
    "20190607/0012/1": ("included", "6d9719cf3aac5cd73d8ca76a2b6225bbfe50ee24e49d429ce8efd68dab3772dd"),
    "20190607/0013/1": ("included", "aaca6430bf4be7084a6159c5c532c2d01cb08f3354c79a5f96bf3f0e2237d699"),
    "20190607/0018/1": ("included", "974f7c2934b49019096bb493d66a30f9fc8380e562d2d23dc98b914bfb7a72b5"),
    "20190607/0019/1": ("included", "47678f0bcd2dbbf738425b3301c17e6fac2b174850d42fa5987d2e4bfe95de49"),
    "20190607/0030/1": ("included", "d88a58165cddb9e984388d94399deaee1e480cb943fe6306b2bc3178bd283787"),
    "20191101/0003/5": ("included", "a41191d31927e26e903c19efa67e78b444bd8a83201c7abeecc851fecd812a3c"),
    "20191101/0007/5": ("included", "c0efdcfec5c3df0b54c788399c91d5f64d388ac3d36180330d83edef355faa18"),
    "20191101/0008/5": ("included", "43853cd2dff7324f6a0e4e7467d10eb18542c8542c4a4edb63e1ec4a780420e4"),
    "20191101/0009/5": ("included", "c597087851eb199dd559051a70dc60a6f41b52ce512bdb4fa2ba234ecc6a570d"),
    "20191101/0010/5": ("included", "cd4d59f5f8a43b8f3992b86d9bd3c487592d082b4b8418c9e378af286cfe216e"),
    "20191101/0011/5": ("included", "d45fd96bb341f1dca3a57a92055df1af78244324673c90c2cf1e41eb0a8bd2ab"),
    "20191108/0001/1": ("included", "7981442cff67ef09a3a32bd905e8d116fd397fa5bcc9de568ee1d6ec60dde580"),
    "20200101/0001/1": ("included", "69a965dc7e87ad145f98db119b2b5a7b3a537603f79cdac0e4ab6208fc784004"),
    "20200101/0002/6": ("mohw_copy", "9f0c2e03e0430a39ced5cac2dbd45248b683003ba488e77a9df3714b2347b160"),
    "20200401/0002/1": ("mohw_copy", "713ee1aacff47071f3d2ae841f9b1ba480c2fcc06f30fc42db1779e9ceed5aa0"),
    "20200401/0003/1": ("mohw_copy", "622d97938859124f9658da664e54c4434aaedf4879b7a70439b9874c75d096f3"),
    "20200701/0003/5": ("included", "e6b28233635750de317fdf6d9b29d45ba3b7942806a7624a693077b7f55981e8"),
    "20200901/0001/4": ("mohw_copy", "b7dd18af54ec35120abc2a5e6fac781c433abacf56c4146ec4854f1626cf5b15"),
    "20201001/0005/5": ("included", "0f06f394e9ac46690f3fe04268f29e8b83cb7ff7f7f63866617368e81d597f4d"),
    "20201101/0002/5": ("included", "9dfc9c1cd2d5a2173b29ec53b08c4dbd9310a808d15b544f7d2146719c6dddb0"),
    "20201201/0004/5": ("included", "d015ba698b603f2c761a9a5067cf0b1abe39762930649c2a726087bf70d19eb0"),
    "20210201/0005/5": ("included", "d7da7aadb1c303c192c18432e8e28d7120460f06d92d6a72a54c1cf7fd06cdbf"),
    "20210201/0006/5": ("included", "dcb9126d52c3cb34510d7d0bbe52a6e36409ec40009ab6b91e2f26b9fcc86d15"),
    "20210201/0007/5": ("included", "72fdd0252485ba42e6bb75bfb97c9f9779a73ef8e31ff477cf7636bda3b7c602"),
    "20210201/0008/5": ("included", "b32eef53068bbb8c90a304a9e1b839d90338b685176509734d83fea58fb3b949"),
    "20210201/0011/5": ("included", "c561756588ef6bda0355657516d2fafb2db5b1d8473c6790cff8e5a5a86a3f6f"),
    "20210201/0013/5": ("included", "9f693b69f8f017c81e72b0d9c0a779c3570caff65e98cfd812dcbd4c5b3296e0"),
    "20210201/0014/5": ("included", "5c0d2d476bbb496af7765286c65ad4d88d7b62f65e9dbb43226313f86c3570bb"),
    "20210201/0015/5": ("included", "0e0ec29953688ab5d265841d4fc76a2038bfa26b47f7a7a502a47247c83a62db"),
    "20210301/0004/2": ("incomplete_text", "2e23fe4075fc57fdf6d9ed07a46c6a6deca61c17eef840c8768f620b6bb088ed"),
    "20210601/0002/6": ("included", "fa6c5570dc9092161c853b1736d0131869f90d5b404eb1fa555e434ac32c2f6e"),
    "20220701/0004/3": ("included", "c9e12c51ba0821edbbfd5b13d4d541fb84141ce8b4fa875f13e69866b23f7f95"),
    "20220701/0005/3": ("mohw_copy", "dc3cbacbff20bb0195f828e3798aae79c680585033dcbe1ad77f07f8ba7d11e1"),
    "20220801/0001/3": ("included", "fd585520eb107f559191ded509a8996e11cc7b8d980d2fab0a5261b4979cf263"),
    "20240101/0001/8": ("mohw_copy", "d039cca75e4ca6ac45569c1a4f5d6b3ff61e29d38dd91d91187d07364a40d149"),
    "20240201/0001/4": ("mohw_copy", "cdd8d69dc0596ab5614a77b922d23727f2aca95b7e3309b8b07bfc316459cacc"),
    "20240201/0002/4": ("mohw_copy", "ebb9946c5f3e85e2684b86206d792a0e9f86e61a4ea6d60e4a100dd6fe99f209"),
    "20240201/0003/4": ("mohw_copy", "8a1a5962d6529b755a400011850b056f18338957ff65b06a2c38ea9feeddeba8"),
    "20240201/0005/4": ("mohw_copy", "9af9fd61dade9f5d94e088892f99689f307d763cc52a74b189c37c6a77a43aee"),
    "20240301/0005/1": ("mohw_copy", "64b858ed9120ea53a2fd518e22f4e830ce258bc71e4d0aba9718dbedaae4b2d5"),
    "20240401/0011/1": ("included", "e346767ffb8167bf854f223d8023feeecf501973b6f2053019dae3c85e928b62"),
    "20250901/0004/2": ("mohw_copy", "10ed6ec7c4f9d11bad279e362ef90f72af85a851a47ff2ee31a00877c4b93766"),
    "20260701/0003/1": ("mohw_copy", "4c8b11fc3b4d0a197c6b3f455f9a1de360d3b0471e75056f7efbb5454d8df58a"),
}


def handbook_date(reference, row):
    citation = HANDBOOK_CITATION.search(reference["citation"])
    if (not citation or citation[1] != row["notice_no"]
            or not reference["url"].startswith(HANDBOOK_URLS)
            or not re.search(r"#page=[1-9][0-9]*$", reference["url"])
            or not SHA256.fullmatch(reference["pdf_sha256"])
            or not norm_title("", normalize_punctuation(reference["citation"][:citation.start()]))
            .startswith(norm_title("", title_head(row["title"])))):
        return None
    return f"20{citation[2]}{int(citation[3]):02}{int(citation[4]):02}"


def select_baselines(documents, data=DATA, as_of=None, *, required=False):
    """Validate the tracked inputs before applying the current MOHW exclusions."""
    records = read_snapshot(data, required=required)
    if records is None:
        return [], []
    rows, manifest = records
    as_of = as_of or today_kst()
    versions = data / "versions.json"
    notices = json.loads(versions.read_text(encoding="utf-8")) if versions.exists() else []
    by_sequence = {notice["행정규칙일련번호"]: notice for notice in notices}
    index = mohw_index(documents)
    validate_snapshot(rows, manifest, data, by_sequence, as_of, index)
    validate_reviewed_membership(rows, manifest)
    selected, excluded = [], []
    for row in rows:
        evidence = mohw_exclusion(row, index, as_of)
        if evidence:
            excluded.append((row, exclusion_reason({**row, **evidence})))
        else:
            selected.append(row)
    return selected, excluded


def ingest_site_baselines(documents, data=DATA, *, as_of=None, required=False):
    rows, excluded = select_baselines(documents, data, as_of, required=required)
    return baseline_documents(rows, excluded)
