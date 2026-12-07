from collections import Counter
from hashlib import sha256
import sys

from drug_criteria.l1.material_ledger import IDENTITY
from drug_criteria.parsing.material_sample import baseline_rows, delta_rows
from drug_criteria.parsing.material_workbook import open_workbook


SOURCE_URL = "https://www.hira.or.kr/rc/drug/insuadtcrtr/bbsView.do?pgmid=HIRAA030069000400&brdScnBltNo=4&brdBltNo="
HASHES = {
    (53054, 2): "6bef1d8f9c23307a9f66316fe7211715365e4f4d076e931c0371eb771eda9105",
    (53054, 4): "8cc6bc584b8aaf78de36d3f1d612133c24737567cc3dd9d608057e004be30685",
    (53054, 5): "55d33365c600823cacf1345c5b96a68a52e8ee7e7ef184db33710a768103b506",
    (53077, 8): "1da0c33ae7a262ca74841e0e64a9b8216d8636dc88b260043249bcbb0ce4bd35",
    (53090, 4): "baf4c806a2adb4ecfeaf4be00d26faf037abb359789c7efad150f63bcc6561d3",
}
EDITIONS = (
    (53054, "2025-245 / 2026-2", "20260102", "20260105", (2, 4, 5)),
    (53077, "2026-28", "20260130", "20260201", (8,)),
    (53090, "2026-50", "20260226", "20260301", (4,)),
)


def event(evidence, code, operation, patch, **fields):
    event_id = f"{evidence['edition_id']}:{evidence['attachment']}:{evidence['sheet']}:{evidence['row']}"
    return dict(id=event_id, key={**IDENTITY, "value": code}, operation=operation,
                evidence={**evidence, "column": 1}, patch=patch, **fields)


def editions(root):
    for sequence, (board, notice, issued, effective, ordinals) in enumerate(EDITIONS, 1):
        edition_id = f"hira-{board}"
        attachments = []
        events = []
        read_rows = baseline_rows if sequence == 1 else delta_rows
        for ordinal in ordinals:
            with open_workbook(root / f"{board}_{ordinal}", HASHES[board, ordinal]) as (workbook, digest):
                attachments.append(dict(ordinal=ordinal, sha256=digest))
                counts = Counter()
                for sheet in workbook:
                    source = dict(edition_id=edition_id, attachment=ordinal, sha256=digest,
                                  sheet=sheet.title, table=sheet.title)
                    events.extend(event(row.evidence, row.code, row.operation, row.assignments, **row.attributes)
                                  for row in read_rows(enumerate(sheet.values, 1), source, counts))
                print(f"{board}/{ordinal} {dict(counts)}", file=sys.stderr)
        events.sort(key=lambda record: record.get("effective_date", effective))
        input_hash = sha256("".join(item["sha256"] for item in attachments).encode()).hexdigest()
        publisher = "hira" if sequence == 1 else "mohw"
        yield dict(id=edition_id, notice=notice, publisher=publisher, url=SOURCE_URL + str(board),
                   issued_date=issued, effective_date=effective, kind="full" if sequence == 1 else "delta",
                   attachments=attachments, events=events, sequence=sequence, parser_version="materials-proof-1",
                   input_sha256=input_hash)


def build_sample_ledger(root):
    return dict(schema_version=1, feed_id="mohw:admrul:28658", regime="knhi", scheme="material",
                scope="2026 pilot listed and suspended product rows", covered_until="20260401",
                editions=list(editions(root)))
