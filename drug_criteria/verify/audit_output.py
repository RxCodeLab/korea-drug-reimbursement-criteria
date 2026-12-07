import os
import subprocess

from drug_criteria.contracts.paths import BASE


def private_audit_path(path, *, worktree=None):
    root = worktree or BASE
    directories = (root / "data/raw/material-audit/relations", root / "data/raw/material-audit/current",
                   root / "data/raw/material-audit/history")
    target = path.absolute()
    if target.resolve() != target or not any(directory in target.parents for directory in directories):
        raise ValueError("비공개 자료는 data/raw/material-audit/의 전용 감사 디렉터리에 저장해야 합니다.")
    relative = str(target.relative_to(root))
    git = ["git", "-C", str(root)]
    env = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
    tracked = subprocess.run([*git, "--literal-pathspecs", "ls-files", "-z", "--", relative],
                             env=env, capture_output=True, check=True)
    ignored = subprocess.run([*git, "check-ignore", "--quiet", "--", relative], env=env, capture_output=True)
    if tracked.stdout or ignored.returncode != 0:
        raise ValueError("비공개 자료는 추적되지 않는 Git 제외 경로에 저장해야 합니다.")
    return path
