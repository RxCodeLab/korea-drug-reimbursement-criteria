from __future__ import annotations

import collections
import hashlib
import re

import mfds_match
from criteria_constants import CLASS_HEADER, term_groups_from_titles




def annex_page_path(entry: dict) -> str:
    identifier = hashlib.sha256(entry["block_identity"].encode()).hexdigest()[:16]
    return f"criteria/annex-{identifier}.html"


PRODUCT_DOSE = re.compile(
    r"[0-9][0-9./]*(?:밀리그램|밀리그람|그램|그람|밀리리터|리터|마이크로그램|mg|㎎|㎍|ml|㎖|g|iu|%|만단위|단위).*$", re.I
)
INGREDIENT_CODE = re.compile(r"^\s*\[M\d+\]")
HANGUL = re.compile(r"[가-힣]")
TITLE_NAME_MAX = 20
BRANDS_SHOWN = 3
TRAILING_QUALIFIER = re.compile(r"\s*\([^()]*\)$")
# Korean salt and hydrate suffixes, with the English words that name them in a criterion title. A suffix is
# dropped (펙수프라잔염산염 -> 펙수프라잔) unless the English title names it too (Dimethyl fumarate keeps 푸마르산염).
KOREAN_SALT_SUFFIXES = {
    "프로판디올수화물": ("propanediol", "hydrate"), "반수화물": ("hydrate",), "일수화물": ("hydrate",),
    "이수화물": ("hydrate",), "삼수화물": ("hydrate",), "수화물": ("hydrate",), "무수물": ("anhydrous",),
    "황산수소염": ("sulfate", "bisulfate"), "염산염": ("hydrochloride", "hcl"), "황산염": ("sulfate", "sulphate"),
    "시트르산염": ("citrate",), "메실산염": ("mesylate", "mesilate"), "말레산염": ("maleate",),
    "푸마르산염": ("fumarate",), "타르타르산염": ("tartrate",), "베실산염": ("besylate", "besilate"),
    "숙신산염": ("succinate",), "아세트산염": ("acetate",), "브롬화물": ("bromide",), "인산염": ("phosphate",),
    "탄산염": ("carbonate",), "이나트륨": ("sodium",), "디나트륨": ("sodium",), "나트륨": ("sodium",),
    "칼륨": ("potassium",), "칼슘": ("calcium",), "마그네슘": ("magnesium",),
}
# Dosage-form words inside ingredient names (란소프라졸과립, 클래리트로마이신제피과립).
KOREAN_FORM_SUFFIXES = ("제피과립", "장용과립", "과립", "펠렛")
# A second ingredient is named only when it covers this share of the matched products; below it,
# it is a spelling variant (시클로스포린) or a stray match.
SECOND_INGREDIENT_SHARE = 0.25
STRIPPED_SUFFIXES = (*KOREAN_FORM_SUFFIXES, *sorted(KOREAN_SALT_SUFFIXES, key=len, reverse=True))
# Product-name markers for the dosage forms that criteria titles name.
FORM_MARKERS = {
    "주사제": re.compile(r"주"),
    "경구제": re.compile(r"정|캡슐|시럽|과립|현탁|내용액|산$|환$"),
    "흡입제": re.compile(r"흡입|레스피맷|엘립타|디스커스|에어로|헬러"),
    "점안제": re.compile(r"점안"),
    "외용제": re.compile(r"점안|크림|연고|겔|로션|외용|패취|패치|스프레이|액$"),
}


def ingredient_parts(raw: str) -> list[str]:
    """Same rule as ingredientParts in assets/search-core.js."""
    parts = (INGREDIENT_CODE.sub("", part).strip() for part in str(raw).split("|"))
    return list(dict.fromkeys(part for part in parts if part))


def brand_name(item_name: str) -> str:
    """Same rule as brandName in assets/search-core.js, without lowercasing."""
    return PRODUCT_DOSE.sub("", item_name.split("(", 1)[0]).strip()


def base_ingredient(label: str, english: str = "") -> str:
    """Ingredient name without qualifiers, dosage-form words, and salts the English title does not name."""
    english_words = set(re.findall(r"[a-z]+", english.casefold()))
    label = TRAILING_QUALIFIER.sub("", label).strip() or label
    label = label.removeprefix("미분화").replace(" ", "") or label
    stripped = True
    while stripped:
        stripped = False
        for suffix in STRIPPED_SUFFIXES:
            rest = label[:-len(suffix)]
            if (label.endswith(suffix) and len(rest) >= 3 and HANGUL.search(rest)
                    and not english_words & set(KOREAN_SALT_SUFFIXES.get(suffix, ()))):
                label, stripped = rest, True
                break
    # Hydrate counts left behind, e.g. 오데빅시바트1.5(수화물).
    return re.sub(r"(?<=[가-힣])[\d.]+$", "", label)


# Salt, hydrate and formulation words the search page drops from product ingredient names to group salt variants
# under one heading (productBase in assets/search-core.js). The criteria title salts plus words seen in product names.
PRODUCT_SUFFIXES = ("무수유당혼합물", "비스L-프롤린", "2L-프롤린", "L-프롤린", "포르메이트", "시트르산", "고체분산체",
                    "이토실산염", "토실산염", "브롬화수소산염", "아스파르트산염", "니코틴산염", "살리실산염", "히벤즈산염",
                    "마그네슘염", "나트륨염", "칼륨염", "칼슘염", "사수화물", "오수화물", "육수화물", "칠수화물", "팔수화물", "구수화물", "십수화물")
PRODUCT_STRIPPED = tuple(sorted({*STRIPPED_SUFFIXES, *PRODUCT_SUFFIXES}, key=lambda suffix: (-len(suffix), suffix)))


def korean_ingredient(labels: collections.Counter, english: str = "") -> str:
    """The base name covering most matched products (a shorter base covers its salt variants)."""
    bases: collections.Counter = collections.Counter()
    for label, count in labels.items():
        # Products with no recorded ingredient have an empty label; it must not win.
        if label and " + " not in label:
            bases[base_ingredient(label, english)] += count
    if not bases:
        return next((label for label, _ in labels.most_common() if label), "")
    support = {base: sum(count for other, count in bases.items() if other.startswith(base)) for base in bases}
    ranked = sorted(support, key=lambda base: (-support[base], len(base)))
    named = [ranked[0]]
    total = sum(bases.values())
    for base in ranked[1:]:
        if support[base] >= total * SECOND_INGREDIENT_SHARE and not any(base.startswith(n) for n in named):
            named.append(base)
    return " · ".join(named)


def title_form(title: str) -> str:
    return next((form for form in FORM_MARKERS if form in title_head(title)), "")


def criteria_names(groups: list[list[dict]], products: list[dict]) -> dict[str, dict]:
    """Korean ingredient and product names per criterion, from the MFDS items its title matches.

    Uses the same title-to-item matching as MFDS collection (fetch_mfds, mfds_match).
    """
    if not products:
        return {}
    index = mfds_match.build_index([
        {"ITEM_SEQ": item["item_seq"], "ITEM_NAME": item["item_name"], "MAIN_INGR_ENG": item["main_item_ingr_eng"]}
        for item in products
    ])
    by_seq = {item["item_seq"]: item for item in products}
    names: dict[str, dict] = {}
    for items in groups:
        newest = items[0]
        matching_title = newest.get("matching_title", newest["title"])
        terms = term_groups_from_titles([matching_title])
        # Titles listing several drugs, each with its own (품명 …), get no single Korean name.
        if not terms or matching_title.count("(품명") > 1:
            continue
        # matched is a set; sorted so hash-seed order never decides ties in the chosen names.
        matched = [by_seq[seq] for seq in sorted(mfds_match.match_terms(index, terms).matched) if seq in by_seq]
        form = title_form(matching_title)
        if form:
            matched = [item for item in matched if FORM_MARKERS[form].search(brand_name(item["item_name"]) or item["item_name"])] or matched
        if not matched:
            continue
        labels = collections.Counter(" + ".join(ingredient_parts(item["main_item_ingr"])) for item in matched)
        single = [item for item in matched if len(ingredient_parts(item["main_item_ingr"])) == 1] or matched
        # Earliest permit first, so the originator leads even when it has been withdrawn.
        statuses: dict[str, str] = {}
        for item in sorted(single, key=lambda item: (item["permit_date"] or "99999999", item["item_name"])):
            brand = brand_name(item["item_name"])
            if not brand:
                continue
            label = withdrawal_label(item)
            if brand not in statuses or not label:
                statuses[brand] = label
        # The originator is shown whatever its status; the rest only while marketed.
        ordered = list(statuses.items())
        brands = ordered[:1] + [(brand, state) for brand, state in ordered[1:] if not state]
        names[newest["identity"]] = {
            "ingredient": korean_ingredient(labels, title_head(matching_title)),
            "brands": brands[:BRANDS_SHOWN],
        }
    return names


def name_aliases(names: dict | None) -> str:
    """Extra search text for a criterion; only names that its page also shows.

    The ingredient on the first line and the brands, comma-separated, on the second; the search page
    shows them under the title.
    """
    if not names:
        return ""
    return "\n".join([names["ingredient"], ", ".join(brand for brand, _ in names["brands"])]).strip()


def criteria_groups(documents: list[dict]) -> list[list[dict]]:
    groups: dict[str, list[dict]] = {}
    for document in documents:
        version = document["version"]
        for entry in document["entries"]:
            if not entry["class_no"]:
                continue
            groups.setdefault(entry["block_identity"], []).append({
                "identity": entry["block_identity"],
                "title": entry["title"],
                "class_no": entry["class_no"],
                **({"matching_title": entry["matching_title"]} if "matching_title" in entry else {}),
                "class_header": entry["class_header"],
                "action": entry["action"],
                "body": entry["body"],
                **({"tables": entry["tables"]} if entry.get("tables") else {}),
                "effective_date": version["시행일자"],
                "notice_date": str(version.get("발령일자") or ""),
                "notice_number": version["발령번호"],
                "sequence": version["행정규칙일련번호"],
                **({"hira_url": entry["hira_url"]} if "hira_url" in entry else {}),
            })
    ordered = [
        sorted(items, key=lambda r: (r["effective_date"], r["sequence"]), reverse=True)
        for items in groups.values()
    ]
    ordered.sort(key=lambda items: items[0]["title"].casefold())
    return ordered


def iso_date(value: str) -> str:
    return f"{value[:4]}-{value[4:6]}-{value[6:8]}" if len(value) >= 8 else ""


def title_head(title: str) -> str:
    """The title without the class header and the '(품명 …)' example list."""
    return CLASS_HEADER.sub("", title.split("(품명", 1)[0]).strip()


def withdrawal_label(record: dict) -> str:
    """'2024-04-25 허가 취하' for products whose permit ended; empty while it is valid.

    The MFDS status is kept as written; '허가' says it is the permit that ended, so '유효기간만료' is not read
    as the drug's shelf life.
    """
    status = record.get("status") or ""
    if status in ("", "정상"):
        return ""
    # 폐업 is the company closing, not the permit.
    subject = "업체" if status == "폐업" else "허가"
    return f"{iso_date(str(record.get('cancel_date') or ''))} {subject} {status}".strip()
