import hashlib
import json
import re
from functools import lru_cache
from pathlib import Path


NAMES_PATH = Path(__file__).with_name("onc_title_names.json")
SALT_WORDS = frozenset((
    "acetate", "acetone", "anhydrous", "besylate", "bitartrate", "bromide", "calcium", "camsylate", "chloride",
    "citrate", "dihydrate", "dihydrochloride", "dimaleate", "dimesylate", "disodium", "dispersions", "ditosylate",
    "esylate", "fumarate", "gluconate", "hcl", "hemifumarate", "hemihydrate", "heptahydrate", "hyclate", "hydrate",
    "hydrobromide", "hydrochloride", "hydrochrloride", "lactate", "malate", "maleate", "mesilate", "mesylate",
    "micronized", "monohydrate", "phosphate", "potassium", "sesquihydrate", "sodium", "solid", "solution", "solvate",
    "succinate", "sulfate", "tartrate", "tosylate", "trihydrate",
))
FIRST_WORD_STOP = frozenset((
    "calcium", "sodium", "potassium", "recombinant", "human", "purified", "dried", "light", "heavy", "liquid",
    "concentrated", "sterile", "magnesium", "zinc", "ferric", "ferrous", "aluminum", "aluminium", "ammonium",
))
MARKER = re.compile(r"\s*[∙▪•·]?\s*투여\s*(?:대상|단계|요법|기간)\s*:")
ANNOTATION = re.compile(r"\s*\(?\s*(?:개정\s*)?제\s*\d{4}\s*-[^)]*(?:\)+|$)")
CHANGE_MARK = re.compile(r"<\s*(?:신\s*설|변\s*경|추\s*가|삭\s*제|이\s*동)\s*>")
SCHEDULE = re.compile(r"\d+\s*주\s*:|alternat|protocol|(?:^|\s)-\s*[A-Z]\s*:", re.I)
DOSE_WORDS = re.compile(r"\b(?:high|low)[\s­-]*dose\b|\binfusional\b|\bweekly\b|\bdose\s+dense\b", re.I)
ROUTE = re.compile(r"^(?:iv|po|sc|it|im|ip|tablet|intra-?peritoneal|intravitreal\s+injection|weekly|\d+/\d+|비급여|"
                   r"(?:iv|im|po|sc)(?:\s*(?:,|or)\s*(?:iv|im|po|sc))*)$", re.I)
CONNECTORS = re.compile(r"\s*([+±→/])\s*")
NUMBERED = re.compile(r"(?:^|(?<=\s))([1-9])\)\s*")
ACRONYM = re.compile(r"^[A-Z][A-Za-z0-9]*(?:[-/][A-Za-z0-9]+)*(?:\s+[A-Z][A-Za-z0-9-]*)?$")
REGIMEN_LABELS = frozenset(("항암요법", "항암제 병용요법"))


def name_key(text):
    return " ".join(re.sub(r"[^0-9a-z가-힣 ]", "", text.casefold().replace("­", " ")).split())


def base_names(ingredient):
    text = re.sub(r"\([^()]*\)", " ", ingredient.casefold())
    words = text.split()
    found = {name_key(ingredient), name_key(text)}
    while len(words) > 1 and words[-1] in SALT_WORDS:
        words = words[:-1]
        found.add(name_key(" ".join(words)))
    if len(words) > 1 and words[0] not in FIRST_WORD_STOP and len(words[0]) > 4:
        found.add(name_key(words[0]))
    return {name for name in found if name}


@lru_cache(maxsize=1)
def title_names():
    data = json.loads(NAMES_PATH.read_text(encoding="utf-8"))
    names = {name_key(name) for group in ("mfds", "hira", "acronyms", "groups") for name in data[group]}
    return (frozenset(names), tuple(sorted(data["qualifiers"], key=len, reverse=True)), tuple(data["groups"]),
            data["spellings"])


def acronym(piece):
    return name_key(piece) in title_acronyms()


@lru_cache(maxsize=1)
def title_acronyms():
    return frozenset(name_key(name) for name in json.loads(NAMES_PATH.read_text(encoding="utf-8"))["acronyms"])


def known(piece):
    names, qualifiers, _, _ = title_names()
    piece = piece.strip()
    for qualifier in qualifiers:
        if piece.casefold().startswith(qualifier.casefold() + " "):
            piece = piece[len(qualifier):].strip()
            break
    if not re.fullmatch(r"[A-Za-z0-9가-힣][A-Za-z0-9가-힣 -]*", piece):
        return False
    return name_key(piece) in names or piece.casefold() in {qualifier.casefold() for qualifier in qualifiers}


def title_pieces(title):
    return [piece.strip() for piece in re.split(r"\s[+±→]\s|/|\[|\]|\(|\)", title) if piece.strip()]


def title_unknown(title):
    if not title or "\n" in title:
        return [title]
    names, qualifiers, _, _ = title_names()
    lone = {qualifier.casefold() for qualifier in qualifiers}
    return [piece for piece in title_pieces(title) if not known(piece) or piece.casefold() in lone
            and not re.search(re.escape(piece) + r"\s*\(", title)]


def regimen_field(text):
    values, current = [], None
    for line in text.split("\n"):
        label = re.match(r"(?:[가-하]\.\s*)?([가-힣 ]{2,12}):\s?(.*)$", line)
        if label:
            current = label.group(1).strip()
            if current in REGIMEN_LABELS:
                values.append(label.group(2))
            continue
        if current in REGIMEN_LABELS:
            values.append(line)
    return "\n".join(values)


def regimen_head(field):
    name = re.split(r"\n\s*\((?:개정\s*)?제\s*\d{4}", field, maxsplit=1)[0]
    return re.split(r"\n\s*[※○]", name, maxsplit=1)[0]


def regimen_parts(text):
    field = regimen_field(text)
    head = regimen_head(field)
    numbered = list(NUMBERED.finditer(head))
    if [int(match.group(1)) for match in numbered][:2] == [1, 2]:
        pieces = []
        for number, match in enumerate(numbered):
            end = numbered[number + 1].start() if number + 1 < len(numbered) else len(head)
            pieces.append(head[match.end():end].strip())
        return [piece for piece in pieces if piece]
    lines = [line.strip() for line in field.split("\n")]
    heads = []
    for number, line in enumerate(lines):
        marker = MARKER.search(line)
        if marker and marker.start() > 0 and not line.startswith(("※", "-")):
            heads.append(line[:marker.start()])
        elif marker and marker.start() == 0 and number and lines[number - 1] and not MARKER.search(lines[number - 1]):
            previous = lines[number - 1]
            if not previous.startswith(("※", "-", "①", "②")) and known_head(previous):
                heads.append(previous)
    unique = list(dict.fromkeys(item.strip() for item in heads if item.strip()))
    return unique if len(unique) > 1 else [head]


def known_head(line):
    title = regimen_title(line)
    return bool(title_pieces(title)) and not title_unknown(title)


def part_key(item_id, head, first):
    if first:
        return item_id
    return f"{item_id}+{hashlib.sha256(name_key(head).encode()).hexdigest()[:10]}"


def item_parts(item_id, text):
    parts = regimen_parts(text)
    if len(parts) < 2:
        return []
    return [(part_key(item_id, head, number == 0), head, regimen_title(head)) for number, head in enumerate(parts)]


def item_title(text):
    return regimen_title(regimen_head(regimen_field(text)))


def strip_parentheses(name):
    def replace(match):
        inner = match.group(1).strip()
        if "+" in inner and not re.search(r"[가-힣]", inner):
            return " ⟨" + inner + "⟩"
        if re.match(r"^or\s+", inner, re.I):
            return "/" + inner[3:].strip()
        if re.search(r"\bor\b", inner) and not ROUTE.match(inner):
            return " ⟨" + re.sub(r"\s+or\s+", "/", inner) + "⟩"
        return " "
    previous = None
    while previous != name:
        previous = name
        name = re.sub(r"\(([^()]*)\)", replace, name)
    return name.replace("⟨", "(").replace("⟩", ")")


def reduce_piece(piece):
    text = piece.strip(" .,:")
    if not text or known(text):
        return text
    words = text.split()
    best = ""
    for start in range(len(words)):
        for end in range(len(words), start, -1):
            span = " ".join(words[start:end])
            if len(span) > len(best) and known(span):
                best = span
    return best


def join_wrapped(name):
    joined = []
    for word in name.split(" "):
        if joined and re.fullmatch(r"[a-z]+", word) and re.fullmatch(r"[A-Za-z-]+", joined[-1]) \
                and not known(joined[-1]) and not known(word) and known(joined[-1] + word):
            joined[-1] += word
        else:
            joined.append(word)
    return " ".join(joined)


def regimen_title(text):
    name = MARKER.split(text, maxsplit=1)[0]
    name = re.split(r"\s*※", name, maxsplit=1)[0]
    name = ANNOTATION.sub("", name)
    name = CHANGE_MARK.sub("", name)
    name = re.sub(r"주\s?\d+(?:\s*,\s*\d+)*", "", name)
    name = re.sub(r"\s+", " ", name.replace("­", "-")).strip()
    _, _, groups, spellings = title_names()
    for wrong, right in spellings.items():
        name = re.sub(rf"\b{re.escape(wrong)}\b", right, name)
    for number, group in enumerate(groups):
        name = name.replace(group, f"§{number}§")
    name = re.sub(r"\s*또는\s*", " \u2044 ", name)
    name = name.replace("‘", "").replace("’", "").replace("'", "")
    name = re.sub(r"\[[^\]]*[가-힣][^\]]*\]", " ", name)
    name = re.sub(r"\([^()]*[가-힣][^()]*\)", " ", name)
    name = re.sub(r"〈[^〉]*〉", " ", name)
    if SCHEDULE.search(name):
        acronyms = [token for token in re.findall(r"\(([^()]+)\)", name) if ACRONYM.match(token.strip())]
        lead = re.match(r"\s*([A-Z][A-Za-z0-9-]*(?:\s+[A-Z][A-Za-z0-9-]*)?)\s*(?:-|\(|protocol|〈|→|$)", name)
        if acronyms:
            return acronyms[0].strip()
        if lead:
            return lead.group(1).strip()
    name = re.sub(r"(?<![A-Za-z])([A-Za-z][A-Za-z0-9-]*)\s*\(([^()]*\+[^()]*)\)",
                  lambda match: match.group(0) if known(match.group(1)) and not acronym(match.group(1))
                  else f"({match.group(2)})", name)
    listed = re.fullmatch(r"(?:\s|[A-Z][A-Za-z0-9-]*|or|[Dd]ose dense)*\(([^()]*\+[^()]*)\)\s*", name)
    if listed:
        name = listed.group(1)
    name = DOSE_WORDS.sub(" ", name)
    name = strip_parentheses(name)
    name = re.sub(r"[가-힣]+(?:\s+[가-힣]+)*", " ", name)
    name = re.sub(r"\s+or\s+", "/", name)
    name = re.sub(r"(?:^|\s)-\s+", " \u2044 ", name)
    for number, group in enumerate(groups):
        name = name.replace(f"§{number}§", group)
    name = CONNECTORS.sub(lambda match: match.group(1) if match.group(1) == "/" else f" {match.group(1)} ", name)
    name = re.sub(r"\s+", " ", name).strip(" ,.")
    words = name.split()
    half = len(words) // 2
    if len(words) % 2 == 0 and half and words[:half] == words[half:]:
        name = " ".join(words[:half])
    name = join_wrapped(name)
    name = "".join(reduce_piece(piece) if piece.strip() and piece.strip() not in "+±→/[]()\u2044" else piece
                   for piece in re.split(r"(\s[+±→]\s|/|\u2044|\[|\]|\(|\))", name))
    name = re.sub(r"\(\s*\)|\[\s*\]", "", name)
    name = re.sub(r"\s+", " ", name).strip()
    name = re.sub(r"^(?:[+±→/\u2044]\s*)+|(?:\s*[+±→/\u2044])+$", "", name).strip()
    name = re.sub(r"(?:\s*[+±→]\s*){2,}", lambda match: f" {match.group(0).strip()[-1]} ", name)
    name = re.sub(r"\s*/\s*/\s*|/\s+|\s+/", "/", name)
    name = re.sub(r"\s*\u2044\s*", " / ", name)
    name = re.sub(r"([A-Za-z])\(", r"\1 (", name)
    name = re.sub(r"\s+", " ", name).strip()
    whole = re.fullmatch(r"\(([^()]*)\)", name)
    if whole:
        name = whole.group(1)
    pieces = re.split(r"(\s\+\s)", name)
    seen, kept = set(), []
    for piece in pieces[::2]:
        if piece not in seen or re.search(r"[()\[\]→/]", piece):
            kept.append(piece)
        seen.add(piece)
    return " + ".join(kept)


def disambiguate(rows):
    seen = {}
    for row in rows:
        seen.setdefault((tuple(row["path"][:3]), row["title"]), []).append(row)
    for group in seen.values():
        if len(group) > 1:
            short = [section_row_key(row["item_id"], full=False) for row in group]
            full = len(set(short)) < len(short)
            for row in group:
                row["title"] = f'{row["title"]} ({section_row_key(row["item_id"], full=full)})'


def section_row_key(item_id, *, full=True):
    parts = item_id.split("/")
    last = parts[-1] if full else parts[-1].split("+", 1)[0]
    return f"{parts[1]}/{last}"


DROPPED_WORDS = frozenset((
    "iv", "po", "sc", "it", "im", "ip", "tablet", "intraperitoneal", "intravitreal", "injection", "instillation",
    "high", "low", "dose", "dense", "infusional", "weekly", "or", "alternating", "alternative", "protocol",
    "liposomal", "nanoliposomal", "albumin", "bound", "rt", "radiotherapy", "and", "lar", "intra", "peritoneal",
    "intrathecally", "triple", "for", "leptomeningeal", "seeding", "concurrent", "adjuvant", "grade",
))
SALT_SUFFIX = re.compile(r"(?<=[A-Za-z])(?:\s+(?:" + "|".join(sorted(SALT_WORDS)) + r"))+\b", re.I)


@lru_cache(maxsize=1)
def title_synonyms():
    return json.loads(NAMES_PATH.read_text(encoding="utf-8"))["synonyms"]


def acronym_note(match):
    *words, last = re.split(r"[\s,]+", match.group(1).strip()) or [""]
    if name_key(last) in title_acronyms() and all(
            word in DROPPED_WORDS for piece in words for word in latin_words(piece)):
        return " "
    return match.group(0)


def latin_words(text):
    return [word for word in re.findall(r"[a-z][a-z0-9]*", text.casefold().replace("­", "-"))]


def dropped_words(head, title):
    if ACRONYM.match(title) and name_key(title) in title_names()[0]:
        return []
    text = MARKER.split(head, maxsplit=1)[0]
    text = re.split(r"\s*※", text, maxsplit=1)[0]
    text = CHANGE_MARK.sub("", ANNOTATION.sub("", text))
    for wrong, right in title_names()[3].items():
        text = re.sub(rf"\b{re.escape(wrong)}\b", right, text)
    text = SALT_SUFFIX.sub("", text)
    for other, name in title_synonyms().items():
        text = re.sub(rf"(\b{re.escape(name)})\s*\(\s*{re.escape(other)}\s*\)", r"\1", text, flags=re.I)
    text = re.sub(r"(?<![A-Za-z])[A-Za-z][A-Za-z0-9-]*(?:\s+or\s+[Dd]ose\s+dense\s+[A-Za-z][A-Za-z0-9-]*)?\s*(?=\([^()]*\+)",
                  lambda match: match.group(0) if known(match.group(0)) and not acronym(match.group(0)) else " ", text)
    text = re.sub(r"\(\s*([a-z]?[A-Z][A-Za-z0-9]*(?:[-/][A-Za-z0-9]+)*(?:\s+[A-Z][A-Za-z0-9-]*)?)\s*\)",
                  lambda match: " " if sum(char.isupper() for char in match.group(1)) >= 2 else match.group(0), text)
    text = re.sub(r"\(([^()+]*)\)", acronym_note, text)
    kept = set(latin_words(title)) | set(latin_words(title.replace(" ", "")))
    joined = "".join(latin_words(title))
    return [word for word in latin_words(text)
            if word not in kept and word not in DROPPED_WORDS and word not in joined and not re.fullmatch(r"\d+", word)]


def public_title_unknown(title):
    base = re.sub(r"\s\(\d+(?:-\d+)?/[^()/\s]+\)$", "", title)
    return title_unknown(base)


def mfds_title_names(english_names):
    found = set()
    for value in english_names:
        for name in re.split(r"[|;·/,+]", value or ""):
            if name.strip():
                found |= base_names(name.strip())
    return sorted(name for name in found if re.search(r"[a-z]{3}", name))
