import sys

from drug_criteria.verify.runner import validate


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
