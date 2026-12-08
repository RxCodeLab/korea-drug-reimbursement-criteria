import re
import unicodedata
from collections import Counter, defaultdict
from difflib import SequenceMatcher

from drug_criteria.contracts.ingredient_keys import composition_key, hangul_skeleton, korean_core, latin_skeleton
from drug_criteria.contracts.moiety_synonyms import CODE_CORRECTIONS, MOIETY_COMPOSITIONS, MOIETY_KEPT, MOIETY_SYNONYMS, PERMIT_CORRECTIONS
from drug_criteria.contracts.product_names import ingredient_parts


ENGLISH_PARTS = re.compile(r"\s*(?:[|/·ㆍ]|\s+\+\s+)\s*")
RATIO = re.compile(r"\s*\(\s*\d+\s*:\s*\d+\s*\)$")
ASIDE = re.compile(r"\s*\([^()]*\)")
NAME_AGREES = 0.9
NAME_PARTIAL = 0.5
NAME_GAP = 0.15
FORM_WORDS = frozenset("""
acetate aceponate adipate alfadex amorphous anhydrous aspartate benzoate besilate besylate bis bisulfate bitartrate
bromide butyrate calcium camsilate camsylate carbonate cilexetil citrate coated colloidal concentrate delayed
dihydrate dimaleate dimethyl dimethylsulfoxide dipropionate disodium dispersion dispersions dried dry encapsulated
enteric esilate esylate etexilate extended formate fumarate furoate granule granules hbr hcl hemi hemiedisylate
hemifumarate hemihydrate hemimagnesium heptahydrate hydrate hydrobromide hydrochloride hydrochrloride hydrogen
lactose magnesium malate maleate medoxomil mesilate mesylate microencapsulated micronized microshperes microspheres
mixture monohydrate napadisilate nicotinate orotate palmitate pellet pellets pentahydrate phosphate pivoxil potassium
powder probutate proline propanediol release sesquihydrate silica sodium solid sphere spheres spray stearate
strontium succinate sulfate sulfoxide tartarate tartrate tetrahydrate tetrasodium tosilate tosylate trifenatate
trihydrate trimer valeroacetate with xinafoate dilute 2l recombinant oxalate ditosylate solvate acetone
subnitrate subsalicylate subcarbonate dicitrate tripotassium solution
""".split())
DESCRIPTORS = frozenset("""
amorphous anhydrous coated colloidal concentrate dihydrate dilute diluted dispersion dispersions dried dry encapsulated granular
granule granules hemihydrate heptahydrate hexahydrate hydrate kda lyophilisate lyophilizate lyophilized microencapsulated micronized
microcrystalline microshperes microspheres mixed mixture monohydrate pellet pellets pentahydrate powder precipitated
purified sesquihydrate solid solution
solvate sphere spheres spray sustained tetrahydrate trihydrate ethanolate
""".split())
FORM_PHRASES = (frozenset({"d", "c"}),)
COFORMER_PREFIXES = frozenset({"l", "bis"})
LOOSE_WORDS = frozenset("""
acidic complex diethylamine diethylammonium lysinate lysine polymer
""".split())
EXCIPIENTS = frozenset({"l arginine", "arginine", "maltodextrin", "glycerin", "lactose", "sodium carbonate",
                        "sodium bicarbonate", "mannitol"})
MIXTURE_PARTS = 5
MIXTURE_SLACK = 0.2
WORD_SYNONYMS = {"ext": "extract", "extracts": "extract"}
STEREO = frozenset({"d", "l", "dl"})
CONJUNCTIONS = frozenset({"and", "with", "for", "of"})
VEHICLES = frozenset({"water for injection", "water", "sterile water for injection"})
COUNTER_IONS = frozenset({"arginine", "l arginine", "lysine", "l lysine", "dl lysine", "meglumine", "trometamol",
                          "tromethamine", "deanol", "dimethylaminoethanol", "beta dimethylaminoethanol", "epolamine",
                          "dimeglumine"})
LEADING_COUNTER_IONS = ("meglumine", "dimeglumine")
AMINO_ACIDS = frozenset({"alanine", "arginine", "aspartic acid", "citrulline", "cysteine", "glutamic acid", "glutamine",
                         "glycine", "histidine", "isoleucine", "leucine", "lysine", "methionine", "ornithine",
                         "phenylalanine", "proline", "serine", "threonine", "tryptophan", "tyrosine", "valine"})
KOREAN_GREEK = re.compile(r"(?<=[가-힣\- ])(알파|베타|감마|델타)(?![가-힣])")
ENGLISH_GREEK = re.compile(r"(?i)(?<=[a-z][\s\-])(alfa|alpha|beta|gamma|delta)\b")
GREEK_NAMES = {"알파": "alfa", "베타": "beta", "감마": "gamma", "델타": "delta", "alpha": "alfa"}
NUMBER = re.compile(r"\d+(?:\.\d+)?")
LABEL = re.compile(r"\(([^()]*)\)|\[([^\[\]]*)\]")
LABEL_SPLIT = re.compile(r"\s*(?:,|/|\+|·|ㆍ|`|및)\s*")
LABEL_SKIP = {"유전자재조합", "수출용"}
STANDARD_CODE = re.compile(r"\d{4}[0-9A-Z]{2}[A-Z]{3}")


def plain(text):
    return re.sub(r"[^가-힣A-Za-z0-9]", "", unicodedata.normalize("NFKC", text))


SOLVENT = re.compile(r"\s*[·ㆍ]\s*[^·ㆍ]+?\s+mix(?:ed|ture)\s+solution\s*(?:\([^()]*\))?\s*$", re.I)
KOREAN_SOLVENT = re.compile(r"\s*[·ㆍ]\s*[^·ㆍ]+?혼합[액물]\s*(?:\([^()]*\))?\s*$")


def permit_composition(item, *, strip_salts=False):
    english = [SOLVENT.sub("", value) for value in ingredient_parts(item.get("main_item_ingr_eng", ""))]
    korean = [KOREAN_SOLVENT.sub("", value) for value in ingredient_parts(item.get("main_item_ingr", ""))]
    parts = list(dict.fromkeys(part for value in english
                               for part in ENGLISH_PARTS.split(ASIDE.sub("", RATIO.sub("", value)).strip()) if part))
    korean_count = len({part for value in korean for part in re.split(r"[·ㆍ]", ASIDE.sub("", value)) if part.strip()})
    if not parts or not korean or len(parts) != korean_count:
        return frozenset()
    return composition_key(parts, strip_salts=strip_salts)


def name_coverage(korean, key):
    sound = latin_skeleton(key)
    if not sound:
        return 0.0
    blocks = SequenceMatcher(None, hangul_skeleton(korean), sound, autojunk=False).get_matching_blocks()
    return sum(block.size for block in blocks if block.size >= 2) / len(sound)


def greek_suffixes(item):
    korean = unicodedata.normalize("NFKC", item.get("main_item_ingr") or "")
    english = unicodedata.normalize("NFKC", item.get("main_item_ingr_eng") or "")
    return ({GREEK_NAMES[word] for word in KOREAN_GREEK.findall(korean)},
            {GREEK_NAMES.get(word.lower(), word.lower()) for word in ENGLISH_GREEK.findall(english)})


def permit_mismatches(permits):
    groups = defaultdict(lambda: defaultdict(list))
    for item in permits:
        key = permit_composition(item, strip_salts=True)
        korean = ingredient_parts(item.get("main_item_ingr", ""))
        if len(key) == 1 and len(korean) == 1 and (core := korean_core(korean[0])):
            groups[next(iter(key))][core].append(item)
    found = {}
    for key, cores in sorted(groups.items()):
        if len(cores) < 2:
            continue
        coverage = {core: name_coverage(core, key) for core in cores}
        best = max(sorted(cores), key=lambda core: (coverage[core], len(cores[core])))
        if coverage[best] < NAME_AGREES:
            continue
        for core, items in sorted(cores.items()):
            if (core != best and core in best and len(best) - len(core) >= 2
                    and coverage[core] >= NAME_PARTIAL and coverage[best] - coverage[core] >= NAME_GAP):
                for item in items:
                    found[item["item_seq"]] = {
                        "item_seq": item["item_seq"], "item_name": item["item_name"],
                        "korean": ingredient_parts(item["main_item_ingr"])[0],
                        "english": ingredient_parts(item["main_item_ingr_eng"])[0], "english_key": key,
                        "korean_for_key": ingredient_parts(cores[best][0]["main_item_ingr"])[0]}
    for item in permits:
        korean, english = greek_suffixes(item)
        if korean and english and korean != english and item.get("item_seq") not in found:
            found[item["item_seq"]] = {
                "item_seq": item["item_seq"], "item_name": item["item_name"],
                "korean": ingredient_parts(item["main_item_ingr"])[0],
                "english": ingredient_parts(item["main_item_ingr_eng"])[0],
                "english_key": " + ".join(sorted(permit_composition(item, strip_salts=True))), "korean_for_key": ""}
    return dict(sorted(found.items()))


ION_ADJECTIVES = frozenset({"ferrous", "ferric", "cupric", "cuprous", "stannous", "manganous", "mercuric", "mercurous"})


def form_word(word):
    return word in FORM_WORDS or bool(NUMBER.fullmatch(word)) or word.endswith("kda")


def described(key):
    return [WORD_SYNONYMS.get(word, word) for word in key.split() if word not in DESCRIPTORS and not word.endswith("kda")]


class Moieties:
    def __init__(self, keys, synonyms=MOIETY_SYNONYMS):
        self.synonyms = synonyms
        named = {self.synonyms.get(key, key) for key in keys}
        self.keys = sorted((key for key in named if not all(map(form_word, described(key)))),
                           key=lambda key: (len(described(key)), key))
        self.words = {key: frozenset(described(key)) for key in self.keys}
        self.cache = {}

    def __call__(self, key):
        if key not in self.cache:
            named = self.synonyms.get(key, key)
            kept = described(named)
            if " ".join(kept) in MOIETY_KEPT:
                self.cache[key] = " ".join(kept)
                return self.cache[key]
            while len(kept) > 1 and kept[0] in STEREO:
                kept = kept[1:]
            if not kept or all(map(form_word, kept)):
                found = " ".join(word for word in kept if not NUMBER.fullmatch(word)) or named
            else:
                words = frozenset(kept)
                found = next((other for other in self.keys if self.words[other] <= words and other != named
                              and self.form_only(words - self.words[other])), " ".join(kept))
                trimmed = described(found)
                while (len(trimmed) > 1 and form_word(trimmed[-1]) and not all(map(form_word, trimmed[:-1]))
                       and trimmed[-2] not in ION_ADJECTIVES):
                    last = trimmed.pop()
                    while last == "proline" and len(trimmed) > 1 and trimmed[-1] in COFORMER_PREFIXES:
                        trimmed.pop()
                    if len(trimmed) > 1 and trimmed[-1] in STEREO:
                        trimmed.pop()
                if trimmed[-1] in CONJUNCTIONS:
                    trimmed = described(found)
                found = " ".join(trimmed)
            found = self.synonyms.get(found, found)
            self.cache[key] = found
            if found != key:
                self.cache[key] = self(found)
        return self.cache[key]

    @staticmethod
    def form_only(words):
        extra = frozenset(word for word in words if not form_word(word))
        if "proline" in words:
            extra -= COFORMER_PREFIXES
        return not extra or extra in FORM_PHRASES

    def split(self, key, known):
        words = key.split()
        best = {0: []}
        for end in range(1, len(words) + 1):
            for start in range(end):
                part = " ".join(words[start:end])
                if start in best and part in known and end not in best:
                    best[end] = best[start] + [part]
        found = best.get(len(words))
        return found if found and len(found) > 1 else None

    def identity(self, keys):
        kept = [key for key in keys if described(key)]
        active = [key for key in kept if key not in VEHICLES] or kept
        found = frozenset(self(without_counter_ion(self(key))) for key in active)
        if found in MOIETY_COMPOSITIONS:
            return frozenset({self(MOIETY_COMPOSITIONS[found])})
        salt = found & COUNTER_IONS
        if len(found) == 2 and len(salt) == 1 and not (found - salt) & AMINO_ACIDS:
            found -= salt
        return found or None


def company(name):
    return re.sub(r"\(주\)|주식회사|㈜|\(유\)|유한회사|[\s().,]", "", name or "")


def without_counter_ion(key):
    if key in COUNTER_IONS:
        return key
    words = key.split()
    if words[0] in LEADING_COUNTER_IONS and any(word not in STEREO and not form_word(word) for word in words[1:]):
        key = " ".join(words[1:])
    for ion in sorted(COUNTER_IONS, key=len, reverse=True):
        rest = key[:-len(ion) - 1].split() if key.endswith(" " + ion) else []
        if any(word not in STEREO and not form_word(word) for word in rest):
            return " ".join(rest)
    return key


def loose(name):
    words = [word for word in described(name) if not form_word(word) and word not in LOOSE_WORDS]
    return frozenset(latin_skeleton(word) for word in words or name.split()) - {""}


def agrees(found, listed):
    codes = [loose(name) for name in listed]
    missing = 0
    for name in found - listed:
        words = loose(name)
        if words and words in codes:
            continue
        if name not in EXCIPIENTS and not all(map(form_word, described(name))):
            missing += 1
    return not missing or len(found) >= MIXTURE_PARTS and missing <= len(found) * MIXTURE_SLACK


def edi_codes(item):
    return [code for code in (value.strip() for value in str(item.get("edi_code") or "").split(",")) if code]


def agreed(found):
    if not found:
        return None
    top = max(sorted(found, key=sorted), key=len)
    return top if all(value <= top for value in found) else False


class ProductMembership:
    def __init__(self, products, permits):
        self.mismatched = permit_mismatches(permits)
        usable = [item for item in permits
                  if item.get("item_seq") not in self.mismatched or item.get("item_seq") in PERMIT_CORRECTIONS]
        compositions = [frozenset({PERMIT_CORRECTIONS[item["item_seq"]]["moiety"]})
                        if item.get("item_seq") in PERMIT_CORRECTIONS else permit_composition(item) for item in usable]
        self.moiety = Moieties(key for keys in compositions for key in keys)
        identities = [self.moiety.identity(keys) for keys in compositions]
        self.known = frozenset(part for found in identities if found for part in found)
        exact, core = defaultdict(set), defaultdict(set)
        for item, found in zip(usable, identities):
            korean = ingredient_parts(item.get("main_item_ingr", ""))
            if found and len(found) == 1 and len(korean) == 1:
                exact[plain(korean[0])].add(next(iter(found)))
                if base := korean_core(korean[0]):
                    core[base].add(next(iter(found)))
        self.exact = {name: next(iter(keys)) for name, keys in exact.items() if len(keys) == 1}
        self.core = {name: next(iter(keys)) for name, keys in core.items() if len(keys) == 1}
        self.korean, self.combined = defaultdict(set), defaultdict(set)
        for item, found in zip(usable, identities):
            korean = ingredient_parts(item.get("main_item_ingr", ""))
            if found and len(found) == 1 and len(korean) == 1:
                self.korean[next(iter(found))].add(re.sub(r"\s*\(.*$", "", korean[0]).strip())
            elif found and len(found) > 1 and korean:
                cores = tuple(korean_core(piece) for part in korean for piece in re.split(r"[·ㆍ]", part) if piece.strip())
                if all(cores):
                    self.combined[found].add(cores)
        by_edi = defaultdict(set)
        self.permits = defaultdict(set)
        for item, found in zip(usable, identities):
            if found:
                if "item_seq" in item:
                    self.permits[found].add(item["item_seq"])
                for code in edi_codes(item):
                    by_edi[code].add(found)
        self.label_texts = defaultdict(set)
        by_name, makers = defaultdict(set), defaultdict(set)
        for item, found in zip(usable, identities):
            if found and item.get("item_name"):
                by_name[plain(item["item_name"])].add(found)
                makers[plain(item["item_name"]), found].add((company(item.get("entp_name")), item.get("item_seq", "")[:4]))
        named = {row["insurance_code"]: by_name.get(plain(row["name"].split("_(", 1)[0]), set()) for row in products}
        labels = {row["insurance_code"]: self.label(row["name"]) | named[row["insurance_code"]] for row in products}
        borrowed = {row["insurance_code"] for row in products
                    if named[row["insurance_code"]] and not self.label(row["name"])
                    and not by_edi.get(row["insurance_code"])
                    and all(all(maker != company(row.get("manufacturer")) and year > row["effective_date"][:4]
                                for maker, year in makers[plain(row["name"].split("_(", 1)[0]), found])
                            for found in named[row["insurance_code"]])}
        evidence = {row["insurance_code"]: agreed(labels[row["insurance_code"]] | by_edi.get(row["insurance_code"], set()))
                    for row in products}
        votes, owned = defaultdict(Counter), defaultdict(Counter)
        for row in products:
            if found := evidence[row["insurance_code"]]:
                votes[row["ingredient_code"]][found] += 1
                owned[row["ingredient_code"]][found] += row["insurance_code"] not in borrowed
        self.by_ingredient_code = {}
        for code, counts in votes.items():
            top = max(sorted(counts, key=sorted), key=counts.get)
            if counts[top] * 2 > sum(counts.values()) and (owned[code][top] or counts[top] > 1):
                self.by_ingredient_code[code] = top
        for code, moiety in CODE_CORRECTIONS.items():
            self.by_ingredient_code[code] = frozenset({self.moiety(moiety)})
        self.products, self.labels, self.by_edi, self.evidence = products, labels, by_edi, evidence
        self.borrowed = borrowed
        self.assign()

    def listed(self, code, claims):
        if code in self.by_ingredient_code:
            return self.by_ingredient_code[code]
        if code in claims:
            return claims[code]
        if STANDARD_CODE.fullmatch(code) and len(found := self.prefixes.get(code[:4] + str(code[4:6] == "00"), set())) == 1:
            return next(iter(found))
        return None

    def assign(self, claims=None):
        claims = claims or {}
        self.prefixes = defaultdict(set)
        for code, found in self.by_ingredient_code.items():
            if STANDARD_CODE.fullmatch(code):
                self.prefixes[code[:4] + str(code[4:6] == "00")].add(found)
        self.members, self.review = {}, []
        for row in self.products:
            code, found = row["ingredient_code"], self.evidence[row["insurance_code"]]
            listed = self.listed(code, claims)
            sources = self.labels[row["insurance_code"]] | self.by_edi.get(row["insurance_code"], set())
            if row["insurance_code"] in self.borrowed or code in CODE_CORRECTIONS:
                found, sources = None, set()
            if listed is not None and sources and not any(agrees(value, listed) for value in sources):
                self.review.append({
                    "insurance_code": row["insurance_code"], "name": row["name"], "ingredient_code": code,
                    "coverage": row["coverage"], "code_ingredients": sorted(listed),
                    "name_ingredients": sorted(sorted(value) for value in sources)})
            elif listed is not None:
                self.members[row["insurance_code"]] = listed
            elif found and self.labels[row["insurance_code"]]:
                self.members[row["insurance_code"]] = found
        return self

    def label(self, name):
        found = set()
        for match in LABEL.finditer(name.split("_(", 1)[0]):
            text = (match[1] or match[2] or "").strip()
            parts = [part for part in LABEL_SPLIT.split(text)
                     if part and part.replace(" ", "") not in LABEL_SKIP and not part.startswith("수출명")]
            keys = [self.exact.get(plain(part)) or self.core.get(korean_core(part)) for part in parts]
            if keys and all(keys):
                self.label_texts[frozenset(keys)].add(text)
                return {frozenset(keys)}
        return found
