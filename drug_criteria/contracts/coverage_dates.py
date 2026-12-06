import re
from datetime import date, datetime, timedelta, timezone


KST = timezone(timedelta(hours=9))


def parse_date(value: str) -> date:
    if not isinstance(value, str) or not re.fullmatch(r"[0-9]{8}", value):
        raise ValueError("진료일은 YYYYMMDD 형식의 실제 날짜여야 합니다.")
    return date.fromisoformat(value)


def serialize_date(value: date) -> str:
    return value.isoformat().replace("-", "")


def today_kst(now: datetime | None = None) -> str:
    return serialize_date((now if now is not None else datetime.now(KST)).astimezone(KST).date())


def member_state(member: dict, value: str) -> str:
    parse_date(value)
    start, end = member["valid_from"], member["valid_to"]
    if member["kind"] == "deletion":
        return "종료" if start and start <= value else "해당일 확인 불가"
    if end and end <= value:
        return "종료"
    if member["kind"] != "operative" or not start:
        return "해당일 확인 불가"
    if value < start:
        return "시행 전"
    if any(first <= value and (last is None or value < last) for first, last in member.get("conflicts", ())):
        return "이력 상충"
    if member["unverified_from"] and member["unverified_from"] <= value:
        return "해당일 확인 불가"
    if any(start <= value <= evidence["checked_through"] for evidence in member["proof"]):
        return "시행 중"
    return "해당일 확인 불가"
