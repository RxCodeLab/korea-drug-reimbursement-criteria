from __future__ import annotations

import sys
from pathlib import Path

from drug_criteria.verify import db as verify_db
from drug_criteria.verify import law as verify_law
from drug_criteria.verify import outline as verify_outline
from drug_criteria.infra.common import DATA, DB_PATH, RAW
from drug_criteria.storage.criteria_source import NORMALIZED
from drug_criteria.parsing.documents import RhwpVersionError, extract_document
from drug_criteria.storage.mfds import CAUTIONS_PATH, MFDS_PRODUCT_COLUMNS, read_mfds_cautions, read_mfds_item
from drug_criteria.parsing.outline import entry_trees
from drug_criteria.verify.law import (
    _published_hira_rows, _validate_normalized_links, digest, entry_boundary_errors, revision_title_errors,
    validate_class_names,
)
from drug_criteria.verify.mfds import validate_mfds_items
from drug_criteria.verify.tables import _walk_tables, revision_matrix_errors, table_errors


def _normalized_provenance(document: dict, meta: dict, version_dir: Path) -> None:
    verify_law._normalized_provenance(document, meta, version_dir, extract=extract_document)


def outline_checks(document: dict, *, infos: list[str] | None = None) -> tuple[list[str], list[str]]:
    return verify_outline.outline_checks(document, trees=entry_trees, infos=infos)


def validate_database(normalized: dict[str, dict]) -> list[str]:
    return verify_db.validate_database(normalized, DB_PATH)


def validate(*, outline_warnings: list[str] | None = None, outline_infos: list[str] | None = None) -> list[str]:
    try:
        errors, normalized = verify_law.validate_law(
            RAW, NORMALIZED, DATA, outline_warnings, outline_infos=outline_infos,
            check_outline=outline_checks, extract=extract_document,
        )
    except RhwpVersionError as exc:
        return [str(exc)]
    errors.extend(revision_title_errors(normalized.values()))
    errors.extend(revision_matrix_errors(normalized.values()))
    errors.extend(validate_mfds_items())
    if CAUTIONS_PATH.exists():
        try:
            for _ in read_mfds_cautions(CAUTIONS_PATH):
                pass
        except (OSError, ValueError) as exc:
            errors.append(str(exc))

    errors.extend(validate_database(normalized))
    notices = list(normalized.values())
    hira_rows, hira_errors = _published_hira_rows(notices, DATA)
    errors.extend(hira_errors)
    errors.extend(validate_class_names(notices, hira_rows, DATA / "drug_class_names.json"))
    return errors


def validate_hira_baselines(documents, data: Path | None = None, *, required: bool = False) -> list[str]:
    return _published_hira_rows(documents, DATA if data is None else data, required=required)[1]


def main() -> None:
    warnings: list[str] = []
    infos: list[str] = []
    errors = validate(outline_warnings=warnings, outline_infos=infos)
    for info in infos:
        print(f"[정보] {info}")
    for warning in warnings:
        print(f"[경고] {warning}", file=sys.stderr)
    if errors:
        for error in errors:
            print(f"[오류] {error}", file=sys.stderr)
        raise SystemExit(f"검증에서 오류 {len(errors)}건이 발생했습니다")
    print("검증을 통과했습니다")


if __name__ == "__main__":
    main()
