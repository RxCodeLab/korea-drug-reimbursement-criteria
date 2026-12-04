from __future__ import annotations

from pathlib import Path

import pytest

from drug_criteria.parsing import documents
from drug_criteria.ingest import drug as ingest


def _table(*rows: list[tuple[bool, str]]) -> dict[str, object]:
    cells = [
        {"row": row, "col": column, "rowSpan": 1, "colSpan": 1, "isHeader": header, "text": text}
        for row, values in enumerate(rows)
        for column, (header, text) in enumerate(values)
    ]
    return {"rows": len(rows), "cols": max(map(len, rows)), "cellCount": len(cells), "cells": cells}


def test_split_blocks_joins_multiline_pummyeong_title_before_numbered_body() -> None:
    text = "\n".join([
        "[219]",
        "Lanadelumab",
        "주사제",
        "(품명 :",
        "탁자이로프리필드시린지주)",
        "1. 유전성 혈관부종 환자에게 투여한다.",
        "2. 추가 조건",
    ])
    blocks = ingest.split_blocks(text)
    assert blocks == [{
        "action": "",
        "class_no": "219",
        "class_header": "",
        "title": "Lanadelumab 주사제 (품명 : 탁자이로프리필드시린지주)",
        "body": "1. 유전성 혈관부종 환자에게 투여한다.\n2. 추가 조건",
    }]


def test_split_blocks_moves_general_principle_subtitle_into_title_and_removes_page_headers() -> None:
    text = "\n".join([
        "[일반원칙]",
        "경구용 항혈전제",
        "(항혈소판제 및",
        "Heparinoid 제제)",
        "각 약제의 기준",
        "- 7 -",
        "구  분",
        "세부인정기준 및 방법",
        "[일반원칙]",
        "경구용 항혈전제",
        "계속되는 기준",
    ])

    (block,) = ingest.split_blocks(text)

    assert block["title"] == "경구용 항혈전제 (항혈소판제 및 Heparinoid 제제)"
    assert block["class_header"] == "[일반원칙] 경구용 항혈전제 (항혈소판제 및 Heparinoid 제제)"
    assert block["body"] == "각 약제의 기준\n계속되는 기준"


def test_split_blocks_rejects_gu_bun_pseudo_item() -> None:
    text = "[142]\n구 분\n설명\n[143]\n성분명(품명: 제품)\n급여 기준"
    blocks = ingest.split_blocks(text)
    assert len(blocks) == 1
    assert blocks[0]["class_no"] == "143"


REAL_ANNEX_PDF = Path(__file__).resolve().parent.parent / "data" / "raw" / "20260901_2026-176" / "002_별지. 신설 및 변경 급여기준.pdf"


def test_real_2026_176_annex_separates_sirolimus_from_copd_inhaler() -> None:
    """2026-176 고시 원문은 `(품명∶라파뮨` 과 `[222］` 처럼 전각 구분 기호를 쓴다.

    이 문자를 놓치면 Sirolimus 제목에 본문이 들어가고 Budesonide 복합제 기준이
    Sirolimus 본문에 합쳐진다(실제 배포됐던 오염). 원문 파일이 없으면 실패한다.
    """
    assert REAL_ANNEX_PDF.is_file(), f"회귀 원문이 없습니다: {REAL_ANNEX_PDF}"
    blocks = ingest.split_blocks(documents.extract_document(REAL_ANNEX_PDF, "pdf"))
    (sirolimus,) = [block for block in blocks if block["title"].startswith("Sirolimus")]
    (inhaler,) = [block for block in blocks if block["title"].startswith("Budesonide +Formoterol")]
    assert (sirolimus["class_no"], inhaler["class_no"]) == ("142", "222")
    assert sirolimus["title"] == "Sirolimus시럽제 (품명:라파뮨 시럽)"
    assert sirolimus["class_header"] == "[142] 자격료법제(비특이성 면역원제포함)"
    assert sirolimus["body"].startswith("식품의약품안전처장이 인정한 범위 내에서 투여 시 약값 전액을")
    assert "Budesonide" not in sirolimus["body"]
    assert "[222]" not in sirolimus["body"]
    assert inhaler["title"] == "Budesonide +Formoterol fumarate + Glycopyrronium bromide 흡입제"
    assert inhaler["class_header"] == "[222] 진해거담제"
    assert inhaler["body"].startswith("허가사항범위 내에서아래와같은 기준으로투여 시 요양급여를")
    assert all(len(block["title"]) <= 200 for block in blocks)


def test_split_blocks_normalizes_fullwidth_punctuation_before_matching() -> None:
    text = "\n".join([
        "［142］ 자격료법제",
        "［142］",
        "Sirolimus시럽제",
        "（품명∶라파뮨",
        " 시럽）",
        "약값 전액을 환자가 부담토록 함.",
        "［222］",
        "Budesonide 흡입제",
        "허가사항 범위 내에서 인정함.",
    ])
    blocks = ingest.split_blocks(text)
    assert [(b["class_no"], b["title"]) for b in blocks] == [
        ("142", "Sirolimus시럽제 (품명:라파뮨 시럽)"),
        ("222", "Budesonide 흡입제"),
    ]
    assert blocks[0]["body"] == "약값 전액을 환자가 부담토록 함."
    assert blocks[0]["class_header"] == "[142] 자격료법제"
    assert ingest.norm_title("142", blocks[0]["title"]) == ingest.norm_title("142", "Sirolimus시럽제 (품명:라파뮨 시럽)")


def test_split_blocks_stops_title_at_body_opening_line() -> None:
    """품명 없이 제목이 여러 줄이면 본문 첫 줄('허가사항…')은 제목에 붙지 않는다."""
    text = "\n".join([
        "[259] 기타의 비뇨생식기관 및 항문용약",
        "[259]",
        "만성폐쇄성폐질환",
        "흡입용 치료제",
        "허가사항 범위 내에서 아래와 같은 기준으로 투여 시 요양급여를 인정함.",
        "- 아 래 -",
        "○ 조건",
    ])
    (block,) = ingest.split_blocks(text)
    assert block["title"] == "만성폐쇄성폐질환 흡입용 치료제"
    assert block["body"].startswith("허가사항 범위 내에서")


def test_split_blocks_assigns_class_header_by_class_number() -> None:
    """분류 헤더가 한 쪽에 여럿 나열되면 각 항목은 자기 분류번호의 헤더를 가진다."""
    text = "\n".join([
        "[142] 자격료법제",
        "[222] 진해거담제",
        "[142]",
        "A(품명: 가)",
        "본문 A",
        "[222]",
        "B(품명: 나)",
        "본문 B",
    ])
    first, second = ingest.split_blocks(text)
    assert first["class_header"] == "[142] 자격료법제"
    assert second["class_header"] == "[222] 진해거담제"


def test_norm_title_folds_compatibility_characters_into_one_identity() -> None:
    """Ⅷ와 VIII로 표기만 다른 같은 약제가 두 이력으로 갈라지지 않는다(실데이터에서 1쌍 발견)."""
    assert ingest.norm_title("339", "Recombinant blood coagulation factor Ⅷ 주사제 (품명: 애드베이트주 등)") == \
        ingest.norm_title("339", "Recombinant blood coagulation factor VIII 주사제 (품명: 애드베이트주)")
    assert ingest.norm_title("131", "Dexamethasone 700㎍ 이식제") == "[131]dexamethasone700μg이식제"


def test_next_class_header_does_not_leak_into_previous_body() -> None:
    """다음 분류의 헤더 줄('[222] 진해거담제')이 직전 항목 본문 끝에 붙지 않는다(배포 페이지 367개 중 295개에 있던 결함)."""
    text = "\n".join([
        "[142] 자격료법제(비특이성 면역원제포함)",
        "[142]",
        "Sirolimus 시럽제 (품명:라파뮨 시럽)",
        "약값 전액을 환자가 부담토록 함.",
        " - 장기이식거부 반응",
        "[222] 진해거담제",
        "구  분",
        "세부인정기준 및 방법",
        "[222]",
        "Budesonide 흡입제",
        "허가사항 범위 내에서 인정함.",
    ])
    first, second = ingest.split_blocks(text)
    assert first["body"] == "약값 전액을 환자가 부담토록 함.\n - 장기이식거부 반응"
    assert second["class_header"] == "[222] 진해거담제"
    assert second["body"] == "허가사항 범위 내에서 인정함."


def test_split_blocks_accepts_class_number_and_title_on_one_line() -> None:
    """'[113] Cannabidiol (품명: …)'처럼 번호와 제목이 한 줄이면 분류 헤더가 아니라 항목이다(예전엔 조용히 사라짐)."""
    text = "\n".join([
        "[113] 항전간제",
        "[113] Cannabidiol (품명: 에피디올렉스 내복액)",
        "식품의약품안전처장이 인정한 범위 내에서 인정함.",
        "[114] 해열진통소염제",
        "[114] Fremanezumab 주사제 (품명: 아조비오토인젝터주,",
        "아조비프리필드시린지주)",
        "허가사항 범위 내에서 인정함.",
    ])
    first, second = ingest.split_blocks(text)
    assert (first["class_no"], first["title"], first["class_header"]) == ("113", "Cannabidiol (품명: 에피디올렉스 내복액)", "[113] 항전간제")
    assert first["body"] == "식품의약품안전처장이 인정한 범위 내에서 인정함."
    assert second["title"] == "Fremanezumab 주사제 (품명: 아조비오토인젝터주, 아조비프리필드시린지주)"
    assert second["body"] == "허가사항 범위 내에서 인정함."


@pytest.mark.parametrize("table_headings", [[], ["구  분", "세부인정기준 및 방법"]])
def test_split_annex_starts_item_after_class_header_without_standalone_number(table_headings: list[str]) -> None:
    text = "\n".join([
        "[변경]",
        "[111]",
        "Example 주사제 (품명: 예시주)",
        "허가사항 범위 내에서 인정함.",
        "[243] 갑상선, 부갑상선호르몬제",
        *table_headings,
        "Other 주사제",
        "(품명: 다른주 등)",
        "1. 투여대상",
    ])

    (first, second), sections = ingest.split_annex(text)

    assert first["body"] == "허가사항 범위 내에서 인정함."
    assert second == {
        "action": "변경", "class_no": "243", "class_header": "[243] 갑상선, 부갑상선호르몬제",
        "title": "Other 주사제 (품명: 다른주 등)", "body": "1. 투여대상",
    }
    assert sections == []


@pytest.mark.parametrize("products", [
    ["Example (품명: 예시주)", "", "Other 주사제", "(품명: 다른주 등)"],
    ["A (품명: 가),", "B (품명: 나),", "C (품명: 다),", "D (품명: 라),",
     "E (품명: 마),", "F (품명: 바),", "G (품명: 사),", "Other 주사제", "(품명: 다른주 등)"],
])
def test_split_annex_keeps_grouped_products_in_one_item(products: list[str]) -> None:
    text = "\n".join(["[249]", *products, "1. 각 약제의 허가사항에 따라 인정함."])

    (block,), _ = ingest.split_annex(text)

    assert block["title"].startswith(products[0])
    assert "Other 주사제" in f"{block['title']}\n{block['body']}"
    assert block["body"].endswith("1. 각 약제의 허가사항에 따라 인정함.")


@pytest.mark.parametrize("title_suffix", [[], ["주사제"]])
def test_split_annex_restores_title_continued_after_page_header(title_suffix: list[str]) -> None:
    text = "\n".join([
        "[249]",
        "Example",
        "허가사항 범위 내에서 인정함.",
        "- 2 -",
        "구  분",
        "세부인정기준 및 방법",
        *title_suffix,
        "(품명: 예시주",
        "75IU)",
        "1. 투여대상",
    ])

    (block,), _ = ingest.split_annex(text)

    assert block["title"] == " ".join(["Example", *title_suffix, "(품명: 예시주 75IU)"])
    assert block["body"] == "허가사항 범위 내에서 인정함.\n1. 투여대상"


def test_split_annex_leaves_product_list_in_criterion_body() -> None:
    text = "\n".join([
        "[249]",
        "Example 주사제 (품명: 예시주)",
        "허가사항 범위 내에서 인정함.",
        "- 2 -",
        "구  분",
        "세부인정기준 및 방법",
        "병용 가능한 약제",
        "(품명: 다른주)",
        "1. 투여대상",
    ])

    (block,), _ = ingest.split_annex(text)

    assert block["title"] == "Example 주사제 (품명: 예시주)"
    assert block["body"] == "허가사항 범위 내에서 인정함.\n병용 가능한 약제\n(품명: 다른주)\n1. 투여대상"


def test_split_annex_keeps_general_principle_product_scope_with_its_rule() -> None:
    text = "\n".join([
        "[일반원칙] 일회용 인공누액제",
        "[일반원칙]",
        "일회용 인공누액제",
        "",
        "Example 점안액 (품명: 예시점안액),",
        "Other 점안액",
        "(품명: 다른점안액)",
        "1. 각 약제의 허가사항에 따라 인정함.",
    ])

    (block,), _ = ingest.split_annex(text)

    assert block["title"] == "일회용 인공누액제"
    assert block["class_no"] == "일반원칙"
    assert "Other 점안액\n(품명: 다른점안액)" in block["body"]


def test_split_annex_ends_last_criterion_at_next_annex() -> None:
    procedure = "□ 심사 대상\n ○ 다제내성결핵을 진료한 주치의가 신약 사용 전 심사를 요청하는 경우\n" * 5
    text = "\n".join([
        "[639]",
        "Ravulizumab 주사제 (품명: 울토미리스주)",
        "1. 사전 승인을 받은 경우에 한하여 인정함.",
        "[별지 3]",
        "Ⅱ. 약제 2. 약제별 세부인정 기준 및 방법 [기타]",
        "[붙임]",
        "다제내성결핵 치료 신약 사전심사 절차 및 방법",
        procedure,
        "[별지 2]",
        "Ⅱ. 약제 2. 약제별 세부인정 기준 및 방법",
        "[640]",
        "Next 주사제 (품명: 다음주)",
        "허가사항 범위 내에서 인정함.",
    ])

    blocks, sections = ingest.split_annex(text)

    assert [block["title"] for block in blocks] == ["Ravulizumab 주사제 (품명: 울토미리스주)", "Next 주사제 (품명: 다음주)"]
    assert blocks[0]["body"] == "1. 사전 승인을 받은 경우에 한하여 인정함."
    # The procedure becomes its own section; the header-only '[별지 2]' leftover is dropped.
    (section,) = sections
    assert section["title"] == "[별지 3] 다제내성결핵 치료 신약 사전심사 절차 및 방법"
    assert section["body"].startswith("[붙임]\n다제내성결핵 치료 신약 사전심사 절차 및 방법\n□ 심사 대상")
    assert "Ⅱ. 약제" not in section["body"]
    assert ingest.split_blocks(text) == blocks


def test_split_annex_keeps_action_and_class_header_after_next_annex_marker() -> None:
    # Real layout: a new annex repeats the running header with its action tag and the class header.
    text = "\n".join([
        "[별지 1]",
        "Ⅱ. 약제 2. 약제별 세부인정 기준 및 방법 [신설]",
        "[232] 소화성궤양용제",
        "[232]",
        "Fexuprazan 경구제 (품명: 펙수클루정)",
        "허가사항 범위 내에서 투여 시 요양급여를 인정함.",
        "[별지 2]",
        "Ⅱ. 약제 2. 약제별 세부인정 기준 및 방법 [변경]",
        "[119] 기타의 중추신경용약",
        "[119]",
        "Modafinil 경구제 (품명: 프로비질정)",
        "허가사항 범위 내에서 인정함.",
    ])

    blocks, sections = ingest.split_annex(text)

    assert [(block["action"], block["class_header"]) for block in blocks] == [
        ("신설", "[232] 소화성궤양용제"), ("변경", "[119] 기타의 중추신경용약")]
    assert blocks[0]["body"] == "허가사항 범위 내에서 투여 시 요양급여를 인정함."
    assert sections == []


def test_split_blocks_keeps_wrapped_general_principle_title() -> None:
    text = "\n".join([
        "[일반원칙] 보조생식술에 사용되는 호르몬 약제",
        "구 분 세부인정기준및방법",
        "[일반원칙]",
        "보조생식술에",
        "사용되는",
        "호르몬약제",
        "1. 각 약제의 허가사항 및 급여기준 범위 내에서 투여 시 요양급",
        "여를 인정함.",
        "[일반원칙]",
        "코로나바이러스",
        "감염증-19(COV",
        "ID-19) 치료제",
        "관련본인부담",
        "경감등",
        "허가사항 범위를 초과하여 투여 시 요양급여를 인정함.",
    ])
    first, second = ingest.split_blocks(text)
    assert first["title"] == "보조생식술에 사용되는 호르몬 약제"
    assert first["body"].startswith("1. 각 약제의")
    assert second["title"] == "코로나바이러스 감염증-19(COVID-19) 치료제 관련본인부담 경감등"
    assert second["body"] == "허가사항 범위를 초과하여 투여 시 요양급여를 인정함."


def test_steroid_row_with_extra_bracket_ends_evolocumab_block() -> None:
    text = (
        "[변경]\n[218] 동맥경화용제\n"
        "[218] Evolocumab 주사제 (품명: 레파타주 프리필드펜)\n"
        "1. Evolocumab 투여 대상\n    • 울혈성 심부전 과거력\n"
        "[245] 부신호르몬제\n[245]]\n\n"
        "스테로이드 주사제 (품명: 제일덱사메타손주사액 등)\n1. 스테로이드 투여 대상\n"
        "[245] Epinephrine bitartrate 주사제 (품명: 에피네프린주)\n1. Epinephrine 투여 대상"
    )
    evolocumab, steroid, epinephrine = ingest.split_blocks(text)
    assert evolocumab["body"] == "1. Evolocumab 투여 대상\n    • 울혈성 심부전 과거력"
    assert steroid == {
        "action": "변경", "class_no": "245", "class_header": "[245] 부신호르몬제",
        "title": "스테로이드 주사제 (품명: 제일덱사메타손주사액 등)", "body": "1. 스테로이드 투여 대상",
    }
    assert epinephrine["class_header"] == "[245]]"
    assert len(ingest.split_blocks(text.replace("스테로이드 주사제", "다른 주사제"))) == 2


@pytest.mark.parametrize(
    ("source_title", "title"),
    [
        ("[142]\nOzanimod 경구제\n(품명:\n제포시아캡슐\n0.92밀리그램 등)",
         "Ozanimod 경구제 (품명: 제포시아캡슐 0.92밀리그램 등)"),
        ("[214]\nRiociguat 경구제\n(품명:아뎀파스정\n0.5mg 등)",
         "Riociguat 경구제 (품명:아뎀파스정 0.5mg 등)"),
        ("[219]\nMavacamten\n경구제\n(품명: 캄지오스캡슐\n2.5밀리그램 등)",
         "Mavacamten 경구제 (품명: 캄지오스캡슐 2.5밀리그램 등)"),
        ("[245]\nBudesonide\n(micronized)\n2.3mg 제제(품명:\n엔토코트)",
         "Budesonide (micronized) 2.3mg 제제(품명: 엔토코트)"),
        ("[629]\nValganciclovir 경구제\n(품명: 발싸이트정450밀리그람 등, 발싸이트액제용분말))",
         "Valganciclovir 경구제 (품명: 발싸이트정450밀리그람 등, 발싸이트액제용분말))"),
    ],
)
def test_split_blocks_restores_title_before_body(source_title: str, title: str) -> None:
    body = "1. 허가사항 범위 내에서 투여 시 인정함.\n\n  가. 세부 조건"
    (entry,) = ingest.split_blocks(f"{source_title}\n\n{body}")
    assert entry["title"] == title
    assert entry["body"] == body


def test_split_blocks_keeps_body_indentation_after_budesonide_title() -> None:
    text = (
        "[245]\nBudesonide\n(micronized)\n2.3mg 제제(품명:\n엔토코트)\n\n"
        " 허가사항 범위 내에서 궤양성 대장염, 직장항문염 상병에 투\n여 시 요양급여를 인정함."
    )
    (entry,) = ingest.split_blocks(text)
    assert entry["body"] == " 허가사항 범위 내에서 궤양성 대장염, 직장항문염 상병에 투\n여 시 요양급여를 인정함."


@pytest.mark.parametrize(
    ("source_title", "body_opening", "tail", "body_continuation", "title"),
    [
        ("[399]\nTiopronin\n경구제(품명:", "식품의약품안전처장이 인정한 범위 내에서 투여 시 인정함.\n\n"
         " ○ 식품의약품안전처장이 인정한 범위:",
         "비아트리스티올라정\n)", "  시스틴뇨증 환자의 시스틴 결석형성 예방 (※타 요법 병행)",
         "Tiopronin 경구제(품명: 비아트리스티올라정)"),
        ("[639]\nEculizumab\n주사제\n(품명: 솔리리스주", "1. 각 약제별 허가사항 범위 내에서 인정함.\n- 아    래 -",
         "등)", " 가. 발작성 야간 혈색소뇨증(PNH: Paroxysmal Nocturnal Hemoglobinuria)",
         "Eculizumab 주사제 (품명: 솔리리스주 등)"),
        ("[131]\nTriamcinolone", "허가사항 범위 내에서 인정함.\n\n- 아    래 -\n",
         "acetonide\n주사제(품명:\n마카이드주)", "\n○ 당뇨병성 황반부종",
         "Triamcinolone acetonide 주사제(품명: 마카이드주)"),
    ],
)
def test_split_blocks_restores_title_across_table_page_break(
    source_title: str, body_opening: str, tail: str, body_continuation: str, title: str,
) -> None:
    text = f"{source_title}\n\n{body_opening}\n- 97 -\n구  분\n세부인정기준 및 방법\n{tail}\n{body_continuation}"
    (entry,) = ingest.split_blocks(text)
    assert entry["title"] == title
    expected_body = f"{body_opening}\n{body_continuation}"
    assert entry["body"] == expected_body

    (without_table_header,) = ingest.split_blocks(text.replace("세부인정기준 및 방법\n", ""))
    assert tail in without_table_header["body"]


@pytest.mark.parametrize("header", ["[131]", "[일반원칙] 일회용 인공누액제\n[일반원칙]"])
def test_split_blocks_keeps_all_artificial_tear_products_in_title(header: str) -> None:
    text = (
        f"{header}\n일회용 인공누액제\n\nSodium hyaluronate\n(품명: 알론점안액 등),\n\n"
        "Carboxymethylcellulose\n(품명: 리프레쉬플러스 \n점안액0.5% 등),\n\n"
        "Polysorbate 80\n(품명: 아이듀점안액 등),\n\n"
        "Polyethyleneglycol 400+Propyleneglycol (품명: 시스폴점안액),\n\n"
        "Diquafosol\n(품명: 디쿠아스-에스 \n점안액 3% 등),\n\n"
        "Rebamipide\n(품명: 레바아이점안액 등),\n\n"
        "Cyclosporine0.05%\n(품명: 레스타시스점안액 등),\n\n"
        "Cyclosporine0.1%\n(품명: 아이커비스점안액)\n"
        "1. 각 약제의 “세부사항” 범위 내에서 요양급여 함을 원칙으로 함."
    )
    (entry,) = ingest.split_blocks(text)
    _, _, title = text.partition("\n일회용 인공누액제\n")
    products, _, _ = title.partition("\n1. ")
    assert entry["title"] == "일회용 인공누액제 " + " ".join(products.split())
    assert entry["body"] == "1. 각 약제의 “세부사항” 범위 내에서 요양급여 함을 원칙으로 함."


def test_split_annex_keeps_distinct_inline_titles_in_the_same_class() -> None:
    text = "[142] 면역억제제\n[142] A 주사제 (품명: 예시주)\n1. 첫째 기준\n[142] B 주사제\n1. 둘째 기준"

    assert [(entry["title"], entry["body"], entry["class_header"]) for entry in ingest.split_blocks(text)] == [
        ("A 주사제 (품명: 예시주)", "1. 첫째 기준", "[142] 면역억제제"),
        ("B 주사제", "1. 둘째 기준", "[142] 면역억제제"),
    ]


def test_split_annex_keeps_action_mention_in_body() -> None:
    note = "※ 종전 [삭제] 표시는 참고 사항이다."
    text = f"[변경]\n[142] A (품명: 예시주)\n1. 첫째 기준\n{note}\n[143] B (품명: 다른주)\n1. 둘째 기준"

    first, second = ingest.split_blocks(text)
    assert first["body"] == f"1. 첫째 기준\n{note}"
    assert second["action"] == "변경"


def test_split_annex_stops_title_at_next_action_heading() -> None:
    text = "[삭제]\n[142]\nA 주사제\n[변경]\n[143] B (품명: 다른주)\n1. 둘째 기준"

    assert [(entry["title"], entry["action"], entry["body"]) for entry in ingest.split_blocks(text)] == [
        ("A 주사제", "삭제", ""),
        ("B (품명: 다른주)", "변경", "1. 둘째 기준"),
    ]


@pytest.mark.parametrize(("wrapped", "expected"), [
    ("심퍼니프리필드시\n린지주", "심퍼니프리필드시 린지주"),
    ("트렘피어프리 \n필드시린지주", "트렘피어프리 필드시린지주"),
    ("라파뮨\n 시럽", "라파뮨 시럽"),
    ("에피디올렉스 내복액", "에피디올렉스 내복액"),
])
def test_split_annex_preserves_source_spacing_in_wrapped_product_name(wrapped: str, expected: str) -> None:
    (entry,) = ingest.split_blocks(f"[142]\nA 주사제\n(품명: {wrapped})\n1. 기준")
    assert entry["title"] == f"A 주사제 (품명: {expected})"


def test_round_two_splits_korean_inline_title() -> None:
    text = "[142] 면역억제제\n[142] A 주사제 (품명: 예시주)\n1. 첫째 기준\n[142] 한글성분 주사제\n1. 둘째 기준"
    assert [(item["title"], item["body"], item["class_header"]) for item in ingest.split_blocks(text)] == [
        ("A 주사제 (품명: 예시주)", "1. 첫째 기준", "[142] 면역억제제"),
        ("한글성분 주사제", "1. 둘째 기준", "[142] 면역억제제"),
    ]


def test_round_two_removes_inline_title_repeated_after_table_header() -> None:
    title = "[142] A 주사제 (품명: 예시주)"
    text = f"[변경]\n{title}\n1. 앞 기준\n- 2 -\n구분\n세부인정기준 및 방법\n{title}\n2. 뒤 기준"
    (item,) = ingest.split_blocks(text)
    assert item["body"] == "1. 앞 기준\n2. 뒤 기준"


@pytest.mark.parametrize("heading", ["2. 약제별 세부인정 기준 및 방법 [삭제]", "2. 약제별\n세부인정 기준 및 방법\n[삭제]",
                                     "Ⅱ.\n약제\n2.\n약제별 세부인정 기준 및 방법\n[삭제]"])
def test_round_two_reads_numbered_action_heading(heading: str) -> None:
    text = f"[변경]\n[142] A 주사제 (품명: 예시주)\n1. 첫째 기준\n{heading}\n[142] B 주사제\n1. 둘째 기준"
    first, second = ingest.split_blocks(text)
    assert first["body"] == "1. 첫째 기준"
    assert second["action"] == "삭제"


def test_round_two_keeps_bare_action_inside_prose() -> None:
    text = "[변경]\n[142] A 주사제 (품명: 예시주)\n1. 첫째 기준\n설명 앞줄\n[삭제]\n설명 뒷줄\n[142] B 주사제\n1. 둘째 기준"
    first, second = ingest.split_blocks(text)
    assert first["body"] == "1. 첫째 기준\n설명 앞줄\n[삭제]\n설명 뒷줄"
    assert second["action"] == "변경"


@pytest.mark.parametrize("title", ["A 주사제 (품명: 예시주)  ", "B 주사제"])
def test_round_two_keeps_first_prose_line_out_of_title(title: str) -> None:
    (item,) = ingest.split_blocks(f"[142] {title}\n급여대상에 한함.\n1. 다음 조건")
    assert item["title"] == title.rstrip()
    assert item["body"] == "급여대상에 한함.\n1. 다음 조건"


@pytest.mark.parametrize(("page", "positioned", "expected"), [
    ("트렘피어프리\n필드시린지주", None, "트렘피어프리 필드시린지주"),
    ("트렘피어프리필드시린지주", "트렘피어프리 필드시린지주", "트렘피어프리 필드시린지주"),
    ("심퍼니프리필드시 린지주(예시)", "심퍼니프리필드시린지주(예시)", "심퍼니프리필드시린지주(예시)"),
])
def test_round_two_uses_source_product_boundaries(page: str, positioned: str | None, expected: str) -> None:
    def annex(product: str) -> str:
        return f"[142] A 주사제 (품명: {product})\n1. 보기"

    if positioned is None:
        entries = ingest.split_blocks(annex(page))
    else:
        entries, _ = ingest._existing_annex_text(ingest.split_blocks(annex(positioned)), annex(page))
    assert [item["title"] for item in entries] == [f"A 주사제 (품명: {expected})"]


@pytest.mark.parametrize("title_prefix", ["[142] ", ""])
def test_positioned_title_and_body_keep_their_column_boundaries(title_prefix: str) -> None:
    table = _table(
        [(True, "구분"), (True, "세부인정기준 및 방법")],
        [(False, "[142] A 주사제 (품명: 예시주)"), (False, "1. 첫째 기준\n[삭제]\n본문 설명")],
        [(False, f"{title_prefix}한글성분 주사제"), (False, "급여대상에 한함\n1. 둘째 기준")],
    )
    table.update(index=0, section=0, paragraph=2, control=0)
    extracted = documents._reconstruct_tables(
        [table], [(None, "[변경]"), (None, "[142] 면역억제제"), ((0, 2, 0), "")],
    )
    first, second = ingest.split_blocks(extracted)
    assert first["action"] == second["action"] == "변경"
    assert first["body"] == "1. 첫째 기준\n[삭제]\n본문 설명"
    assert (second["class_header"], second["title"], second["body"]) == (
        "[142] 면역억제제", "한글성분 주사제", "급여대상에 한함\n1. 둘째 기준",
    )


def test_pdf_page_fallback_keeps_uncertain_product_boundary() -> None:
    pdf_text = documents.ExtractedText("[142] A 주사제 (품명: 심퍼니프리필드시\n린지주)\n1. 보기", [])
    (item,) = ingest.split_blocks(pdf_text)
    assert item["title"] == "A 주사제 (품명: 심퍼니프리필드시 린지주)"
