import json
import math
import re
from types import SimpleNamespace

import pytest

from drug_criteria.contracts.lookup_scoring import SCORING, unpack_terms
from drug_criteria.search.local import LOOKUP_VERSION, checked_lookup
from drug_criteria.search.semantic.build import SERIES, current_items
from drug_criteria.storage.semantic import safe_url


def write_l1(directory, records):
    for series in SERIES:
        path = directory / f"{series}.jsonl"
        rows = [row for row in records if row["series"] == series]
        path.write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")


def item(item_id, start, end=None, status="in_force"):
    return {
        "series": "mohw_drug", "item_id": item_id, "valid_from": start,
        "valid_to": end, "status": status, "source": {"url": "https://example.org/notice"},
    }


def test_current_items_use_exclusive_end_and_inclusive_start(tmp_path):
    write_l1(tmp_path, [
        item("revised", "20260101", "20261203"),
        item("revised", "20261203"),
        item("unknown", None, "20260101"),
        item("future", "20261204"),
        item("deleted", "20261203", status="deleted"),
        item("old_delete", "20261001", "20261101", status="deleted"),
    ])
    items, statistics = current_items(tmp_path, "20261203")
    assert [row["item_id"] for row in items] == ["revised"]
    assert statistics["mohw_drug"] == {
        "total": 6, "indexed": 1, "expired": 2, "unknown_start": 1, "future": 1,
        "current_deleted": 1, "deleted_revisions": 2, "expired_revisions": 3,
        "missing_source_url": 0,
    }


def test_current_items_skip_revisions_unverified_on_the_date(tmp_path):
    gap = item("gap", "20180601", "20220801")
    gap["source"]["unverified_from"] = "20190101"
    write_l1(tmp_path, [gap])
    assert [row["item_id"] for row in current_items(tmp_path, "20181231")[0]] == ["gap"]
    items, statistics = current_items(tmp_path, "20200601")
    assert not items and statistics["mohw_drug"]["unverified"] == 1


def test_current_items_reject_overlapping_active_revisions(tmp_path):
    write_l1(tmp_path, [item("revision", "20260101"), item("revision", "20260301")])
    with pytest.raises(ValueError, match="시행 구간이 겹칩니다"):
        current_items(tmp_path, "20261203")


def test_source_links_exclude_credentials():
    assert safe_url("https://example.org/notice?id=3") == "https://example.org/notice?id=3"
    assert safe_url("https://example.org/?%4Fc=a") is None
    assert safe_url("https://example.org/?service%4Bey=a") is None
    assert safe_url("https://user:pass@example.org/") is None
    assert safe_url("javascript:alert(1)") is None


def test_long_passages_keep_all_tokens_with_header_and_overlap():
    from drug_criteria.search.semantic.build import HEADER_TOKENS, MAX_TOKENS, OVERLAP, Encoder

    def encode(text, *, add_special_tokens):
        assert add_special_tokens is False
        matches = list(re.finditer(r"\S+", text))
        return SimpleNamespace(
            offsets=[match.span() for match in matches],
            ids=[3 if match[0] == "passage:" else int(match[0][1:]) + 4 for match in matches],
        )

    encoder = Encoder.__new__(Encoder)
    encoder.tokenizer = SimpleNamespace(encode=encode)
    encoder.bos, encoder.eos = 0, 1
    title = " ".join(f"t{i}" for i in range(146))
    body = " ".join(f"t{i}" for i in range(146, 1600))
    expected = list(range(3, 1604))
    chunks = list(encoder.passage({"title": title, "path": [], "text": body}))
    assert len(chunks) > 2
    for chunk in chunks:
        assert chunk[0] == encoder.bos and chunk[-1] == encoder.eos
        assert len(chunk) <= MAX_TOKENS
        assert chunk[1:1 + HEADER_TOKENS] == expected[:HEADER_TOKENS]
    reconstructed = chunks[0][1:-1]
    for previous, current in zip(chunks, chunks[1:]):
        window = current[1 + HEADER_TOKENS:-1]
        assert window[:OVERLAP] == previous[-1 - OVERLAP:-1]
        reconstructed.extend(window[OVERLAP:])
    assert reconstructed == expected


def test_index_only_projects_active_l1_fields(tmp_path, monkeypatch):
    from drug_criteria.search.semantic import build

    input_dir = tmp_path / "items"
    input_dir.mkdir()
    draft = tmp_path / "rules/drafts_v2/sol/example.json"
    draft.parent.mkdir(parents=True)
    sentinel = "UNREVIEWED_RULE_SENTINEL_SEARCH_3B"
    draft.write_text(json.dumps({"when": sentinel}), encoding="utf-8")
    active = item("same-item", "20261203")
    active.update(revision_id="active", title="기준", path=[], text="시행 조항", draft=sentinel)
    expired = item("same-item", "20261202", "20261203")
    expired.update(revision_id="expired", title=sentinel, path=[], text=sentinel)
    write_l1(input_dir, [active, expired])

    class Encoder:
        def __init__(self, paths, threads):
            pass

        def passage(self, row):
            assert (row["revision_id"], row["text"]) == ("active", "시행 조항")
            assert "draft" not in row
            yield [1]

        def vector(self, tokens):
            return bytes([6]) * build.DIM

    monkeypatch.setattr(build, "model_files", lambda model, output: {})
    monkeypatch.setattr(build, "Encoder", Encoder)
    monkeypatch.setattr(build, "quantize_vector", lambda vector: vector)
    output = tmp_path / "embeddings"
    report = build.build_index(input_dir, output, tmp_path / "model", "20261203", 1)
    index = (output / "index.json").read_text(encoding="utf-8")

    assert report["items"] == report["chunks"] == 1
    assert sentinel not in index
    assert json.loads(index)["items"][0]["revision_id"] == "active"


def test_publication_selects_existing_current_criterion_pages():
    from drug_criteria.site.semantic.publication import current_criteria

    first = {"identity": "a", "title": "시행 기준", "effective_date": "20261205",
             "action": "변경", "body": "요약", "source_body": "전체 기준", "sequence": "123"}
    groups = [
        [dict(first, effective_date="20261206"), first],
        [dict(first, identity="b", action="삭제"), dict(first, identity="b", effective_date="20261204")],
        [dict(first, identity="c", effective_date="20261206")],
        [dict(first, identity="d", hira_url="https://www.hira.or.kr/notice")],
    ]
    catalog = [{"identity": identity, "class_header": "분류", "path": f"criteria/{identity}.html"}
               for identity in "abcd"]

    rows = list(current_criteria(groups, catalog, "20261205"))
    assert [(row["item_id"], row["page"], row["text"]) for row in rows] == [
        ("a", "criteria/a.html", "전체 기준"), ("d", "criteria/d.html", "전체 기준"),
    ]
    assert rows[0]["url"].endswith("?admRulSeq=123")
    assert rows[1]["url"] == "https://www.hira.or.kr/notice"


def test_publication_reuses_unmodified_chunks_with_a_changed_criterion(tmp_path, monkeypatch, capsys):
    from drug_criteria.site.semantic import publication

    inferred = []

    def vector(tokens):
        inferred.append(tokens[0])
        return bytes(tokens) * publication.DIM

    encoder = SimpleNamespace(passage=lambda record: [[token] for token in record["text"]], vector=vector)
    monkeypatch.setattr(publication, "quantize_vector", lambda vector: vector)
    cache = tmp_path / "vectors.sqlite"
    rows = [{"item_id": "a", "text": [1, 2]}, {"item_id": "b", "text": [3]}]
    publication.criterion_vectors(cache, rows, encoder)
    assert inferred == [1, 2, 3]

    inferred.clear()
    rows[0]["text"][1] = 4
    items, counts, vectors = publication.criterion_vectors(cache, rows, encoder)
    assert inferred == [4]
    assert vectors == b"".join(bytes([i]) * publication.DIM for i in [1, 4, 3])
    assert [item["item_id"] for item in items] == ["a", "b"] and counts == [2, 1]
    assert capsys.readouterr().out.splitlines()[-1].endswith("캐시 적중 2개 · 신규 추론 1개")


def lookup_inputs():
    from urllib.parse import quote

    from drug_criteria.site.data import criteria_groups
    from drug_criteria.site.inputs import SiteInputs
    from drug_criteria.site.urls import page_slugs
    from tests.site_test_support import normalized_document

    drug = normalized_document()
    row = drug["entries"][0]
    row["source_body"] = "검토한 약제 원문"
    identity = row["block_identity"]
    inputs = SiteInputs([drug], [], {"219": "약제"}, {}, "", None)
    catalog = [{"identity": identity, "class_header": "약제",
                "path": f"criteria/{quote(page_slugs([identity])[identity])}.html"}]
    return drug, inputs, criteria_groups(inputs.documents), catalog


def fake_lookup_encoder(monkeypatch, publication, encoded):
    def passage(record):
        encoded.append(record["text"])
        return [[1]]

    encoder = SimpleNamespace(passage=passage, vector=lambda tokens: bytes([1]) * publication.DIM)
    monkeypatch.setattr(publication, "model_files", lambda directory, output: {})
    monkeypatch.setattr(publication, "Encoder", lambda files, threads: encoder)
    monkeypatch.setattr(publication, "quantize_vector", lambda vector: vector)
    monkeypatch.setattr(publication, "term_similarity", lambda *args: {})
    monkeypatch.setattr(publication, "term_postings", lambda content, *args: {term: [1000, [0]] for term in content})


def test_lookup_publication_pins_the_lookup_and_rejects_unapproved_text_before_encoder(tmp_path, monkeypatch):
    from dataclasses import replace

    from drug_criteria.contracts.publication import PublicationRecords
    from drug_criteria.infra.common import file_sha256
    from drug_criteria.site.build import LOOKUP_PATH, approved_output, build_output
    from drug_criteria.site.semantic import publication
    from drug_criteria.site.urls import page_slugs
    from drug_criteria.verify.book_text import BookText
    from drug_criteria.verify.coverage import assemble_coverage, validate_staged

    encoded = []
    fake_lookup_encoder(monkeypatch, publication, encoded)
    drug, inputs, group, catalog = lookup_inputs()
    approved = publication.approved_criterion_spans(inputs, "20261205")
    cache = tmp_path / "cache"
    cache.mkdir()
    coverage, books = assemble_coverage(PublicationRecords([drug], []), [], {}, page_slugs)
    inputs = replace(inputs, coverage=coverage)
    lookup = publication.lookup_builder(cache, 1, "20261205", approved)
    expected = approved_output(inputs, books, lookup=lookup)
    allowed = tmp_path / "allowed"
    build_output(allowed, inputs, lookup=lookup)
    assert encoded == ["검토한 약제 원문"]
    validate_staged(allowed, coverage, books, expected, restricted=BookText())
    content = json.loads((allowed / LOOKUP_PATH).read_bytes())
    assert content["index_sha256"] == file_sha256(allowed / "search-index.json")
    assert content["scoring"] == SCORING and content["version"] == LOOKUP_VERSION
    assert content["forms"] == {"oral": [0]} and content["formless"] == [] and isinstance(content["generic"], list)
    assert content["targets"] == [[group[0][0]["identity"], group[0][0]["effective_date"]]]
    assert content["codes"] == content["relations"] == {}
    assert json.loads((allowed / "search-index.json").read_bytes())[0]["cited_codes"] == ["2024-1"]
    assert isinstance(content["terms"], list)
    assert all(value == [1000, [0]] for value in unpack_terms(content["terms"]).values())
    digest = file_sha256(allowed / LOOKUP_PATH)
    pin = f'<meta name="search-lookup" content="search-lookup.json" data-sha256="{digest}">'
    home = (allowed / "index.html").read_text(encoding="utf-8")
    assert pin in home
    assert "semantic/" not in home and not (allowed / "semantic").exists()
    (allowed / "index.html").write_text(home.replace(digest, "0" * 64), encoding="utf-8")
    with pytest.raises(ValueError):
        validate_staged(allowed, coverage, books, expected, restricted=BookText())

    encoded.clear()
    group[0][0]["source_body"] = "PRIVATE_BOOK_SENTINEL"
    with pytest.raises(ValueError, match="허용된 약제 급여기준 원문"):
        publication.lookup_builder(cache, 1, "20261205", approved)(group, catalog, [], "0" * 64)
    assert not encoded
    group[0][0]["source_body"] = "검토한 약제 원문"

    select = publication.current_criteria
    for field, value in (("text", "PRIVATE_BOOK_SENTINEL"), ("path", ["PRIVATE_BOOK_SENTINEL"])):
        def polluted(groups, pages, as_of):
            for item in select(groups, pages, as_of):
                yield {**item, field: value}

        monkeypatch.setattr(publication, "current_criteria", polluted)
        with pytest.raises(ValueError, match="허용된 약제 급여기준 원문"):
            publication.lookup_builder(cache, 1, "20261205", approved)(group, catalog, [], "0" * 64)
        assert not encoded


def test_lookup_build_fails_closed_without_the_pinned_model(tmp_path):
    from drug_criteria.site.semantic import publication

    _, inputs, group, catalog = lookup_inputs()
    build = publication.lookup_builder(tmp_path, 1, "20261205")
    with pytest.raises(FileNotFoundError):
        build(group, catalog, [], "0" * 64)
    (publication.model_cache(tmp_path) / "onnx").mkdir(parents=True)
    for name in publication.FILE_HASHES:
        (publication.model_cache(tmp_path) / name).write_bytes(b"other")
    with pytest.raises(ValueError, match="해시"):
        build(group, catalog, [], "0" * 64)


def test_lookup_terms_need_literal_evidence_and_generic_words_only_reorder():
    np = pytest.importorskip("numpy")
    from drug_criteria.search.local import lookup_words
    from drug_criteria.site.semantic import publication

    documents = [
        {"title": "Apixaban 경구제", "aliases": "아픽사반\n엘리퀴스정, 엘리퀴스", "class_header": "[333] 혈액응고저지제",
         "body": "심방세동 환자\n뇌졸중 예방 CYP3A4"},
        {"title": "Rivaroxaban 경구제", "aliases": "리바록사반\n자렐토정", "class_header": "",
         "body": "심방세동 환자\n정맥혈전증 정맥혈전증"},
        {"title": "Warfarin 경구제", "aliases": "", "class_header": "", "body": "심방세동 환자에게 투여 뇌졸중 1 2 3"},
        *({"title": f"기타 {index} 주사제", "aliases": "", "class_header": "", "body": "기타 예방"} for index in range(17)),
    ]
    terms, title_words = publication.vocabulary(documents)
    assert {"apixaban", "엘리퀴스", "뇌졸중", "혈액응고저지제", "cyp3a4"} <= set(terms)
    assert {"정맥혈전증", "기타 예방", "경구제", "주사제"}.isdisjoint(terms)
    assert not any(term.replace(" ", "").isdigit() for term in terms)
    content, title_terms, generic, lengths = publication.term_counts(documents, terms, title_words)
    assert {"심방세동", "예방", "기타"}.isdisjoint(content)
    assert {"심방세동", "예방", "기타", "환자"} <= set(generic)
    assert title_terms == {"기타": [round(math.log(20 / 17) * 1000), list(range(3, 20))]}
    assert content["뇌졸중"] == ([1, 0, 1, *[0] * 17], [False] * 20)
    assert publication.occurrences("in", " insulin ") == 0 and publication.occurrences("인슐린", " 인슐린을 ") == 1
    assert publication.alias_postings(documents) == {
        "리바록사반": [1], "아픽사반": [0], "엘리퀴스": [0], "엘리퀴스정": [0], "자렐토정": [1],
    }
    dates = ["20240101"] * 20
    similarity = {"뇌졸중": np.array([0.1, 0.0, 0.9])}
    postings = publication.term_postings({"뇌졸중": content["뇌졸중"], "apixaban": content["apixaban"]},
                                         similarity, documents, dates, lengths)
    assert postings == {"뇌졸중": [round(math.log(10) * 1000), [2, 0]], "apixaban": [round(math.log(20) * 1000), [0]]}
    assert lookup_words("Ｅliquis 5㎎, 엘리퀴스 B형간염 ab형") == ["eliquis", "5mg", "엘리퀴스", "b형간염", "ab", "형"]


def test_lookup_text_drops_passing_mentions_and_complications():
    from drug_criteria.site.semantic import publication

    body = "\n".join((
        "1. 허가사항 범위 내에서 심부전 환자에게 투여함. 다만, 당뇨병 환자는 제외함.",
        "  2) 고위험요인",
        "    • 고혈압",
        "    • 신부전",
        "",
        "  3) 투여대상: 골다공증 환자",
        "사용상의 주의사항 경고(간경변 환자)를 참고함.",
        "당뇨병성 황반부종 및 골다공증성 골절",
    ))
    kept = publication.searchable_body(body)
    assert kept.splitlines() == ["1.", "허가사항 범위 내에서 심부전 환자에게 투여함.", "  3) 투여대상: 골다공증 환자",
                                 "당뇨병성 황반부종 및 골다공증성 골절"]
    joined = publication.complications_removed(publication._joined(kept))
    assert " 당뇨병성 " not in joined and " 골다공증성 " not in joined and " 황반부종 " in joined
    assert publication.complications_removed(" 류마티스성 관절염 다발성 경화증 ") == " 류마티스성 관절염 다발성 경화증 "


def test_lookup_forms_come_from_drug_titles_and_whole_form_words_in_other_titles_and_series_targets_are_current():
    from drug_criteria.site.semantic import publication

    documents = [{"title": title, "aliases": "", "class_header": "", "body": ""} for title in (
        "Infliximab 제제(품명: 레미케이드 주 등)", "Azithromycin (품명: 지스로맥스정 등)", "골다공증치료제",
        "Tacrolimus 제제 (품명: 프로그랍캅셀·주사 등)", "연속혈당 측정 검사의 급여기준", "자가투여 주사제 단독 조제시 수가산정방법",
        "내시경용 주사침 급여기준", "콜라겐을 이용한 관절강내 주사", "경구 포도당 부하검사", "캡슐내시경검사의 급여기준",
    )]
    assert publication.title_forms(documents, 5) == ({"injection": [0, 3, 5, 7], "oral": [1, 3, 8]}, [2, 4])
    row = {"title": "t", "aliases": "", "class_header": "h", "body": "b", "class_no": "1", "ordinal": 1}
    index = [
        {**row, "key": "drug", "series": None, "effective_date": "20200101", "sequence": "1", "action": "변경"},
        {**row, "key": "onc", "series": "hira_onc", "effective_date": "", "sequence": ":a", "action": "수록 기준"},
        {**row, "key": "act", "series": "mohw_benefit", "effective_date": "20200101", "sequence": "1", "action": "변경",
         "title": "old"},
        {**row, "key": "act", "series": "mohw_benefit", "effective_date": "20250101", "sequence": "2", "action": "변경",
         "title": "new"},
        {**row, "key": "act", "series": "mohw_benefit", "effective_date": "20270101", "sequence": "3", "action": "삭제"},
        {**row, "key": "gone", "series": "mohw_benefit", "effective_date": "20250101", "sequence": "4", "action": "삭제"},
        {**row, "key": "pending", "series": "hira_guideline", "effective_date": "20270101", "sequence": "5",
         "action": "신설"},
    ]
    assert [(key, date, document["title"]) for key, date, document in publication.series_targets(index, "20261208")] == [
        ("act", "20250101", "new"), ("onc", "", "t")]


def test_lookup_targets_include_current_series_criteria(tmp_path, monkeypatch):
    pytest.importorskip("numpy")
    from drug_criteria.site.semantic import publication

    monkeypatch.setattr(publication, "model_files", lambda directory, output: {})
    monkeypatch.setattr(publication, "Encoder", lambda files, threads: None)
    monkeypatch.setattr(publication, "criterion_vectors", lambda cache, items, encoder, **options: (items, [], b""))
    monkeypatch.setattr(publication, "term_similarity", lambda *args: {})
    row = {"aliases": "", "class_no": "1", "ordinal": 1, "sequence": "1", "action": "변경", "effective_date": "20250101"}
    index = [
        {**row, "key": "act", "series": "mohw_benefit", "title": "수면다원검사 급여기준", "class_header": "검사료",
         "body": "수면무호흡 환자"},
        {**row, "key": "onc", "series": "hira_onc", "title": "osimertinib", "effective_date": "",
         "class_header": "비소세포폐암", "body": ""},
        *({**row, "key": f"z{number:02}", "series": "mohw_benefit", "title": f"기타 {number}", "class_header": "",
           "body": "기타"} for number in range(18)),
    ]
    content = json.loads(publication.build_lookup([], index, tmp_path, 1, "20261208", "0" * 64))
    assert content["targets"][:2] == [["act", "20250101"], ["onc", ""]] and len(content["targets"]) == 20
    terms = checked_lookup(content)["terms"]
    assert terms["수면다원검사"][1] == [0] and terms["비소세포폐암"][1] == [1]
    assert content["forms"] == {} and content["formless"] == []
