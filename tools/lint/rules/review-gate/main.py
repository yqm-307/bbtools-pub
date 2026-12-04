import contextlib
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "git-hooks" / "core"))
from runner import guarded, rule_input
from review_gate import check


def main():
    # stdout 是 runner 的单条 JSON 失败协议；基线或先通过的 ref 不能盖住补票据清单。
    with contextlib.redirect_stdout(sys.stderr):
        return check(rule_input())


if __name__ == "__main__":
    sys.exit(guarded(main))
