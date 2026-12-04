import sys

from drug_criteria.search.local import main


if __name__ == "__main__":
    sys.argv[0] = "python -m drug_criteria.cli.search"
    main()
