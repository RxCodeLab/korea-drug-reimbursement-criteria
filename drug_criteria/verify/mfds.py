from pathlib import Path

from drug_criteria.storage.mfds import ITEMS_DIR, read_mfds_item


def validate_mfds_items(items_dir: Path = ITEMS_DIR) -> list[str]:
    errors: list[str] = []
    for path in sorted(items_dir.glob("*.json")):
        try:
            read_mfds_item(path)
        except (OSError, KeyError, TypeError, ValueError) as exc:
            errors.append(f"{path}: {exc}")
    return errors
