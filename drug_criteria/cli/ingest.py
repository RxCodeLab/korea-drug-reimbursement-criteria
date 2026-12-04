from drug_criteria.ingest.drug import RhwpVersionError, SourceParagraphError, main


if __name__ == "__main__":
    try:
        main()
    except (RhwpVersionError, SourceParagraphError) as exc:
        raise SystemExit(str(exc)) from None
