from drug_criteria.contracts.publication import SourceParagraphError
from drug_criteria.ingest.drug import ingest
from drug_criteria.parsing.documents import RhwpVersionError
from drug_criteria.verify import hira_snapshot


def prepare_hira(documents, data_root):
    as_of = hira_snapshot.today_kst()
    return hira_snapshot.ingest_site_baselines(documents, data_root, as_of=as_of), as_of


def main() -> None:
    try:
        ingest(prepare_hira=prepare_hira)
    except (RhwpVersionError, SourceParagraphError) as exc:
        raise SystemExit(str(exc)) from None


if __name__ == "__main__":
    main()
