import hashlib
import json
import sqlite3
from contextlib import closing
from dataclasses import dataclass
from enum import Enum
from html.parser import HTMLParser
from pathlib import Path

from drug_criteria.contracts.coverage_display import BENEFIT_SERIES
from drug_criteria.contracts.criteria_constants import MAX_BODY_CHARS, ROLE_ORDER
from drug_criteria.contracts.hira_products import PRODUCT_INDEX_FILE, product_shard_path
from drug_criteria.contracts.paths import BASE, DB_PATH
from drug_criteria.storage.fingerprints import file_sha256, matches_ingest_run


PUBLIC = BASE / "public"
_COVERAGE_PATH = "coverage/phase1.json"
_LOOKUP_PATH = "search-lookup.json"


class SearchFallback(Enum):
    DATABASE_UNREADABLE = "database_unreadable"
    INDEX_UNPAIRED = "index_unpaired"
    INGEST_REQUIRED = "ingest_required"


class LookupProblem(Enum):
    CHECKSUM = "checksum"
    UNREADABLE = "unreadable"


@dataclass(frozen=True)
class SearchSnapshot:
    records: list[dict]
    published: bool
    fallback: SearchFallback | None = None
    index_hashes: dict[str, str] | None = None


class _PinParser(HTMLParser):
    def __init__(self, name: str) -> None:
        super().__init__()
        self.name = name
        self.pin: dict[str, str | None] | None = None

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag == "meta" and self.pin is None:
            attributes = dict(reversed(attrs))
            if attributes.get("name") == self.name:
                self.pin = attributes


def _pinned_bytes(public: Path, name: str, path: str) -> bytes | None:
    parser = _PinParser(name)
    parser.feed((public / "index.html").read_text(encoding="utf-8"))
    if parser.pin is None or parser.pin.get("content") != path:
        return None
    content = (public / path).read_bytes()
    return content if parser.pin.get("data-sha256") == hashlib.sha256(content).hexdigest() else None


def _read_search_asset(public: Path | None, name: str, filename: str) -> tuple[object | None, LookupProblem | None]:
    public = PUBLIC if public is None else public
    parser = _PinParser(name)
    try:
        parser.feed((public / "index.html").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None, None
    if parser.pin is None:
        return None, None
    try:
        if parser.pin.get("content") != filename:
            return None, LookupProblem.UNREADABLE
        content = (public / filename).read_bytes()
        if parser.pin.get("data-sha256") != hashlib.sha256(content).hexdigest():
            return None, LookupProblem.CHECKSUM
        return json.loads(content), None
    except (OSError, ValueError):
        return None, LookupProblem.UNREADABLE


def read_published_lookup(public: Path | None = None) -> tuple[object | None, LookupProblem | None]:
    return _read_search_asset(public, "search-lookup", _LOOKUP_PATH)


def read_published_products(public: Path | None = None, *, key="", route="") -> tuple[object | None, LookupProblem | None]:
    index, problem = _read_search_asset(public, "search-products", PRODUCT_INDEX_FILE)
    if not isinstance(index, dict) or index.get("version") != 2:
        return index, problem
    public = PUBLIC if public is None else public

    def read(shard, digest):
        content = (public / product_shard_path(shard)).read_bytes()
        if hashlib.sha256(content).hexdigest() != digest:
            raise ProductChecksumError()
        return json.loads(content)

    try:
        if not (digest := index["routes"].get(route)):
            return None, None
        result = read(route, digest)
        if route.startswith("codes/"):
            return {"version": 1, "aliases": {}, "names": {}, **result}, None
        if key not in result["queries"]:
            return None, None
        canonical, base, group, codes = result["queries"][key]
        data = read(f"groups/{group}", group) if group else {"rows": [], "links": {}, "criteria": {}}
        wanted = set(codes)
        return {
            "version": 1, "aliases": {key: canonical, base: canonical}, "names": {base: codes},
            "rows": [*data["rows"], *(row for row in result["rows"] if row[0] in wanted)],
            "links": {**data["links"], **result["links"]}, "criteria": {**data["criteria"], **result["criteria"]},
        }, None
    except ProductChecksumError:
        return None, LookupProblem.CHECKSUM
    except (KeyError, OSError, TypeError, ValueError):
        return None, LookupProblem.UNREADABLE


def read_published_targets(public: Path | None, index_path: str, shard_path: str = "", shard: str = ""
                           ) -> tuple[dict | None, dict, LookupProblem | None]:
    index, problem = _read_search_asset(public, "search-targets", index_path)
    if not isinstance(index, dict) or index.get("version") != 1:
        return None, {}, problem if index is None else LookupProblem.UNREADABLE
    public = PUBLIC if public is None else public
    try:
        if not shard or not (digest := index["shards"].get(shard)):
            return index, {}, None
        content = (public / shard_path).read_bytes()
        if hashlib.sha256(content).hexdigest() != digest:
            return None, {}, LookupProblem.CHECKSUM
        return index, {shard: json.loads(content)}, None
    except (KeyError, OSError, TypeError, ValueError):
        return None, {}, LookupProblem.UNREADABLE


class ProductChecksumError(ValueError):
    pass


def _coverage_classes(public: Path) -> dict[tuple[str, str], str]:
    try:
        content = (public / _COVERAGE_PATH).read_bytes()
        if _pinned_bytes(public, "coverage-phase1", _COVERAGE_PATH) != content:
            return {}
        view = json.loads(content)
        if not isinstance(view, dict) or view.get("schema_version") != 1:
            return {}
        members = view.get("benefit_members")
        if not isinstance(members, list):
            return {}
        classes = {}
        for member in members:
            item, revision, path = member["item_id"], member["revision_id"], member["path_display"]
            if (not isinstance(item, str) or not isinstance(revision, str)
                    or not isinstance(path, list) or not all(isinstance(part, str) for part in path)):
                return {}
            classes[item, revision] = " › ".join(path)
        return classes
    except (OSError, ValueError, KeyError, TypeError, AssertionError):
        return {}


def _apply_coverage_classes(records: list[dict], classes: dict[tuple[str, str], str]) -> None:
    for row in records:
        if row.get("series") == BENEFIT_SERIES and not row.get("role"):
            key = row["key"], row["sequence"].rsplit(":", 1)[-1]
            if key in classes:
                row["classDisplay"] = classes[key]


def indexes_match_database(database_hash: str, index_hashes: dict[str, str]) -> bool:
    try:
        build = json.loads(DB_PATH.with_name("site-build.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    return build == {"db_sha256": database_hash, "index_sha256": index_hashes}


def read_published_indexes(public: Path | None = None) -> tuple[list[dict], dict[str, str]] | None:
    public = PUBLIC if public is None else public
    try:
        directory = public.stat()
        records = []
        hashes = {}
        for filename, is_document in (
            ("search-index.json", False),
            ("documents-index.json", True),
        ):
            contents = (public / filename).read_bytes()
            rows = json.loads(contents.decode("utf-8"))
            text_fields = ("role",) if is_document else ("key", "action")
            required = ("title", "body", "effective_date", "notice_number", "sequence", *text_fields)
            if not isinstance(rows, list) or any(
                not isinstance(row, dict)
                or any(not isinstance(row.get(key), str) for key in required)
                or any(row.get(key) is not None and not isinstance(row[key], str)
                       for key in ("class_header", "aliases", "hira_url", "source_name"))
                or (is_document and (row["role"] not in ROLE_ORDER or type(row.get("ordinal")) is not int))
                or (not is_document and (row.get("role", "") != ""
                    or not isinstance(row.get("cited_codes", []), list)
                    or any(not isinstance(code, str) for code in row.get("cited_codes", []))))
                for row in rows
            ):
                return None
            records.extend(rows)
            hashes[filename] = hashlib.sha256(contents).hexdigest()
        _apply_coverage_classes(records, _coverage_classes(public))
        current_directory = public.stat()
        if (directory.st_dev, directory.st_ino) != (current_directory.st_dev, current_directory.st_ino):
            return None
        return records, hashes
    except (OSError, ValueError):
        return None


def read_database() -> list[dict]:
    try:
        DB_PATH.stat()
        with closing(sqlite3.connect(f"{DB_PATH.as_uri()}?mode=ro", uri=True)) as con:
            con.row_factory = sqlite3.Row
            has_sources = con.execute(
                "SELECT 1 FROM sqlite_schema WHERE type = 'table' AND name = 'qa_sources'"
            ).fetchone()
            provenance_columns = ", q.source_page, q.attribution, q.source_ordinal AS qa_source_ordinal" if has_sources else ""
            provenance_join = "LEFT JOIN qa_sources q ON q.attachment_id = a.attachment_id" if has_sources else ""
            rows = con.execute(f"""
                SELECT e.*, v.효력일, v.발령번호, v.일련번호,
                       a.original_name AS source_name, a.sha256 AS source_sha256,
                       a.role AS source_role, a.ordinal AS source_ordinal{provenance_columns}
                FROM entries e
                JOIN versions v ON v.ver_id = e.ver_id
                JOIN attachments a ON a.attachment_id = e.attachment_id
                {provenance_join}
                ORDER BY e.block_identity, v.효력일, v.일련번호, a.sha256, e.id
            """)
            return [record_from_row(row) for row in rows]
    except FileNotFoundError as exc:
        raise RuntimeError(f"검색 DB가 없습니다: {DB_PATH} (`python ingest.py`를 먼저 실행하세요)") from exc
    except (OSError, sqlite3.DatabaseError, IndexError) as exc:
        raise RuntimeError("검색 DB를 읽을 수 없습니다. `python ingest.py`로 다시 생성하세요") from exc


def search_records() -> SearchSnapshot:
    published = read_published_indexes()
    if published is None:
        return SearchSnapshot(read_database(), published=False)
    records, index_hashes = published
    try:
        try:
            database_hash = file_sha256(DB_PATH)
        except FileNotFoundError:
            return SearchSnapshot(records, published=True, index_hashes=index_hashes)
        if indexes_match_database(database_hash, index_hashes):
            with closing(sqlite3.connect(f"{DB_PATH.as_uri()}?mode=ro", uri=True)) as con:
                con.execute("SELECT 1 FROM versions LIMIT 1").fetchone()
            return SearchSnapshot(records, published=True, index_hashes=index_hashes)
        database_records = read_database()
    except (OSError, sqlite3.DatabaseError, RuntimeError):
        return SearchSnapshot(records, published=True, fallback=SearchFallback.DATABASE_UNREADABLE,
                              index_hashes=index_hashes)
    fallback = (
        SearchFallback.INDEX_UNPAIRED
        if matches_ingest_run(DB_PATH, DB_PATH.parent / "normalized", database_hash)
        else SearchFallback.INGEST_REQUIRED
    )
    return SearchSnapshot(database_records, published=False, fallback=fallback)


def database_body(row: sqlite3.Row) -> str:
    body = row["search_body"] if "search_body" in row.keys() else None
    return row["body"] if body is None else body


def record_from_row(row: sqlite3.Row) -> dict:
    body = database_body(row)
    truncated = bool(row["class_no"]) and len(body) > MAX_BODY_CHARS
    return {
        "key": row["block_identity"],
        "title": row["title"],
        "body": body[:MAX_BODY_CHARS] if truncated else body,
        **({"truncated": True} if truncated else {}),
        "action": row["action"],
        "class_no": row["class_no"],
        "class_header": row["class_header"],
        "effective_date": row["효력일"],
        "notice_number": row["발령번호"],
        "sequence": row["일련번호"],
        "source_name": row["source_name"],
        "source_sha256": row["source_sha256"],
        "role": "" if row["class_no"] else row["source_role"],
        "ordinal": row["source_ordinal"],
        **({"source_page": row["source_page"], "attribution": row["attribution"],
            "source_ordinal": row["qa_source_ordinal"]}
           if "source_page" in row.keys() and row["source_page"] else {}),
    }


def latest_notice() -> tuple[str, str] | None:
    """DB에 수록된 가장 최근 발령 고시의 (발령일자, 발령번호)."""
    try:
        with closing(sqlite3.connect(f"{DB_PATH.as_uri()}?mode=ro", uri=True)) as con:
            row = con.execute(
                "SELECT 발령일자, 발령번호 FROM versions ORDER BY 발령일자 DESC, 일련번호 DESC LIMIT 1"
            ).fetchone()
    except sqlite3.DatabaseError:
        return None
    return (row[0], row[1]) if row else None


def restore_truncated_bodies(records: list[dict]) -> list[dict]:
    if not any(record.get("truncated") for record in records):
        return records
    restored = records.copy()
    try:
        with closing(sqlite3.connect(f"{DB_PATH.as_uri()}?mode=ro", uri=True)) as con:
            con.row_factory = sqlite3.Row
            for index, record in enumerate(records):
                if not record.get("truncated"):
                    continue
                rows = con.execute("""
                    SELECT e.*
                    FROM entries e JOIN versions v USING (ver_id) JOIN attachments a USING (attachment_id)
                    WHERE v.일련번호 = :sequence AND e.title = :title AND (
                        (e.class_no = '' AND a.role = :role AND a.ordinal = :ordinal) OR
                        (e.class_no != '' AND e.block_identity = :key AND e.action = :action
                         AND a.original_name = :source_name)
                    )
                """, {field: record.get(field) for field in
                      ("sequence", "title", "role", "ordinal", "key", "action", "source_name")})
                prefix = record["body"]
                bodies = {body for row in rows if len(body := database_body(row)) > len(prefix) and body.startswith(prefix)}
                if len(bodies) == 1:
                    restored[index] = {**record, "body": bodies.pop(), "truncated": False}
    except sqlite3.DatabaseError:
        pass
    return restored
