def checked_pages(fetch, page_size, label, *, required_ids=()):
    for attempt in range(2):
        rows, seen = [], set()
        expected = None
        page = 1
        try:
            while True:
                total, returned, last, items = fetch(page, attempt > 0)
                if type(total) is not int or total < 0:
                    raise ValueError(f"{label} 전체 건수가 올바르지 않습니다")
                if expected is None:
                    expected = total
                pages = max(1, (expected + page_size - 1) // page_size)
                size = min(page_size, expected - (page - 1) * page_size)
                if (total != expected or returned != page or (last is not None and last != pages)
                        or not isinstance(items, list) or len(items) != size):
                    raise ValueError(f"{label} 건수 또는 페이지 불일치 ({page})")
                for identity, row in items:
                    if identity in seen:
                        raise ValueError(f"{label} 중복 ID ({page})")
                    seen.add(identity)
                    rows.append(row)
                if page == pages:
                    if not seen.issuperset(required_ids):
                        raise ValueError(f"{label}에서 검토된 기존 ID가 누락되었습니다 ({len(set(required_ids) - seen)}건)")
                    return expected, rows
                page += 1
        except ValueError:
            if attempt:
                raise
