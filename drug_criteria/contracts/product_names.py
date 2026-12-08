import re
import unicodedata


INGREDIENT_CODE = re.compile(r"^\s*\[M\d+\]")
def ingredient_parts(raw: str) -> list[str]:
    """Same rule as ingredientParts in assets/search-core.js."""
    parts = (INGREDIENT_CODE.sub("", part).strip() for part in str(raw).split("|"))
    return list(dict.fromkeys(part for part in parts if part))


BRAND_PAREN = re.compile(r"\(\s*품\s*[명목]\s*:?\s*((?:[^()]|\([^()]*\))*)\)")
NEW_GROUP = re.compile(r",\s*[A-Za-z]")
ASIDE = re.compile(r"\([^()]*\)")
BRAND_SPLIT = re.compile(r"\s*,\s*(?![0-9])")


def spaced(text):
    return " ".join(unicodedata.normalize("NFKC", text or "").split())


def name_pattern(name):
    letters = [re.escape(char) for char in spaced(name).casefold() if not char.isspace()]
    return re.compile(r"(?<![a-z0-9])" + r"\s*".join(letters) + r"(?![a-z])") if letters else None


def brand_after(text, pattern):
    for found in pattern.finditer(text.casefold()):
        match = BRAND_PAREN.search(text, found.end())
        between = ASIDE.sub("", text[found.end():match.start()]) if match else "("
        if match and "(" not in between and not NEW_GROUP.search(between):
            return match
    return None


def title_brands(title, name):
    text = spaced(title)
    parts = [part for part in re.split(r"\s*\+\s*", spaced(name)) if part]
    tries = [spaced(name), parts[-1] if len(parts) > 1 else "", (parts[0].split() or [""])[0] if len(parts) == 1 else ""]
    for wanted in tries:
        if (pattern := name_pattern(wanted)) and (match := brand_after(text, pattern)):
            brands = (re.sub(r"\s*등\s*$", "", part).strip() for part in BRAND_SPLIT.split(ASIDE.sub("", match[1])))
            return [brand for brand in brands if brand]
    return []
