from copy import deepcopy
from types import SimpleNamespace

import pytest

from drug_criteria.l1.benefit_succession import succession_acceptance
from drug_criteria.cli.link_material_criteria import archived_history_paths
from drug_criteria.verify import material_relations as relations


def test_relation_retains_all_proved_intervals_and_separate_mention_state():
    item = {"series": "mohw_benefit", "item_id": "example", "revision_id": "example-revision",
            "valid_from": "20200903", "valid_to": "20201015", "source": {
                "notice_no": "2020-1", "attachment_ordinal": 1, "attachment_sha256": "a" * 64,
                "url": "https://www.law.go.kr/admRulInfoP.do?admRulSeq=123"}}
    assignment = SimpleNamespace(value="예시 품목", evidence=SimpleNamespace(row=3, column=4))
    identity = SimpleNamespace(value="J0000001")
    periods = [("20200901", "20201001", "active"), ("20201001", "20201101", "suspended")]
    entries = [(SimpleNamespace(key=SimpleNamespace(identity=identity, valid_from=start, valid_to=end),
                                evidence=SimpleNamespace(row=6), status=state), assignment)
               for start, end, state in periods]
    source_cells = {"table": 0, "cells": [[1, 2]], "basis": "comparison"}
    relation = relations.proof(item, entries, source_cells, "explicit_code")
    assert relation["relation"] == "mentions_material"
    assert [(row["valid_from"], row["valid_to"], row["state"]) for row in relation["intervals"]] == [
        ("20200903", "20201001", "active"), ("20201001", "20201015", "suspended")]
    assert all(row["material"]["source"]["column"] == 4 for row in relation["intervals"])
    after = relations.proof(dict(item, valid_from="20210201", valid_to=None), entries, source_cells, "explicit_code")
    assert after["relation"] == "mentions_material" and after["date_state"] == "해당일 확인 불가"
    assert after["intervals"] == []


@pytest.fixture
def coil(monkeypatch, tmp_path):
    keys = (("mohw_benefit:old", "a"), ("mohw_benefit:new", "b"), ("mohw_benefit:new", "c"))
    monkeypatch.setattr(relations, "COIL_KEYS", keys)
    old_loc = {"new": {"table": 4, "rows": [23, 23], "cells": [[23, 3], [23, 5]]}}
    observation_loc = {"table": 8, "rows": [9, 9], "cells": [[9, 0], [9, 1]]}
    new_loc = {"old": observation_loc, "new": {"table": 8, "rows": [9, 9], "cells": [[9, 2], [9, 4]]}}
    specs = [("1", old_loc, "20190801", None, ["Ⅰ. 행위"], "종전 기준"),
             ("2", new_loc, "20191101", None, [relations.MATERIAL_SECTION, "제5장 중재적 시술료"], "개정 기준"),
             ("2", observation_loc, None, "20191101", [relations.MATERIAL_SECTION, "제5장 중재적 시술료"], "종전 기준")]
    items = {}
    for (item, revision), (seq, locator, start, end, path, text) in zip(keys, specs, strict=True):
        items[item, revision] = dict(item_id=item, revision_id=revision, status="in_force", valid_from=start,
                                     valid_to=end, path=path, title="Detachable coil", text=text, source=dict(
                                     sequence=seq, locator=locator, notice_no="2020-" + seq,
                                     attachment_sha256=seq * 64, attachment_ordinal=2,
                                     observed_prior_text=start is None))
    monkeypatch.setattr(relations, "criterion_grant", lambda *args: (tmp_path / "synthetic.hwp", {}))
    tables = [{} for _ in range(9)]
    for table, cells in ((4, [(23, 3), (23, 5)]), (8, [(9, 0), (9, 1), (9, 2), (9, 4)])):
        tables[table]["cells"] = [dict(row=row, col=col, text="Detachable coil") for row, col in cells]
    monkeypatch.setattr(relations, "source_tables", lambda *_: tables)
    monkeypatch.setattr(relations, "parse_notice", lambda *args, **kwargs: {
        "entries": [{"locator": new_loc}], "instructions": [dict(ordinal=6, attachment_ordinal=2,
                       text="치료재료 Detachable coil", target_entries=[0])],
    })
    prior, revised, observation = (items[key] for key in keys)
    sources = [dict(notice_number=row["source"]["notice_no"], version_id=row["source"]["sequence"],
                    attachment_ordinal=2, attachment_sha256=row["source"]["attachment_sha256"],
                    locator=row["source"]["locator"]) for row in (prior, revised)]
    paths = {"a": "criteria/mohw-benefit-old.html#revision-1", "b": "criteria/mohw-benefit-new.html#revision-1",
             "c": "criteria/mohw-benefit-new.html#revision-2"}
    claim = dict(decision="succession", effective="20191101", reviewed_on="20261206", observation=list(keys[2]),
                 source={"revisions": sources, "instruction": {"attachment_ordinal": 2, "attachment_sha256": "2" * 64,
                        "locator": {"instruction": 6}}, "extra_private": "WITHHELD"},
                 applicability=succession_acceptance("20191101", prior, revised, observation, paths),
                 extra_private="WITHHELD", **{"from": list(keys[0]), "to": list(keys[1])})
    return items, claim, tmp_path, paths


def test_coil_scope_boundary_observation_and_whitelisted_fields(coil):
    items, claim, raw, paths = coil
    result = relations.checked_coil(items, claim, {}, raw, paths)
    assert result["applicability"]["checks"] == {"20191031": "a", "20191101": "b"}
    assert result["applicability"]["corroborating_observation"] == "c"
    assert len(result["applicability"]["historical_paths"]) == 3
    assert "WITHHELD" not in str(result)
    unexpected_path = dict(paths, b=paths["b"].replace("#revision-1", "#revision-3"))
    with pytest.raises(ValueError, match="이력 URL"):
        relations.checked_coil(items, claim, {}, raw, unexpected_path)
    for data, altered in ((items, dict(claim, effective="20191102")), (items, dict(claim, to=["wrong", "b"]))):
        with pytest.raises(ValueError):
            relations.checked_coil(data, altered, {}, raw, paths)
    changed = deepcopy(claim)
    changed["source"]["revisions"][0]["attachment_sha256"] = "0" * 64
    with pytest.raises(ValueError, match="해시"):
        relations.checked_coil(items, changed, {}, raw, paths)
    changed = deepcopy(items)
    changed[tuple(claim["to"])]["path"] = [relations.MATERIAL_SECTION, "다른 적용 범위"]
    with pytest.raises(ValueError, match="범위"):
        relations.checked_coil(changed, claim, {}, raw, paths)


def test_archive_history_uses_site_slug_collision_and_revision_order(coil):
    items, _, _, _ = coil
    rows = [dict(row, action="baseline", source=dict(row["source"], url=f"https://www.law.go.kr/admRulInfoP.do?admRulSeq={row['source']['sequence']}"))
            for row in items.values()]
    rows.append(dict(rows[0], item_id=rows[0]["item_id"].replace(":", "-"), revision_id="collision"))
    rows.append(dict(rows[1], revision_id="later", valid_from="20200101"))
    history = archived_history_paths(rows)
    assert history["a"] != history["collision"]
    assert history["later"].endswith("#revision-1")
    assert history["b"] == history["later"].replace("#revision-1", "#revision-2")


def test_unverified_triage_path_is_confined_to_gitignored_audit_storage(tmp_path):
    from drug_criteria.verify.audit_output import private_audit_path

    with pytest.raises(ValueError, match="전용 감사"):
        private_audit_path(tmp_path / "public" / "triage.json")


def test_private_audit_rejects_tracked_target_even_under_ignored_directory(tmp_path):
    import subprocess

    from drug_criteria.verify.audit_output import private_audit_path

    def git(*args):
        subprocess.run(["git", "-C", str(tmp_path), *args], capture_output=True, check=True)

    git("init", "-q")
    (tmp_path / ".gitignore").write_text("/data/raw/\n")
    directory = tmp_path / "data/raw/material-audit/relations"
    directory.mkdir(parents=True)
    tracked = directory / "tracked.json"
    tracked.write_text("{}")
    git("add", "-f", str(tracked))
    with pytest.raises(ValueError, match="추적되지 않는"):
        private_audit_path(tracked, worktree=tmp_path)
    assert private_audit_path(directory / "unused.json", worktree=tmp_path) == directory / "unused.json"
    with pytest.raises(ValueError, match="전용 감사"):
        private_audit_path(tmp_path / "data/raw/old.json", worktree=tmp_path)


@pytest.mark.parametrize("codes", [("J0000001",), ("J0000001", "J0000002")])
def test_name_only_match_goes_to_private_triage_even_with_title_and_overlap(codes, monkeypatch, tmp_path):
    name = "Example product"
    item = dict(path=[relations.MATERIAL_SECTION], status="in_force", item_id="example",
                revision_id="example-revision", title=f"희소·필수 치료재료 ({name})의 급여기준",
                text=name, valid_from="20200901", valid_to=None)
    segment = SimpleNamespace(key=SimpleNamespace(valid_from="20200901", valid_to="20201001"))
    products = {code: [(segment, SimpleNamespace(value=name))] for code in codes}
    monkeypatch.setattr(relations, "criterion_grant", lambda *_: (tmp_path / "notice.hwp", {}))
    monkeypatch.setattr(relations, "verified_cells", lambda *_: pytest.fail("name-only export opened an attachment"))
    triage = []
    assert relations.link_materials([item], products, set(), tmp_path, {}, triage) == []
    assert len(triage) == 1 and triage[0]["candidate_codes"] == list(codes)


def test_track_c_sample_rejects_public_output_before_reading_any_rows(monkeypatch, tmp_path, capsys):
    import sys

    from drug_criteria.cli import build_material_ledger_sample as sample

    out = tmp_path / "published.json"
    monkeypatch.setattr(sys, "argv", ["build_material_ledger_sample", str(tmp_path), str(out)])
    monkeypatch.setattr(sample, "build_sample_ledger", lambda *_: pytest.fail("restricted inputs were opened"))
    with pytest.raises(SystemExit, match="2"):
        sample.main()
    assert "비공개 표본 저장 경로" in capsys.readouterr().err
    assert not out.exists()
