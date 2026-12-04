import sys
from runpy import run_module


if __name__ == "__main__":
    sys.argv[0] = "python -m drug_criteria.cli.build_site"
    run_module("drug_criteria.site.build", run_name="__main__", alter_sys=False)
