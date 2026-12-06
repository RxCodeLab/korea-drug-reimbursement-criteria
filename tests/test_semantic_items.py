import json
import re
from types import SimpleNamespace

import pytest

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


def test_publication_reuses_unmodified_chunks_with_a_changed_criterion(tmp_path, monkeypatch):
    from drug_criteria.site.semantic import publication

    inferred = []

    def vector(tokens):
        inferred.append(tokens[0])
        return bytes(tokens) * publication.DIM

    encoder = SimpleNamespace(passage=lambda record: [[token] for token in record["text"]], vector=vector)
    monkeypatch.setattr(publication, "quantize_vector", lambda vector: vector)
    cache = tmp_path / "vectors.sqlite"
    rows = [{"item_id": "a", "text": [1, 2]}, {"item_id": "b", "text": [3]}]
    publication.write_criterion_index(tmp_path, cache, rows, encoder, "20261205")
    assert inferred == [1, 2, 3]

    inferred.clear()
    rows[0]["text"][1] = 4
    publication.write_criterion_index(tmp_path, cache, rows, encoder, "20261205")
    assert inferred == [4]
    assert (tmp_path / "index.bin").read_bytes() == b"".join(bytes([i]) * publication.DIM for i in [1, 4, 3])
    manifest = json.loads((tmp_path / "index.json").read_text())
    assert manifest["items"] == [
        {"item_id": "a", "chunk_start": 0, "chunk_count": 2},
        {"item_id": "b", "chunk_start": 2, "chunk_count": 1},
    ]


def test_semantic_publication_rejects_unapproved_text_and_path_before_encoder(tmp_path, monkeypatch):
    from dataclasses import replace
    from urllib.parse import quote

    from drug_criteria.contracts.publication import PublicationRecords
    from drug_criteria.infra.common import file_sha256
    from drug_criteria.site.build import approved_output, build_output
    from drug_criteria.site.data import criteria_groups
    from drug_criteria.site.inputs import SiteInputs
    from drug_criteria.site.semantic import publication
    from drug_criteria.site.urls import page_slugs
    from drug_criteria.verify.book_text import BookText
    from drug_criteria.verify.coverage import assemble_coverage, validate_semantic, validate_staged
    from tests.site_test_support import normalized_document

    def fake_assets(cache, target, base_url, hashes):
        target.mkdir(parents=True)
        for name in hashes:
            (target / name).parent.mkdir(parents=True, exist_ok=True)
            (target / name).write_bytes(b"asset")
        return {}

    encoded = []

    def passage(record):
        encoded.append(record["text"])
        return [[1]]

    encoder = SimpleNamespace(passage=passage, vector=lambda tokens: bytes([1]) * publication.DIM)
    for name in ("MODEL_HASHES", "RUNTIME_HASHES"):
        monkeypatch.setattr(publication, name, {path: publication.digest(b"asset") for path in getattr(publication, name)})
    monkeypatch.setattr(publication, "pinned_assets", fake_assets)
    monkeypatch.setattr(publication, "Encoder", lambda files, threads: encoder)
    monkeypatch.setattr(publication, "quantize_vector", lambda vector: vector)
    drug = normalized_document()
    row = drug["entries"][0]
    row["source_body"] = "검토한 약제 원문"
    identity = row["block_identity"]
    title = row["title"]
    inputs = SiteInputs([drug], [], {"219": "약제"}, {}, "", None)
    approved = publication.approved_criterion_spans(inputs, "20261205")
    catalog = [{"identity": identity, "class_header": "약제",
                "path": f"criteria/{quote(page_slugs([identity])[identity])}.html"}]
    group = criteria_groups(inputs.documents)
    cache = tmp_path / "cache"
    cache.mkdir()

    def build(name):
        target = tmp_path / name
        manifest = publication.build_semantic(
            target, group, catalog, cache, 1, approved_spans=approved, as_of="20261205")
        return target, manifest

    allowed = tmp_path / "allowed"
    coverage, books = assemble_coverage(PublicationRecords([drug], []), [], {}, page_slugs)
    inputs = replace(inputs, coverage=coverage)
    assets = publication.approved_semantic_assets()
    expected = approved_output(inputs, books, semantic=True) | assets
    receipt = None

    def build_receipt(target, groups, pages):
        nonlocal receipt
        receipt = publication.build_semantic(
            target, groups, pages, cache, 1, approved_spans=approved, as_of="20261205")

    build_output(allowed, inputs, semantic_builder=build_receipt)
    assert all(file_sha256(allowed / path) == digest for path, digest in assets.items())
    validate_staged(allowed, coverage, books, expected, restricted=BookText(), semantic_manifest=receipt)
    manifest = json.loads(receipt)
    assert encoded == ["검토한 약제 원문"]
    validate_semantic(allowed, receipt)
    encoded.clear()
    index = allowed / "semantic/index.json"
    for field, value in (("title", title + " private-derived-token"), ("page", "criteria/other.html"),
                         ("chunk_start", 1), ("chunk_count", 2)):
        changed = {**manifest, "items": [{**manifest["items"][0], field: value}]}
        index.write_text(json.dumps(changed))
        with pytest.raises(ValueError, match="의미 검색 색인"):
            validate_semantic(allowed, receipt)

    group[0][0]["source_body"] = "PRIVATE_BOOK_SENTINEL"
    with pytest.raises(ValueError, match="허용된 약제 급여기준 원문"):
        build("contaminated-group")
    assert not encoded
    group[0][0]["source_body"] = "검토한 약제 원문"

    select = publication.current_criteria
    for field, value in (("text", "PRIVATE_BOOK_SENTINEL"), ("path", ["PRIVATE_BOOK_SENTINEL"])):
        def polluted(groups, pages, as_of):
            for item in select(groups, pages, as_of):
                yield {**item, field: value}

        monkeypatch.setattr(publication, "current_criteria", polluted)
        with pytest.raises(ValueError, match="허용된 약제 급여기준 원문"):
            build(field)
        assert not encoded
        assert not (tmp_path / field / "semantic/index.json").exists()
