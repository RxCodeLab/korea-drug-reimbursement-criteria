"""Build the current L1 search index with CPU ONNX Runtime."""
import hashlib
import json
import os
import sqlite3
from collections import Counter
from functools import cached_property
from pathlib import Path

from drug_criteria.storage.semantic import safe_url, write_index

SERIES = ("mohw_drug", "mohw_benefit", "hira_onc", "hira_guideline")
MODEL = "Xenova/multilingual-e5-small"
COMMIT = "761b726dd34fb83930e26aab4e9ac3899aa1fa78"
WEIGHTS = "onnx/model_quantized.onnx"
FILE_HASHES = {
    WEIGHTS: "f80102d3f2a1229f387d3c81909990d8945513e347b0eab049f7de3c6f98c193",
    "tokenizer.json": "0b44a9d7b51c3c62626640cda0e2c2f70fdacdc25bbbd68038369d14ebdf4c39",
}
MAX_TOKENS, HEADER_TOKENS, OVERLAP, DIM = 512, 128, 64, 384
CACHE_FORMAT = "e5-mean-l2-int8-v2-h128-o64"


def digest(data):
    return hashlib.sha256(data).hexdigest()


def model_files(local_dir, output):
    hub = Path(os.environ.get("HF_HUB_CACHE", Path(os.environ.get(
        "HF_HOME", Path.home() / ".cache" / "huggingface")) / "hub"))
    snapshot = hub / "models--Xenova--multilingual-e5-small" / "snapshots" / COMMIT
    paths = {}
    for name, expected in FILE_HASHES.items():
        path = Path(local_dir) / name if local_dir else snapshot / name
        if not local_dir and not path.is_file():
            path = output / "model" / COMMIT / name
        if not path.is_file():
            raise FileNotFoundError(f"로컬 모델 파일이 없습니다. {path}")
        with path.open("rb") as stream:
            if hashlib.file_digest(stream, "sha256").hexdigest() != expected:
                raise ValueError(f"모델 파일 해시가 다릅니다 ({name})")
        paths[name] = path
    return paths


def current_items(input_dir, as_of):
    items = {}
    stats = {}
    for series in SERIES:
        counts = Counter()
        stats[series] = counts
        with (input_dir / f"{series}.jsonl").open(encoding="utf-8") as stream:
            for line in stream:
                item = json.loads(line)
                key = (series, item["item_id"])
                if item["series"] != series or item["status"] not in {"in_force", "deleted"}:
                    raise ValueError(f"L1 시리즈 또는 상태가 잘못되었습니다 ({key})")
                end = item["valid_to"]
                start = item["valid_from"]
                counts["total"] += 1
                counts["deleted_revisions"] += item["status"] == "deleted"
                counts["expired_revisions"] += bool(end and end <= as_of)
                if not start:
                    counts["unknown_start"] += 1
                elif start > as_of:
                    counts["future"] += 1
                elif end and end <= as_of:
                    counts["expired"] += 1
                elif (item["source"].get("unverified_from") or "99999999") <= as_of:
                    counts["unverified"] += 1
                elif item["status"] == "deleted":
                    counts["current_deleted"] += 1
                else:
                    if key in items:
                        raise ValueError(f"현재 개정본의 시행 구간이 겹칩니다 ({key})")
                    counts["indexed"] += 1
                    counts["missing_source_url"] += safe_url(item["source"]["url"]) is None
                    items[key] = item
    return list(items.values()), stats


class Encoder:
    def __init__(self, paths, threads):
        from tokenizers import Tokenizer

        self.tokenizer = Tokenizer.from_file(str(paths["tokenizer.json"]))
        self.bos = self.tokenizer.token_to_id("<s>")
        self.eos = self.tokenizer.token_to_id("</s>")
        self.weights = paths[WEIGHTS]
        self.threads = threads

    @cached_property
    def session(self):
        import onnxruntime as ort

        options = ort.SessionOptions()
        options.intra_op_num_threads = self.threads
        options.log_severity_level = 3
        return ort.InferenceSession(self.weights, options, providers=["CPUExecutionProvider"])

    def passage(self, item):
        heading = "\n".join([f"passage: {item['title']}", *item["path"]])
        encoded = self.tokenizer.encode(f"{heading}\n{item['text']}", add_special_tokens=False)
        header_end = next((i for i, (start, _) in enumerate(encoded.offsets)
                           if start > len(heading)), len(encoded.ids))
        header_size = min(HEADER_TOKENS, header_end)
        header, body = encoded.ids[:header_size], encoded.ids[header_size:]
        capacity = MAX_TOKENS - len(header) - 2
        start = 0
        while True:
            end = min(start + capacity, len(body))
            yield [self.bos, *header, *body[start:end], self.eos]
            if end == len(body):
                break
            start = end - OVERLAP

    def vector(self, tokens):
        import numpy as np

        ids = np.asarray([tokens], dtype=np.int64)
        hidden, = self.session.run(["last_hidden_state"], {
            "input_ids": ids, "attention_mask": np.ones_like(ids), "token_type_ids": np.zeros_like(ids),
        })
        pooled = hidden[0].mean(axis=0)
        return pooled / np.linalg.norm(pooled)


def quantize_vector(vector):
    import numpy as np

    return np.rint(vector * 127).clip(-127, 127).astype(np.int8).tobytes()


def build_index(input_dir, output, model_dir, as_of, threads):
    items, stats = current_items(input_dir, as_of)
    if not items:
        raise ValueError("시행 중인 항목이 없습니다")
    output.mkdir(parents=True, exist_ok=True)
    paths = model_files(model_dir, output)
    encoder = None
    rows, vectors = [], []
    hits = new_chunks = chunk_start = 0
    model_key = f"{COMMIT}/{FILE_HASHES[WEIGHTS]}/{FILE_HASHES['tokenizer.json']}/{CACHE_FORMAT}"
    with sqlite3.connect(output / "vectors.sqlite") as cache:
        cache.execute("""CREATE TABLE IF NOT EXISTS passage_vectors (
            model TEXT, revision TEXT, content TEXT, vectors BLOB NOT NULL,
            PRIMARY KEY (model, revision, content))""")
        for index, item in enumerate(items, start=1):
            row = {key: item[key] for key in ("series", "item_id", "revision_id", "title",
                                              "path", "text", "valid_from")}
            row["url"] = safe_url(item["source"]["url"])
            content_hash = digest(json.dumps([item["title"], item["path"], item["text"]],
                                             ensure_ascii=False).encode())
            key = (model_key, item["revision_id"], content_hash)
            result = cache.execute("SELECT vectors FROM passage_vectors WHERE model=? "
                                   "AND revision=? AND content=?", key).fetchone()
            if result and len(result[0]) >= DIM and len(result[0]) % DIM == 0:
                data, = result
                hits += 1
            else:
                if encoder is None:
                    encoder = Encoder(paths, threads)
                parts = []
                for tokens in encoder.passage(row):
                    vector = encoder.vector(tokens)
                    parts.append(quantize_vector(vector))
                data = b"".join(parts)
                new_chunks += len(parts)
                cache.execute("INSERT OR REPLACE INTO passage_vectors VALUES (?, ?, ?, ?)", (*key, data))
                cache.commit()
            row["chunk_start"] = chunk_start
            row["chunk_count"] = len(data) // DIM
            chunk_start += row["chunk_count"]
            stats[row["series"]]["chunks"] += row["chunk_count"]
            rows.append(row)
            vectors.append(data)
            if index % 256 == 0 or index == len(items):
                print(f"임베딩 항목 처리 {index}/{len(items)}", flush=True)

    binary = b"".join(vectors)
    manifest = {"version": 1, "as_of": as_of, "model": MODEL, "commit": COMMIT,
                "onnx_sha256": FILE_HASHES[WEIGHTS], "dtype": "int8", "dimensions": DIM,
                "chunks": chunk_start, "binary_sha256": digest(binary), "items": rows}
    write_index(output, manifest, binary)
    return {"stats": stats, "items": len(rows), "chunks": chunk_start,
                      "cache_hits": hits, "new_items": len(rows) - hits,
                      "new_chunks": new_chunks, "vector_bytes": len(binary)}
