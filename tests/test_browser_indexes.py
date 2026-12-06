import json
import re
import subprocess

import pytest

from drug_criteria.cli import build_site as publication_cli
from drug_criteria.search import indexes
from drug_criteria.search import mfds_indexes
from drug_criteria.site import assets
from drug_criteria.site import home
from drug_criteria.storage import mfds_public
from tests.site_test_support import normalized_document, publish_mfds, write_output


def write_projected_mfds_index(output, rows):
    layout = mfds_indexes.mfds_layout()
    encoded, build, index = mfds_indexes.mfds_index(rows, layout)
    write_output(output, "search-index.json", index)
    for path, content in mfds_indexes.mfds_shards(rows, encoded, build, layout):
        write_output(output, path, content)
    return build


def test_static_index_is_deterministic_and_contains_provenance(tmp_path, monkeypatch, site_class_names):
    normalized = tmp_path / "normalized"
    public = tmp_path / "public"
    normalized.mkdir()
    document = normalized_document()
    (normalized / "seq-1.json").write_text(json.dumps(document, ensure_ascii=False), encoding="utf-8")

    publication_cli.publish(public.parent, public)
    first = (public / "search-index.json").read_bytes()
    publication_cli.publish(public.parent, public)
    second = (public / "search-index.json").read_bytes()

    assert first == second
    row = json.loads(first)[0]
    assert row["sequence"] == "seq-1"
    assert "다파글리플로진" in row["body"]
    # Only fields the page reads; hashes stay in the SQLite snapshot.
    assert set(row) <= set(indexes.CRITERIA_INDEX_FIELDS) and "source_sha256" not in row
    page = (public / "index.html").read_text(encoding="utf-8")
    assert 'const actionLabels={"notice":"고시문"' in page
    assert '"notice":"고시문"' in page and '"comparison":"변경대비표"' in page
    assert 'const roleRanks={"notice":0' in page
    assert "관련 고시문 및 첨부자료" in page
    assert "국가법령정보센터 약제 급여기준 고시" in page
    assert "source_sha256.slice" not in page
    assert "const list=el('ul')" not in page
    assert "title.append(el('span',shortProductName(representative.item_name,representative.main_item_ingr)))" in page
    # Example searches, with the newest effective date from the data.
    assert 'data-q="2025-01-01"' in page and '2025-01-01 시행분' in page
    # 저장 순서가 현재 개정 우선이므로 클라이언트는 재정렬하지 않는다.
    assert "const revisions=doc.revisions||[];" in page
    assert ".slice().sort" not in page


def test_build_index_adds_role_and_ordinal(tmp_path, monkeypatch, site_class_names):
    normalized = tmp_path / "normalized"
    public = tmp_path / "public"
    normalized.mkdir()
    (normalized / "seq-1.json").write_text(json.dumps(normalized_document(), ensure_ascii=False), encoding="utf-8")

    publication_cli.publish(public.parent, public)
    criteria = json.loads((public / "search-index.json").read_text(encoding="utf-8"))
    documents = json.loads((public / "documents-index.json").read_text(encoding="utf-8"))
    assert [row["key"] for row in criteria] == ["[219]dapagliflozin경구제"]
    assert "role" not in criteria[0] and "ordinal" not in criteria[0]
    (notice,) = documents
    assert notice["role"] == "notice"
    assert notice["ordinal"] == 2
    assert set(notice) <= set(indexes.DOCUMENT_INDEX_FIELDS)


def test_has_clean_current_text_rejects_only_stale_markup_leftovers():
    # 파손이 없으면(정상) 게시 대상이다.
    assert mfds_public.has_clean_current_text({"revisions": [{"ee_text": "당뇨병"}]})
    assert mfds_public.has_clean_current_text({"revisions": [{"ee_text": ""}]})
    # revisions 자체가 없으면 게시 대상이 아니다.
    assert not mfds_public.has_clean_current_text({"revisions": []})
    assert not mfds_public.has_clean_current_text({})
    # 현행(revisions[0]) 텍스트에 예전 파싱 버그의 HTML 태그·미해제 엔티티가 남아 있으면 게시하지 않는다.
    assert not mfds_public.has_clean_current_text({"revisions": [{"ee_text": "위<sup>.</sup>십이지장굴양"}]})
    assert not mfds_public.has_clean_current_text({"revisions": [{"ee_text": "&nbsp;적응증"}]})
    # 과거 개정에 깨진 텍스트가 있어도 현행이 깨끗하면 게시 대상이다.
    assert mfds_public.has_clean_current_text({
        "revisions": [{"ee_text": "깨끗함"}, {"ee_text": "<sup>깨짐</sup>"}],
    })


def test_encode_mfds_index_round_trips_every_row():
    """Decoding the columns gives back every row; the browser relies on the same rules."""
    rows = [
        ["1", "가정", "제약갑", "성분A", "IngredientA", "20200101", 2, "a" * 64, "", "a1"],
        ["2", "나정", "제약갑", "성분A", "IngredientA", "20200101", 1, "b" * 64, "2024-04-25 취하", "b1"],
        ["3", "다정", "제약을", "성분B", "", "20210202", 3, "a" * 64, "", "a1"],
    ]
    written = mfds_indexes.encode_mfds_index(rows)

    dicts = written["dicts"]
    fields = mfds_indexes.MFDS_INDEX_FIELDS
    decode = lambda field, r: dicts[field][written[field][r]] if field in dicts else written[field][r]
    restored = [[str(written["item_seq"][r]), *(decode(field, r) for field in fields[1:7]), decode("withdrawn", r), decode("detail_version", r)]
                for r in range(len(rows))]
    assert restored == [row[:7] + row[8:] for row in rows]
    # Same indication hash, same group id; hashes themselves are not shipped.
    assert written["content_group"] == [0, 1, 0]
    assert written["item_seq"] == [1, 2, 3]
    assert dicts["entp_name"] == ["제약갑", "제약을"]
    assert dicts["withdrawn"] == ["", "2024-04-25 취하"]


def test_encode_mfds_index_handles_empty_rows():
    written = mfds_indexes.encode_mfds_index([])
    assert written["item_name"] == [] and written["content_group"] == []
    assert written["dicts"] == {field: [] for field in mfds_indexes.MFDS_INDEX_DICT_FIELDS}


def test_build_mfds_public_writes_search_and_detail_indexes(tmp_path, monkeypatch):
    source = tmp_path / "mfds" / "items"
    public = tmp_path / "public"
    source.mkdir(parents=True)
    item = {
        "schema_version": 1,
        "complete": True,
        "item_seq": "202600001",
        "item_name": "시험약",
        "entp_name": "시험제약",
        "permit_date": "20260101",
        "cancel_date": "",
        "status": "정상",
        "main_item_ingr": "Dapagliflozin",
        "main_item_ingr_eng": "Dapagliflozin",
        "edi_code": "",
        "atc_code": "A10BK01",
        "source_url": "https://nedrug.mfds.go.kr/pbp/CCBBB01/getItemDetail?itemSeq=202600001",
        "revisions": [{
            "revision_id": "202600001-" + "a" * 8,
            "content_sha256": "a" * 64,
            "ee_text": "제2형 당뇨병",
            "ee_doc_id": "EE-1",
            "normalizer_version": 3,
            "first_observed_at": "2026-08-21T00:00:00Z",
            "last_observed_at": "2026-08-21T01:00:00Z",
        }],
    }
    # normalizer_version이 없는(옛 검색어 API 시절 수집, 아직 재수집 안 됨) 품목도 게시 대상이다 —
    # 급여기준과의 연결 여부는 더 이상 게시 조건이 아니다. ee_text가 깨끗하면(태그·엔티티 잔존 없음) 실린다.
    unrematched_item = {**item, "item_seq": "202600002", "item_name": "무관 품목"}
    unrematched_item["revisions"] = [{
        "revision_id": "202600002-" + "b" * 8,
        "content_sha256": "b" * 64,
        "ee_text": "무관 품목",
        "ee_doc_id": "EE-2",
        "first_observed_at": "2026-08-21T00:00:00Z",
        "last_observed_at": "2026-08-21T01:00:00Z",
    }]
    # 옛 파싱 버그로 본문에 HTML 태그가 그대로 남은 레코드는 재수집 전까지 게시하지 않는다.
    broken_item = {**item, "item_seq": "202600003", "item_name": "깨진 품목"}
    broken_item["revisions"] = [{
        "revision_id": "202600003-" + "c" * 8,
        "content_sha256": "c" * 64,
        "ee_text": "위<sup>.</sup>십이지장궤양",
        "ee_doc_id": "EE-3",
        "first_observed_at": "2026-08-21T00:00:00Z",
        "last_observed_at": "2026-08-21T01:00:00Z",
    }]
    (source / "202600001.json").write_text(json.dumps(item, ensure_ascii=False), encoding="utf-8")
    (source / "202600002.json").write_text(json.dumps(unrematched_item, ensure_ascii=False), encoding="utf-8")
    (source / "202600003.json").write_text(json.dumps(broken_item, ensure_ascii=False), encoding="utf-8")

    index, build = publish_mfds(public, tuple(mfds_public.iter_mfds_records(source)))

    assert [row[:-1] for row in index] == [
        ["202600002", "무관 품목", "시험제약", "Dapagliflozin", "Dapagliflozin", "20260101", 1, "b" * 64, ""],
        ["202600001", "시험약", "시험제약", "Dapagliflozin", "Dapagliflozin", "20260101", 1, "a" * 64, ""],
    ]
    written = json.loads((public / "mfds" / "search-index.json").read_text(encoding="utf-8"))
    encoded = mfds_indexes.encode_mfds_index(index)
    assert written == {**encoded, "build": build} and build == mfds_indexes.mfds_build_id(encoded, mfds_indexes.mfds_layout())
    assert set(written) == {"item_seq", "item_name", "revision_count", "content_group", "dicts", "build", "detail_version",
                            *mfds_indexes.MFDS_INDEX_DICT_FIELDS}
    # Both rows share manufacturer and ingredient, so each dictionary has one entry.
    assert written["dicts"]["entp_name"] == ["시험제약"] and written["entp_name"] == [0, 0]
    assert written["content_group"] == [0, 1]
    assert json.loads((public / "mfds" / "items" / "202600001.json").read_text(encoding="utf-8")) == {**item, "detail_version": written["detail_version"][1]}
    assert json.loads((public / "mfds" / "items" / "202600002.json").read_text(encoding="utf-8")) == {**unrematched_item, "detail_version": written["detail_version"][0]}
    # 옛 파싱 버그로 본문이 깨진 레코드는 재수집되기 전까지 색인과 상세 어느 쪽에도 실리지 않는다.
    assert not (public / "mfds" / "items" / "202600003.json").exists()


@pytest.mark.parametrize("setting", ["MFDS_BLOCK_ROWS", "MFDS_GRAM_BUCKETS", "MFDS_SHARD_FORMAT_VERSION"])
def test_mfds_build_id_changes_when_shard_layout_changes(monkeypatch, setting):
    encoded = mfds_indexes.encode_mfds_index([
        ["1", "약", "제약", "성분", "Ingredient", "20200101", 1, "a" * 64, "", "a1"],
    ])
    original = mfds_indexes.mfds_build_id(encoded, mfds_indexes.mfds_layout())
    monkeypatch.setattr(mfds_indexes, setting, getattr(mfds_indexes, setting) + 1)
    assert mfds_indexes.mfds_build_id(encoded, mfds_indexes.mfds_layout()) != original


def test_mfds_pages_reject_shards_built_with_different_character_rules(tmp_path, monkeypatch):
    name = "㐀㐁"
    rows = [["1", name, "제약", "성분", "Ingredient", "20200101", 1, "a", "", "a1"]]
    shard = f"grams/{mfds_indexes.gram_bucket(name)}.json"
    current, previous = (tmp_path / version for version in ("current", "previous"))
    for output in (current, previous):
        output.mkdir()
        if output == previous:
            previous_gram = re.compile(f"{mfds_indexes.MFDS_GRAM.pattern}|[㐀-䶿]{{2}}")
            monkeypatch.setattr(mfds_indexes, "MFDS_GRAM", previous_gram)
        build = write_projected_mfds_index(output, rows)
        page = home.render_index_page([], "", mfds_build=build)
        (output / "index.html").write_text(page, encoding="utf-8")

    assert name not in json.loads((current / shard).read_text(encoding="utf-8"))["grams"]
    assert json.loads((previous / shard).read_text(encoding="utf-8"))["grams"][name] == [0]
    subprocess.run(["node", "-e", """
const assert = require('node:assert/strict');
const { readFileSync } = require('node:fs');
const { join } = require('node:path');
const { runInNewContext } = require('node:vm');
const [current, previous, shard] = process.argv.slice(1);
const read = (dir, file) => readFileSync(join(dir, file), 'utf8');
for (const [pageDir, otherDir] of [[current, previous], [previous, current]]) {
    const page = read(pageDir, 'index.html');
    const guard = page.slice(page.indexOf('const mfdsBuild='), page.indexOf('const MFDS_FILE_CACHE='));
    const checkBuild = runInNewContext(guard + '\\ncheckBuild');
    const own = JSON.parse(read(pageDir, shard));
    const other = JSON.parse(read(otherDir, shard));
    assert.equal(checkBuild(own), own);
    assert.throws(() => checkBuild(other), { name: 'Error', message: `product data build ${other.build}` });
}
""", str(current), str(previous), shard], check=True)


def test_mfds_shards_cover_every_row_and_fragment(tmp_path):
    rows = [
        ["3", "다파진정", "시험제약", "다파글리플로진", "Dapagliflozin", "20200101", 1, "a" * 64, "", "a1"],
        ["1", "가정", "시험제약", "메트포르민", "Metformin", "20210101", 2, "b" * 64, "2024-04-25 취하", "b1"],
        ["2", "나정", "다른제약", "다파글리플로진|메트포르민", "Dapagliflozin/Metformin", "20220101", 1, "a" * 64, "", "a1"],
    ]
    encoded = mfds_indexes.encode_mfds_index(rows)
    build = mfds_indexes.mfds_build_id(encoded, mfds_indexes.mfds_layout())
    for name, content in mfds_indexes.mfds_shards(rows, encoded, build, mfds_indexes.mfds_layout()):
        write_output(tmp_path, name, content)

    blocks = [json.loads(path.read_text(encoding="utf-8")) for path in sorted((tmp_path / "blocks").glob("*.json"))]
    assert sorted(r for block in blocks for r in block["row"]) == [0, 1, 2]  # each row in exactly one block
    assert all(block["build"] == build for block in blocks)
    # Blocks cluster rows by ingredient; values are spelled out, not dictionary ids.
    assert blocks[0]["main_item_ingr"] == ["다파글리플로진", "다파글리플로진|메트포르민", "메트포르민"]
    grams = {}
    for path in (tmp_path / "grams").glob("*.json"):
        file = json.loads(path.read_text(encoding="utf-8"))
        assert file["build"] == build
        grams.update(file["grams"])
    assert len(list((tmp_path / "grams").glob("*.json"))) == mfds_indexes.MFDS_GRAM_BUCKETS
    for text in ("다파", "파글", "metf", "시험"):
        assert all(text[i:i + 2] in grams for i in range(len(text) - 1))
    # Fragments with punctuation or spaces are not indexed.
    assert all(gram.isalnum() for gram in grams) and "a/" not in grams
    assert blocks[0]["withdrawn"] == ["", "", "2024-04-25 취하"]
    assert mfds_indexes.gram_bucket("다파") == 40


def test_python_mfds_indexes_match_node_search_core(tmp_path, monkeypatch):
    newer_letter = "\U00010940"
    rows = [
        ["1", "다파진정", "시험제약", "다파글리플로진", "Dapagliflozin", "20200101", 1, "a", "", "a1"],
        ["2", "다른정", "다른제약", "메트포르민", "Metformin", "20210101", 1, "b", "", "b1"],
        ["3", "다파진정 10밀리그램", "시험제약", "다파글리플로진", "Dapagliflozin", "20220101", 1, "c", "", "c1"],
        ["4", newer_letter * 2 + " 1", "시험제약", "별도성분", "", "20230101", 1, "d", "", "d1"],
        ["5", f"혼합{newer_letter}", "시험제약", "혼합성분", "", "20240101", 1, "e", "", "e1"],
        ["6", "ABΣ\uA7CE", "다른제약", "별도성분", "", "20250101", 1, "f", "", "f1"],
    ]
    monkeypatch.setattr(mfds_indexes, "MFDS_BLOCK_ROWS", 1)
    write_projected_mfds_index(tmp_path, rows)
    subprocess.run(
        ["node", "-e", """
const assert = require('node:assert/strict');
const fs = require('node:fs/promises');
const path = require('node:path');
const [corePath, output, buckets, newerLetter] = process.argv.slice(1);
const core = require(corePath);
async function run() {
    assert.equal(core.GRAM_BUCKETS, Number(buckets));
    const read = async name => JSON.parse(await fs.readFile(path.join(output, name), 'utf8'));
    const encoded = await read('search-index.json');
    const full = core.buildMfdsIndex(encoded);
    const results = ({ index, matches }) => matches.map(([tier, row]) => [tier, index.seqs[row]]);
    for (const [query, expected, useFull] of [
        ['다파진정', [[0, 1], [0, 3]], false],
        ['다파', [[1, 1], [1, 3]], false],
        ['Dapagliflozin', [[3, 1], [3, 3]], false],
        ['시험제약', [[3, 1], [3, 3], [3, 4], [3, 5]], false],
        ['다파진정 10밀리그램', [[2, 3]], false],
        ['없는품목', [], false],
        [newerLetter.repeat(2) + ' 1', [[0, 4]], true],
        ['혼합' + newerLetter, [[0, 5]], false],
        ['ABΣ\uA7CE', [[0, 6]], false],
        ['BΣ\uA7CE', [[2, 6]], true],
    ]) {
        const terms = core.productTerms(core.searchTerms(query));
        let fullLoads = 0;
        const split = await core.productResults(terms, async name => {
            const shard = await read(name);
            assert.equal(shard.build, encoded.build);
            return shard;
        }, async () => { fullLoads++; return full; });
        assert.deepEqual(results(split), results({ index: full, matches: core.matchMfds(full, terms) }), query);
        assert.deepEqual(results(split), expected, query);
        assert.equal(fullLoads, Number(useFull), query);
    }
    const indexed = new Set();
    for (let bucket = 0; bucket < Number(buckets); bucket++) {
        for (const gram of Object.keys((await read(`grams/${bucket}.json`)).grams)) {
            assert.equal(core.gramBucket(gram), bucket);
            indexed.add(gram);
        }
    }
    for (const name of encoded.item_name) {
        const grams = core.gramsOf(name.toLowerCase());
        assert.ok(grams.every(gram => indexed.has(gram)), name);
    }
    assert.deepEqual(core.gramsOf(core.searchTerms('ABΣ\uA7CE')[0]), ['ab']);
}
run().catch(error => { console.error(error); process.exitCode = 1; });
""", str(assets.ASSETS / "search-core.js"), str(tmp_path), str(mfds_indexes.MFDS_GRAM_BUCKETS),
         newer_letter],
        check=True,
    )


def test_historical_mfds_detail_edits_change_the_indexed_version(tmp_path, monkeypatch):
    source = tmp_path / "items"
    source.mkdir()
    item = {
        "complete": True, "item_seq": "42", "item_name": "시험약", "entp_name": "시험제약",
        "main_item_ingr": "시험성분", "permit_date": "20260101",
        "revisions": [{"content_sha256": "a" * 64, "ee_text": "현재"}, {"ee_text": "과거"}],
    }
    path = source / "42.json"
    public = tmp_path / "public"

    def publish():
        path.write_text(json.dumps(item, ensure_ascii=False), encoding="utf-8")
        _, build = publish_mfds(public, tuple(mfds_public.iter_mfds_records(source)))
        output = public / "mfds"
        detail = json.loads((output / "items" / "42.json").read_text())
        full = json.loads((output / "search-index.json").read_text())
        block = json.loads((output / "blocks" / "0.json").read_text())
        assert full["detail_version"] == block["detail_version"] == [detail["detail_version"]]
        return build, detail["detail_version"]

    old_build, old_detail = publish()
    item["revisions"][1]["ee_text"] = "정정된 과거"
    new_build, new_detail = publish()
    assert old_build != new_build and old_detail != new_detail


def test_new_unicode_letters_match_in_python_mfds_output(tmp_path):
    names = ["\U00010940" * 2, "\U00011db0" * 2]
    rows = [[str(i), name, "제약", "성분", "Ingredient", "", 1, "a", "", "a1"]
            for i, name in enumerate(names, 1)]
    write_projected_mfds_index(tmp_path, rows)
    subprocess.run(["node", "-e", """
const assert = require('node:assert/strict');
const { readFileSync } = require('node:fs');
const { join } = require('node:path');
const core = require('./drug_criteria/site/assets/search-core.js');
const [output, ...names] = process.argv.slice(1);
const load = async file => JSON.parse(readFileSync(join(output, file), 'utf8'));
(async () => {
  const full = core.buildMfdsIndex(await load('search-index.json'));
  for (const name of names) {
    const terms = core.productTerms(core.searchTerms(name));
    assert.deepEqual(terms, [name]);
    const expected = core.matchMfds(full, terms);
    assert.equal(expected.length, 1);
    const result = await core.productResults(terms, load, async () => full);
    assert.deepEqual(result.matches, expected);
  }
})().catch(error => { console.error(error); process.exitCode = 1; });
""", str(tmp_path), *names], check=True)
