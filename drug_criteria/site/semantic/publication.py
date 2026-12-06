import hashlib
import json
import shutil
import sqlite3
import struct
import tempfile
from contextlib import closing
from pathlib import Path
from urllib.parse import quote
from urllib.request import urlopen

from drug_criteria.contracts.criterion_text import criterion_text
from drug_criteria.infra.common import file_sha256, today_kst
from drug_criteria.search.semantic.build import (
    CACHE_FORMAT, COMMIT, DIM, FILE_HASHES, MODEL, WEIGHTS, Encoder, digest, quantize_vector,
)
from drug_criteria.site.urls import official_hira_url, page_slugs
from drug_criteria.storage.semantic import safe_url, write_index


ASSETS = Path(__file__).resolve().parents[1] / "assets/semantic"
RUNTIME_VERSION = "3.8.1"
MODEL_HASHES = {
    **FILE_HASHES,
    "config.json": "cb99455288675345e1a4f411438d5d0adbba5fbd3a67ea4fb03c015433b996c1",
    "tokenizer_config.json": "a1d6bc8734a6f635dc158508bef000f8e2e5a759c7d92f984b2c86e5ff53425b",
}
RUNTIME_HASHES = {
    "transformers.min.js": "aa5002b70e789798da263f5f99c62bd3e8fcd0c119258a493c40c180648365fa",
    "ort-wasm-simd-threaded.jsep.mjs": "08fb86ec433c78bfb032c5d84a68b8e8e5a8d81268fa39e24314179a5767a5b9",
    "ort-wasm-simd-threaded.jsep.wasm": "c46655e8a94afc45338d4cb2b840475f88e5012d524509916e505079c00bfa39",
}
PUBLIC_ASSETS = ("search.mjs", "model-worker.mjs", "published.css")


def approved_semantic_assets():
    return {
        **{f"semantic/{name}": file_sha256(ASSETS / name) for name in PUBLIC_ASSETS},
        **{f"semantic/models/{COMMIT}/{MODEL}/{name}": digest for name, digest in MODEL_HASHES.items()},
        **{f"semantic/runtime/{RUNTIME_VERSION}/{name}": digest for name, digest in RUNTIME_HASHES.items()},
    }


def pinned_assets(cache, target, base_url, hashes):
    paths = {}
    for name, expected in hashes.items():
        source = cache / name
        if not source.is_file():
            source.parent.mkdir(parents=True, exist_ok=True)
            with tempfile.NamedTemporaryFile(dir=source.parent, delete=False) as temp:
                temporary = Path(temp.name)
                try:
                    with urlopen(f"{base_url}/{name}", timeout=60) as response:
                        shutil.copyfileobj(response, temp)
                    temp.close()
                    if file_sha256(temporary) != expected:
                        raise ValueError(f"의미 검색 자산의 SHA-256이 다릅니다 ({name})")
                    temporary.replace(source)
                finally:
                    temporary.unlink(missing_ok=True)
        destination = target / name
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source, destination)
        if file_sha256(destination) != expected:
            raise ValueError(f"의미 검색 자산의 SHA-256이 다릅니다 ({name})")
        paths[name] = destination
    return paths


def span_receipt(item):
    return ({key: value for key, value in item.items() if key not in {"text", "path"}},
            tuple(item["path"]), digest(item["text"].encode()))


def source_item(identity, record, page):
    source = record.get("hira_url")
    notice = (official_hira_url(source) if source else
              "https://www.law.go.kr/LSW/admRulLsInfoP.do?admRulSeq=" + quote(str(record["sequence"])))
    if not safe_url(notice):
        raise ValueError(f"의미 검색에 필요한 공식 출처 주소가 없습니다 ({identity})")
    return {
        "item_id": identity, "title": record["title"], "text": record.get("source_body", record["body"]),
        "path": [page["class_header"]], "page": page["path"], "url": notice,
        "valid_from": record["effective_date"], "hira": bool(source),
    }


def approved_criterion_spans(inputs, as_of):
    newest, active = {}, {}
    for document in (*inputs.documents, *inputs.hira_documents):
        version = document["version"]
        order = version["시행일자"], version["행정규칙일련번호"]
        attachments = {row["ordinal"]: row for row in document["attachments"]}
        for row in document["entries"]:
            if not row["class_no"] or row.get("series") or row.get("link_only"):
                continue
            identity = row["block_identity"]
            if identity not in newest or order > newest[identity][0]:
                newest[identity] = order, row["class_no"]
            if order[0] and order[0] <= as_of and (identity not in active or order > active[identity][0]):
                active[identity] = order, row, attachments[row["attachment_ordinal"]]
    series_ids = {row["block_identity"] for document in inputs.series_documents for row in document["entries"]
                  if row["class_no"]}
    slugs = page_slugs([*newest, *series_ids])
    headings = {**inputs.class_headings, "일반원칙": "일반원칙"}
    approved = {}
    for identity, (order, row, attachment) in active.items():
        if row["action"] == "삭제":
            continue
        record = {**criterion_text(row, attachment), "effective_date": order[0], "sequence": order[1]}
        class_no = newest[identity][1]
        page = {"path": f"criteria/{quote(slugs[identity])}.html",
                "class_header": headings.get(class_no, f"[{class_no}]")}
        approved[identity] = span_receipt(source_item(identity, record, page))
    return approved


def current_criteria(groups, catalog, as_of):
    pages = {entry["identity"]: entry for entry in catalog}
    for records in groups:
        record = next((row for row in records if row["effective_date"] and row["effective_date"] <= as_of), None)
        if record is None or record["action"] == "삭제":
            continue
        identity = record["identity"]
        yield source_item(identity, record, pages[identity])


def write_criterion_index(output, cache_db, items, encoder, as_of, *, approved_spans=None):
    if approved_spans is not None:
        items = list(items)
        actual = {item["item_id"]: span_receipt(item) for item in items}
        if len(actual) != len(items) or actual != approved_spans:
            raise ValueError("의미 검색 입력이 허용된 약제 급여기준 원문과 다릅니다.")
    vectors = bytearray()
    rows = []
    hits = added = 0
    model_key = f"{COMMIT}/{CACHE_FORMAT}/" + "/".join(FILE_HASHES.values())
    with closing(sqlite3.connect(cache_db)) as cache:
        cache.execute("""CREATE TABLE IF NOT EXISTS chunks (
            model TEXT, tokens TEXT, vector BLOB NOT NULL, PRIMARY KEY (model, tokens))""")
        for item in items:
            metadata = (approved_spans[item["item_id"]][0] if approved_spans is not None else
                        {key: value for key, value in item.items() if key not in {"text", "path"}})
            start = len(vectors) // DIM
            for tokens in encoder.passage(item):
                key = (model_key, hashlib.sha256(struct.pack(f"<{len(tokens)}I", *tokens)).hexdigest())
                result = cache.execute("SELECT vector FROM chunks WHERE model=? AND tokens=?", key).fetchone()
                if result is None:
                    vector = quantize_vector(encoder.vector(tokens))
                    if len(vector) != DIM or not any(vector):
                        raise ValueError("의미 검색 벡터가 올바르지 않습니다.")
                    cache.execute("INSERT OR IGNORE INTO chunks VALUES (?, ?, ?)", (*key, vector))
                    added += 1
                else:
                    vector, = result
                    if len(vector) != DIM or not any(vector):
                        raise ValueError("저장된 의미 검색 벡터가 올바르지 않습니다.")
                    hits += 1
                vectors.extend(vector)
            rows.append({**metadata, "chunk_start": start, "chunk_count": len(vectors) // DIM - start})
            cache.commit()
    if not rows:
        raise ValueError("의미 검색에 색인할 시행 중인 약제 기준이 없습니다.")
    manifest = {
        "version": 1, "as_of": as_of, "model": MODEL, "commit": COMMIT,
        "onnx_sha256": FILE_HASHES[WEIGHTS], "dtype": "int8", "dimensions": DIM,
        "chunks": len(vectors) // DIM, "binary_sha256": digest(vectors), "items": rows,
    }
    receipt = (json.dumps(manifest, ensure_ascii=False, indent=1) + "\n").encode()
    write_index(output, manifest, vectors)
    (output / "index.lock").unlink()
    print(f"의미 검색 기준 {len(rows)}개 · 청크 {manifest['chunks']}개 · 캐시 적중 {hits}개 · 신규 추론 {added}개",
          flush=True)
    return receipt


def build_semantic(public, groups, catalog, cache, threads, *, approved_spans=None, as_of=None):
    output = public / "semantic"
    files = pinned_assets(cache / "models" / COMMIT, output / "models" / COMMIT / MODEL,
                          f"https://huggingface.co/{MODEL}/resolve/{COMMIT}", MODEL_HASHES)
    pinned_assets(cache / "runtime" / RUNTIME_VERSION, output / "runtime" / RUNTIME_VERSION,
                  f"https://cdn.jsdelivr.net/npm/@huggingface/transformers@{RUNTIME_VERSION}/dist", RUNTIME_HASHES)
    as_of = as_of or today_kst()
    receipt = write_criterion_index(output, cache / "vectors.sqlite", current_criteria(groups, catalog, as_of),
                                    Encoder(files, threads), as_of, approved_spans=approved_spans)
    for name in PUBLIC_ASSETS:
        shutil.copyfile(ASSETS / name, output / name)
    return {"semantic/index.json", "semantic/index.bin", *approved_semantic_assets()}, receipt
