import ast
import io
import json
import os
import re
import subprocess
import tarfile
import unicodedata
from itertools import chain
from pathlib import Path

from drug_criteria.contracts.paths import BASE
from drug_criteria.storage.rule_defaults import l2_mappings, rule_schema


def strings(value, *, keys=False):
    if isinstance(value, str):
        yield value
    elif isinstance(value, list):
        for child in value:
            yield from strings(child, keys=keys)
    elif isinstance(value, dict):
        for key, child in value.items():
            if keys:
                yield key
            yield from strings(child, keys=keys)


def normalized(value):
    return " ".join(unicodedata.normalize("NFC", value).split())


def json_file(path):
    return json.loads(path.read_text(encoding="utf-8"))


def source_text(items_dir):
    for path in sorted(items_dir.glob("*.jsonl")):
        if "." in path.stem:
            continue
        with path.open(encoding="utf-8") as stream:
            for line in stream:
                if line.strip():
                    yield from strings(json.loads(line))
    archived = git("archive", "HEAD", "--", "data/normalized")
    if archived.returncode:
        raise ValueError(f"추적 원문을 읽지 못했습니다. {archived.stderr.decode(errors='replace').strip()}")
    with tarfile.open(fileobj=io.BytesIO(archived.stdout)) as archive:
        for member in archive:
            if member.isfile() and member.name.endswith(".json"):
                with archive.extractfile(member) as stream:
                    for entry in json.load(stream).get("entries", ()):
                        yield entry["body"]


def local_strings(review_dir):
    drafts = sorted(review_dir.glob("drafts*/*/*.json"))
    if not drafts:
        raise ValueError(f"검사할 로컬 초안이 없습니다. {review_dir}")
    values = set(chain.from_iterable(strings(json_file(path)) for path in drafts))
    aliases = review_dir / "aliases.json"
    if aliases.is_file():
        for by_kind in json_file(aliases).values():
            for names in by_kind.values():
                for name, entry in names.items():
                    values.update((name, entry if isinstance(entry, str) else entry["target"]))
    expectations = review_dir / "expectations.json"
    if expectations.is_file():
        expected = json_file(expectations)
        for case in expected if isinstance(expected, list) else expected["cases"]:
            values.update(case.get("agreed_contains", ()))
            values.update(case.get("review_contains", ()))
    return drafts, values


def patterns_for(values, items_dir):
    generic = set(strings(rule_schema(), keys=True)) | {"| 조건 구조 |", "같은 뜻, 인용 범위 다름", "별칭 후보:"}
    source = "\x00".join(normalized(value) for value in chain(source_text(items_dir), strings(l2_mappings())))
    candidates = set()
    variants = set()
    for value in values:
        clean = normalized(value)
        if not clean or clean in generic or clean in source:
            continue
        candidates.add(clean)
        for spelling in {value, clean}:
            quoted = {json.dumps(spelling, ensure_ascii=ascii_only) for ascii_only in (False, True)}
            quoted.add(repr(spelling))
            variants.update(quoted if len(clean) < 4 else {form[1:-1] for form in quoted})
    return candidates, variants


def git(*args, **kwargs):
    return subprocess.run(["git", "-C", str(BASE), *args], capture_output=True, **kwargs)


def git_paths(*args):
    result = git(*args, "-z", "--")
    if result.returncode:
        raise ValueError(f"Git 파일 목록을 읽지 못했습니다. {result.stderr.decode(errors='replace').strip()}")
    return dict.fromkeys(os.fsdecode(result.stdout).split("\0")[:-1])


def string_constant(node):
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
        left, right = string_constant(node.left), string_constant(node.right)
        if left is not None and right is not None:
            return left + right
    if isinstance(node, ast.JoinedStr) and all(isinstance(part, ast.Constant) for part in node.values):
        return "".join(part.value for part in node.values)
    return None


def decoded_strings(path, content):
    if path.suffix == ".py":
        for node in ast.walk(ast.parse(content, filename=str(path))):
            value = string_constant(node)
            if value is not None:
                yield node.lineno, value
    elif path.suffix == ".json":
        for value in strings(json.loads(content), keys=True):
            yield None, value
    elif path.suffix == ".jsonl":
        for line_number, line in enumerate(content.decode("utf-8-sig").split("\n"), 1):
            if line.strip():
                for value in strings(json.loads(line), keys=True):
                    yield line_number, value


def compile_patterns(patterns):
    ordered = sorted(patterns, key=lambda pattern: (-len(pattern), pattern))
    if not ordered:
        return re.compile(r"(?!)")
    initials = re.escape("".join(sorted({pattern[0] for pattern in ordered})))
    alternatives = "|".join(map(re.escape, ordered))
    return re.compile(f"(?=[{initials}])(?:{alternatives})")


def file_matches(path, content, exact, decoded, raw):
    if path.suffix in {".py", ".json", ".jsonl"}:
        try:
            for line_number, value in decoded_strings(path, content):
                value = normalized(value)
                if value in exact:
                    yield line_number, value
                for match in decoded.finditer(value):
                    yield line_number, match[0]
        except (SyntaxError, ValueError) as error:
            raise ValueError(f"추적 파일의 문자열을 해석하지 못했습니다. {path} ({error})") from error
    if b"\0" in content:
        return
    try:
        text = content.decode("utf-8")
    except UnicodeDecodeError:
        return
    for line_number, line in enumerate(text.split("\n"), 1):
        for spelling in dict.fromkeys((line, unicodedata.normalize("NFC", line))):
            for match in raw.finditer(spelling):
                yield line_number, match[0]


def audit_tracked(review_dir, items_dir):
    drafts, values = local_strings(review_dir)
    candidates, variants = patterns_for(values, items_dir)
    if not candidates:
        raise ValueError("검사할 초안 고유 문자열을 찾지 못했습니다.")
    exact = {value for value in candidates if len(value) < 4}
    decoded = compile_patterns(candidates - exact)
    raw = compile_patterns(variants)
    matches = []

    def inspect(label, path, content):
        for line_number, value in dict.fromkeys(file_matches(path, content, exact, decoded, raw)):
            location = path if line_number is None else f"{path}:{line_number}"
            matches.append(f"{label} {location} {value!r}")

    for name in git_paths("ls-files", "--cached"):
        try:
            content = (BASE / name).read_bytes()
        except FileNotFoundError:
            continue
        inspect("추적 파일", Path(name), content)
    for name in git_paths("diff", "--cached", "--name-only", "--diff-filter=ACMRT"):
        result = git("show", f":{name}")
        if result.returncode:
            raise ValueError(f"Git 스테이지 파일을 읽지 못했습니다. {name}")
        inspect("스테이지", Path(name), result.stdout)

    return len(drafts), len(variants), matches
