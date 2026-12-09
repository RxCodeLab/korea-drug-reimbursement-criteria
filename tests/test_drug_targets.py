import gzip
import hashlib
import json
import re
from pathlib import Path

import pytest

from drug_criteria.contracts.coverage_dates import member_state
from drug_criteria.contracts.ingredient_keys import base_key, composition_key
from drug_criteria.contracts.relations import finish
from drug_criteria.search.drug_targets import (
    TARGET_CODES, TARGET_INDEX, assemble_targets, code_shard, permit_mismatches, resolve_targets, target_files,
    target_slugs,
)
from drug_criteria.site.targets import permit_member, product_member, target_pages
from drug_criteria.verify import relation_publication as publication


FIXTURE = json.loads((Path(__file__).parent / "fixtures" / "drug_target_lookup.json").read_text(encoding="utf-8"))
DIGEST = "b" * 64
REGIMEN_QUOTE = "가상 요법 제목"


def mohw(role="subject", quote="Pregabalin 경구제"):
    return {"role": role, "publisher": "보건복지부", "notice_no": "2024-10", "sequence": "2100000000001",
            "attachment": {"ordinal": 1, "sha256": DIGEST}, "locator": {"block": "[119]pregabalin경구제"},
            "field": "title", "series": "mohw_drug", "revision_id": "1111111111111111", "quote": quote}


def revision(identifier="1111111111111111", start="20240201"):
    return {"type": "revision", "series": "mohw_drug", "id": identifier, "item_id": "[119]pregabalin경구제",
            "notice_no": "2024-10", "valid_from": start, "label": "Pregabalin 경구제"}


def applies(target, **changes):
    base = {"kind": "applies_to", "subject": revision(), "target": target, "evidence": [mohw()],
            "interval": {"start": "20240201", "end": None}, "method": "title_ingredient",
            "review": {"status": "confirmed"}, "attributes": {"route": "경구제", "named_at": "title"}}
    base.update(changes)
    return finish(base)


def regimen():
    evidence = {"role": "subject", "publisher": "건강보험심사평가원", "notice_no": "2025-210", "series": "hira_onc",
                "revision_id": "2222222222222222", "field": "title", "quote": REGIMEN_QUOTE,
                "attachment": {"artifact": "onc/compilation-2025-210.pdf", "sha256": DIGEST},
                "locator": {"artifact": "onc/compilation-2025-210.pdf", "page": 50, "table": 1, "row": 1}}
    return finish({"kind": "parent_of", "subject": {"type": "regimen", "id": "Ⅰ/1/1", "label": REGIMEN_QUOTE,
                                                    "notice_no": "2025-210", "revision_id": "2222222222222222",
                                                    "series": "hira_onc"},
                   "target": {"type": "ingredient", "id": "etoposide", "label": "etoposide"},
                   "evidence": [evidence], "interval": {"start": "20251001", "end": None}, "method": "regimen_title",
                   "review": {"status": "confirmed"},
                   "attributes": {"anchor": ["hira_onc", "2222222222222222"], "regimen_components": 2}})


PREGABALIN = {"type": "ingredient", "id": "pregabalin", "label": "Pregabalin"}
COMBINATION = {"type": "ingredient_combination", "id": "sacubitril + valsartan", "label": "Sacubitril + Valsartan",
               "parts": ["sacubitril", "valsartan"]}


def report(records, failed=()):
    return [{"id": record["id"], "ok": record["id"] not in failed} for record in records]


def product(code, name, ingredient="111501ATB", coverage="급여"):
    return {"insurance_code": code, "name": name, "manufacturer": "제조사", "ingredient_code": ingredient,
            "coverage": coverage, "ceiling_price": "500", "effective_date": "20240101", "prescription": "전문",
            "unit": "1정"}


def permit(seq, english, korean, edi, permit_date="20200101", cancel_date=""):
    return {"item_seq": seq, "item_name": f"품목 {seq}", "entp_name": "업체", "permit_date": permit_date,
            "cancel_date": cancel_date, "status": "취하" if cancel_date else "정상", "main_item_ingr": korean,
            "main_item_ingr_eng": english, "edi_code": edi}


def test_base_keys_strip_salts_but_keep_salt_named_ingredients():
    assert base_key("Donepezil Hydrochloride Hydrate") == "donepezil"
    assert base_key("Valsartan Sodium Hydrate") == "valsartan"
    assert base_key("Blood Coagulation Factor VIII, Rurioctocog Alpha Pegol (rDNA") == "rurioctocog alfa pegol"
    assert base_key("Calcium Acetate") == "calcium acetate"
    assert base_key("Sodium Bicarbonate") == "sodium bicarbonate"
    assert composition_key(["Sacubitril", "Valsartan Sodium Hydrate"]) == {"sacubitril", "valsartan"}


def test_publication_keeps_confirmed_and_verified_relations_only():
    confirmed, failed = applies(PREGABALIN), applies(COMBINATION)
    candidate = finish({"kind": "candidate", "subject": revision(), "target": PREGABALIN, "evidence": [mohw()],
                        "interval": {"start": "20240201", "end": None}, "method": "title_match",
                        "review": {"status": "candidate"}, "attributes": {}})
    published = publication.publishable([confirmed, failed, candidate], report([confirmed, failed, candidate], {failed["id"]}))
    assert [record["id"] for record in published] == [confirmed["id"]]
    assert published[0]["attributes"] == {"route": "경구제"}


def candidate_regimen(target_id="pregabalin"):
    record = dict(regimen())
    record.update(kind="candidate", review={"status": "candidate"},
                  target={"type": "ingredient", "id": target_id, "label": target_id},
                  attributes={"anchor": ["hira_onc", "2222222222222222"], "reason": "쪽 안에서 행을 특정하지 못함"})
    record.pop("id")
    return finish(record)


def located(records, failed=()):
    return [{"id": record["id"], "ok": record["id"] not in failed,
             "evidence": [{"ok": record["id"] not in failed} for _ in record["evidence"]]} for record in records]


def test_candidates_are_published_only_when_their_evidence_is_located():
    confirmed, shown, hidden = applies(PREGABALIN), candidate_regimen(), candidate_regimen("etoposide")
    published = publication.publishable([confirmed, shown, hidden], report([confirmed]),
                                        located([shown, hidden], {hidden["id"]}))
    assert [(record["id"], record["status"]) for record in published] == [
        (confirmed["id"], "confirmed"), (shown["id"], "candidate")]
    assert "quote" not in published[1]["evidence"][0]


def test_licence_controls_what_evidence_shows():
    shown = publication.evidence_view(applies(PREGABALIN)["evidence"][0])
    assert shown["quote"] == "Pregabalin 경구제"
    assert shown["url"].endswith("admRulSeq=2100000000001")
    booklet = publication.project(regimen())["evidence"][0]
    assert "quote" not in booklet and booklet["mode"] == "쪽 링크만"
    assert booklet["url"].endswith("#page=50")
    board = dict(booklet_evidence := regimen()["evidence"][0], locator={"artifact": "onc/attachments/45661-5.bin"})
    assert publication.evidence_view(board)["url"].endswith("brdScnBltNo=4&brdBltNo=45661")
    assert booklet_evidence["publication"]["mode"] == "쪽 링크만"
    hidden = dict(applies(PREGABALIN)["evidence"][0], publication={"licence": "", "mode": "게시 안 함", "publisher": "보건복지부"})
    assert publication.evidence_view(hidden) is None


def test_pinned_failures_pass_and_a_new_failure_stops_the_build(tmp_path):
    first, second = applies(PREGABALIN), applies(COMBINATION)
    rows = report([first, second], {first["id"]})
    assert publication.gate(rows, frozenset({first["id"]})) == [first["id"]]
    rows = report([first, second], {first["id"], second["id"]})
    with pytest.raises(publication.RelationPublicationError, match="고정 목록에 없는"):
        publication.gate(rows, frozenset({first["id"]}))


def write_folder(folder, records, rows, digests, targets=None, candidates=()):
    folder.mkdir()
    lines = lambda values: "".join(json.dumps(value, ensure_ascii=False) + "\n" for value in values)
    (folder / "relations.jsonl").write_text(lines(records), encoding="utf-8")
    (folder / "verification.jsonl").write_text(lines(rows), encoding="utf-8")
    (folder / publication.CANDIDATE_REPORT).write_text(lines(candidates), encoding="utf-8")
    (folder / publication.TITLE_TARGETS).write_text(json.dumps(targets or {}), encoding="utf-8")
    manifest = publication.publication_manifest(digests, rows, records, targets or {}, candidates)
    (folder / publication.MANIFEST).write_text(json.dumps(manifest), encoding="utf-8")


def test_build_reads_only_relations_made_from_the_current_ledgers(tmp_path):
    records = [applies(PREGABALIN), applies(COMBINATION)]
    rows = report(records, {records[1]["id"]})
    digests = {"mohw_drug": "x"}
    write_folder(tmp_path / "relations", records, rows, digests)
    published, _ = publication.load_publication(tmp_path / "relations", digests, frozenset({records[1]["id"]}))
    assert [record["id"] for record in published] == [records[0]["id"]]
    with pytest.raises(publication.RelationPublicationError, match="현재 원장"):
        publication.load_publication(tmp_path / "relations", {"mohw_drug": "y"}, frozenset({records[1]["id"]}))
    with pytest.raises(publication.RelationPublicationError, match="고정 목록에 없는"):
        publication.load_publication(tmp_path / "relations", digests, frozenset())
    (tmp_path / "relations" / "relations.jsonl").write_text(json.dumps(records[0]) + "\n", encoding="utf-8")
    with pytest.raises(publication.RelationPublicationError, match="매니페스트"):
        publication.load_publication(tmp_path / "relations", digests, frozenset({records[1]["id"]}))
    with pytest.raises(publication.RelationPublicationError, match="읽을 수 없습니다"):
        publication.load_publication(tmp_path / "missing", digests, frozenset())


def test_build_reads_located_candidates_and_rejects_an_edited_candidate_report(tmp_path):
    records = [applies(PREGABALIN), candidate_regimen()]
    write_folder(tmp_path / "relations", records, report(records[:1]), {"mohw_drug": "x"},
                 candidates=located(records[1:]))
    published, _ = publication.load_publication(tmp_path / "relations", {"mohw_drug": "x"}, frozenset())
    assert [record["status"] for record in published] == ["confirmed", "candidate"]
    (tmp_path / "relations" / publication.CANDIDATE_REPORT).write_text("", encoding="utf-8")
    with pytest.raises(publication.RelationPublicationError, match="매니페스트"):
        publication.load_publication(tmp_path / "relations", {"mohw_drug": "x"}, frozenset())


def test_pinned_failure_list_is_well_formed():
    assert len(publication.pinned_failures()) == 5


def assembled():
    records = [applies(PREGABALIN), applies(COMBINATION, subject=revision("3333333333333333", "20230101")), regimen()]
    candidates = [candidate_regimen(), candidate_regimen("nivolumab")]
    relations = publication.publishable([*records, *candidates], report(records), located(candidates))
    products = [product("653004940", "리가린캡슐75mg"), product("653004941", "다른 캡슐", "222201ATB"),
                product("073001020", "엔트레스토정", "511100ATB")]
    permits = [permit("1", "Pregabalin", "[M1]프레가발린", "653004940"),
               permit("2", "Pregabalin", "[M1]프레가발린", "653004941", cancel_date="20240501"),
               permit("3", "Sacubitril/Valsartan Sodium Hydrate", "[M2]사쿠비트릴·발사르탄나트륨수화물", "073001020")]
    return assemble_targets(relations, {}, [], products, permits), products, permits


def test_targets_collect_criteria_products_permits_and_regimens():
    targets, products, _ = assembled()
    assert sorted(targets) == ["etoposide", "pregabalin", "sacubitril + valsartan"]
    assert len(targets["pregabalin"]["candidates"]) == 1 and not targets["pregabalin"]["regimens"]
    pregabalin = targets["pregabalin"]
    assert pregabalin["products"] == {"653004940", "653004941"}
    assert pregabalin["ingredient_codes"] == {"111501ATB", "222201ATB"}
    assert pregabalin["korean_names"] == {"프레가발린"}
    assert targets["sacubitril + valsartan"]["products"] == {"073001020"}
    assert len(targets["etoposide"]["regimens"]) == 1
    slugs = target_slugs(targets)
    assert slugs["sacubitril + valsartan"] == "sacubitril-valsartan"
    index, files = target_files(targets, products, slugs)
    loaded = json.loads(index)
    shards = {path.removeprefix(TARGET_CODES + "/").removesuffix(".json"): json.loads(content)
              for path, content in files.items()}
    assert loaded["shards"].keys() == shards.keys()
    assert [row["id"] for row in resolve_targets(loaded, shards, "073001020")] == ["sacubitril + valsartan"]
    assert [row["id"] for row in resolve_targets(loaded, shards, "프레가발린")] == ["pregabalin"]


def test_salt_and_ester_forms_merge_into_one_active_moiety_target():
    salt = {"type": "ingredient", "id": "methylprednisolone sodium succinate", "label": "Methylprednisolone sodium succinate"}
    plain = {"type": "ingredient", "id": "methylprednisolone", "label": "Methylprednisolone"}
    fumarate = {"type": "ingredient", "id": "vonoprazan fumarate", "label": "Vonoprazan fumarate"}
    tosylate = {"type": "ingredient", "id": "vonoprazan tosylate", "label": "Vonoprazan tosylate"}
    relations = [applies(salt), applies(plain, subject=revision("4444444444444444")),
                 applies(fumarate, subject=revision("5555555555555555")), applies(tosylate, subject=revision("6666666666666666"))]
    products = [product("111111111", "주사(메틸프레드니솔론숙신산나트륨)", "193302BIJ"),
                product("222222222", "정(메틸프레드니솔론)", "193301ATB")]
    permits = [permit("1", "Methylprednisolone Sodium Succinate", "[M]메틸프레드니솔론숙신산나트륨", "111111111"),
               permit("2", "Methylprednisolone", "[M]메틸프레드니솔론", "222222222")]
    targets = assemble_targets(relations, {}, [], products, permits)
    assert sorted(targets) == ["methylprednisolone", "vonoprazan"]
    assert targets["methylprednisolone"]["products"] == {"111111111", "222222222"}
    assert targets["methylprednisolone"]["forms"] == ["Methylprednisolone sodium succinate"]
    assert len(targets["methylprednisolone"]["applies"]) == 2
    assert targets["vonoprazan"]["label"] == "Vonoprazan"
    assert targets["vonoprazan"]["forms"] == ["Vonoprazan fumarate", "Vonoprazan tosylate"]


def test_products_attach_by_ingredient_code_and_disagreeing_rows_go_to_review():
    from drug_criteria.search.product_membership import ProductMembership

    rows = [product("100000001", "가정(메틸프레드니솔론)_(4mg/1정)", "193301ATB"),
            product("100000002", "나정(메틸프레드니솔론)_(4mg/1정)", "193301ATB"),
            product("100000003", "다정_(16mg/1정)", "193302ATB"),
            product("100000004", "라정(시메티딘)_(4mg/1정)", "193301ATB"),
            product("100000005", "마정", "A0050701")]
    permits = [permit("1", "Methylprednisolone", "[M]메틸프레드니솔론", "100000001"),
               permit("2", "Cimetidine", "[M]시메티딘", "")]
    membership = ProductMembership(rows, permits)
    assert membership.members == {code: frozenset({"methylprednisolone"})
                                  for code in ("100000001", "100000002", "100000003")}
    [held] = membership.review
    assert held["insurance_code"] == "100000004"
    assert held["code_ingredients"] == ["methylprednisolone"] and held["name_ingredients"] == [["cimetidine"]]


@pytest.mark.parametrize("case", FIXTURE["cases"], ids=lambda case: case["phrase"])
def test_lookup_matches_browser_fixture(case):
    assert resolve_targets(FIXTURE["index"], FIXTURE["shards"], case["phrase"]) == case["expected"]
    assert code_shard("653004940") == "653"


@pytest.mark.parametrize(("day", "state"), [
    ("20191231", "시행 전"), ("20200101", "시행 중"), ("20240430", "시행 중"), ("20240501", "종료"),
    ("20241201", "종료"),
])
def test_permit_dates_use_the_shared_evaluator(day, state):
    member = permit_member(permit("2", "Pregabalin", "[M1]프레가발린", "", cancel_date="20240501"), "20241208")
    assert member_state(member, day) == state


def test_permit_after_its_last_check_is_unknown():
    member = permit_member(permit("1", "Pregabalin", "[M1]프레가발린", ""), "20241208")
    assert member_state(member, "20241208") == "시행 중"
    assert member_state(member, "20241209") == "해당일 확인 불가"


@pytest.mark.parametrize(("coverage", "day", "state"), [
    ("급여", "20241208", "시행 중"), ("급여", "20241207", "해당일 확인 불가"), ("급여", "20241209", "해당일 확인 불가"),
    ("삭제", "20240101", "해당일 확인 불가"), ("삭제", "20241207", "해당일 확인 불가"), ("삭제", "20241208", "종료"),
    ("삭제", "20241209", "해당일 확인 불가"),
])
def test_price_list_rows_prove_only_their_fetch_day(coverage, day, state):
    assert member_state(product_member(product("1", "품목", coverage=coverage), "20241208"), day) == state


def page_inputs():
    targets, products, permits = assembled()
    record = {"identity": "[119]pregabalin경구제", "sequence": "2100000000001", "attachment_ordinal": 1,
              "attachment_sha256": DIGEST, "title": "Pregabalin 경구제", "effective_date": "20240201",
              "notice_number": "2024-10", "action": "신설"}
    member = {"item_id": record["identity"], "revision_id": "2100000000001", "attachment_ordinal": 1, "kind": "operative",
              "valid_from": "20240201", "valid_to": None, "unverified_from": None,
              "proof": [{"checked_through": "20241208"}], "ledger_revision_id": "1111111111111111"}
    catalog = [{"identity": record["identity"], "path": "criteria/pregabalin.html"}]
    members = {(record["identity"], "2100000000001", 1): member}
    pages = dict(target_pages(targets, target_slugs(targets), groups=[[record]], catalog=catalog, members=members,
                              products=products, permits=permits, fetched_on="20241208", mfds_checked="20241208",
                              footer="바닥글"))
    return pages


def test_target_page_has_every_block_with_row_states_and_sources():
    pages = page_inputs()
    page = pages["targets/drug/pregabalin.html"]
    for heading in ("① 진료일에 시행 중인 급여기준", "② 개정 이력", "③ 관련 근거", "④ 약가기준 품목", "⑤ 식약처 허가"):
        assert heading in page
    assert "⑥" not in page and 'id="target-hira"' not in page
    assert page.index('id="target-permits"') < page.index('<p class="meta">이 사이트에 자료 없음: 심평원 약제 기준</p>')
    assert 'href="../../criteria/pregabalin.html#revision-1111111111111111"' in page
    assert 'data-kind="operative" data-start="20240201"' in page
    assert 'data-kind="snapshot" data-start="20241208"' in page
    assert "고시 제2024-10호" in page and "보건복지부" in page and "admRulSeq=2100000000001" in page
    assert "보험코드 653004940" in page and '<span class="date">적용일 2024-01-01</span>' in page
    assert "품목기준코드 2" in page and '<span class="date">취하 2024-05-01</span>' in page
    assert "바닥글" in page
    assert len(gzip.compress(page.encode())) < 150_000


def test_candidates_sit_in_a_folded_list_outside_the_block_summary():
    page = page_inputs()["targets/drug/pregabalin.html"]
    section = re.search(r'id="target-relations".*?</section>', page, re.S).group(0)
    folded = re.search(r"<details[^>]*data-candidates>.*?</details>", section, re.S).group(0)
    assert "관련 가능 1건" in folded and "관련 가능 · 항암요법 이름이 같은 후보" in folded
    assert "data-candidate-row" in folded and "data-target-row" not in folded
    assert "data-target-row" not in section
    assert re.search(r"data-block-summary>미수록<", section)
    assert REGIMEN_QUOTE not in page and "#page=50" in folded
    assert "data-candidates" not in page_inputs()["targets/drug/sacubitril-valsartan.html"]


def mismatch_permits():
    return [permit("10", "Blood Coagulation Factor VIII, Rurioctocog Alpha Pegol (rDNA)",
                   "[M1]혈액응고인자VIII, 루리옥토코그알파페골(유전자재조합)", ""),
            permit("11", "Blood Coagulation Factor VIII, Rurioctocog Alpha Pegol (rDNA)",
                   "[M2]옥토코그알파(혈액응고인자VIII,유전자재조합)", ""),
            permit("20", "Esomeprazole Magnesium Trihydrate", "[M3]에스오메프라졸마그네슘삼수화물", ""),
            permit("21", "Esomeprazole", "[M4]에스오메프라졸", ""),
            permit("22", "Esomeprazole Magnesium", "[M5]에스오메프라졸마그네슘염", ""),
            permit("30", "Ranitidine Hydrochloride", "[M6]염산라니티딘", ""),
            permit("31", "Ranitidine", "[M7]라니티딘", ""),
            permit("40", "Thymomodulin", "[M8]치모모둘린", ""),
            permit("41", "Thymomodulin", "[M9]티모모둘린", ""),
            permit("50", "Glucose", "[M10]포도당", ""),
            permit("51", "Glucose", "[M11]글루코스", "")]


def test_korean_name_that_disagrees_with_the_english_key_is_not_attached():
    found = permit_mismatches(mismatch_permits())
    assert list(found) == ["11"]
    assert found["11"]["korean"] == "옥토코그알파(혈액응고인자VIII,유전자재조합)"
    assert found["11"]["english_key"] == "rurioctocog alfa pegol"
    target = {"type": "ingredient", "id": "rurioctocog alfa pegol", "label": "Rurioctocog alfa pegol"}
    esomeprazole = {"type": "ingredient", "id": "esomeprazole", "label": "Esomeprazole"}
    targets = assemble_targets([applies(target), applies(esomeprazole, subject=revision("5555555555555555"))],
                               {}, [], [], mismatch_permits())
    assert targets["rurioctocog alfa pegol"]["permits"] == {"10"}
    assert "옥토코그알파" not in targets["rurioctocog alfa pegol"]["korean_names"]
    assert targets["esomeprazole"]["permits"] == {"20", "21", "22"}


def test_tracked_mismatch_list_holds_both_names():
    from drug_criteria.cli.build_site import MFDS_REVIEW, unreviewed_mismatches

    entries = json.loads(MFDS_REVIEW.read_text(encoding="utf-8"))["items"]
    assert entries and all(entry["korean"] and entry["english"] and entry["reviewed"] for entry in entries)
    listed = [dict(item, item_seq=entries[0]["item_seq"]) if item["item_seq"] == "11" else item
              for item in mismatch_permits()]
    assert unreviewed_mismatches(listed) == []
    assert [entry["item_seq"] for entry in unreviewed_mismatches(mismatch_permits())] == ["11"]


def test_regimen_rows_link_the_booklet_page_without_its_text():
    page = page_inputs()["targets/drug/etoposide.html"]
    assert "#page=50" in page and "항암요법 구성 약제" in page and "책자 17쪽" in page
    assert REGIMEN_QUOTE not in page


def test_cli_prints_the_target_link(tmp_path, capsys):
    from drug_criteria.cli.search import published_targets

    shard = json.dumps(FIXTURE["shards"]["653"]).encode()
    index = json.dumps(FIXTURE["index"] | {"shards": {"653": hashlib.sha256(shard).hexdigest()}}).encode()
    (tmp_path / "targets" / "codes").mkdir(parents=True)
    (tmp_path / TARGET_INDEX).write_bytes(index)
    (tmp_path / TARGET_CODES / "653.json").write_bytes(shard)
    (tmp_path / "index.html").write_text(
        f'<meta name="search-targets" content="{TARGET_INDEX}" data-sha256="{hashlib.sha256(index).hexdigest()}">',
        encoding="utf-8")
    found = published_targets(tmp_path, "653004940")
    assert [row["reason"] for row in found] == ["약가기준 보험코드 일치: 653004940"]
    assert found[0]["path"] == str(tmp_path / "targets/drug/pregabalin.html")
    (tmp_path / TARGET_CODES / "653.json").write_bytes(b"{}")
    assert published_targets(tmp_path, "653004940") == []
    assert "약제 대상 자료를 확인할 수 없습니다" in capsys.readouterr().err


def test_only_benefit_rows_can_run_and_other_classes_are_counted_apart():
    from drug_criteria.site.targets import block, product_groups

    rows = [product("100000001", "가캡슐_(75mg/1캡슐)", "222801ACH"), product("100000002", "나캡슐_(75mg/1캡슐)", "222801ACH", "비급여"),
            product("100000003", "다캡슐_(150mg/1캡슐)", "222802ACH", "삭제")]
    built, body = product_groups(rows, "20241208")
    markup = block("target-products", "② 약가기준 품목", built, day="20241208", body=body)
    assert re.search(r"data-block-summary>시행 중 1건 · 종료 1건 · 비급여 1건<", markup)
    assert re.search(r'data-coverage-class="비급여">나캡슐_\(75mg/1캡슐\)<p class="meta">[^\n]*?<span class="coverage-class">비급여</span></p></li>', markup)
    assert markup.index("75mg/1캡슐 · 급여 1 · 비급여 1 · 222801ACH") < markup.index("150mg/1캡슐 · 삭제 1 · 222802ACH")
    assert markup.count("<details") == 2


def test_target_page_folds_history_and_export_permits_and_names_forms():
    targets, products, permits = assembled()
    target = targets["pregabalin"] | {"forms": ["Pregabalin besylate"], "combinations": ["sacubitril + valsartan"]}
    from drug_criteria.site.targets import target_page

    exported = permit("9", "Pregabalin", "[M1]프레가발린", "") | {"item_name": "리가린캡슐(수출용)"}
    target["permits"] = target["permits"] | {"9"}
    slugs = target_slugs(targets)
    _, page = target_page(target, "pregabalin", lookup={}, products={row["insurance_code"]: row for row in products},
                          permits={item["item_seq"]: item for item in [*permits, exported]}, hira_records={},
                          fetched_on="20241208", mfds_checked="20241208", collected="20241208", slugs=slugs,
                          labels={key: value["label"] for key, value in targets.items()}, day="20241208")
    assert "<dt>포함 형태</dt><dd>Pregabalin besylate</dd>" in page
    assert 'href="../../targets/drug/sacubitril-valsartan.html"' in page
    nav = re.search(r'<nav class="target-jump meta"[^>]*>(.*?)</nav>', page).group(1)
    assert 'href="#target-criteria"' not in nav and '<a href="#target-permits">③ 식약처 허가 <span data-jump-count>3</span></a>' in nav
    assert 'id="target-history"' not in page and "자료 없음: 진료일에 시행 중인 급여기준 · 심평원 약제 기준 · 개정 이력" in page
    assert page.index('id="target-relations"') < page.index('id="target-permits"') < page.index('id="target-empty"')
    assert "<summary>허가 2건 보기</summary>" in page and "<summary>수출용 허가 1건 보기</summary>" in page
    permits_block = re.search(r'id="target-permits".*?</section>', page, re.S).group(0)
    assert permits_block.count("식품의약품안전처") == 1


def test_one_regimen_row_lists_each_relation_notice_and_interval():
    from drug_criteria.site.targets import regimen_row

    first = regimen()
    later = finish({key: value for key, value in first.items() if key not in ("id", "schema_version")}
                   | {"subject": first["subject"] | {"notice_no": "2026-88", "revision_id": "3333333333333333",
                                                     "indication": "신장암(Kidney Cancer) · 고식적요법(palliative)"},
                      "interval": {"start": "20260402", "end": None}})
    first = finish({key: value for key, value in first.items() if key not in ("id", "schema_version")}
                   | {"interval": {"start": "20251001", "end": "20260402"}})
    projected = publication.publishable([first, later], report([first, later]))
    markup, member = regimen_row(projected, {}, "20261208")
    assert markup.count("<li") == 1 and REGIMEN_QUOTE not in markup
    assert "제2025-210호 2025-10-01~2026-04-01" in markup and "제2026-88호 2026-04-02 시행" in markup
    assert "신장암(Kidney Cancer)" in markup and member["valid_from"] == "20251001" and member["valid_to"] is None


def test_discretionary_rows_run_like_benefit_rows_and_keep_their_label():
    from drug_criteria.site.targets import block, product_groups

    rows = [product("100000001", "가패취_(1매)", "646900ATD", "임의불가"), product("100000002", "나캡슐_(1캡슐)", "646900ATD", "비급여")]
    built, body = product_groups(rows, "20241208")
    markup = block("target-products", "② 약가기준 품목", built, day="20241208", body=body)
    assert re.search(r"data-block-summary>시행 중 1건 · 비급여 1건<", markup)
    assert 'data-coverage-class="임의불가"' not in markup and "임의불가 · " in markup


def titled(target, identifier, title):
    return applies(target, subject=revision(identifier) | {"label": title})


def test_zero_product_target_takes_the_moiety_or_code_of_its_title_brand():
    cyclosporin = {"type": "ingredient", "id": "cyclosporin", "label": "Cyclosporin"}
    aztreonam = {"type": "ingredient", "id": "aztreonam", "label": "Aztreonam"}
    relations = [titled(cyclosporin, "4444444444444444", "Cyclosporin 0.05% 외용제(품명: 레스타시스점안액 등)"),
                 titled(aztreonam, "5555555555555555", "Aztreonam 주사제 (품명: 메작탐주사 등)")]
    products = [product("111111111", "레스타시스점안액0.05%(사이클로스포린)_(0.4mL)", "137302CED"),
                product("222222222", "메작탐주사1그램_(1g/1병)", "113001BIJ"),
                product("333333333", "다른아즈트레오남주_(1g/1병)", "113001BIJ", "삭제")]
    permits = [permit("1", "Cyclosporine", "[M]사이클로스포린", "111111111")]
    targets = assemble_targets(relations, {}, [], products, permits)
    assert sorted(targets) == ["aztreonam", "cyclosporine"]
    assert targets["cyclosporine"]["products"] == {"111111111"} and targets["cyclosporine"]["forms"] == ["Cyclosporin"]
    assert targets["aztreonam"]["products"] == {"222222222", "333333333"}
    assert {merge["rule"] for target in targets.values() for merge in target["brand_merges"]} == {
        "품명 품목의 성분", "품명 품목의 주성분코드"}


def test_salt_only_compounds_and_title_typos_keep_their_active_moiety():
    from drug_criteria.search.product_membership import Moieties

    moiety = Moieties(["dimethyl fumarate", "potassium", "potassium citrate", "esomeprazole magnesium trihydrate",
                       "lamivudine", "zidovudine"])
    assert moiety("dimethyl fumarate") == "dimethyl fumarate"
    assert moiety("potassium citrate") == "potassium citrate"
    assert moiety("anhydrous sodium sulfate") == "sodium sulfate"
    assert moiety("esomeprazole magnesium trihydrate") == "esomeprazole"
    assert moiety("esomeprazol") == "esomeprazole"
    assert moiety("caffeine and sodium benzoate") == "caffeine and sodium benzoate"
    assert moiety("l lysine") == "lysine"
    assert moiety.split("lamivudine zidovudine", {"lamivudine", "zidovudine"}) == ["lamivudine", "zidovudine"]


def test_cross_check_ignores_wording_and_holds_only_disagreeing_moieties():
    from drug_criteria.search.product_membership import Moieties, agrees

    assert not agrees(frozenset({"ginkgo leaf extract"}), frozenset({"ginkgo biloba leaf extract"}))
    assert Moieties(["ginkgo biloba leaf extract"])("ginkgo leaf extract") == "ginkgo biloba leaf extract"
    assert agrees(frozenset({"amoxicillin", "potassium clavulanate"}), frozenset({"amoxicillin", "clavulanate"}))
    assert agrees(frozenset({"cefotiam", "sodium carbonate"}), frozenset({"cefotiam"}))
    assert agrees(frozenset({"5 fluorourasil"}), frozenset({"fluorouracil"}))
    assert not agrees(frozenset({"acetaminophen", "chlorzoxazone"}), frozenset({"baclofen"}))


def test_candidate_row_names_its_own_notice_and_marks_previous_edition_evidence():
    from drug_criteria.site.targets import relation_row

    base = candidate_regimen("nivolumab")
    record = finish({key: value for key, value in base.items() if key not in ("id", "schema_version")}
                    | {"subject": base["subject"] | {"notice_no": "2026-88"},
                       "interval": {"start": "20260402", "end": None}})
    [projected] = publication.publishable([record], [], located([record]))
    markup, _ = relation_row(projected, {}, candidate=True)
    assert "제2026-88호 · 2026-04-02 시행" in markup
    assert "이전 판 위치 · " in markup


def test_candidate_row_keeps_its_own_notice_when_its_regimen_row_has_none(monkeypatch):
    from drug_criteria.site import targets

    base = candidate_regimen("nivolumab")
    record = finish({key: value for key, value in base.items() if key not in ("id", "schema_version")}
                    | {"subject": base["subject"] | {"notice_no": "2026-88"},
                       "interval": {"start": "20260402", "end": None}})
    [projected] = publication.publishable([record], [], located([record]))
    regimen = {"series": "hira_onc", "notice_number": "", "effective_date": ""}
    monkeypatch.setattr(targets, "node_markup", lambda node, lookup, open_text: ("nivolumab", (regimen, None)))
    markup, _ = targets.relation_row(projected, {}, candidate=True)
    assert "후보 · 제2026-88호 · 2026-04-02 시행 · <a" in markup and ">이전 판 위치 · " in markup


def test_large_mixtures_get_names_in_their_own_order_only():
    from drug_criteria.search.drug_targets import target_names

    parts = [f"amino{index}" for index in range(17)]
    target = {"label": "Mixture", "korean_names": set(), "parts": parts, "combined_names": [tuple(parts)],
              "part_names": [[part] for part in parts]}
    names = target_names(" + ".join(parts), target)
    assert len(names) < 50 and "/".join(parts) in names


def test_water_for_injection_alone_keeps_its_own_identity():
    from drug_criteria.search.product_membership import Moieties

    moiety = Moieties(["water for injection", "sterile water for irrigation", "sodium chloride"])
    assert moiety.identity(["water for injection"]) == frozenset({"water for injection"})
    assert moiety.identity(["sodium chloride", "water for injection"]) == frozenset({"sodium chloride"})


def test_moiety_names_settle_on_one_spelling_whatever_the_word_order():
    from drug_criteria.search.product_membership import Moieties

    moiety = Moieties(["clavulanate potassium", "amoxicillin", "sodium ozagrel", "ozagrel hydrochloride"])
    names = ["clavulanate potassium", "potassium clavulanate", "ozagrel sodium", "sodium ozagrel", "ozagrel hydrochloride"]
    assert [moiety(name) for name in names] == ["clavulanate", "clavulanate", "ozagrel", "ozagrel", "ozagrel"]
    assert all(moiety(moiety(name)) == moiety(name) for name in names)


def test_class_criteria_reach_every_member_composition():
    from types import SimpleNamespace

    from drug_criteria.search.drug_targets import class_targets, routed

    classes = [{"name": "Lipid", "match": "only", "members": ["refined soybean oil", "olive oil", "fish oil"]},
               {"name": "Recombinant blood coagulation factor Ⅸ", "match": "exact",
                "members": ["nonacog alfa", "nonacog gamma"]}]
    members = {"a": frozenset({"refined soybean oil"}), "b": frozenset({"olive oil", "refined soybean oil"}),
               "c": frozenset({"glucose", "refined soybean oil"}), "d": frozenset({"nonacog alfa"}),
               "e": frozenset({"nonacog gamma"}), "f": frozenset({"eftrenonacog alfa"})}
    nodes = {"lipid": {"id": "lipid"}, "recombinant blood coagulation factor ix": {"id": "x"}}
    found = class_targets(nodes, SimpleNamespace(members=members), {}, classes)
    assert found == {"lipid": ["olive oil + refined soybean oil", "refined soybean oil"],
                     "recombinant blood coagulation factor ix": ["nonacog alfa", "nonacog gamma"]}
    record = {"kind": "applies_to", "target": {"id": "recombinant blood coagulation factor ix", "type": "ingredient"}}
    assert [copy["target"]["id"] for copy in routed(record, {}, found)] == ["nonacog alfa", "nonacog gamma"]


def test_greek_suffix_disagreement_holds_the_permit_and_a_tracked_correction_resolves_it():
    from drug_criteria.contracts.moiety_synonyms import PERMIT_CORRECTIONS
    from drug_criteria.search.product_membership import ProductMembership, permit_mismatches

    benefix = {"item_seq": "200606257", "item_name": "베네픽스주", "edi_code": "X1",
               "main_item_ingr": "[M1]혈액응고인자IX, 노나코그-알파(유전자재조합)",
               "main_item_ingr_eng": "[M1]Blood Coagulation Factor Ⅸ, Nonacog Gamma (rDNA)"}
    rixubis = {"item_seq": "201501851", "item_name": "릭수비스주", "edi_code": "X2",
               "main_item_ingr": "[M2]혈액응고인자IX, 노나코그감마(유전자재조합)",
               "main_item_ingr_eng": "[M2]Blood Coagulation Factor Ⅸ, Nonacog Gamma (rDNA)"}
    alfacalcidol = {"item_seq": "1", "item_name": "알파칼시돌", "main_item_ingr": "[M3]알파칼시돌",
                    "main_item_ingr_eng": "[M3]Alfacalcidol"}
    assert set(permit_mismatches([benefix, rixubis, alfacalcidol])) == {"200606257"}
    assert PERMIT_CORRECTIONS["200606257"]["moiety"] == "nonacog alfa"
    products = [{"insurance_code": "X1", "name": "베네픽스주", "ingredient_code": "431701BIJ", "coverage": "급여"},
                {"insurance_code": "X2", "name": "릭수비스주", "ingredient_code": "649701BIJ", "coverage": "급여"}]
    membership = ProductMembership(products, [benefix, rixubis])
    assert membership.members == {"X1": frozenset({"nonacog alfa"}), "X2": frozenset({"nonacog gamma"})}


@pytest.mark.parametrize(("one", "other"), [
    ("codeine", "dihydrocodeine"), ("cortisone", "hydrocortisone"), ("ofloxacin", "levofloxacin"),
    ("cetirizine", "levocetirizine"), ("omeprazole", "esomeprazole"), ("ibuprofen", "dexibuprofen"),
    ("l carnitine", "acetyl l carnitine")])
def test_cross_check_does_not_match_a_name_contained_in_another(one, other):
    from drug_criteria.search.product_membership import agrees

    assert not agrees(frozenset({one}), frozenset({other}))
    assert not agrees(frozenset({other}), frozenset({one}))


def test_cross_check_matches_names_that_differ_only_by_salt_form_or_hydrate_words():
    from drug_criteria.search.product_membership import agrees

    assert agrees(frozenset({"esomeprazole magnesium trihydrate"}), frozenset({"esomeprazole"}))
    assert agrees(frozenset({"risedronate sodium 2.5 hydrate"}), frozenset({"risedronate"}))


def test_counter_ions_leave_a_single_moiety_and_keep_real_combinations():
    from drug_criteria.search.product_membership import Moieties

    moiety = Moieties(["ibuprofen", "l arginine", "aspartic acid", "diclofenac"])
    assert moiety.identity(["ibuprofen", "l arginine"]) == frozenset({"ibuprofen"})
    assert moiety.identity(["diclofenac beta dimethylaminoethanol"]) == frozenset({"diclofenac"})
    assert moiety.identity(["ketorolac tromethamine"]) == frozenset({"ketorolac"})
    assert moiety.identity(["l arginine", "aspartic acid"]) == frozenset({"arginine", "aspartic acid"})
    assert moiety.identity(["l arginine"]) == frozenset({"arginine"})


def test_tracked_starting_materials_and_meglumine_salts_resolve_to_the_active_moiety():
    from drug_criteria.search.product_membership import Moieties

    moiety = Moieties(["dota", "gadolinium oxide", "meglumine", "gadoterate", "meglumine gadopentetate"])
    assert moiety.identity(["dota", "gadolinium oxide", "meglumine"]) == frozenset({"gadoteric acid"})
    assert moiety.identity(["gadoterate"]) == frozenset({"gadoteric acid"})
    assert moiety.identity(["meglumine gadopentetate"]) == frozenset({"gadopentetate"})
    assert moiety.identity(["fosaprepitant dimeglumine"]) == frozenset({"fosaprepitant"})
    assert moiety.identity(["dota", "gadolinium oxide"]) == frozenset({"dota", "gadolinium oxide"})
    assert moiety.identity(["meglumine"]) == frozenset({"meglumine"})


def test_a_name_reused_later_by_another_company_does_not_decide_an_ingredient_code():
    from drug_criteria.search.product_membership import ProductMembership

    rows = [product("100000001", "파나제정", "888801ATE", "삭제"),
            product("100000002", "가나제정(프로나제비)", "888801ATE", "삭제"),
            product("100000003", "다나제정", "888802ATE", "삭제")]
    reused = {**permit("202502949", "Cellulase/Pancreatin", "[M1]셀룰라제|[M2]판크레아틴", ""),
              "item_name": "파나제정", "entp_name": "다른제약(주)"}
    membership = ProductMembership(rows, [reused])
    assert membership.members == {}
    own = {**reused, "item_seq": "201002949", "entp_name": "(주)제조사"}
    assert ProductMembership(rows, [own]).members["100000002"] == frozenset({"cellulase", "pancreatin"})


def test_combination_codes_do_not_borrow_a_single_ingredient_from_the_same_four_digits():
    from drug_criteria.search.product_membership import ProductMembership

    rows = [product("100000001", "가정(리팍시민)", "452001ATB"), product("100000002", "나콜드정", "452000ATB", "비급여"),
            product("100000003", "다정", "452002ATB")]
    permits = [permit("1", "Rifaximin", "[M]리팍시민", "100000001")]
    members = ProductMembership(rows, permits).members
    assert members == {"100000001": frozenset({"rifaximin"}), "100000003": frozenset({"rifaximin"})}


def test_a_mixed_solution_partner_is_the_vehicle_of_the_extract():
    from drug_criteria.search.product_membership import permit_composition

    item = permit("1", "Pelargonium Sidoides 11% Ethanol Extract (1→8~10)·Glycerin Mixed Solution (8:2)",
                  "[M]펠라고니움시도이데스11%에탄올추출물(1→8~10)ㆍ글리세린혼합액(8:2)", "")
    assert permit_composition(item) == frozenset({"pelargonium sidoides ethanol extract"})
    paired = permit("2", "Ivy Leaf Extract/Pelargonium Sidoides Extract·Maltodextrin Mixed Solution (1:4.56)",
                    "[M1]아이비엽엑스|[M2]펠라고니움시도이데스추출물·말토덱스트린혼합물(1:4.56)", "")
    assert permit_composition(paired) == frozenset({"ivy leaf extract", "pelargonium sidoides extract"})


def test_regimen_and_label_names_map_to_the_permitted_moiety():
    from drug_criteria.search.product_membership import Moieties

    moiety = Moieties(["leuprorelin", "calcium folinate", "brentuximab vedotin", "thiotepa", "darunavir ethanolate",
                       "cobicistat silicon dioxide", "grape seed oil extract", "isosorbide dinitrate sustained"])
    expected = {"leuprolide": "leuprorelin", "leucovorin": "calcium folinate", "brentuximab": "brentuximab vedotin",
                "triethylenethiophosphoramide": "thiotepa", "darunavir ethanolate": "darunavir",
                "cobicistat silicon dioxide": "cobicistat", "grape seed oil extract": "grape seed extract",
                "isosorbide dinitrate sustained": "isosorbide dinitrate"}
    for name, found in expected.items():
        assert moiety.identity([name]) == frozenset({found}), name


def test_brand_aliases_resolve_to_the_card_moiety_name():
    from drug_criteria.search.product_membership import Moieties
    from drug_criteria.search.products import card_name

    moiety = Moieties(["esomeprazole magnesium trihydrate", "esomeprazole"])
    assert card_name("esomeprazole magnesium trihydrate", moiety) == "esomeprazole"
    assert card_name("amoxicillin + clavulanate", Moieties(["amoxicillin", "clavulanate"])) == "amoxicillin + clavulanate"


def test_reviewed_ingredient_codes_ion_names_and_esters_keep_the_active_moiety():
    from drug_criteria.search.product_membership import Moieties, ProductMembership
    from drug_criteria.search.product_identity import base_ingredient

    rows = [product("100000001", "가나제정", "219301ATE", "삭제"), product("100000002", "나연고", "113401COM", "삭제"),
            product("100000003", "다정", "A0146801", "삭제")]
    permits = [{**permit("1", "Sodium Fusidate", "[M1]퓨시드산나트륨", ""), "item_name": "나연고"}]
    members = ProductMembership(rows, permits).members
    assert members == {"100000001": frozenset({"pronase"}), "100000002": frozenset({"bacitracin"}),
                       "100000003": frozenset({"otilonium"})}
    moiety = Moieties(["dried ferrous sulfate", "etofylline nicotinate", "etofylline", "ferric citrate"])
    assert moiety("dried ferrous sulfate") == "ferrous sulfate"
    assert moiety("etofylline nicotinate") == "etofylline nicotinate"
    assert moiety("ferric citrate") == "ferric citrate"
    assert base_ingredient("dried ferrous sulfate") == "dried ferrous sulfate"
    assert base_ingredient("amlodipine besylate") == "amlodipine"


def test_faq_block_follows_relations_and_numbers_stay_consecutive():
    targets, products, permits = assembled()
    from drug_criteria.site.targets import target_page

    faq = [{"id": "45119", "number": "119", "category": "항암제", "title": "Pregabalin 질의 응답", "department": "약제기준부",
            "posted": "20261101", "url": "https://www.hira.or.kr/bbsDummy.do?brdBltNo=45119", "basis": "title"}]
    _, page = target_page(targets["pregabalin"], "pregabalin", lookup={},
                          products={row["insurance_code"]: row for row in products},
                          permits={item["item_seq"]: item for item in permits}, hira_records={},
                          fetched_on="20241208", mfds_checked="20241208", collected="20241208", day="20241208", faq=faq)
    order = [page.index(f'id="target-{key}"') for key in ("relations", "faq", "products", "permits", "empty")]
    assert order == sorted(order)
    assert "① 관련 근거" in page and "② 심평원 항암제 FAQ" in page and "④ 식약처 허가" in page
    assert '<a href="#target-faq">② 심평원 항암제 FAQ <span data-jump-count>1</span></a>' in page
    assert "이 사이트에 자료 없음: 진료일에 시행 중인 급여기준 · 심평원 약제 기준 · 개정 이력" in page
    assert "심평원 「<a href=" in page and "제목에 이 약제가" not in page


def test_history_lines_link_to_their_revision():
    from drug_criteria.site.targets import history_groups

    record = {"identity": "[119]가", "sequence": "2100000000001", "attachment_ordinal": 1, "attachment_sha256": DIGEST,
              "title": "가 기준", "effective_date": "20220501", "notice_number": "2022-111", "action": "변경"}
    rows, markup = history_groups([(record, None, "../../criteria/a.html#revision-1"),
                                   ({**record, "effective_date": "20190701"}, None, "../../criteria/a.html#revision-2")], {})
    assert markup.count('href="../../criteria/a.html"') == 1
    assert '<a href="../../criteria/a.html#revision-1" data-coverage-link>2022-05-01 시행 · 변경</a>' in markup
    assert 'href="../../criteria/a.html#revision-2"' in markup


def test_relation_sentences_read_as_subject_object_verb_and_name_missing_pages():
    from drug_criteria.site.targets import particle, relation_row

    record = {"kind": "references", "method": "", "interval": {"start": "20250101", "end": None},
              "subject": {"id": "a", "type": "criterion", "label": "Pregabalin 일반형 경구제 (품명: 리리카캡슐 등)"},
              "target": {"id": "b", "type": "criterion", "label": "암환자에게 처방·투여하는 약제에 대한 세부사항"},
              "evidence": [{"mode": "본문 게시 가능", "url": ""}]}
    markup, _ = relation_row(record, {"a": ({"title": "Pregabalin 일반형 경구제 (품명: 리리카캡슐 등)", "notice_number": "2025-1",
                                                     "effective_date": "20250101"}, None, "../../criteria/a.html")})
    assert ("「<a href=\"../../criteria/a.html\" data-coverage-link>Pregabalin 일반형 경구제 (품명: 리리카캡슐 등)</a>」이 "
            "「암환자에게 처방·투여하는 약제에 대한 세부사항」을 참조 · 이 사이트에 없는 기준") in markup
    assert "(미수록)" not in markup and "에서" not in markup
    assert [particle(text, "이", "가") for text in ("카테터", "Pregabalin", "제2025-1", "세부사항")] == ["가", "이", "이", "이"]


def test_the_first_jump_link_counts_only_rows_in_force_on_the_date():
    from drug_criteria.site.targets import running_count

    def member(start, end=None):
        return {"kind": "operative", "valid_from": start, "valid_to": end, "unverified_from": None,
                "proof": [{"checked_through": "20261208"}]}

    rows = [("a", member("20250101")), ("b", member("20240101", "20250101")), ("c", None), ("d", member("20250101"))]
    assert running_count(rows, "20261201") == 2
    assert running_count(rows, "20261209") == 2
    assert running_count(rows, "20230101") == 0


def test_notice_numbers_and_dates_do_not_break_inside_history_lines():
    from drug_criteria.site.targets import keep_dates

    markup = keep_dates('<p class="meta history-line"><a href="x">2019-08-01 시행 · 변경</a> · 고시 제2019-171호</p>')
    assert '<span class="date">2019-08-01 시행 · 변경</span>' in markup
    assert '<span class="date">고시 제2019-171호</span>' in markup
