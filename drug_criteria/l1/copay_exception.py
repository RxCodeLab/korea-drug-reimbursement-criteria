from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import date, timedelta
from hashlib import sha256
import re

from drug_criteria.l1.copay_exception_sources import DIRECTIVES, OUTSIDE_TEXT, PAGE_ORDINAL, SOURCES, BoardSource
from drug_criteria.parsing.copay_exception import (
    PARSER_VERSION, SPECIAL_CODE, annex_reading, board_reading, compact, kcd_codes, label_free, notice_text,
    page_reading, pharmacy_terms, provisos, rates, registration_periods, registration_terms, spaced,
)


FEED_ID = "mohw:admrul:36368"
REGIME = "knhi"
SCHEME = "copay_exception"
LEVEL = "special_code"
CATEGORY_LEVEL = "category"
TRANSITIONAL_LEVEL = "transitional"
UNIT = "percent"
UNKNOWN_STATE = "해당일 확인 불가"
NOT_LISTED = "고시 별표에 없음"
ACTIVE = "시행 중"
CHECKED_THROUGH = "20261208"
COVERED_UNTIL = "20261209"
TEXT, LIST = "text", "list"
SINGLE, BASIS, EXCLUDED, PHARMACY = "single", "basis", "excluded", "pharmacy"
ANNEX_ROWS, OUTSIDE_ANNEX = "annex_rows", "outside_annex"
KEY_PUNCTUATION = str.maketrans({"∙": "·", "・": "·", "•": "·", "〔": "[", "〕": "]", "～": "~", "∼": "~", "〜": "~",
                                  "∽": "~"})
PHARMACY_RATES = re.compile(r"상급종합병원외래진료시에?는?약국요양급여비용총액의100분의(\d+),?종합병원외래진료시에?는?"
                            r"약국요양급여비용총액의100분의(\d+)")
EFFECTIVE = re.compile(r"이고시는(\d{4})년(\d{1,2})월(\d{1,2})일부터시행")
ON_ISSUE = re.compile(r"이고시는(?:\d{4}년)?발령한\s*날\s*부터시행")
PROVISO_MARK = re.compile(r"다만|(?<![가-힣])단\s*,")
MAIN_SENTENCE = re.compile(r"(?:제1조\(시행일\))?이고시는(?:\d{4}년)?(?:\d{4}년\d{1,2}월\d{1,2}일|발령한날)부터시행한다\.")
LISTED_EFFECTIVE = re.compile(r"(\d{4})년(\d{1,2})월(\d{1,2})일")


@dataclass(frozen=True)
class Category:
    name: str
    form: str
    article: str
    rule: str


CATEGORIES = {
    "외래진료시산정특례대상": Category("외래", TEXT, r"외래진료시산정특례대상", SINGLE),
    "가정간호산정특례대상": Category("가정간호", TEXT, r"가정간호산정특례대상", BASIS),
    "가정형호스피스산정특례대상": Category("가정형 호스피스", TEXT, r"가정형호스피스.*산정특례대상", BASIS),
    "중증질환자산정특례대상": Category("중증질환", TEXT, r"중증질환자산정특례대상", SINGLE),
    "희귀난치성질환자산정특례대상": Category("희귀난치성질환", LIST, r"희귀.*산정특례대상", SINGLE),
    "희귀질환자산정특례대상": Category("희귀질환", LIST, r"희귀.*산정특례대상", SINGLE),
    "중증난치질환자산정특례대상": Category("중증난치질환", LIST, r"희귀.*산정특례대상", SINGLE),
    "시행령별표2제3호가목3)에따른결핵질환의적용범위": Category("결핵", TEXT, r".*결핵.*산정특례대상", EXCLUDED),
    "약국요양급여비용총액의본인부담률산정특례대상": Category(
        "약국 본인부담률", LIST, r"약국요양급여비용총액의본인부담률산정특례대상", PHARMACY),
}
TITLE_ALIASES = {("2011-86", "[별표3]"): ("중증질환자산정특례대상", frozenset({"V193", "V191", "V192"}))}
RATE_EXCEPTIONS = {"(등록암환자는100분5)": ("5", "등록한암환자")}
DELETED_TITLE = "삭제"
TUBERCULOSIS_SECTIONS = {"": "결핵", "결핵질환": "결핵", "잠복결핵감염": "잠복결핵"}


@dataclass(frozen=True)
class Proviso:
    clause: str
    kind: str
    effective: str | None = None
    category: str | None = None
    level: str | None = None
    fields: frozenset = frozenset()
    section: str | None = None
    care_group: str | None = None


PROVISOS = {
    "2014-177": (Proviso("다만,별표4중결핵(A15~A19)에관한개정규정은2015년1월1일부터시행한다.", ANNEX_ROWS, "20150101",
                         "희귀난치성질환", CATEGORY_LEVEL, frozenset({"registration_exceptions"})),),
    "2015-197": (Proviso("다만,별표4의구분제5호니목의개정규정은2015년12월1일부터,제9조및제10조의개정규정은2016년1월1일부터"
                         "시행한다.", ANNEX_ROWS, "20151201", "희귀난치성질환", LEVEL, section="5",
                         care_group="니.순환기계통의선천기형"),),
    "2016-219": (Proviso("이고시는다음각호의구분에의한날부터시행한다.1.제9조제3호의개정규정:2017년1월1일2.별첨2의개정규정:"
                         "2016년12월1일", OUTSIDE_ANNEX),),
    "2017-94": (Proviso("다만,제7조제4항의개정규정과별지는2017년7월1일부터시행한다.", OUTSIDE_ANNEX),),
}


@dataclass(frozen=True)
class OmittedAnnex:
    category: str
    ordinal: int
    file_id: str
    sha256: str
    amends: str
    reason: str

    @property
    def filename(self):
        return f"fl-{self.file_id}"

    @property
    def url(self):
        return f"https://www.law.go.kr/LSW/flDownload.do?flSeq={self.file_id}"


OMITTED_ANNEXES = {
    "2020-24": OmittedAnnex("약국 본인부담률", 1, "57117437",
                            "2d0131334f9d7302a2edaea72e44152f49d3add8de6471df584315a6f6aefc28",
                            "일부를다음과같이개정한다.[별첨2]를다음과같이한다.",
                            "법제처 판에 별표 6이 없으나 개정문은 별첨 2만 고친다"),
}


RARE_TERMS_AFTER_TABLE = {"registration_period": "등록일부터 5년",
                          "registration_exceptions": "상세불명희귀질환: 등록일부터 1년"}
PREAMBLE_AFTER_TABLE = {("2015-226", "희귀난치성질환"): {
    "registration_period": "등록일부터 5년",
    "registration_exceptions": "결핵(A15~A19): 등록일부터 2년; 상세불명희귀질환: 등록일부터 1년",
    "registration_excluded": "인체면역결핍바이러스병(B20~B24)"}} | {
    (notice, "희귀질환"): RARE_TERMS_AFTER_TABLE for notice in (
        "2019-281", "2020-24", "2020-111", "2020-138", "2020-176", "2020-188", "2020-201", "2020-203", "2020-229",
        "2020-256")}
REVIEWED_RATE_PROVISOS = frozenset()
BORROWED_ORDINAL = 2


@dataclass(frozen=True)
class StaleAnnexes:
    categories: frozenset
    matches: str
    reason: str
    ordinal: int
    list_no: str
    seq: int
    sha256: str

    @property
    def file_id(self):
        return f"mohw-{self.list_no}-{self.seq}"

    @property
    def filename(self):
        return self.file_id

    @property
    def url(self):
        return f"https://www.mohw.go.kr/boardDownload.es?bid=0026&list_no={self.list_no}&seq={self.seq}"


STALE_ANNEXES = {
    "2011-86": StaleAnnexes(frozenset({"외래", "가정간호", "중증질환", "희귀난치성질환"}), "2010-46",
                            "2011-86 개정문은 제5조·제6조와 별표5만 고친다; 법제처 판의 별표1~4는 2010-121(20110101 시행) "
                            "이전의 2010-46 문구 그대로다", 1, "321105", 1,
                            "6950c7444970317002f1f11563768bbc53d29f05cd03272f33b9f48be6b62da7"),
}
STATUTE_ANNEX = re.compile(r"(?:법|시행령|규칙)(?:제\d+조)?(?:제\d+항)?\[?별표\d+\]?")


@dataclass(frozen=True)
class UnverifiedWindow:
    start: str
    end: str
    reason: str


UNVERIFIED_WINDOWS = {}
APPLICATION, TERM = "application", "term"


@dataclass(frozen=True)
class Transition:
    clause: str
    kind: str
    categories: tuple = ()
    applies_to: str = ""
    until: str | None = None

    @property
    def article(self):
        return re.match(r"제\d+조", self.clause)[0]


SERVICE_DATE_RULE = "이고시의개정규정은이고시시행일이속하는날이후에실시되는요양급여부터적용한다."
TRANSITIONS = {
    **{notice: (Transition(f"제2조(본인일부부담{gap}산정특례적용례){SERVICE_DATE_RULE}", APPLICATION),)
       for notice, gap in (("2009-89", ""), ("2009-184", ""), ("2009-208", ""), ("2009-239", ""), ("2010-121", ""))},
}
TRANSITIONS["2009-89"] += (Transition(
    "제3조(희귀난치성질환자등록에관한경과조치)별표4의규정에불구하고이고시시행이후등록되지않은희귀난치성질환자는"
    "2009년9월30일까지는개정규정에의해등록된것으로본다.", TERM, ("희귀난치성질환",), until="20090930"),)
TRANSITIONS.update({
    "2010-46": (Transition(
        "제2조(중증화상환자등록에관한경과조치)별표2및별표3의규정에도불구하고이고시시행이후등록되지않은중증화상환자는"
        "2010년10월31일까지는개정규정에의해등록된것으로본다.", TERM, ("가정간호", "중증질환"),
        "V247, V248, V249, V250, V251", "20101031"),),
    "2014-8": (Transition("제2조(산정특례변경에따른적용례)별표4및별첨2의개정규정은이고시시행후최초로실시하는요양급여부터"
                          "적용한다.", APPLICATION),),
    "2014-177": (Transition("제2조(산정특례재등록에관한적용례)제8조제1항제1호의개정규정은이고시시행전에재등록대상이된자에"
                            "대하여도적용하고,같은항제2호의개정에의한산정특례적용은2015년1월1월이후최초로실시하는"
                            "요양급여부터한다.", OUTSIDE_ANNEX),),
    "2018-255": (Transition("제2조(서식이용에관한경과조치)암,결핵또는중증화상에대한산정특례적용신청은부칙제1조의"
                            "개정규정에도불구하고2019년2월28일까지종전서식을이용한다.", OUTSIDE_ANNEX),),
    "2020-308": (
        Transition("제2조(중증화상환자산정특례재등록에관한적용례)제8조제1항의개정규정은이고시시행전에산정특례대상자로"
                   "등록된중증화상환자에대한산정특례적용이이고시시행일이후에종료되는경우에도적용한다.", OUTSIDE_ANNEX),
        Transition("제3조(중증화상환자산정특례재등록에관한특례)이고시시행전에기능및일상생활에중요한영향을주는2도이상의"
                   "안면부,수부,족부,성기및회음부화상및눈,각막등안구화상으로종전의규정에따라산정특례대상자로등록된"
                   "사람으로서이고시시행일이후에산정특례적용이종료되고그종료된날부터2년이내에별첨3의개정규정에따른"
                   "수술을받는사람은제8조제1항제1호의2의개정규정에도불구하고산정특례재등록을신청할수있다.", TERM,
                   ("중증질환",), "V249"),
        Transition("제4조(중증화상환자산정특례기간연장에관한경과조치)이고시시행전에종전의별표3에따라산정특례등록기간을"
                   "연장하여이고시시행당시그기간이진행중인중증화상환자에대하여는별표3의개정규정에도불구하고종전의"
                   "규정에따른다.", TERM, ("중증질환",), "V247, V248, V249, V250"),
    ),
    "2022-136": (Transition("제2조(가정형호스피스산정특례대상에관한적용례)이고시는연명의료결정법시행규칙(2022.4.14."
                            "보건복지부령제880호로개정된것을말한다)에따라4월14일이후호스피스대상환자가된자에대하여도"
                            "적용한다.", TERM, ("가정형 호스피스",)),),
})


@dataclass(frozen=True)
class Row:
    category: str
    kind: Category
    code: str
    scope: str
    annex: object
    item: object
    fields: tuple
    level: str = LEVEL


@dataclass(frozen=True)
class EditionRows:
    source: object
    page: object
    rows: dict
    annexes: tuple
    provisos: tuple
    carried: frozenset = frozenset()
    stale: dict = None


def key_text(text):
    return compact(text).translate(KEY_PUNCTUATION)


def title_key(source, title):
    stripped = re.sub(r"^\[별표[^\]]*\]\s*", "", title)
    flat = re.sub(r"\(제\d+(?:조|호)(?:의\d+)?관련\)$", "", compact(stripped))
    return flat


def category_of(source, annex, reading):
    flat = title_key(source, annex.title)
    if flat == DELETED_TITLE:
        if reading.tables:
            raise ValueError(f"삭제된 별표에 특정기호 표가 있습니다 ({source.notice}:{annex.position}).")
        return None
    alias = TITLE_ALIASES.get((source.notice, flat))
    if alias is not None:
        flat, required = alias
        if not required <= {row.code for row in reading.rows}:
            raise ValueError(f"별표 제목 대응을 표 내용으로 확인할 수 없습니다 ({source.notice}:{annex.position}).")
    category = CATEGORIES.get(flat)
    if category is None:
        raise ValueError(f"알 수 없는 별표 제목입니다 ({source.notice}: {annex.title}).")
    if reading.tables != 1:
        raise ValueError(f"특정기호 표를 찾을 수 없습니다 ({source.notice}:{annex.position}).")
    return category


def page_locator(source, number):
    return dict(edition_id=source.id, attachment=PAGE_ORDINAL, sha256=source.page_sha256, table=f"article:{number}",
                row=1)


def supplement_locator(source):
    return dict(edition_id=source.id, attachment=PAGE_ORDINAL, sha256=source.page_sha256,
                table=f"supplement:{source.notice}", row=1)


def preamble_locator(source, annex):
    return dict(edition_id=source.id, attachment=annex.ordinal, sha256=annex.sha256, table="preamble", row=1)


def row_locator(source, annex, item, column):
    return dict(edition_id=source.id, attachment=annex.ordinal, sha256=annex.sha256, table=item.table, row=item.row,
                column=column)


def article_for(source, page, category):
    found = [(number, text) for number, (heading, text) in page.articles.items()
             if re.fullmatch(category.article, compact(heading))]
    if len(found) != 1:
        raise ValueError(f"부담률 조문을 하나로 특정할 수 없습니다 ({source.notice}: {category.name}).")
    return found[0]


def rate_fields(source, page, category, annex=None):
    number, text = article_for(source, page, category)
    evidence = page_locator(source, number) if annex is None else preamble_locator(source, annex)
    flat = compact(text)
    proviso = PROVISO_MARK.search(flat) or PROVISO_MARK.search(spaced(text))
    if proviso and (source.notice, number) not in REVIEWED_RATE_PROVISOS and category.rule != BASIS:
        raise ValueError(f"부담률 조문에 검토되지 않은 단서가 있습니다 ({source.notice}:{number}).")
    if category.rule == SINGLE:
        main = compact(text.split("다만")[0])
        exceptions = []
        for clause, (rate, marker) in RATE_EXCEPTIONS.items():
            if clause in main:
                main = main.replace(clause, "")
                exceptions.append((marker, (("copay_rate", rate, UNIT, evidence),)))
        found = rates(main)
        if len(found) != 1:
            raise ValueError(f"부담률이 하나로 정해지지 않습니다 ({source.notice}:{number}: {found}).")
        return tuple(exceptions) + ((None, (("copay_rate", found[0], UNIT, evidence),)),)
    if category.rule == BASIS:
        return ((None, (("copay_basis", spaced(text), None, evidence),)),)
    if category.rule == EXCLUDED:
        if "본인부담의제외" not in flat or rates(flat):
            raise ValueError(f"결핵 산정특례 조문이 본인부담 제외로 확인되지 않습니다 ({source.notice}:{number}).")
        return ((None, (("copay_rate", "0", UNIT, evidence),)),)
    match = PHARMACY_RATES.search(flat)
    if match is None or len(rates(flat)) != 2:
        raise ValueError(f"약국 본인부담률 조문을 해석할 수 없습니다 ({source.notice}:{number}).")
    return ((None, (("pharmacy_rate_tertiary_hospital", match[1], UNIT, evidence),
                    ("pharmacy_rate_general_hospital", match[2], UNIT, evidence))),)


def row_category(source, category, item):
    if category.name != "결핵":
        return category.name
    name = TUBERCULOSIS_SECTIONS.get(compact(item.section))
    if name is None:
        raise ValueError(f"결핵 별표의 구분을 알 수 없습니다 ({source.notice}: {item.section}).")
    return name


def row_fields(source, annex, item, rate):
    target = row_locator(source, annex, item, item.target_column)
    fields = [("target", item.target, None, target)]
    if item.listed_codes:
        fields.append(("listed_codes", item.listed_codes, None, row_locator(source, annex, item, item.listed_column)))
    if item.group:
        fields.append(("care_group", item.group, None, target))
    period = registration_periods(f"{item.group} {item.target}")
    if period:
        fields.append(("registration_period", period, None, target))
    flat = compact(item.target)
    return tuple(fields) + next(found for marker, found in rate if marker is None or marker in flat)


def check_supplement(source, page):
    texts = page.supplements.get(source.notice)
    if not texts or len(texts) != 1:
        raise ValueError(f"해당 판의 부칙을 하나로 특정할 수 없습니다 ({source.notice}).")
    flat = compact(texts[0])
    stated = {f"{year}{int(month):02d}{int(day):02d}" for year, month, day in EFFECTIVE.findall(flat)}
    if ON_ISSUE.search(flat):
        stated.add(source.issued)
    reviewed = PROVISOS.get(source.notice, ())
    if any(item.clause.startswith("이고시는다음각호") for item in reviewed):
        stated.update(f"{year}{int(month):02d}{int(day):02d}" for year, month, day in LISTED_EFFECTIVE.findall(flat))
    if source.effective not in stated:
        raise ValueError(f"부칙의 시행일이 판 시행일과 다릅니다 ({source.notice}: {sorted(stated)}).")
    found = provisos(texts[0])
    if found != tuple(item.clause for item in reviewed):
        raise ValueError(f"검토되지 않은 부칙 단서가 있습니다 ({source.notice}: {found}).")
    for item in reviewed:
        if item.kind == OUTSIDE_ANNEX and "별표" in item.clause:
            raise ValueError(f"별표를 고치는 부칙 단서는 행 범위를 정해야 합니다 ({source.notice}).")
    rest = MAIN_SENTENCE.sub("", flat, count=1)
    for clause in [item.clause for item in reviewed] + [item.clause for item in TRANSITIONS.get(source.notice, ())]:
        if clause not in rest:
            raise ValueError(f"검토한 부칙 조항이 판의 부칙에 없습니다 ({source.notice}: {clause[:30]}).")
        rest = rest.replace(clause, "", 1)
    if rest:
        raise ValueError(f"검토되지 않은 부칙 조항이 있습니다 ({source.notice}: {rest[:60]}).")
    return reviewed


def check_omission(source, omission, text):
    flat = compact(text)
    if omission.amends not in flat or re.search(r"별표\d", flat.split("부칙")[0].split("일부를다음과같이개정한다")[-1]):
        raise ValueError(f"별표가 빠진 판의 개정문이 검토 내용과 다릅니다 ({source.notice}).")


def merge_edition(source, page, readings, omission_text=None, rates_from=None, stale_text=None):
    if (page.notice, page.issued, page.effective) != (source.notice, source.issued, source.effective):
        raise ValueError(f"법령 본문의 판 정보가 검토본과 다릅니다 ({source.notice}).")
    reviewed = check_supplement(source, page)
    rows = {}
    annexes = []
    for annex, reading in zip(source.annexes, readings, strict=True):
        category = category_of(source, annex, reading)
        annexes.append((annex, reading, category))
        if category is None:
            continue
        check_outside(source, annex, reading)
        if rates_from is None:
            rate = rate_fields(source, page, category)
        else:
            rate = rate_fields(source, rates_from, category, annex)
            check_restated_rates(source, category, reading, rate)
        terms = category_terms(source, category, reading, rate)
        if terms:
            evidence = preamble_locator(source, annex)
            fields = tuple((name, value, None, evidence) for name, value in terms.items())
            rows[(category.name, category.name)] = Row(category.name, category, category.name, category.name,
                                                       annex, None, fields, CATEGORY_LEVEL)
        seen = {}
        pairs = Counter((row_category(source, category, item), item.code, item.listed_codes) for item in reading.rows)
        for item in reading.rows:
            name = row_category(source, category, item)
            if category.form == TEXT:
                seen[(name, item.code)] = seen.get((name, item.code), 0) + 1
                scope = f"{name}|occurrence:{seen[(name, item.code)]}"
            elif pairs[(name, item.code, item.listed_codes)] == 1:
                scope = f"{name}|kcd:{item.listed_codes}"
            else:
                scope = f"{name}|kcd:{item.listed_codes}|name:{key_text(label_free(item.target))}"
            if (item.code, scope) in rows:
                raise ValueError(f"한 판에 같은 특정기호 행이 둘 이상입니다 ({source.notice}: {item.code} {scope}).")
            rows[(item.code, scope)] = Row(name, category, item.code, scope, annex, item,
                                           row_fields(source, annex, item, rate))
    omission = OMITTED_ANNEXES.get(source.notice)
    carried = frozenset()
    if omission is not None:
        if omission_text is None:
            raise ValueError(f"별표가 빠진 판의 개정문을 읽지 않았습니다 ({source.notice}).")
        check_omission(source, omission, omission_text)
        if any(row.category == omission.category for row in rows.values()):
            raise ValueError(f"빠졌다고 검토한 별표가 판에 있습니다 ({source.notice}: {omission.category}).")
        carried = frozenset({omission.category})
    stale = STALE_ANNEXES.get(source.notice)
    held = None
    if stale is not None:
        check_stale_amendment(source, stale, stale_text, annexes)
        held = {key: row for key, row in rows.items() if row.category in stale.categories}
        if {row.category for row in held.values()} != stale.categories:
            raise ValueError(f"옛 문구로 검토한 별표가 판에 없습니다 ({source.notice}).")
        rows = {key: row for key, row in rows.items() if key not in held}
        carried |= stale.categories
    names = {category.name for _, _, category in annexes if category is not None}
    for item in TRANSITIONS.get(source.notice, ()):
        if item.kind != TERM:
            continue
        for name in item.categories:
            if name not in names:
                raise ValueError(f"부칙 경과조치가 가리키는 별표가 판에 없습니다 ({source.notice}: {name}).")
            key = (name, f"{name}|부칙:{source.notice}:{item.article}")
            evidence = supplement_locator(source)
            text = page.supplements[source.notice][0]
            fields = [("provision", transition_text(text, item), None, evidence)]
            fields += [(field, value, None, evidence) for field, value in (("applies_to", item.applies_to),
                                                                          ("until", item.until)) if value]
            rows[key] = Row(name, None, name, key[1], None, None, tuple(fields), TRANSITIONAL_LEVEL)
    return EditionRows(source, page, rows, tuple(annexes), reviewed, carried, held)


def transition_text(text, item):
    start = text.find(item.article + "(")
    following = re.search(r"제\d+조\(", text[start + 1:])
    return spaced(text[start:start + 1 + following.start()] if following else text[start:])


def category_terms(source, category, reading, rate):
    before, after = reading.preamble, reading.trailer
    stated = {value for _, found in rate for name, value, _, _ in found if name != "copay_basis"}
    if category.rule in (SINGLE, PHARMACY) and not set(rates(compact(f"{before} {after}"))) <= stated:
        raise ValueError(f"별표 머리말의 부담률이 조문과 다릅니다 ({source.notice}: {category.name}).")
    named = set(SPECIAL_CODE.findall(compact(f"{before} {after}")))
    if category.rule == PHARMACY:
        terms = pharmacy_terms(before)
        if terms.pop("pharmacy_rates_stated") != ", ".join(value for _, found in rate for _, value, _, _ in found):
            raise ValueError(f"약국 별표 머리말의 부담률이 조문과 다릅니다 ({source.notice}).")
        kept = set(SPECIAL_CODE.findall(compact(terms["exclusions"]))) | {terms.get("exclusion_code")}
        if after or not named <= kept:
            raise ValueError(f"약국 별표 머리말에 해석하지 않은 내용이 있습니다 ({source.notice}).")
        items = exclusion_items(terms["exclusions"])
        if "exclusion_code" in terms and (not items or not all(subjects for subjects, _ in items)):
            raise ValueError(f"약국 별표 머리말의 제외 항목을 목별로 나눌 수 없습니다 ({source.notice}).")
        return terms
    if category.form == LIST:
        if named:
            raise ValueError(f"등록 요건 머리말에 특정기호가 있습니다 ({source.notice}: {category.name}: {sorted(named)}).")
        terms, trailing = registration_terms(before), registration_terms(after)
        if not terms and not trailing:
            raise ValueError(f"별표 머리말에서 등록 요건을 찾을 수 없습니다 ({source.notice}: {category.name}).")
        pinned = PREAMBLE_AFTER_TABLE.get((source.notice, category.name))
        if bool(trailing) != bool(pinned) or (terms and trailing):
            raise ValueError(f"별표 머리말의 위치가 검토본과 다릅니다 ({source.notice}: {category.name}).")
        if pinned and trailing != pinned:
            raise ValueError(f"표 뒤 머리말의 등록 요건이 검토본과 다릅니다 ({source.notice}: {category.name}: {trailing}).")
        return terms or trailing
    text = spaced(f"{before} {after}")
    return {"annex_preamble": text} if text else {}


def check_outside(source, annex, reading):
    key = (reading.sha256, reading.rows[0].table if reading.rows else "")
    found = sha256(reading.outside.encode()).hexdigest() if reading.outside else "none"
    pinned = OUTSIDE_TEXT.get(key)
    if pinned is None:
        raise ValueError(f"표 밖 문장을 검토하지 않은 별표 파일입니다 ({source.notice}:{annex.position} {key[0][:12]}).")
    if found != pinned:
        raise ValueError(f"표 밖 문장이 검토본과 다릅니다 ({source.notice}:{annex.position}).")


def check_restated_rates(source, category, reading, rate):
    stated = set(rates(f"{reading.preamble} {reading.trailer}"))
    if category.rule == SINGLE:
        carried = {value for _, found in rate for name, value, _, _ in found}
    elif category.rule == BASIS:
        carried = {value for _, found in rate for _, text, _, _ in found for value in rates(text)}
    else:
        carried = None
    if carried is None or stated != carried:
        raise ValueError(f"별표 머리말의 부담률이 이어받은 조문과 다릅니다 ({source.notice}: {category.name}).")


def check_stale_amendment(source, stale, text, annexes):
    if text is None:
        raise ValueError(f"옛 문구로 검토한 별표의 근거 개정문을 읽지 않았습니다 ({source.notice}).")
    directive = DIRECTIVES[source.notice]
    if (directive.file_id, directive.sha256, directive.kind) != (stale.file_id, stale.sha256, "amendment") or (
            directive.annexes & stale.categories):
        raise ValueError(f"옛 문구로 검토한 별표가 고정한 개정문과 맞지 않습니다 ({source.notice}).")
    flat = compact(text)
    if f"보건복지부고시제{source.notice}호" not in flat or "일부를다음과같이개정한다" not in flat:
        raise ValueError(f"옛 문구로 검토한 별표의 근거가 해당 판의 개정문이 아닙니다 ({source.notice}).")
    body = STATUTE_ANNEX.sub("", flat.split("일부를다음과같이개정한다", 1)[1].split("부칙", 1)[0])
    named = {int(number) for number in re.findall(r"별표(\d+)", body)}
    held = {annex.position for annex, _, category in annexes
            if category is not None and category.name in stale.categories}
    if named & held:
        raise ValueError(f"개정문이 옛 문구로 검토한 별표를 고칩니다 ({source.notice}: {sorted(named & held)}).")


def check_stale(editions):
    by_notice = {edition.source.notice: edition for edition in editions}
    for edition in editions:
        stale = STALE_ANNEXES.get(edition.source.notice)
        if stale is None:
            continue
        older = by_notice[stale.matches]
        expected = {key: values(row) for key, row in older.rows.items()
                    if row.category in stale.categories and row.level != TRANSITIONAL_LEVEL}
        if {key: values(row) for key, row in edition.stale.items()} != expected:
            raise ValueError(f"옛 문구로 검토한 별표가 {stale.matches} 판과 다릅니다 ({edition.source.notice}).")


def read_board_source(root, source, previous):
    page, readings = board_reading(root / source.page_filename, source.sha256, source.notice, source.issued,
                                   source.kind, len(source.titles), source.nested_tables)
    edition = merge_edition(source, page, readings, rates_from=previous.page)
    added = sorted(key for key, row in edition.rows.items()
                   if key not in previous.rows and row.kind is not None and row.kind.rule != SINGLE)
    if added:
        raise ValueError(f"조문 없는 고시 첨부에 부담률 근거가 없는 새 행이 있습니다 ({source.notice}: {added}).")
    return edition


def read_source(root, source):
    page = page_reading(root / source.page_filename, source.page_sha256)
    stale = STALE_ANNEXES.get(source.notice)
    stale_text = notice_text(root / stale.filename, stale.sha256) if stale is not None else None
    readings = tuple(annex_reading(root / annex.filename, annex.sha256) for annex in source.annexes)
    omission = OMITTED_ANNEXES.get(source.notice)
    text = notice_text(root / omission.filename, omission.sha256) if omission is not None else None
    return merge_edition(source, page, readings, text, stale_text=stale_text)


def read_editions(root, sources=SOURCES):
    editions = []
    for source in sources:
        if isinstance(source, BoardSource):
            editions.append(read_board_source(root, source, editions[-1]))
        else:
            editions.append(read_source(root, source))
    check_stale(editions)
    return tuple(editions)


def identity(row):
    return dict(regime=REGIME, issuer="mohw", scheme=SCHEME, level=row.level, value=row.code, scope=row.scope)


def code_evidence(source, row):
    if row.level == TRANSITIONAL_LEVEL:
        return supplement_locator(source)
    if row.level == CATEGORY_LEVEL:
        return preamble_locator(source, row.annex)
    return row_locator(source, row.annex, row.item, row.item.code_column)


def values(row):
    return {name: (key_text(value), unit) for name, value, unit, _ in row.fields}


def patch_of(row, names=None):
    return [dict(name=name, value=value, evidence=evidence, **({"unit": unit} if unit else {}))
            for name, value, unit, evidence in row.fields if names is None or name in names]


def event_id(source, key, operation):
    digest = sha256(f"{key[0]}|{key[1]}".encode()).hexdigest()[:12]
    return f"{source.id}:{key[0]}:{digest}:{operation}"


def deletion_locator(edition, current):
    source = edition.source
    for annex, reading, category in edition.annexes:
        if category == current.kind:
            table = reading.rows[0].table if reading.rows else "annex"
            return dict(edition_id=source.id, attachment=annex.ordinal, sha256=annex.sha256, table=table, row=1)
    for annex, reading, category in edition.annexes:
        if annex.position == current.annex.position:
            table = reading.rows[0].table if reading.rows else "annex"
            return dict(edition_id=source.id, attachment=annex.ordinal, sha256=annex.sha256, table=table, row=1)
    raise ValueError(f"삭제 근거가 될 별표를 찾을 수 없습니다 ({source.notice}: {current.code}).")


def proviso_for(edition, row, changed=None):
    matched = []
    for item in edition.provisos:
        if item.kind != ANNEX_ROWS or row is None or row.category != item.category or row.level != item.level:
            continue
        if item.fields and (changed is None or not changed <= item.fields):
            continue
        if item.section is not None and compact(row.item.section) != item.section:
            continue
        if item.care_group is not None and item.care_group not in compact(row.item.group).split(">"):
            continue
        matched.append(item)
    if len(matched) > 1:
        raise ValueError(f"한 행에 부칙 단서가 둘 이상 걸립니다 ({edition.source.notice}).")
    return matched[0] if matched else None


def base_index(editions, index):
    issued = editions[index].source.issued
    for candidate in range(index - 1, -1, -1):
        if editions[candidate].source.issued <= issued:
            return candidate
    raise ValueError(f"기준 판을 찾을 수 없습니다 ({editions[index].source.notice}).")


def same_day_order(editions, index):
    effective = editions[index].source.effective
    group = [position for position, edition in enumerate(editions) if edition.source.effective == effective]
    return group.index(index) + 1 if len(group) > 1 else None


def excluded(edition, key, row):
    return row.category in edition.carried or (row.level == TRANSITIONAL_LEVEL and key not in edition.rows)


def edition_events(editions, index, state, origin, applied):
    edition = editions[index]
    source = edition.source
    if index == 0:
        events = []
        for key, row in sorted(edition.rows.items()):
            events.append(dict(id=event_id(source, key, "baseline"), key=identity(row), operation="baseline",
                               evidence=code_evidence(source, row), patch=patch_of(row)))
            state[key] = row
            origin[key] = (source.issued, source.effective)
        return events
    base_edition = editions[base_index(editions, index)]
    base = {key: row for key, row in base_edition.rows.items() if not excluded(edition, key, row)}
    order = same_day_order(editions, index)
    touched = {key for key in base.keys() | edition.rows.keys()
               if key not in base or key not in edition.rows or values(base[key]) != values(edition.rows[key])}
    touched |= {key for key, row in state.items()
                if not excluded(edition, key, row) and origin[key][0] < source.issued
                and origin[key][1] <= source.effective
                and (key not in edition.rows or values(edition.rows[key]) != values(row))}
    events = []
    for key in sorted(touched):
        new, current = edition.rows.get(key), state.get(key)
        changed = None
        if new is not None and current is not None:
            before, after = values(current), values(new)
            changed = {name for name in after.keys() | before.keys() if before.get(name) != after.get(name)}
        item = proviso_for(edition, new if new is not None else current, changed)
        extra = {}
        if item is not None:
            extra = dict(effective_date=item.effective, effective_evidence=supplement_locator(source))
            applied.add((source.notice, item.clause))
        if order is not None:
            extra["order"] = order
        if new is None:
            if current is None:
                continue
            evidence = deletion_locator(edition, current)
            events.append(dict(id=event_id(source, key, "delete"), key=identity(current), operation="delete",
                               evidence=evidence, **extra))
            del state[key], origin[key]
            continue
        evidence = code_evidence(source, new)
        if current is None:
            events.append(dict(id=event_id(source, key, "new"), key=identity(new), operation="new",
                               evidence=evidence, patch=patch_of(new), **extra))
        else:
            before, after = values(current), values(new)
            changed = {name for name in after if before.get(name) != after[name]}
            cleared = [dict(name=name, value=None, evidence=evidence) for name in sorted(before.keys() - after.keys())]
            if not changed and not cleared:
                state[key] = new
                continue
            events.append(dict(id=event_id(source, key, "change"), key=identity(new), operation="change",
                               evidence=evidence, patch=patch_of(new, changed) + cleared, **extra))
        state[key] = new
        origin[key] = (source.issued, extra.get("effective_date") or source.effective)
    events.sort(key=lambda event: (event.get("effective_date") or source.effective, event["id"]))
    return events


def next_day(day):
    return (date(int(day[:4]), int(day[4:6]), int(day[6:])) + timedelta(days=1)).strftime("%Y%m%d")


def expiry_events(editions, issue_order, events):
    borrowed = {}
    for position, index in enumerate(issue_order):
        edition = editions[index]
        for key, row in sorted(edition.rows.items()):
            fields = {name: value for name, value, _, _ in row.fields}
            if row.level != TRANSITIONAL_LEVEL or "until" not in fields:
                continue
            ends = next_day(fields["until"])
            if position:
                host = edition.source
                evidence = supplement_locator(host)
            else:
                later = [editions[item].source for item in issue_order[1:] if editions[item].source.effective <= ends]
                if not later:
                    raise ValueError(f"경과조치의 종료를 기록할 판이 없습니다 ({edition.source.notice}).")
                host = later[-1]
                origin = edition.source
                borrowed.setdefault(host.id, []).append(dict(ordinal=BORROWED_ORDINAL, sha256=origin.page_sha256,
                                                             url=origin.page_url))
                evidence = dict(edition_id=host.id, attachment=BORROWED_ORDINAL, sha256=origin.page_sha256,
                                table=f"supplement:{origin.notice}", row=1)
            extra = {} if ends == host.effective else dict(effective_date=ends, effective_evidence=evidence)
            order = same_day_order(editions, next(item for item in issue_order if editions[item].source is host))
            if order is not None:
                extra["order"] = order
            host_events = events[host.id]
            host_events.append(dict(id=event_id(host, key, "expire"), key=identity(row), operation="delete",
                                    evidence=evidence, **extra))
            host_events.sort(key=lambda event: (event.get("effective_date") or host.effective, event["id"]))
    return {host: [dict(item) for item in dict.fromkeys(tuple(sorted(entry.items())) for entry in found)]
            for host, found in borrowed.items()}


def edition_record(source, sequence, events, borrowed=()):
    extra = [dict(ordinal=item.ordinal, sha256=item.sha256, url=item.url)
             for item in (OMITTED_ANNEXES.get(source.notice), STALE_ANNEXES.get(source.notice)) if item is not None]
    extra += list(borrowed)
    attachments = sorted([dict(ordinal=annex.ordinal, sha256=annex.sha256, url=annex.url) for annex in source.annexes]
                         + [dict(ordinal=PAGE_ORDINAL, sha256=source.page_sha256, url=source.page_url)] + extra,
                         key=lambda item: item["ordinal"])
    return dict(id=source.id, notice=source.notice, publisher="mohw", url=source.url,
                issued_date=source.issued, effective_date=source.effective,
                kind="full" if sequence == 1 else "delta", sequence=sequence, parser_version=PARSER_VERSION,
                attachments=attachments,
                input_sha256=sha256("".join(item["sha256"] for item in attachments).encode()).hexdigest(),
                events=events)


def assemble(editions, covered_until=COVERED_UNTIL):
    if not editions:
        raise ValueError("원장에 넣을 판이 없습니다.")
    state, origin, applied = {}, {}, set()
    issue_order = sorted(range(len(editions)), key=lambda index: (editions[index].source.issued, index))
    if issue_order[0] != 0:
        raise ValueError("가장 먼저 발령된 판이 기준 판이 아닙니다.")
    events = {editions[index].source.id: edition_events(editions, index, state, origin, applied)
              for index in issue_order}
    borrowed = expiry_events(editions, issue_order, events)
    missing = [(edition.source.notice, item.clause) for edition in editions for item in edition.provisos
               if item.kind == ANNEX_ROWS and (edition.source.notice, item.clause) not in applied]
    if missing:
        raise ValueError(f"부칙 단서가 가리키는 별표 행이 해당 판의 변경에 없습니다 ({missing}).")
    records = [edition_record(editions[index].source, sequence, events[editions[index].source.id],
                              borrowed.get(editions[index].source.id, ()))
               for sequence, index in enumerate(issue_order, 1)]
    return dict(schema_version=1, feed_id=FEED_ID, regime=REGIME, scheme=SCHEME,
                scope="copayment exception special codes (특정기호) of MOHW notice 36368 by annex row, with the "
                      "category, target condition and listed KCD codes, registration period stated in the row, and "
                      "the copayment rate or basis from the governing article; law.go.kr history checked through "
                      f"{CHECKED_THROUGH}; notices missing from that history are read from the MOHW notice board",
                covered_from=editions[0].source.effective, covered_until=covered_until, editions=records)


def code_span(code):
    head, _, tail = code.partition(".")
    return (head, tail), (head, tail + "~")


def code_covers(listed, query):
    query = compact(query).upper()
    low, high = code_span(query)
    codes = re.sub(r"\([^)]*\)", "", listed or "").translate(str.maketrans("", "", "*†"))
    for token in filter(None, (part.strip() for part in codes.split(","))):
        start, _, end = token.partition("~")
        first, last = code_span(start)[0], code_span(end or start)[1]
        if low <= last and first <= high:
            return True
    return False


def live_terms(segments, notices, day):
    terms, transitional = {}, defaultdict(list)
    for segment in segments:
        identity_key = segment.key.identity
        values_of = {field.name: field.value for field in segment.assignments}
        if identity_key.level == CATEGORY_LEVEL:
            terms[identity_key.value] = dict(values_of, notice=notices[segment.evidence.edition_id])
        elif identity_key.level == TRANSITIONAL_LEVEL and values_of.get("until", day) >= day:
            transitional[identity_key.value].append(dict(values_of, notice=notices[segment.evidence.edition_id]))
    return terms, transitional


def applies(term, code):
    return not term.get("applies_to") or code in term["applies_to"].split(", ")


def listed_codes(segments, name, kcd):
    found = set()
    for segment in segments:
        identity_key = segment.key.identity
        if identity_key.level != LEVEL or identity_key.scope.split("|")[0] != name:
            continue
        fields = {field.name: field.value for field in segment.assignments}
        if code_covers(fields.get("listed_codes") or "", kcd):
            found.add(identity_key.value)
    return found


def exclusion_items(text):
    items = []
    for item in re.split(r"\s(?=[가나다라마바사아자차카타파하]\.\s)", spaced(text))[1:]:
        parts = re.split(r"\s(?=\d\)\s?)", item)
        items.append((set(SPECIAL_CODE.findall(item.split("대상", 1)[0])), parts[1:] or parts))
    return items


def exclusion_covers(text, kcd, codes):
    for subjects, parts in exclusion_items(text):
        if not subjects & codes:
            continue
        for part in parts:
            listed = kcd_codes(part)
            if not listed or code_covers(listed, kcd):
                return True
    return False


def unverified_on(ledger, day, windows, *, code, kcd, category):
    found = []
    for (value, scope), window in sorted(windows.items()):
        if not window.start <= day < window.end:
            continue
        if (code is not None and value != code) or (category is not None and scope.split("|")[0] != category):
            continue
        if kcd is not None:
            listed = [field.value for when in (window.start, window.end) for segment in ledger.replay(when)
                      if (segment.key.identity.value, segment.key.identity.scope) == (value, scope)
                      for field in segment.assignments if field.name == "listed_codes"]
            if not any(code_covers(item or "", kcd) for item in listed):
                continue
        found.append(dict(code=value, scope=scope, unverified_from=window.start, unverified_until=window.end,
                          reason=window.reason))
    return found


def exception_on(ledger, day, *, code=None, kcd=None, category=None, windows=UNVERIFIED_WINDOWS):
    if code is None and kcd is None:
        raise ValueError("특정기호와 상병코드 중 하나 이상을 지정해야 합니다.")
    if kcd is not None and not kcd_codes(kcd):
        raise ValueError(f"상병코드 형식이 아닙니다 ({kcd}).")
    if not ledger.covered_from <= day < ledger.covered_until:
        return dict(state=UNKNOWN_STATE, rows=[])
    unverified = unverified_on(ledger, day, windows, code=code, kcd=kcd, category=category)
    if unverified:
        return dict(state=UNKNOWN_STATE, rows=[], unverified=unverified)
    notices = {edition.id: edition.notice for edition in ledger.editions}
    segments = ledger.replay(day)
    terms, transitional = live_terms(segments, notices, day)
    rows = []
    for segment in segments:
        identity_key = segment.key.identity
        if identity_key.level != LEVEL:
            continue
        name = identity_key.scope.split("|")[0]
        fields = {field.name: field for field in segment.assignments}
        if code is not None and identity_key.value != code:
            continue
        if category is not None and name != category:
            continue
        if kcd is not None and not code_covers(fields["listed_codes"].value if "listed_codes" in fields else "", kcd):
            continue
        row = dict(code=identity_key.value, category=name, scope=identity_key.scope,
                   valid_from=segment.key.valid_from, valid_to=segment.key.valid_to,
                   notice=notices[segment.evidence.edition_id])
        for field in segment.assignments:
            row[field.name] = field.value
            if field.name.startswith(("copay_", "pharmacy_rate")):
                row[f"{field.name}_notice"] = notices[field.evidence.edition_id]
        if name in terms:
            row["category_terms"] = terms[name]
        notes = [term for term in transitional.get(name, ()) if applies(term, identity_key.value)]
        if notes:
            row["transitional"] = notes
        rows.append(row)
    if code is not None:
        for name, found in terms.items():
            if found.get("exclusion_code") != code or category not in (None, name):
                continue
            if kcd is not None and not exclusion_covers(found["exclusions"], kcd, listed_codes(segments, name, kcd)):
                continue
            rows.append(dict(code=code, category=name, scope=f"{name}|exclusion", exclusions=found["exclusions"],
                             notice=found["notice"]))
    rows.sort(key=lambda row: (row["code"], row["scope"]))
    result = dict(state=ACTIVE if rows else NOT_LISTED, rows=rows)
    if code is not None and not rows:
        notes = [dict(term, category=name) for name, found in transitional.items() for term in found
                 if term.get("applies_to") and applies(term, code) and category in (None, name)]
        if notes:
            result["transitional"] = notes
    return result
