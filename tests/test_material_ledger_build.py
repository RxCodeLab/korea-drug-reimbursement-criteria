from drug_criteria.l1.material_ledger import amendment_events, initial_events
from drug_criteria.parsing.material_full import MaterialRow


def row(code, status, date, amount, *, scheduled=False):
    return MaterialRow(
        code, status, date, scheduled, "20200801",
        dict(edition_id="full" if scheduled else "delta", attachment=1, sheet="J군", table="J군", row=8),
        3, dict(amount=amount),
    )


def test_scheduled_deletion_preserves_prior_listing_and_amount():
    code = "J1230001"
    previous = {code: [row(code, "active", "20201001", "1000", scheduled=True)]}
    following = {code: [row(code, "deleted", "20201001", None)]}
    baseline, = initial_events(previous, "20200901", set())
    assert baseline["operation"] == "baseline"
    assert baseline["patch"][0]["value"] == "1000"
    deletion, = amendment_events(previous, following, "20200901", "20201001", set())
    assert deletion["operation"] == "delete"
    assert deletion["effective_date"] == "20201001"
    assert deletion["effective_evidence"]["column"] == 12


def test_future_price_alone_does_not_backdate_listing():
    code = "J1230001"
    previous = {code: [row(code, "active", "20201001", "1000")]}
    assert not initial_events(previous, "20200901", set())


def test_missing_reader_has_controlled_error(monkeypatch, tmp_path):
    import sys

    import pytest

    from drug_criteria.parsing.material_workbook import open_workbook

    monkeypatch.setitem(sys.modules, "openpyxl", None)
    with pytest.raises(ValueError, match="requirements-audit.txt"):
        with open_workbook(tmp_path / "예시.xlsx"):
            pytest.fail("워크북 생성기가 실행됨")
