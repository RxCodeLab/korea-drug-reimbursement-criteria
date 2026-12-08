import gzip
import json
from collections import defaultdict
from hashlib import sha256

from drug_criteria.contracts.hira_products import PRODUCT_GZIP_LIMIT, product_route, product_shard_path
from drug_criteria.search.query_shape import product_query_key


def json_bytes(value):
    return (json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")) + "\n").encode()


def gzip_size(content):
    return len(gzip.compress(content, compresslevel=9, mtime=0))


def product_shards(index, emit, *, limit=PRODUCT_GZIP_LIMIT):
    manifest, sizes, dependencies = {}, {}, {}
    rows = {row[0]: row for row in index["rows"]}
    by_ingredient, by_code = defaultdict(set), defaultdict(set)
    for row in rows.values():
        if row[9]:
            by_ingredient[row[9]].add(row[0])
        for code in (row[0], row[3]):
            if route := product_route("", code.lower()):
                by_code[route].add(row[0])

    def payload(codes):
        selected = sorted(codes)
        links = {code: index["links"][code] for code in selected if code in index["links"]}
        return {"rows": [rows[code] for code in selected], "links": links,
                "criteria": {link[0]: index["criteria"][link[0]] for link in links.values()}}

    groups = {}
    for ingredient, codes in sorted(by_ingredient.items()):
        content = json_bytes(payload(codes))
        digest = sha256(content).hexdigest()
        groups[ingredient] = digest
        sizes[digest] = gzip_size(content)
        emit(product_shard_path(f"groups/{digest}"), content)

    buckets = defaultdict(dict)
    for name, canonical in index["aliases"].items():
        key = product_query_key(name, index["aliases"])
        codes = index["names"].get(key, [])
        buckets[product_route(name)][name] = [canonical, key, groups.get(canonical, ""), codes]

    def write(route, content):
        sizes[route] = gzip_size(content)
        manifest[route] = sha256(content).hexdigest()
        emit(product_shard_path(route), content)

    for route, codes in sorted(by_code.items()):
        write(route, json_bytes(payload(codes)))
    for route, queries in sorted(buckets.items()):
        extras = {code for canonical, _, _, codes in queries.values() for code in codes
                  if rows[code][9] != canonical or not canonical}
        write(route, json_bytes({"queries": queries, **payload(extras)}))
        dependencies[route] = max((sizes.get(query[2], 0) for query in queries.values()), default=0)

    content = json_bytes({"version": 2, "routes": manifest})
    base = gzip_size(content)
    largest = base + max((sizes[route] + dependencies.get(route, 0) for route in manifest), default=0)
    if largest > limit:
        raise ValueError(f"약가기준 검색 자료가 압축 후 {largest:,}바이트로 한도 {limit:,}바이트를 넘습니다.")
    return content
