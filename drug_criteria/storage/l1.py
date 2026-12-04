import json
import os
from tempfile import NamedTemporaryFile

from drug_criteria.infra.common import validate_credential_fields
from drug_criteria.infra.checked_files import checked_urls


LINE_BREAKS = str.maketrans({"\x85": r"\u0085", "\u2028": r"\u2028", "\u2029": r"\u2029"})


def read_json(path):
    return json.loads(path.read_text(encoding="utf-8"))


def write_jsonl(path, rows, *, compact=False, escape_line_breaks=False):
    path.parent.mkdir(parents=True, exist_ok=True)
    separators = (",", ":") if compact else None
    with NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False,
                            delete_on_close=False) as output:
        try:
            for row in rows:
                row = checked_urls(row) if compact else validate_credential_fields(row)
                line = json.dumps(row, ensure_ascii=False, separators=separators)
                output.write((line.translate(LINE_BREAKS) if escape_line_breaks else line) + "\n")
            output.close()
            os.replace(output.name, path)
        finally:
            if os.path.exists(output.name):
                os.unlink(output.name)
