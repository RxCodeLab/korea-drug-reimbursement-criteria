from dataclasses import replace
from hashlib import sha256

from drug_criteria.parsing.material_full import field_cell, snapshot
from drug_criteria.parsing.material_fx_annex import read_price_adjustments


ISSUER = "https://www.law.go.kr"
SOURCES = (
    ("2100000192431", "2020-185", "20200827", "20200901", "75985263",
     "9cea42698058500f9083dcb234816ac81a4247ae56567c0513b98175ae9606ae"),
    ("2100000193997", "2020-212", "20200924", "20201001", "79950861",
     "7caf2ac79aa47a12bc003d7aa0adc726d0645229774ab561e0659bd3a231d276"),
)
OCTOBER_ANNEX = ("mohw-360039-2", "1675eeaf8211de5b68a62c89af13c76f9ff645e093e3a634b6aa4793684aa7fa")
OCTOBER_ANNEX_URL = "https://www.mohw.go.kr/boardDownload.es?bid=0026&list_no=360039&seq=2"
COVERED_UNTIL = "20201101"
IDENTITY = dict(regime="knhi", issuer="mohw", scheme="material", level="product", scope="national")


UNKNOWN_STATE = "해당일 확인 불가"


def event(row, operation, *, fields=(), effective=None, order=None, proofs=None, date_proof=None, uncertainties=None):
    locator = row.cell(1)
    evidence_id = f"{locator['edition_id']}:{locator['attachment']}:{locator['sheet']}:{locator['row']}"
    patch = []
    for name in fields:
        value = row.fields[name]
        proof = (proofs or {}).get(name) or field_cell(row, name)
        unit = "KRW" if name == "amount" and value not in {None, UNKNOWN_STATE} else None
        assignment = dict(name=name, value=value, unit=unit, evidence=proof)
        uncertainty = (uncertainties or {}).get(name)
        if uncertainty:
            assignment.update(value=None, uncertainty=uncertainty)
        patch.append(assignment)
    result = dict(id=f"{evidence_id}:{operation}" + (f":{effective}" if effective else ""),
                  key={**IDENTITY, "value": row.code}, operation=operation, evidence=locator, patch=patch)
    if effective:
        result.update(effective_date=effective, effective_evidence=date_proof or row.cell(12))
    if order:
        result["order"] = order
    if operation == "baseline" and row.status == "suspended":
        result["baseline_suspended"] = True
    return result


def october_prices(root):
    filename, digest = OCTOBER_ANNEX
    return read_price_adjustments(root / filename, digest, SOURCES[1][0])


def resolve_fields(row, prior, day, prices):
    values = dict(row.fields)
    proofs = {}
    explanations = {}
    dated = [price for price in prices if price.date == day]
    price = dated[0] if len(dated) == 1 else None
    if row.effective > day and prior and (row.scheduled_end or row.status == "suspended"):
        for name, value in row.fields.items():
            previous = prior.fields[name]
            if value != previous:
                values[name] = previous if row.status == "suspended" else UNKNOWN_STATE
        if price:
            values.update(amount=price.value, amount_availability="priced")
            proofs.update(amount=price.value_proof, amount_availability=price.value_proof)
        for name, value in values.items():
            if value != prior.fields[name]:
                explanations[name] = dict(previous=field_cell(prior, name), replacement=field_cell(row, name),
                                          dated_value=proofs.get(name), date_proof=price.date_proof if name in proofs else None,
                                          effective_date=day if name in proofs else None,
                                          resolution="proved" if value != UNKNOWN_STATE else "unconfirmed")
    return values, proofs, price, explanations


def initial_events(rows, day, excluded):
    return [
        event(row, "baseline", fields=row.fields)
        for code, group in sorted(rows.items()) if code not in excluded
        for row in group if row.operative_at(day)
    ]


def amendment_events(before, after, baseline_day, day, excluded, prices=None, *, audit=None):
    events = []
    prices = prices or {}
    for code, rows in sorted(after.items()):
        if code in excluded or len(rows) != 1:
            continue
        row, = rows
        prior = next(iter(before.get(code, ())), None)
        known_prior = prior and prior.operative_at(baseline_day)
        effective = row.effective
        previous = prior.fields if known_prior else {}
        if effective > day and known_prior and (row.scheduled_end or row.status == "suspended"):
            fields, proofs, price, explanations = resolve_fields(row, prior, day, prices.get(code, ()))
            changed = [name for name, value in fields.items() if value != previous[name]]
            if changed:
                uncertainties = {name: dict(kind="conflicting_values_unknown_effective_date", evaluation_from=day,
                                            prior=details["previous"], conflicting=details["replacement"])
                                 for name, details in explanations.items() if details["resolution"] == "unconfirmed"}
                events.append(event(replace(row, fields=fields), "change", fields=changed,
                                    effective=day if price else None, proofs=proofs, uncertainties=uncertainties,
                                    date_proof=price.date_proof if price else None))
            if explanations and audit is not None:
                audit.append({"code": code, "fields": explanations})
            previous = fields
        if not day <= effective < COVERED_UNTIL:
            continue
        if row.status == "deleted" or row.scheduled_end:
            if known_prior:
                operation = row.scheduled_operation if row.scheduled_end else "delete"
                events.append(event(row, operation, effective=effective))
        elif not known_prior:
            if row.status != "active":
                raise ValueError(f"종전 시행 상태를 확인할 수 없습니다 ({code}).")
            introduction = event(row, "new", fields=row.fields, effective=effective)
            introduction["replay_introduction"] = True
            listings = [candidate for candidate in (prior, row) if candidate is not None
                        and candidate.status == "active" and candidate.listed and candidate.listed <= effective]
            if listings:
                earliest = min(listings, key=lambda candidate: candidate.listed)
                introduction["first_listing"] = dict(date=earliest.listed, evidence=earliest.cell(11))
            events.append(introduction)
        else:
            changed = [field for field in row.fields if row.fields[field] != previous[field]]
            if row.status == "active" and prior.status == "suspended":
                events.append(event(row, "resume", fields=changed, effective=effective))
            elif row.status == "suspended" and prior.status == "active":
                if changed:
                    events.append(event(row, "change", fields=changed, effective=effective, order=1))
                events.append(event(row, "suspension", effective=effective, order=2 if changed else None))
            elif changed:
                events.append(event(row, "change", fields=changed, effective=effective))
    return sorted(events, key=lambda row: row.get("effective_date", day))


def edition(source, sequence, events):
    identity, notice, issued, day, file_id, digest = source
    attachments = [dict(ordinal=1, sha256=digest)]
    if source == SOURCES[1] and sequence > 1:
        attachments.append(dict(ordinal=2, sha256=OCTOBER_ANNEX[1], url=OCTOBER_ANNEX_URL))
    return dict(id=identity, notice=notice, publisher="mohw",
                url=f"{ISSUER}/LSW/admRulLsInfoP.do?admRulSeq={identity}",
                issued_date=issued, effective_date=day, kind="full" if sequence == 1 else "delta",
                sequence=sequence, parser_version="materials-law-2", attachments=attachments,
                input_sha256=sha256("".join(row["sha256"] for row in attachments).encode()).hexdigest(), events=events)


def build_ledger(root):
    snapshots = [snapshot(root / f"fl-{source[4]}", source[0], source[5]) for source in SOURCES]
    before, after = snapshots
    ambiguous = {code for rows in snapshots for code, group in rows.items()
                 if len(group) > 1 and any(row.status != "deleted" for row in group)}
    baseline_day, amendment_day = (source[3] for source in SOURCES)
    prices = october_prices(root)
    conflicts = []
    events = (
        initial_events(before, baseline_day, ambiguous),
        amendment_events(before, after, baseline_day, amendment_day, ambiguous, prices, audit=conflicts),
    )
    data = dict(schema_version=1, feed_id="mohw:admrul:28658", regime="knhi", scheme="material",
                scope="national coded material rows with positive dated evidence", covered_until=COVERED_UNTIL,
                editions=[edition(source, i, changes)
                          for i, (source, changes) in enumerate(zip(SOURCES, events, strict=True), 1)])
    return data, snapshots, ambiguous, prices, conflicts
