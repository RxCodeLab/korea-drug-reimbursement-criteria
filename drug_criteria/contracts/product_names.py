import re


INGREDIENT_CODE = re.compile(r"^\s*\[M\d+\]")
def ingredient_parts(raw: str) -> list[str]:
    """Same rule as ingredientParts in assets/search-core.js."""
    parts = (INGREDIENT_CODE.sub("", part).strip() for part in str(raw).split("|"))
    return list(dict.fromkeys(part for part in parts if part))
