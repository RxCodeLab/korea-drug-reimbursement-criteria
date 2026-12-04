from runpy import run_module


if __name__ == "__main__":
    run_module("drug_criteria.sources.hira.drug_site", run_name="__main__", alter_sys=True)
