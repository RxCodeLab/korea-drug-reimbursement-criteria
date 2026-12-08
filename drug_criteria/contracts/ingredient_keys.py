import re
import unicodedata


STRENGTH = re.compile(r"\d+(?:\.\d+)?(?:\s*,\s*\d+(?:\.\d+)?)*\s*(?:mg|g|ml|mL|IU|μg|µg|mcg|밀리그램|%)"
                      r"(?:\s*/\s*(?:\d+(?:\.\d+)?\s*)?(?:mg|g|ml|mL))?")
GREEK = {"α": " alfa", "β": " beta", "γ": " gamma"}
FACTOR_INN = re.compile(r"(?i)\bfactor\b.*?(?P<inn>\b[a-z]+cog\s*(?:α|β|γ|alfa|beta|gamma)(?:\s+pegol)?)\s*$")
PERMIT_FACTOR_INN = re.compile(r"(?i)\bfactor\b.*?(?P<inn>\b[a-z]+cog\s*(?:α|β|γ|alfa|alpha|beta|gamma)(?:\s+pegol)?)\b")
SALT = re.compile(r"\s(?:hcl|hydrochloride|hbr|hydrobromide|sodium|potassium|calcium|magnesium|maleate|tartrate|"
                  r"bitartrate|citrate|acetate|succinate|besylate|besilate|fumarate|mesylate|mesilate|tosilate|"
                  r"tosylate|sulfate|bisulfate|phosphate|bromide|trifenatate|xinafoate|dipropionate|furoate|"
                  r"(?:mono|di|tri|hemi|sesqui)?hydrate|micronized|anhydrous)$")
CATIONS = {"sodium", "potassium", "calcium", "magnesium", "hcl", "hydrochloride", "bromide", "phosphate", "sulfate",
           "acetate", "citrate"}
QUALIFIER = re.compile(r"\s*\([^()]*\)?\s*$|\b(?:rdna|recombinant)\b")


def ingredient_key(text):
    text = STRENGTH.sub(" ", unicodedata.normalize("NFKC", text or ""))
    for letter, spelled in GREEK.items():
        text = text.replace(letter, spelled)
    text = re.sub(r"(?i)\balpha\b", "alfa", text)
    return " ".join(re.sub(r"[^0-9a-z가-힣]+", " ", text.casefold()).split())


def ingredient_id(name):
    inn = FACTOR_INN.search(unicodedata.normalize("NFKC", name))
    return ingredient_key(inn["inn"] if inn else name)


def base_key(name, *, strip_salts=True):
    text = unicodedata.normalize("NFKC", name or "")
    inn = PERMIT_FACTOR_INN.search(text)
    if inn:
        return ingredient_key(inn["inn"])
    previous = None
    while previous != text:
        previous, text = text, QUALIFIER.sub("", text).strip()
    key = ingredient_key(text)
    while strip_salts and (base := SALT.sub("", key)) != key and base and base not in CATIONS:
        key = base
    return key


def composition_key(names, *, strip_salts=True):
    return frozenset(filter(None, (base_key(name, strip_salts=strip_salts) for name in names)))


HANGUL_INITIALS = ("k", "k", "n", "t", "t", "l", "m", "p", "p", "s", "s", "", "s", "s", "s", "k", "t", "p", "")
HANGUL_FINALS = ("", "k", "k", "k", "n", "n", "n", "t", "l", "l", "l", "l", "l", "l", "l", "l", "m", "p", "p", "s",
                 "s", "n", "s", "s", "k", "t", "p", "")
LATIN_SOUNDS = str.maketrans("bcdfgjklmnpqrstvxz", "pktpksklmnpklstpss")
KOREAN_SALT = re.compile(
    r"^(?:염산|메실산|브롬화|구연산|말레인산|주석산|초산|황산수소|황산|인산|미세|미결정|결정|미분화|아세트산|타르타르산|"
    r"푸마르산|숙신산|호박산|살리실산|옥살산|질산|베실산|토실산|칼슘|나트륨|칼륨|마그네슘)"
    r"|(?:염산염|염산|메실산염|브롬화수소산염|브롬화물|브로마이드|구연산염|시트르산염|말레산염|타르타르산염|황산염|인산염|"
    r"아세트산염|푸마르산염|숙신산염|살리실산염|옥살산염|질산염|베실산염|토실산염|나트륨염?|칼륨염?|칼슘염?|마그네슘염?|[0-9.]+|"
    r"[일이삼사오육반무]?수화물|세스퀴수화물|세스키히드레이트|히드레이트|헤미|옥살산염|디토실산염|무수물|미분화)$")


def squash(text):
    return re.sub(r"(.)\1+", r"\1", text)


def latin_skeleton(text):
    text = text.casefold()
    for spelling, sound in (("ph", "p"), ("th", "t"), ("ch", "k"), ("qu", "k"), ("x", "ks")):
        text = text.replace(spelling, sound)
    text = re.sub(r"c(?=[eiy])", "s", text)
    text = re.sub(r"g(?=[eiy])", "s", text)
    return squash(re.sub(r"[^a-z]", "", text).translate(LATIN_SOUNDS).translate({ord(v): None for v in "aeiouyhw"}))


def hangul_skeleton(text):
    sounds = []
    for run in re.findall(r"[A-Za-z]+|[가-힣]+", text):
        if run.isascii():
            sounds.append(latin_skeleton(run))
            continue
        for letter in run:
            code = ord(letter) - 0xAC00
            sounds.append(HANGUL_INITIALS[code // 588] + HANGUL_FINALS[code % 28])
    return squash("".join(sounds))


def korean_core(name):
    name = re.sub(r"[^가-힣A-Za-z0-9.]", "", re.sub(r"\([^()]*\)|\[[^\[\]]*\]", "", unicodedata.normalize("NFKC", name)))
    while (base := KOREAN_SALT.sub("", name)) != name and base:
        name = base
    return name.replace(".", "")
