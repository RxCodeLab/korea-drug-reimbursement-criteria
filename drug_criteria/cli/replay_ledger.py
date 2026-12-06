import argparse
from dataclasses import asdict
import json
from pathlib import Path

from drug_criteria.contracts.ledger import SCHEMA_VERSION, ledger_from_json
from drug_criteria.infra.common import validate_credential_fields
from drug_criteria.storage.l1 import read_json


def main():
    parser = argparse.ArgumentParser(description="코드·수가·본인부담 원장 조회")
    parser.add_argument("ledger", type=Path)
    parser.add_argument("--as-of", required=True, metavar="YYYYMMDD")
    parser.add_argument("--code")
    parser.add_argument("--count", action="store_true")
    args = parser.parse_args()

    try:
        inputs = read_json(args.ledger)
        validate_credential_fields(inputs)
        ledger = ledger_from_json(**inputs)
        segments = tuple(segment for segment in ledger.replay(args.as_of)
                         if args.code is None or segment.key.identity.value == args.code)
    except (OSError, ValueError, TypeError) as error:
        parser.exit(1, f"원장 조회 실패 ({type(error).__name__})\n")

    result = {"schema_version": SCHEMA_VERSION, "feed_id": ledger.feed_id, "as_of": args.as_of,
              "count": len(segments)}
    if not args.count:
        result["editions"] = [{key: value for key, value in vars(edition).items()
                               if key not in {"attachments", "events"}} for edition in ledger.editions]
        result["segments"] = [asdict(segment) for segment in segments]
    print(json.dumps(result, ensure_ascii=False, sort_keys=True))


if __name__ == "__main__":
    main()
