def replay_days(ledger, *checkpoints):
    dates = {edition.effective_date for edition in ledger.editions}
    dates.update(event.effective_date for edition in ledger.editions for event in edition.events if event.effective_date)
    return sorted(day for day in dates | set(checkpoints) if ledger.covered_from <= day < ledger.covered_until)


def window_snapshots(ledger, *checkpoints):
    return {day: {row.key.identity.value: row for row in ledger.replay(day, include_ended=True)}
            for day in replay_days(ledger, ledger.covered_from, *checkpoints)}
