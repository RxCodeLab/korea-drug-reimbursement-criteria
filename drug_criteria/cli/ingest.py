from drug_criteria.ingest.drug import RhwpVersionError, main


if __name__ == "__main__":
    try:
        main()
    except RhwpVersionError as exc:
        raise SystemExit(str(exc)) from None
