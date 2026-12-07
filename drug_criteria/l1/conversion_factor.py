from dataclasses import dataclass
from hashlib import sha256

from drug_criteria.parsing.conversion_factor import PARSER_VERSION, compact, read_attachment


LAW = "https://www.law.go.kr"
MOHW = "https://www.mohw.go.kr"
FEED_ID = "mohw:admrul:38049"
REGIME = "knhi"
SCHEME = "conversion_factor"
UNIT = "KRW/point"
UNKNOWN_STATE = "해당일 확인 불가"
NOT_LISTED = "고시 표에 없음"
SPLIT_FROM = "20250101"
BASE_CODES = frozenset({"hospital", "clinic", "dental", "korean_medicine", "midwifery", "pharmacy", "public_health"})
SPLIT_CODE = "care_psychiatric_hospital"
CODES = BASE_CODES | {SPLIT_CODE}
REHABILITATION = "요양병원(의료재활시설)"
TYPE_ORDER = ("병원", "요양병원", "정신병원", "종합병원", "의원", "치과병원", "치과의원", "한방병원", "한의원", "조산원",
              "약국", "한국희귀의약품센터", "한국희귀·필수의약품센터", "보건소", "보건의료원", "보건지소", "보건진료소",
              REHABILITATION)
TYPE_ALIASES = {"한국희귀의약품센터": "한국희귀·필수의약품센터"}
PROVISO_BASIS_ONLY = "legal_basis_wording"


@dataclass(frozen=True)
class Category:
    code: str
    institution_types: tuple[str, ...]
    excluded: tuple[str, ...] = ()


@dataclass(frozen=True)
class Inclusion:
    institution_type: str
    parent: str
    start: str | None
    end: str | None
    basis: str


INCLUSIONS = (
    Inclusion("정신병원", "병원", None, "20100131",
              "의료법 제3조제2항(법률 제9135호, MST 89248)에 정신병원 종류가 없고, 법률 제17069호 부칙 제5조는 "
              "정신병원이 종전 규정에 따라 병원 또는 요양병원으로 개설 허가를 받았음을 전제한다."),
    Inclusion("정신병원", "요양병원", "20100131", "20210305",
              "의료법 제3조제2항제3호라목(법률 제9386호 시행 20100131, MST 91333부터 법률 제17472호 MST 220901까지)은 "
              "정신의료기관 중 정신병원을 요양병원에 포함한다. 법률 제17069호 부칙 제1조 단서에 따라 "
              "정신병원을 마목으로 분리한 개정규정은 20210305부터 시행한다(MST 215393)."),
    Inclusion(REHABILITATION, "요양병원", "20100131", None,
              "의료법 제3조제2항제3호라목은 장애인복지법에 따른 의료재활시설로서 제3조의2 요건을 갖춘 의료기관을 "
              "요양병원에 포함한다(MST 91333 이후)."),
)


@dataclass(frozen=True)
class Attachment:
    ordinal: int
    filename: str
    sha256: str
    format: str
    role: str
    url: str


@dataclass(frozen=True)
class Source:
    id: str
    notice: str
    issued: str
    effective: str
    url: str
    attachments: tuple[Attachment, ...]
    provisos: tuple[tuple[str, str], ...] = ()


LABELS = {compact(label): Category(code, *types) for label, code, *types in (
    ("「의료법」제3조제3항부터 제5항까지의 규정에 따른 의료기관 중 종합병원, 병원 및 요양병원",
     "hospital", ("종합병원", "병원", "요양병원")),
    ("「의료법」제3조제2항제3호에 따른 의료기관 중 병원, 요양병원 및 종합병원",
     "hospital", ("병원", "요양병원", "종합병원")),
    ("「의료법」제3조제2항제3호에 따른 의료기관 중 병원, 요양병원, 정신병원 및 종합병원",
     "hospital", ("병원", "요양병원", "정신병원", "종합병원")),
    ("「의료법」제3조제2항제3호에 따른 의료기관 중 병원 및 종합병원", "hospital", ("병원", "종합병원")),
    ("「의료법」제3조제2항제3호에 따른 의료기관 중 요양병원(단, 「장애인복지법」 제58조제1항제4호에 따른 "
     "의료재활시설은 제외) 및 정신병원", SPLIT_CODE, ("요양병원", "정신병원"), (REHABILITATION,)),
    ("「의료법」제3조제6항에 따른 의료기관 중 의원", "clinic", ("의원",)),
    ("「의료법」제3조제2항제1호에 따른 의료기관 중 의원", "clinic", ("의원",)),
    ("「의료법」제3조제4항 및 제6항에 따른 의료기관 중 치과병원 및 치과의원", "dental", ("치과병원", "치과의원")),
    ("「의료법」제3조제2항제1호 및 같은 항 제3호에 따른 의료기관 중 치과의원 및 치과병원",
     "dental", ("치과의원", "치과병원")),
    ("「의료법」제3조제4항부터 제6항까지의 규정에 따른 의료기관 중 한방병원 및 한의원",
     "korean_medicine", ("한방병원", "한의원")),
    ("「의료법」제3조제2항제1호 및 같은 항 제3호에 따른 의료기관 중 한의원 및 한방병원",
     "korean_medicine", ("한의원", "한방병원")),
    ("「의료법」제3조제7항에 따른 조산원", "midwifery", ("조산원",)),
    ("「의료법」제3조제2항제2호에 따른 조산원", "midwifery", ("조산원",)),
    ("「약사법」제2조제3호에 따른 약국 및 같은 법 제 91조에 따른 한국희귀의약품센터",
     "pharmacy", ("약국", "한국희귀의약품센터")),
    ("「약사법」제2조제3호에 따른 약국 및 같은 법 제 91조에 따른 한국희귀·필수의약품센터",
     "pharmacy", ("약국", "한국희귀·필수의약품센터")),
    ("「지역보건법」에 따른 보건소·보건의료원 및 보건지소와 「농어촌 등 보건의료를 위한 특별조치법」에 따라 "
     "설치된 보건진료소", "public_health", ("보건소", "보건의료원", "보건지소", "보건진료소")),
)}


def law_page(seq):
    return f"{LAW}/LSW/admRulLsInfoP.do?admRulSeq={seq}"


def _law(seq, notice, issued, effective, *files, provisos=()):
    return Source(seq, notice, issued, effective, law_page(seq), tuple(
        Attachment(ordinal, f"fl-{file_id}", digest, kind, role, f"{LAW}/LSW/flDownload.do?flSeq={file_id}")
        for ordinal, file_id, digest, kind, role in files), provisos)


def _mohw(post, notice, issued, effective, *files, law_edition=None):
    return Source(law_edition or f"mohw-{post}", notice, issued, effective,
                  law_page(law_edition) if law_edition else
                  f"{MOHW}/board.es?mid=a10409020000&bid=0026&act=view&list_no={post}", tuple(
                      Attachment(ordinal, f"mohw-{post}-{ordinal}", digest, kind, role,
                                 f"{MOHW}/boardDownload.es?bid=0026&list_no={post}&seq={ordinal}")
                      for ordinal, digest, kind, role in files))


SOURCES = (
    _mohw("320407", "2008-166", "20081223", "20090101",
          (1, "744ef423260a2fddd079148d1e7096493293ac75c0e7d32dc38f3c20a231dad1", "hwp", "notice"),
          law_edition="2000000068126"),
    _law("2000000012806", "2009-231", "20091221", "20100101",
         (1, "1831671", "704f5b0ae5ed0eb5d1af083a8b9eed54552773c4141262fca728e4811a16de84", "hwp", "notice"),
         provisos=(("다만,유형별분류중의료기관종별에대한「의료법」근거조항의개정은2010년1월31일부터시행한다.",
                    PROVISO_BASIS_ONLY),)),
    _mohw("320727", "2010-14", "20100423", "20100423",
          (1, "5aaa67e1e1b461c6705730e37432896b8b3d5d2c8e69dadb4d7dcbd487257b06", "hwp", "rename")),
    _mohw("320934", "2010-112", "20101220", "20110101",
          (1, "d524c787a85eec7e4bd0304d5d39ba50072b54fa051aff3402f8ccf1e0bb8ef6", "hwp", "notice")),
    _mohw("321202", "2011-158", "20111220", "20120101",
          (1, "13dc84db3240211b16e54fa8812f0bc31105b52708c4012c553f755219c7426e", "hwp", "notice")),
    _law("2000000021776", "2012-166", "20121221", "20130101",
         (1, "12532186", "9bffdf9485d51a37cb5bc2911b5706aebf946048858eb4a7d7fa05820fc41e49", "hwp", "notice")),
    _law("2000000025981", "2013-170", "20131105", "20140101",
         (3, "15472033", "ef0bb1c80550443dda07981d8a8330b424ca5ce567eb88095c4b08029fc51cf2", "hwp", "notice")),
    _law("2100000006432", "2014-189", "20141027", "20150101",
         (2, "18544047", "a07190bc1c726cb00c06ea8afa8b66c9ffa196bea9fb87dab9a1299ba9b661b7", "hwp", "notice")),
    _law("2100000031583", "2015-190", "20151105", "20160101",
         (3, "22189277", "43cc40c6ff8ee333268269b318d27fd9f710756351114599921d61748ff73198", "hwp", "notice"),
         (2, "22189278", "ab99e53b67dc311b6ddd951bcbd42f54ae8a09b075d9e1143c58a46d26e8789a", "hwp", "notice")),
    _law("2100000060902", "2016-179", "20160922", "20170101",
         (1, "26107940", "3e5839b05fcaa28930e37f91617491a7f36083168dc263f8fa8572efb7621513", "hwp", "notice")),
    _law("2100000100273", "2017-189", "20171024", "20180101",
         (1, "31710902", "31542ce57f25abd1eaca09d4ace2fa26bba1d9222756ee90eaa0aefe2cba1b88", "hwp", "notice"),
         (2, "31710903", "8fcca6140aa577ff3d3c2865dd25cff4131d69d76e54190377870f798ac724a6", "hwp", "reason")),
    _law("2100000163369", "2018-233", "20181025", "20190101",
         (2, "37762048", "52f8a583d2a92ef94591495c10f6e0a9758354a30e778ba5dea0e800ef0f3c92", "hwp", "notice"),
         (1, "37762047", "5727390ece885348949152a6d2ddf7830edbd1a018b55239b845fd0574db98fe", "hwp", "reason")),
    _law("2100000182681", "2019-214", "20190927", "20200101",
         (3, "46784766", "d589ee2e457b119bbeed44d286e911a999a3b15ec6eeace0311444bdf19c98d2", "hwp", "notice"),
         (2, "46784765", "ee64b61718d079deb162c7d45e661100d2257d44b92369d82100cadbecc2830c", "hwp", "reason")),
    _law("2100000194914", "2020-263", "20201124", "20210101",
         (1, "83324309", "636432d3520b948ce994eeb19d93cf98bd5c6472a337170d56e0407ff7b61ddc", "hwp", "notice"),
         (2, "83324311", "bfa79cafb7c3975c4a59273f1ed1d87b6d5bfa119840c824e64e51bc55fa2cb6", "hwp", "reason")),
    _law("2100000206050", "2021-276", "20211111", "20220101",
         (1, "109739739", "d952cd01cbb62fb43d1b133a231df0ccad0da8a9b792a0c2c6c388f68623193a", "pdf", "notice"),
         (2, "109739741", "f72099ed64adffac416d941c8bbd53363049b36f7dc43a22b5441c5878434506", "hwp", "reason")),
    _law("2100000216630", "2022-276", "20221209", "20230101",
         (1, "122267693", "85dbb7a7c6f470d0ea56d956d49a07d48dba17c1714944af5437621a00c527e9", "hwpx", "notice"),
         (2, "122267695", "a583f3b1f4a9ce3648ad096c7e2f78672ee9e2624ce32fbc564e9db86f610d6a", "hwp", "reason")),
    _law("2100000231490", "2023-215", "20231116", "20240101",
         (1, "134725237", "1863cc769adbc993666bcc85ad03212f9af392b5e5e989b9f068911917d855d4", "hwpx", "notice"),
         (2, "134737877", "5583a64aa774f9b336f331f710beff5eb8e41ae64e2d98f63ae8633169b3593a", "hwp", "reason")),
    _law("2100000233438", "2023-271", "20231226", "20240101",
         (3, "135801245", "268dea111cd030271b5fda69ec772508a6bcb3ef426db7ac91bbf4365b511e2a", "hwpx", "notice")),
    _law("2100000249942", "2024-241", "20241128", "20250101",
         (1, "145869047", "3bbb1a2664047d3aa5ab111e73897528303a777b78350c322cb965d3ad753d01", "hwpx", "notice"),
         (2, "145879317", "9304debff6b02ed0937a7c44277a2890d469e89c188a624fac3b878f34865b0f", "hwp", "reason")),
    _law("2100000268180", "2025-186", "20251118", "20260101",
         (1, "158265603", "a5dd926df7625bbbf5bd42f017363c931284479bcae97391ef49be19f61752cc", "hwpx", "notice")),
    _law("2100000287058", "2026-217", "20261019", "20270101",
         (1, "170759305", "d53e7b9dcd2c13d4dc404f4919d3c650b92837ebd2c29cfef5277503400614d0", "hwpx", "notice")),
)


@dataclass(frozen=True)
class EditionRows:
    source: Source
    rows: dict
    readings: tuple


def classify(row):
    category = LABELS.get(compact(row.label))
    if category is None:
        raise ValueError(f"알 수 없는 유형별 분류입니다 ({row.table}:{row.row}).")
    return category


def required_codes(source):
    return BASE_CODES | {SPLIT_CODE} if source.effective >= SPLIT_FROM else BASE_CODES


def check_provisos(source, attachment, reading):
    reviewed = tuple(clause for clause, _ in source.provisos)
    if attachment.role != "reason" and reading.text.provisos != reviewed:
        raise ValueError(f"검토되지 않은 부칙 단서가 있습니다 ({source.notice}:{attachment.ordinal}).")


def merge_readings(source, readings):
    for attachment, reading in zip(source.attachments, readings, strict=True):
        check_provisos(source, attachment, reading)
    if [attachment.role for attachment in source.attachments] == ["rename"]:
        reading, = readings
        if reading.tables or reading.text.notice != source.notice or not reading.text.renames_only:
            raise ValueError(f"부처명칭 변경 외 개정이 있는지 확인할 수 없습니다 ({source.notice}).")
        return EditionRows(source, {}, tuple(readings))
    required = required_codes(source)
    merged = {}
    for attachment, reading in zip(source.attachments, readings, strict=True):
        if attachment.role == "notice" and (reading.text.notice, reading.text.effective) != (
                source.notice, source.effective):
            raise ValueError(f"첨부가 해당 고시 원문으로 확인되지 않습니다 ({source.notice}:{attachment.ordinal}).")
        if attachment.role not in {"notice", "reason"}:
            raise ValueError(f"알 수 없는 첨부 역할입니다 ({source.notice}:{attachment.ordinal}).")
        if not reading.tables:
            raise ValueError(f"점수당 단가 표가 없습니다 ({source.notice}:{attachment.ordinal}).")
        for table in reading.tables:
            seen = {}
            for row in table:
                category = classify(row)
                if category.code in seen:
                    raise ValueError(f"한 표에 같은 유형별 분류가 둘 이상입니다 ({source.notice}:{category.code}).")
                seen[category.code] = row
                if category.code in merged:
                    first_attachment, first_row, first_category = merged[category.code]
                    if (first_row.value, first_row.note, first_category) != (row.value, row.note, category):
                        raise ValueError(
                            f"같은 판에서 한 유형별 분류의 값이 서로 다릅니다 ({source.notice}:{category.code}).")
                else:
                    merged[category.code] = (attachment, row, category)
            if seen.keys() != required:
                missing = sorted(required - seen.keys())
                extra = sorted(seen.keys() - required)
                raise ValueError(f"유형별 분류 행이 기대 구성과 다릅니다 ({source.notice}: 누락 {missing}, 추가 {extra}).")
    hospital = merged["hospital"][2].institution_types
    if ("요양병원" in hospital) == (SPLIT_CODE in merged):
        raise ValueError(f"요양병원 소속 분류가 둘이거나 없습니다 ({source.notice}).")
    return EditionRows(source, merged, tuple(readings))


def read_source(root, source):
    readings = tuple(read_attachment(root / attachment.filename, attachment.sha256, attachment.format)
                     for attachment in source.attachments)
    return merge_readings(source, readings)


def locator(source, attachment, row, column):
    result = dict(edition_id=source.id, attachment=attachment.ordinal, sha256=attachment.sha256,
                  table=row.table, row=row.row, column=column)
    if row.page is not None:
        result["page"] = row.page
    return result


def identity(code, year):
    return dict(regime=REGIME, issuer="mohw", scheme=SCHEME, level="institution_category", value=code,
                scope=f"service_year:{year}")


def ordered(types):
    return ", ".join(sorted(types, key=TYPE_ORDER.index))


def fields(source, edition, code):
    attachment, row, category = edition.rows[code]
    value = locator(source, attachment, row, 2)
    label = locator(source, attachment, row, 1)
    patch = [dict(name="krw_per_point", value=row.value, unit=UNIT if row.value is not None else None, evidence=value),
             dict(name="institution_types", value=ordered(category.institution_types), evidence=label)]
    if row.note is not None:
        patch.append(dict(name="value_note", value=row.note, evidence=value))
    if category.excluded:
        patch.append(dict(name="excluded_types", value=ordered(category.excluded), evidence=label))
    if code == "hospital" and SPLIT_CODE in edition.rows:
        split_attachment, split_row, split = edition.rows[SPLIT_CODE]
        if split.excluded:
            patch.append(dict(name="residual_types", value=ordered(split.excluded),
                              evidence=locator(source, split_attachment, split_row, 1)))
    return patch


def comparable(entry):
    _, row, category = entry
    return row.value, row.note, category


def edition_events(edition, sequence, open_keys):
    source = edition.source
    year = source.effective[:4]
    events = []
    if not edition.rows:
        if not open_keys:
            raise ValueError(f"기준 판 없이 개정만 있습니다 ({source.notice}).")
        return events
    if source.effective[4:] != "0101":
        raise ValueError(f"연중에 시행되는 단가 고시는 연도 단위 원장에 넣을 수 없습니다 ({source.notice}: {source.effective}).")
    previous_year = next(iter(open_keys.values()))["year"] if open_keys else None
    if previous_year == year:
        if open_keys.keys() != edition.rows.keys():
            raise ValueError(f"같은 연도의 재고시가 유형별 분류 구성을 바꿉니다 ({source.notice}).")
        for code, entry in sorted(edition.rows.items()):
            current = open_keys[code]
            if comparable(entry) == comparable(current["entry"]):
                continue
            if current["operation"] != "new":
                raise ValueError(f"기준 판의 값을 정정할 수 없습니다 ({source.notice}:{code}).")
            attachment, row, _ = entry
            events.append(dict(id=f"{source.id}:{code}:correction", key=identity(code, year), operation="correction",
                               corrects=current["event"], replacement="new",
                               evidence=locator(source, attachment, row, 1),
                               patch=fields(source, edition, code)))
            open_keys[code] = dict(current, entry=entry)
        return events
    for code, current in sorted(open_keys.items()):
        attachment, row, _ = edition.rows[code]
        events.append(dict(id=f"{source.id}:{code}:delete:{current['year']}", key=identity(code, current["year"]),
                           operation="delete", evidence=locator(source, attachment, row, 1)))
    operation = "baseline" if sequence == 1 else "new"
    opened = {}
    for code, entry in sorted(edition.rows.items()):
        attachment, row, _ = entry
        event_id = f"{source.id}:{code}:{operation}"
        events.append(dict(id=event_id, key=identity(code, year), operation=operation,
                           evidence=locator(source, attachment, row, 1),
                           patch=fields(source, edition, code)))
        opened[code] = dict(year=year, event=event_id, operation=operation, entry=entry)
    open_keys.clear()
    open_keys.update(opened)
    return events


def edition_record(source, sequence, events):
    attachments = sorted(source.attachments, key=lambda item: item.ordinal)
    return dict(id=source.id, notice=source.notice, publisher="mohw", url=source.url,
                issued_date=source.issued, effective_date=source.effective,
                kind="full" if sequence == 1 else "delta", sequence=sequence, parser_version=PARSER_VERSION,
                attachments=[dict(ordinal=item.ordinal, sha256=item.sha256, url=item.url) for item in attachments],
                input_sha256=sha256("".join(item.sha256 for item in attachments).encode()).hexdigest(),
                events=events)


def assemble(editions):
    if not editions:
        raise ValueError("원장에 넣을 판이 없습니다.")
    open_keys = {}
    records = [edition_record(edition.source, sequence, edition_events(edition, sequence, open_keys))
               for sequence, edition in enumerate(editions, 1)]
    last_year = int(editions[-1].source.effective[:4])
    return dict(schema_version=1, feed_id=FEED_ID, regime=REGIME, scheme=SCHEME,
                scope="national unit price per relative-value point by institution category and service year; "
                      f"the last service year ({last_year}) is as published by the last edition and a later "
                      "same-year notice may still correct it",
                covered_until=f"{last_year + 1}0101", editions=records)


def read_editions(root, sources=SOURCES):
    return tuple(read_source(root, source) for source in sources)


def build_ledger(root):
    return assemble(read_editions(root))


def canonical(name):
    return TYPE_ALIASES.get(name, name)


def query_names(institution_type, day):
    names = {canonical(institution_type)}
    names.update(canonical(rule.parent) for rule in INCLUSIONS if rule.institution_type == institution_type
                 and (rule.start is None or rule.start <= day) and (rule.end is None or day < rule.end))
    return names


def row_matches(values, institution_type, day):
    def listed(name):
        field = values.get(name)
        return {canonical(item) for item in field.value.split(", ")} if field is not None else set()
    target = canonical(institution_type)
    if target in listed("excluded_types"):
        return False
    return target in listed("residual_types") or bool(query_names(institution_type, day) & listed("institution_types"))


def factor_on(ledger, day, *, code=None, institution_type=None):
    if (code is None) == (institution_type is None):
        raise ValueError("분류 코드와 기관 유형 중 하나만 지정해야 합니다.")
    if code is not None and code not in CODES:
        raise ValueError(f"알 수 없는 분류 코드입니다 ({code}).")
    if institution_type is not None and institution_type not in TYPE_ORDER:
        raise ValueError(f"알 수 없는 기관 유형입니다 ({institution_type}).")
    if not ledger.covered_from <= day < ledger.covered_until:
        return dict(state=UNKNOWN_STATE)
    matches = []
    for segment in ledger.replay(day):
        values = {field.name: field for field in segment.assignments}
        if (segment.key.identity.value == code if code is not None
                else row_matches(values, institution_type, day)):
            matches.append((segment, values))
    if not matches:
        return dict(state=NOT_LISTED)
    if len(matches) > 1:
        raise ValueError(f"한 기관 유형이 여러 분류에 속합니다 ({day}).")
    segment, values = matches[0]
    notice = next(edition.notice for edition in ledger.editions
                  if edition.id == values["krw_per_point"].evidence.edition_id)
    note = values["value_note"].value if "value_note" in values else None
    optional = {name: values[name].value if name in values else None for name in ("excluded_types", "residual_types")}
    return dict(state=note if values["krw_per_point"].value is None else "시행 중", code=segment.key.identity.value,
                scope=segment.key.identity.scope, krw_per_point=values["krw_per_point"].value,
                unit=values["krw_per_point"].unit, value_note=note,
                institution_types=values["institution_types"].value, notice=notice,
                valid_from=segment.key.valid_from, valid_to=segment.key.valid_to, **optional)
