from hashlib import sha256
import json
import os
from pathlib import Path

import pytest

from drug_criteria.contracts.ledger import ledger_from_json
from drug_criteria.l1.copay_exception import (
    ACTIVE, CATEGORIES, NOT_LISTED, STALE_ANNEXES, TRANSITIONS, UNKNOWN_STATE, EditionRows, Row, UnverifiedWindow,
    assemble, check_restated_rates, check_stale, check_stale_amendment, code_covers, exception_on, merge_edition,
)
from drug_criteria.parsing.copay_exception import PageText
from drug_criteria.l1.copay_exception_sources import OUTSIDE_TEXT, AnnexFile, Source
from drug_criteria.parsing.copay_exception import (
    AnnexReading, AnnexRow, annex_reading, check_listed_codes, listed_code_cell, page_text, pharmacy_terms,
    outside_text, preamble_of, registration_periods, registration_terms, table_rows, trailer_of,
)


DIGEST = "a" * 64
SEVERE = "[별표 3] 중증질환자 산정특례 대상"
RARE = "[별표 4] 희귀난치성질환자 산정특례 대상"
RARE_PREAMBLE = ("[별표4] 희귀난치성질환자 산정특례 대상 - 외래 또는 입원진료시 요양급여비용총액의 100분의 10을 "
                 "본인일부부담(별지 서식에 따라 등록(인체면역결핍바이러스질환(B20～B24)은 등록에서 제외)한 환자가 "
                 "등록일로부터 5년간 해당 상병으로 진료를 받은 경우{extra})")
TB_EXCEPTION = ". 단, 결핵(A15∼A19)은 등록일로부터 2년간 해당상병으로 진료를 받은 경우"
SEVERE_ARTICLE = ("제4조(중증질환자 산정특례 대상) 외래 또는 입원진료시 요양급여비용총액의 {rate}에 해당하는 금액을 "
                  "부담하는 대상은 별표3과 같다.")
RARE_ARTICLE = ("제5조(희귀난치성질환자 산정특례 대상) 외래 또는 입원진료시 요양급여비용총액의 100분의 10 또는 영 별표2 "
                "제2호가목의 산식에 따라 계산한 금액의 100분의 10에 해당하는 금액을 부담하는 대상은 별표4와 같다.")
CANCER = "[별지] 서식에 따라 등록한 암환자가 등록일로부터 5년간 해당 상병(C00~C97)으로 진료를 받은 경우"
STROKE = "[별첨 1]에 해당하는 상병의 뇌혈관질환자가 입원하여 해당 상병의 치료를 받은 경우 (최대 30일)"


@pytest.fixture(autouse=True)
def synthetic_outside_pin(monkeypatch):
    monkeypatch.setitem(OUTSIDE_TEXT, (DIGEST, "table-1"), "none")


def date_text(day):
    return f"{day[:4]}년 {int(day[4:6])}월 {int(day[6:])}일"


def source(identifier, notice, issued, effective):
    annexes = (AnnexFile(3, f"{identifier}3", DIGEST, "hwp", SEVERE),
               AnnexFile(4, f"{identifier}4", DIGEST, "hwp", RARE))
    return Source(identifier, notice, issued, effective, "일부개정", DIGEST, annexes)


def page(spec, severe_rate="100분의 10", supplement=None):
    articles = {"제4조": ("중증질환자 산정특례 대상", SEVERE_ARTICLE.format(rate=severe_rate)),
                "제5조": ("희귀난치성질환자 산정특례 대상", RARE_ARTICLE)}
    text = supplement or f"이 고시는 {date_text(spec.effective)}부터 시행한다."
    return PageText(DIGEST, spec.notice, spec.issued, spec.effective, spec.kind, articles, {spec.notice: (text,)})


def severe_rows(*extra):
    rows = (AnnexRow("table-1", 2, "1", "", STROKE, "", "V191", 2, 3, 2),
            AnnexRow("table-1", 3, "2", "", CANCER, "C00~C97", "V193", 2, 3, 2))
    return rows + extra


def rare_rows(*extra, dialysis="가. 인공신장투석 실시 당일 외래진료"):
    rows = (AnnexRow("table-1", 2, "1", "만성신부전증환자의 경우", dialysis, "", "V001", 2, 3, 2),
            AnnexRow("table-1", 3, "5", "아래의 상병 > 가. 결핵", "- 결핵(A15~A19)", "A15~A19", "V246", 2, 3, 2))
    return rows + extra


def edition(spec, *, severe=None, rare=None, preamble=RARE_PREAMBLE.format(extra=""), trailer="", **options):
    readings = (AnnexReading(DIGEST, 1, severe if severe is not None else severe_rows()),
                AnnexReading(DIGEST, 1, rare if rare is not None else rare_rows(), preamble, trailer))
    return merge_edition(spec, page(spec, **options), readings)


def ledger_of(*editions):
    return ledger_from_json(**assemble(editions))


def row(state, scope):
    return next(item for item in state["rows"] if item["scope"] == scope)


def test_changed_attachment_hash_fails_closed(tmp_path):
    path = tmp_path / "fl-1"
    path.write_bytes(b"changed")
    assert sha256(b"changed").hexdigest() != DIGEST
    with pytest.raises(ValueError, match="해시"):
        annex_reading(path, DIGEST)


def test_code_missing_from_parsed_rows_fails_closed():
    rows = rare_rows()
    text = "구분\n대상\n특정기호\n가. 인공신장투석\nV001\n- 결핵(A15~A19)\nV2\n46\n- 다른 질환\nV247"
    with pytest.raises(ValueError, match="특정기호가 다릅니다.*V247"):
        check_listed_codes(Path("fl-1"), text, rows, "")
    check_listed_codes(Path("fl-1"), text.replace("V247", "V001"), rows, "")
    noted = text.replace("V247", "V001") + "\n이 경우 특정기호는 V100으로 한다."
    with pytest.raises(ValueError, match="V100"):
        check_listed_codes(Path("fl-1"), noted, rows, "")
    check_listed_codes(Path("fl-1"), noted, rows, "이 경우 특정기호는 V100으로 한다.")


def test_two_values_for_one_key_in_one_edition_fail_closed():
    spec = source("e1", "2099-1", "20090521", "20090701")
    again = AnnexRow("table-1", 9, "5", "아래의 상병 > 나. 다른 묶음", "- 결핵(A15~A19)", "A15~A19", "V246", 2, 3, 2)
    with pytest.raises(ValueError, match="같은 특정기호 행이 둘 이상"):
        edition(spec, rare=rare_rows(again))


def test_unreviewed_proviso_fails_closed():
    spec = source("e1", "2099-1", "20090521", "20090701")
    text = "이 고시는 2009년 7월 1일부터 시행한다. 다만, 별표 4의 개정규정은 2010년 1월 1일부터 시행한다."
    with pytest.raises(ValueError, match="검토되지 않은 부칙 단서"):
        edition(spec, supplement=text)


def test_preamble_after_the_table_is_read_only_where_reviewed():
    title = "[별표4] 희귀난치성질환자 산정특례 대상"
    after = RARE_PREAMBLE.format(extra=TB_EXCEPTION).split("대상 ", 1)[1]
    with pytest.raises(ValueError, match="등록 요건을 찾을 수 없습니다"):
        edition(source("e1", "2099-1", "20090521", "20090701"), preamble=title)
    with pytest.raises(ValueError, match="머리말의 위치"):
        edition(source("e1", "2099-1", "20090521", "20090701"), preamble=title, trailer=after)
    with pytest.raises(ValueError, match="머리말의 위치"):
        edition(source("e1", "2015-226", "20151222", "20160101"))
    with pytest.raises(ValueError, match="표 뒤 머리말의 등록 요건이 검토본과 다릅니다"):
        edition(source("e1", "2015-226", "20151222", "20160101"), preamble=title, trailer=after)
    stated = (after.replace("바이러스질환", "바이러스병")[:-1]
              + "로 하며, 상세불명 희귀질환은 등록일로부터 1년간 해당 임상 소견으로 진료를 받은 경우)")
    reviewed = edition(source("e1", "2015-226", "20151222", "20160101"), preamble=title, trailer=stated)
    terms = dict((name, value) for name, value, _, _ in reviewed.rows[("희귀난치성질환", "희귀난치성질환")].fields)
    assert terms["registration_excluded"] == "인체면역결핍바이러스병(B20~B24)"
    lines = "[별표4] 대상\n구\n분\n대상\n특정기호\n1\n가. 투석\nV001\n - 외래 또는 입원진료시 \n- 8 -\n등록일로부터 5년간"
    cells = "구분대상특정기호1가.투석V001"
    assert preamble_of(lines, "구분") == "[별표4] 대상"
    assert trailer_of(lines, cells) == "- 외래 또는 입원진료시 등록일로부터 5년간"
    assert trailer_of(lines + "\n- 9 -", cells + "-외래또는입원진료시등록일로부터5년간") == ""


def test_supplement_must_state_the_edition_effective_date():
    spec = source("e1", "2099-1", "20090521", "20090701")
    with pytest.raises(ValueError, match="부칙의 시행일"):
        edition(spec, supplement="이 고시는 2009년 8월 1일부터 시행한다.")


def test_reviewed_proviso_defers_only_the_named_registration_term():
    first = edition(source("e1", "2099-1", "20090521", "20090701"))
    clause = ("이 고시는 발령한 날부터 시행한다. 다만, 별표 4 중 결핵(A15~A19)에 관한 개정규정은 2015년 1월 1일부터 시행한다."
              + TRANSITIONS["2014-177"][0].clause)
    second = edition(source("e2", "2014-177", "20141013", "20141013"), supplement=clause,
                     preamble=RARE_PREAMBLE.format(extra=TB_EXCEPTION),
                     rare=rare_rows(dialysis="가. 인공신장투석 실시 당일 외래진료 또는 입원진료"))
    ledger = ledger_of(first, second)
    before, after = exception_on(ledger, "20141231", code="V246"), exception_on(ledger, "20150101", code="V246")
    terms = "registration_exceptions"
    assert terms not in row(before, "희귀난치성질환|kcd:A15~A19")["category_terms"]
    assert row(after, "희귀난치성질환|kcd:A15~A19")["category_terms"][terms] == "결핵(A15~A19): 등록일부터 2년"
    dialysis = row(exception_on(ledger, "20141013", code="V001"), "희귀난치성질환|kcd:")
    assert dialysis["target"].endswith("또는 입원진료") and dialysis["notice"] == "2014-177"
    unapplied = edition(source("e2", "2014-177", "20141013", "20141013"), supplement=clause)
    with pytest.raises(ValueError, match="부칙 단서가 가리키는"):
        assemble((first, unapplied))


def test_rate_exception_for_one_code_does_not_propagate():
    first = edition(source("e1", "2099-1", "20090521", "20090701"))
    second = edition(source("e2", "2099-2", "20091120", "20091201"), severe_rate="100분의 10(등록 암환자는 100분 5)")
    third = edition(source("e3", "2099-3", "20091229", "20100101"), severe_rate="100분의 5")
    ledger = ledger_of(first, second, third)
    rates = {day: {item["code"]: item["copay_rate"]
                   for code in ("V191", "V193") for item in exception_on(ledger, day, code=code)["rows"]}
             for day in ("20091130", "20091201", "20100101")}
    assert rates == {"20091130": {"V191": "10", "V193": "10"}, "20091201": {"V191": "10", "V193": "5"},
                     "20100101": {"V191": "5", "V193": "5"}}


def test_service_date_boundaries_and_outside_coverage():
    first = edition(source("e1", "2099-1", "20090521", "20090701"))
    removed = edition(source("e2", "2099-2", "20100620", "20100701"), rare=rare_rows()[:1])
    ledger = ledger_of(first, removed)
    assert exception_on(ledger, "20090630", code="V246") == dict(state=UNKNOWN_STATE, rows=[])
    assert exception_on(ledger, ledger.covered_until, code="V246") == dict(state=UNKNOWN_STATE, rows=[])
    assert exception_on(ledger, "20090701", code="V246")["rows"][0]["valid_from"] == "20090701"
    on_last_day = exception_on(ledger, "20100630", code="V246")["rows"][0]
    assert (on_last_day["valid_to"], on_last_day["listed_codes"]) == ("20100701", "A15~A19")
    assert exception_on(ledger, "20100701", code="V246") == dict(state=NOT_LISTED, rows=[])
    assert [item["code"] for item in exception_on(ledger, "20100701", kcd="C18.2")["rows"]] == ["V193"]
    with pytest.raises(ValueError, match="상병코드 형식"):
        exception_on(ledger, "20100701", kcd="암")


def test_checkpoint_mismatch_raises():
    from drug_criteria.verify.copay_exception import checkpoint_values

    ledger = ledger_of(edition(source("e1", "2099-1", "20090521", "20090701")))
    with pytest.raises(ValueError, match="검증점"):
        checkpoint_values(ledger)


def test_build_writes_nothing_when_checks_fail(tmp_path, monkeypatch):
    import sys

    from drug_criteria.cli import copay_exception as cli

    def failing(_):
        raise ValueError("검증점 기대값과 재생값이 다릅니다")

    output = tmp_path / "ledger.json"
    monkeypatch.setattr(cli, "build_checked_ledger", failing)
    monkeypatch.setattr(sys, "argv", ["copay_exception", "build", str(tmp_path), str(output)])
    with pytest.raises(SystemExit) as stopped:
        cli.main()
    assert stopped.value.code == 1 and not output.exists()
    monkeypatch.setattr(cli, "build_checked_ledger",
                        lambda _: ({"url": "https://www.law.go.kr/x?serviceKey=secret"}, {}))
    with pytest.raises(SystemExit) as stopped:
        cli.main()
    assert stopped.value.code == 1 and not output.exists()


def test_cells_registration_terms_and_page_header():
    assert listed_code_cell("M8220/0 (D12.6)") == listed_code_cell("D12.6 (M8220/0)") == "D12.6 (M8220/0)"
    assert listed_code_cell("G73.1*") == "G73.1*"
    assert code_covers("G73.1*", "G73.1") and code_covers("D12.6 (M8220/0)", "D12.6")
    assert code_covers("C00~C97, D00~D09", "C18.2") and not code_covers("D12.6 (M8220/0)", "M82")
    with pytest.raises(ValueError, match="상병코드 칸"):
        listed_code_cell("상세불명")
    assert registration_terms(RARE_PREAMBLE.format(extra=TB_EXCEPTION)) == {
        "registration_period": "등록일부터 5년", "registration_exceptions": "결핵(A15~A19): 등록일부터 2년",
        "registration_excluded": "인체면역결핍바이러스질환(B20~B24)"}
    assert registration_terms("[별표4] 희귀질환자 산정특례 대상") == {}
    with pytest.raises(ValueError, match="등록 기간"):
        registration_terms("[별표4] 희귀질환자 산정특례 대상 - 등록한 환자가 진료를 받은 경우")
    table = dict(rows=3, cols=3, cells=[
        dict(row=row, col=col, rowSpan=1, colSpan=1, text=text)
        for row, cells in enumerate((("구분", "대상", "특정기호"), ("1", "가. 투석", "V001\nV001"),
                                     ("2", "나. 결핵(A15～A19)", "V246")))
        for col, text in enumerate(cells)])
    dialysis, tuberculosis = table_rows(table, "table-1")
    assert (dialysis.code, tuberculosis.listed_codes, tuberculosis.row) == ("V001", "A15~A19", 3)
    table["cells"][-1]["text"] = "V246 V247"
    with pytest.raises(ValueError, match="특정기호 칸"):
        table_rows(table, "table-1")
    document = ('<div>[시행 2014. 10. 13.] [보건복지부고시 제2014-177호, 2014. 10. 13., 일부개정]</div>'
                '<a name="J4-1:0"></a><p>제4조(중증질환자 산정특례 대상) 100분의 5</p>'
                '<a name="ar"></a><p>부칙 &lt;제2014-177호, 2014. 10. 13.&gt; 이 고시는 발령한 날부터 시행한다.</p>')
    parsed = page_text(document, DIGEST)
    assert (parsed.notice, parsed.issued, parsed.effective) == ("2014-177", "20141013", "20141013")
    assert list(parsed.articles) == ["제4조"] and parsed.supplements["2014-177"][0].strip().startswith("이 고시는")


PHARMACY = "[별표 6] 약국 요양급여비용총액의 본인부담률 산정특례 대상"
PHARMACY_ARTICLE = ("제6조(약국 요양급여비용총액의 본인부담률 산정특례 대상) 상급종합병원 외래진료시에는 약국 "
                    "요양급여비용총액의 100분의 50, 종합병원 외래진료시에는 약국 요양급여비용총액의 100분의 40을 "
                    "부담하는 대상은 별표6과 같다.")
PHARMACY_PREAMBLE = ("[별표 6] 약국 요양급여비용총액의 본인부담률 산정특례 대상(제6조 관련) 1. 상급종합병원 외래진료시에는 "
                     "약국 요양급여비용총액의 100분의 50, 종합병원 외래진료시에는 약국 요양급여비용총액의 100분의 40을 "
                     "본인부담하는 대상은 다음 표와 같다. 2. 제1호에도 불구하고, 다음 각 목의 어느 하나에 해당하는 경우에는 "
                     "약국 요양급여비용총액의 본인부담률 산정특례 대상에서 제외한다. 이 경우 특정기호는 V100으로 한다. "
                     "가. 특정기호가 V252인 대상 중 E11.9 상병으로 인슐린을 처방받은 경우 "
                     "나. 특정기호가 V352인 대상 중 J41 상병으로서 6세 미만의 소아인 경우")


def pharmacy_edition(preamble=PHARMACY_PREAMBLE, trailer=""):
    spec = Source("e1", "2099-1", "20090521", "20090701", "일부개정", DIGEST,
                  (AnnexFile(6, "e16", DIGEST, "hwp", PHARMACY),))
    articles = {"제6조": ("약국 요양급여비용총액의 본인부담률 산정특례 대상", PHARMACY_ARTICLE)}
    text = PageText(DIGEST, spec.notice, spec.issued, spec.effective, spec.kind, articles,
                    {spec.notice: ("이 고시는 2009년 7월 1일부터 시행한다.",)})
    rows = (AnnexRow("table-1", 2, "", "", "당뇨병", "E11.9", "V252", 1, 3, 2),
            AnnexRow("table-1", 3, "", "", "만성 기관지염", "J41.0~J41.8", "V352", 1, 3, 2))
    return merge_edition(spec, text, (AnnexReading(DIGEST, 1, rows, preamble, trailer),))


def test_pharmacy_preamble_exclusions_and_exclusion_code():
    ledger = ledger_of(pharmacy_edition())
    [excluded] = exception_on(ledger, "20090701", code="V100")["rows"]
    assert excluded["scope"] == "약국 본인부담률|exclusion" and "6세 미만의 소아" in excluded["exclusions"]
    [diabetes] = exception_on(ledger, "20090701", kcd="E11.9")["rows"]
    assert (diabetes["code"], diabetes["pharmacy_rate_tertiary_hospital"]) == ("V252", "50")
    assert "인슐린" in diabetes["category_terms"]["exclusions"]
    assert diabetes["category_terms"]["exclusion_code"] == "V100"
    with pytest.raises(ValueError, match="약국 별표 머리말"):
        pharmacy_edition(PHARMACY_PREAMBLE.replace("이 경우 특정기호는 V100으로 한다. ", ""))
    with pytest.raises(ValueError, match="부담률이 조문과 다릅니다"):
        pharmacy_edition(PHARMACY_PREAMBLE.replace("100분의 40", "100분의 30"))
    with pytest.raises(ValueError, match="해석하지 않은 내용"):
        pharmacy_edition(trailer="다. 특정기호가 V253인 대상")
    assert pharmacy_terms("[별표6] 약국 요양급여비용총액의 본인부담률 산정특례 대상 - 상급종합병원 외래진료시 100분의 50, "
                          "종합병원 외래진료시 100분의 40을 본인일부부담 - 다만, E11.2∼E11.9 상병에 해당되더라도 "
                          "인슐린을 처방받은 경우에는 산정특례 대상에서 제외") == {
        "pharmacy_rates_stated": "50, 40",
        "exclusions": "E11.2∼E11.9 상병에 해당되더라도 인슐린을 처방받은 경우에는 산정특례 대상에서 제외"}


def test_kcd_query_follows_the_code_hierarchy():
    assert code_covers("J41.0~J41.8", "J41") and code_covers("E11.2~E11.9", "E11")
    assert code_covers("C00~C97", "C97.9") and code_covers("J41.0~J41.8", "J41.80")
    assert not code_covers("J41.0~J41.8", "J41.9") and not code_covers("J41.0~J41.8", "J42")
    assert not code_covers("Q20.0~Q20.2", "Q20.3") and code_covers("A15~A19", "A17.0")


def test_unreviewed_supplement_article_fails_closed():
    spec = source("e1", "2099-1", "20090521", "20090701")
    text = ("제1조(시행일) 이 고시는 2009년 7월 1일부터 시행한다. 제2조(경과조치) 별표 4의 규정에도 불구하고 종전에 "
            "등록한 환자는 2009년 9월 30일까지 등록된 것으로 본다.")
    with pytest.raises(ValueError, match="검토되지 않은 부칙 조항"):
        edition(spec, supplement=text)
    edition(spec, supplement=text.split(" 제2조")[0])
    with pytest.raises(ValueError, match="검토되지 않은 부칙 조항"):
        edition(spec, supplement="이 고시는 2009년 7월 1일부터 시행한다. 다만, 별표 4의 개정규정은 2009년 9월 1일부터 적용한다.")


BURN_ARTICLES = ("제2조(중증화상환자산정특례재등록에관한적용례)제8조제1항의개정규정은이고시시행전에산정특례대상자로등록된"
                 "중증화상환자에대한산정특례적용이이고시시행일이후에종료되는경우에도적용한다.",
                 "제3조(중증화상환자산정특례재등록에관한특례)이고시시행전에기능및일상생활에중요한영향을주는2도이상의안면부,"
                 "수부,족부,성기및회음부화상및눈,각막등안구화상으로종전의규정에따라산정특례대상자로등록된사람으로서이고시"
                 "시행일이후에산정특례적용이종료되고그종료된날부터2년이내에별첨3의개정규정에따른수술을받는사람은제8조제1항"
                 "제1호의2의개정규정에도불구하고산정특례재등록을신청할수있다.",
                 "제4조(중증화상환자산정특례기간연장에관한경과조치)이고시시행전에종전의별표3에따라산정특례등록기간을연장하여"
                 "이고시시행당시그기간이진행중인중증화상환자에대하여는별표3의개정규정에도불구하고종전의규정에따른다.")


def test_reviewed_transitional_clauses_are_kept_with_the_codes_they_name():
    spec = source("e1", "2020-308", "20201230", "20210101")
    supplement = "제1조(시행일)이고시는2021년1월1일부터시행한다." + "".join(BURN_ARTICLES)
    ledger = ledger_of(edition(spec, supplement=supplement))
    gone = exception_on(ledger, "20210101", code="V249")
    assert gone["state"] == NOT_LISTED
    assert [note["provision"][:3] for note in gone["transitional"]] == ["제3조", "제4조"]
    assert "transitional" not in exception_on(ledger, "20210101", code="V191")["rows"][0]
    with pytest.raises(ValueError, match="검토되지 않은 부칙 조항"):
        edition(spec, supplement=supplement + "제5조(서식)종전서식을이용한다.")
    with pytest.raises(ValueError, match="검토한 부칙 조항이 판의 부칙에 없습니다"):
        edition(spec, supplement=supplement.replace(BURN_ARTICLES[2], ""))


def test_proviso_in_a_rate_article_fails_unless_reviewed():
    spec = source("e1", "2099-1", "20090521", "20090701")
    with pytest.raises(ValueError, match="부담률 조문에 검토되지 않은 단서"):
        edition(spec, severe_rate="100분의 10. 다만, 등록 암환자는 100분의 5")
    for clause in ("100분의 10(단, 등록일부터 30일 이내의 진료에 한한다)", "100분의 10. 단, 재등록 환자는 100분의 10"):
        with pytest.raises(ValueError, match="부담률 조문에 검토되지 않은 단서"):
            edition(spec, severe_rate=clause)
    with pytest.raises(ValueError, match="부담률 조문에 검토되지 않은 단서"):
        edition(spec, severe_rate="100분의 10으로 한다 단, 재등록 환자는 100분의 10")
    assert edition(spec, severe_rate="100분의 10(진단, 치료 포함)").rows


def test_period_without_a_registration_anchor_is_kept():
    target = "별표 4의2에 따라 중증난치질환자 중 인체면역결핍바이러스병(B20~B24) 환자가 5년간 해당 상병으로 가정형 호스피스를 받은 경우"
    assert registration_periods(target) == "5년 (기산일 명시 없음)"
    assert registration_periods("등록한 환자가 등록일로부터 5년간 해당 상병으로") == "등록일부터 5년"


def test_tilde_notation_change_alone_is_not_an_event():
    first = edition(source("e1", "2099-1", "20090521", "20090701"))
    wave = rare_rows()[:1] + (AnnexRow("table-1", 3, "5", "아래의 상병 > 가. 결핵", "- 결핵(A15∼A19)", "A15~A19", "V246",
                                       2, 3, 2),)
    second = edition(source("e2", "2099-2", "20100620", "20100701"), rare=wave)
    data = assemble((first, second))
    assert data["editions"][1]["events"] == []


TRACKED = Path(__file__).resolve().parents[1] / "data" / "ledgers" / "copay_exception_36368.json"


def test_events_outside_the_amending_text_fail_unless_pinned(monkeypatch):
    from drug_criteria.verify.copay_exception import UNDIRECTED_EVENTS, check_directives

    data = json.loads(TRACKED.read_text(encoding="utf-8"))
    outside = {row["notice"]: row["outside"] for row in check_directives(data) if row["outside"]}
    assert "2013-4" not in outside and outside["2021-170"] == 13
    monkeypatch.setitem(UNDIRECTED_EVENTS, "2013-4", ("pin", frozenset({("V193", "중증질환|occurrence:1")})))
    with pytest.raises(ValueError, match="개정문 대조"):
        check_directives(data)
    monkeypatch.delitem(UNDIRECTED_EVENTS, "2013-4")
    edition = next(item for item in data["editions"] if item["notice"] == "2019-29")
    edition["events"].append(dict(operation="change", key=dict(level="special_code", value="V193",
                                                                scope="중증질환|occurrence:1"),
                                  patch=[dict(name="target", value="x")]))
    with pytest.raises(ValueError, match="개정문 대조"):
        check_directives(data)


def test_tracked_ledger_replays_the_reviewed_values():
    from drug_criteria.verify.copay_exception import (
        boundary_states, check_directives, checkpoint_values, presence_checks,
    )

    data = json.loads(TRACKED.read_text(encoding="utf-8"))
    ledger = ledger_from_json(**data)
    assert len(ledger.editions) == 51
    checks = (checkpoint_values(ledger), presence_checks(ledger), boundary_states(ledger), check_directives(data))
    for results in checks:
        assert results and all(row["matches"] for row in results)
    [excluded] = exception_on(ledger, "20261201", code="V100")["rows"]
    assert all(word in excluded["exclusions"] for word in ("인슐린", "6세 미만", "J41"))
    [diabetes] = exception_on(ledger, "20261201", kcd="E11.9", category="약국 본인부담률")["rows"]
    rates = (diabetes["pharmacy_rate_tertiary_hospital"], diabetes["pharmacy_rate_general_hospital"])
    assert (diabetes["code"], rates) == ("V252", ("50", "40"))
    assert diabetes["category_terms"]["exclusions"] == excluded["exclusions"]
    assert [row["code"] for row in exception_on(ledger, "20261201", kcd="J41", category="약국 본인부담률")["rows"]] == [
        "V352"]
    burns = exception_on(ledger, "20210101", code="V249")
    assert burns["state"] == NOT_LISTED and [note["provision"][:3] for note in burns["transitional"]] == ["제3조", "제4조"]
    deemed = [note for note in exception_on(ledger, "20101031", code="V247")["rows"][0]["transitional"]]
    assert [note["until"] for note in deemed] == ["20101031"]
    assert "transitional" not in exception_on(ledger, "20101101", code="V247")["rows"][0]

def test_kcd6_revision_is_dated_by_its_own_supplement():
    ledger = ledger_from_json(**json.loads(TRACKED.read_text(encoding="utf-8")))
    edition = next(item for item in ledger.editions if item.notice == "2010-121")
    assert (edition.issued_date, edition.effective_date, edition.url) == (
        "20101224", "20110101", "https://www.mohw.go.kr/board.es?mid=a10409020000&bid=0026&act=view&list_no=320946")
    assert not next(item for item in ledger.editions if item.notice == "2013-4").events

    def severe(day, code):
        result = exception_on(ledger, day, code=code)
        [found] = [row for row in result["rows"] if row["scope"] == "중증질환|occurrence:1"]
        return result["state"], found["notice"], found["listed_codes"]

    old = {"V193": "C00~C97, D00~D09, D32~D33, D37~D48, D76.0, L41.2", "V250": "T27.1~T27.3, T28.1~T28.3"}
    new = {"V193": "C00~C97, D00~D09, D32~D33, D37~D48", "V250": "T27.0~T27.3, T28.0~T28.3"}
    for code in ("V193", "V250"):
        assert severe("20101231", code)[2] == old[code]
        for day in ("20110101", "20120601", "20130104"):
            assert severe(day, code) == (ACTIVE, "2010-121", new[code])
    state, notice, burns = severe("20120601", "V248")
    assert (state, notice) == (ACTIVE, "2010-121") and "T31.11" in burns and "T31.1~T31.9" not in burns
    assert "T31.1~T31.9" in severe("20101231", "V248")[2]
    assert {row["code"] for row in exception_on(ledger, "20101231", kcd="D76.0")["rows"]} == {"V027", "V193", "V194"}
    assert not exception_on(ledger, "20120601", kcd="D76.0")["rows"]


def test_unverified_window_returns_unknown_for_its_keys_only():
    ledger = ledger_from_json(**json.loads(TRACKED.read_text(encoding="utf-8")))
    windows = {("V193", "중증질환|occurrence:1"): UnverifiedWindow("20111001", "20130104", "변경 시점 미확인")}
    inside = exception_on(ledger, "20120601", code="V193", windows=windows)
    assert inside["state"] == UNKNOWN_STATE and not inside["rows"]
    assert inside["unverified"] == [dict(code="V193", scope="중증질환|occurrence:1", unverified_from="20111001",
                                         unverified_until="20130104", reason="변경 시점 미확인")]
    assert exception_on(ledger, "20120601", kcd="C50.9", windows=windows)["state"] == UNKNOWN_STATE
    assert exception_on(ledger, "20120601", kcd="G35", windows=windows)["state"] == ACTIVE
    assert exception_on(ledger, "20120601", code="V191", windows=windows)["state"] == ACTIVE
    assert exception_on(ledger, "20110930", code="V193", windows=windows)["state"] == ACTIVE
    assert exception_on(ledger, "20130104", code="V193", windows=windows)["state"] == ACTIVE


def test_stale_annex_tables_must_equal_the_reviewed_older_edition():
    def stub(notice, rows, stale=None):
        return EditionRows(source(notice, notice, "20100101", "20100101"), None, rows, (), (), frozenset(), stale)

    def code_row(name, target):
        return Row(name, None, "V193", f"{name}|occurrence:1", None, None, (("target", target, None, None),))

    older = stub("2010-46", {("V193", "중증질환|occurrence:1"): code_row("중증질환", "암")})
    kept = {("V193", "중증질환|occurrence:1"): code_row("중증질환", "암")}
    check_stale((older, stub("2011-86", {}, kept)))
    changed = {("V193", "중증질환|occurrence:1"): code_row("중증질환", "암 (개정)")}
    with pytest.raises(ValueError, match="옛 문구로 검토한 별표"):
        check_stale((older, stub("2011-86", {}, changed)))


def test_rate_carried_into_an_annex_only_notice_must_be_restated_in_its_preamble():
    severe = CATEGORIES["중증질환자산정특례대상"]
    rate = ((None, (("copay_rate", "5", "percent", None),)),)
    stated = AnnexReading(DIGEST, 1, (), "[별표3] 중증질환자 산정특례 대상 - 요양급여비용총액의 100분의 5 본인일부부담")
    check_restated_rates(source("x", "2010-121", "20101224", "20110101"), severe, stated, rate)
    for preamble in ("[별표3] 중증질환자 산정특례 대상", "[별표3] 중증질환자 산정특례 대상 - 100분의 10 본인일부부담"):
        with pytest.raises(ValueError, match="이어받은 조문"):
            check_restated_rates(source("x", "2010-121", "20101224", "20110101"), severe,
                                 AnnexReading(DIGEST, 1, (), preamble), rate)


def test_text_outside_the_code_table_is_pinned_per_file():
    head = "[별표4] 희귀난치성질환자 산정특례 대상\n- 등록일로부터 5년간 해당 상병으로 진료를 받은 경우\n"
    table = "구분\n대상\n특정기호\n1\n가. 투석 외래진료를 받은 경우\nV001\n2\n- 주로 단신과 관련된 선천기형 증후군 \nV158\n(Q87.1)"
    cells = "구분대상특정기호1가.투석외래진료를받은경우V0012-주로단신과관련된선천기형증후군(Q87.1)V158"
    assert outside_text(head + table, "구분", cells, cells) == head.strip() + "\n<표 10줄>"
    repeated = outside_text(head + table + "\n- 주로 단신과 관련된 선천기형 증후군", "구분", cells, cells)
    assert repeated.endswith("<표 11줄>")
    note = "\n※ 다음 상병은 2015년 7월 1일부터 등록에서 제외한다.\n- 주로 단신과 관련된 선천기형 증후군 (Q87.1)"
    assert trailer_of(head + table + note, cells) == ""
    with pytest.raises(ValueError, match="머리말로 읽지 않은 문장"):
        outside_text(head + table + note, "구분", cells, cells)
    annex = table + "\n[별첨 1] 뇌혈관질환\n상병명\n뇌출혈"
    every = cells + "상병명뇌출혈"
    assert outside_text(head + annex, "구분", cells, every).endswith("[별첨 1] 뇌혈관질환\n상병명\n뇌출혈")
    with pytest.raises(ValueError, match="머리말로 읽지 않은 문장"):
        outside_text(head + annex.replace("\n[별첨 1]", "\n※ 위 대상 중 일부는 제외한다.\n[별첨 1]"), "구분", cells, every)


def test_unpinned_or_changed_outside_text_fails_the_build(monkeypatch):
    spec = source("e1", "2099-1", "20090521", "20090701")
    monkeypatch.delitem(OUTSIDE_TEXT, (DIGEST, "table-1"))
    with pytest.raises(ValueError, match="표 밖 문장을 검토하지 않은"):
        edition(spec)
    monkeypatch.setitem(OUTSIDE_TEXT, (DIGEST, "table-1"), sha256(b"x").hexdigest())
    with pytest.raises(ValueError, match="표 밖 문장이 검토본과 다릅니다"):
        edition(spec)


def test_2015_39_registration_exclusion_is_kept():
    ledger = ledger_from_json(**json.loads(TRACKED.read_text(encoding="utf-8")))
    edition = next(item for item in ledger.editions if item.notice == "2015-39")
    [segment] = [segment for segment in ledger.replay(edition.effective_date)
                 if segment.key.identity.scope == "희귀난치성질환" and segment.key.identity.level == "category"]
    terms = {field.name: field.value for field in segment.assignments}
    assert terms["registration_excluded"] == "인체면역결핍바이러스질환(B20~B24)"
    assert terms["registration_exceptions"] == "결핵(A15~A19): 등록일부터 2년"


def test_line_wraps_inside_words_are_joined_in_stored_text():
    text = ("[별표 6]\n약국 대상\n\n2. 다음 각 목의 경우 \n약국 요양급여비\n용총액의 산정특례 대상에서 제외한다.\n"
            "  가. 인슐\n린과 경구용\n구분\n대상\n특정기호\n1")
    assert preamble_of(text, "구분") == (
        "[별표 6] 약국 대상 2. 다음 각 목의 경우 약국 요양급여비용총액의 산정특례 대상에서 제외한다. 가. 인슐린과 경구용")
    assert trailer_of("구분\nV001\n- 등록일로부터 5년\n간 해당 상병", "구분V001") == "- 등록일로부터 5년간 해당 상병"


def test_registration_exclusion_in_other_wording_fails_closed():
    stated = "[별표4] 대상 - 등록일로부터 5년간 해당 상병으로 진료를 받은 경우. 단, 인체면역결핍바이러스병(B20~B24)은 등록에서 제외"
    assert registration_terms(stated)["registration_excluded"] == "인체면역결핍바이러스병(B20~B24)"
    for wording in ("산정특례 등록 대상이 아니다", "등록 대상이 아님", "등록하지 않음", "적용하지 아니함", "등록 불가"):
        other = f"[별표4] 대상 - 등록일로부터 5년간 해당 상병으로 진료를 받은 경우. 단, 인체면역결핍바이러스병(B20~B24)은 {wording}"
        with pytest.raises(ValueError, match="등록 요건을 모두 해석하지 못했습니다"):
            registration_terms(other)


def test_pharmacy_exclusion_items_must_parse_when_v100_is_set():
    assert pharmacy_edition().rows
    for old, new in (("가. ", "1. "), ("가. ", "가) ")):
        relabelled = PHARMACY_PREAMBLE.replace(old, new).replace("나. ", new.replace("1", "2").replace("가", "나"))
        with pytest.raises(ValueError, match="제외 항목을 목별로 나눌 수 없습니다"):
            pharmacy_edition(relabelled)


def test_pharmacy_exclusion_answers_a_code_and_kcd_query():
    ledger = ledger_from_json(**json.loads(TRACKED.read_text(encoding="utf-8")))
    cases = (("E11.9", ACTIVE), ("E78.0", NOT_LISTED), ("J41.0", ACTIVE), ("H60.0", ACTIVE), ("A09.0", NOT_LISTED))
    for kcd, state in cases:
        result = exception_on(ledger, "20261201", code="V100", kcd=kcd)
        assert result["state"] == state
        assert [row["scope"] for row in result["rows"]] == (["약국 본인부담률|exclusion"] if state == ACTIVE else [])
    assert exception_on(ledger, "20181031", code="V100", kcd="E11.9")["state"] == NOT_LISTED


def test_transitional_terms_end_with_a_dated_delete():
    data = json.loads(TRACKED.read_text(encoding="utf-8"))
    ledger = ledger_from_json(**data)

    def live(day):
        return sorted(segment.key.identity.scope for segment in ledger.replay(day)
                      if segment.key.identity.level == "transitional")

    assert live("20090930") == ["희귀난치성질환|부칙:2009-89:제3조"]
    assert live("20101031") == ["가정간호|부칙:2010-46:제2조", "중증질환|부칙:2010-46:제2조"]
    assert live("20091001") == live("20101101") == []
    assert live("20261201") == ["가정형 호스피스|부칙:2022-136:제2조", "중증질환|부칙:2020-308:제3조",
                                "중증질환|부칙:2020-308:제4조"]
    ended = {(edition["notice"], event["key"]["scope"], event.get("effective_date"))
             for edition in data["editions"] for event in edition["events"] if event["id"].endswith(":expire")}
    [expired] = [event for edition in data["editions"] if edition["notice"] == "2009-184"
                 for event in edition["events"] if event["id"].endswith(":expire")]
    origin = next(item for item in data["editions"] if item["notice"] == "2009-89")
    page = next(item for item in origin["attachments"] if item["ordinal"] == 200)
    host = next(item for item in data["editions"] if item["notice"] == "2009-184")
    assert dict(ordinal=2, sha256=page["sha256"], url=page["url"]) in host["attachments"]
    assert (expired["evidence"]["attachment"], expired["evidence"]["sha256"], expired["evidence"]["table"]) == (
        2, page["sha256"], "supplement:2009-89")
    assert ended == {("2009-184", "희귀난치성질환|부칙:2009-89:제3조", None),
                     ("2010-46", "가정간호|부칙:2010-46:제2조", "20101101"),
                     ("2010-46", "중증질환|부칙:2010-46:제2조", "20101101")}


def test_stale_tables_rest_on_the_pinned_amendment_text():
    from drug_criteria.l1.copay_exception_sources import DIRECTIVES

    stale = STALE_ANNEXES["2011-86"]
    directive = DIRECTIVES["2011-86"]
    assert (directive.file_id, directive.sha256, directive.kind) == ("mohw-321105-1", stale.sha256, "amendment")
    assert stale.url == "https://www.mohw.go.kr/boardDownload.es?bid=0026&list_no=321105&seq=1"
    data = json.loads(TRACKED.read_text(encoding="utf-8"))
    edition = next(item for item in data["editions"] if item["notice"] == "2011-86")
    assert dict(ordinal=1, sha256=stale.sha256, url=stale.url) in edition["attachments"]
    spec = source("e1", "2011-86", "20110803", "20111001")
    annexes = [(annex, None, CATEGORIES[name]) for annex, name in
               zip(spec.annexes, ("중증질환자산정특례대상", "희귀난치성질환자산정특례대상"))]
    text = ("보건복지부 고시 제2011 - 86호 국민건강보험법시행령 제22조 제1항 [별표2] 제1호 다목 3)에 따라 개정한다. "
            "기준 일부를 다음과 같이 개정한다. 제6조를 신설한다. 질병은 별표5와 같다. 부칙 이 고시는 2011년 10월 1일부터 시행한다.")
    check_stale_amendment(spec, stale, text, annexes)
    with pytest.raises(ValueError, match="옛 문구로 검토한 별표를 고칩니다"):
        check_stale_amendment(spec, stale, text.replace("별표5와 같다", "별표4와 같다"), annexes)
    with pytest.raises(ValueError, match="근거 개정문을 읽지 않았습니다"):
        check_stale_amendment(spec, stale, None, annexes)


ORIGINALS = os.environ.get("COPAY_EXCEPTION_ORIGINALS")


@pytest.mark.skipif(not ORIGINALS, reason="COPAY_EXCEPTION_ORIGINALS가 없어 원문 검증을 건너뜁니다.")
def test_official_originals_replay():
    from drug_criteria.verify.copay_exception import build_checked_ledger

    data, report = build_checked_ledger(Path(ORIGINALS))
    assert len(data["editions"]) == 51
    stale = {row["notice"]: row["explained_differences"] for row in report["editions"]}["2011-86"]
    assert stale == {"stale_table": 158}
    assert all(row["matches"] for row in report["checkpoints"]) and len(report["checkpoints"]) >= 15
    assert all(row["matches"] for row in report["presence"] + report["boundaries"])
    assert (report["covered_from"], report["covered_until"]) == ("20090701", "20261209")
    assert [row["notice"] for row in report["provisos"]] == ["2014-177", "2015-197", "2016-219", "2017-94"]
