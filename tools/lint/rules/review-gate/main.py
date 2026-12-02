import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "git-hooks" / "core"))
from runner import guarded, rule_input
from review_gate import check


if __name__ == "__main__":
    sys.exit(guarded(lambda: check(rule_input())))
