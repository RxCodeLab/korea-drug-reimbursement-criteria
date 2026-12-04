import re
from collections import defaultdict

from drug_criteria.contracts.text_normalization import normalize_punctuation


def normalize_label(text):
    return " ".join(normalize_punctuation(text).split()).casefold()


def mapping_aliases(entries, local_aliases):
    aliases = defaultdict(dict)
    for entry in entries:
        label = normalize_label(entry["label"])
        concept = entry.get("omop_concept_id") or label
        quote = entry["source"]["quote"]
        if entry["kind"] == "ingredient":
            quote = re.sub(r"^\[[^]]+\]", "", quote)
        names = (entry["label"], entry.get("code"), quote)
        if entry["kind"] == "lab_analyte":
            names += tuple(re.findall(r"\(([^()]*)\)", normalize_punctuation(quote)))
        for name in filter(None, names):
            aliases[entry["kind"]][normalize_label(name)] = concept
    for kind, names in local_aliases.items():
        official = aliases[kind]
        for name, target in names.items():
            label = normalize_label(target) if isinstance(target, str) else target
            official[normalize_label(name)] = official.get(label, label)
    return aliases
