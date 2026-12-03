#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
# Naming policy adapted from bbt-framework scripts/ci/check_docs.py.
"""以 bbtools 家族的文档规则调用固定版本的 toolkit 检查器。"""

import re
import runpy
import sys
from pathlib import Path

NAME_PATTERNS = [
    (re.compile(r'(?i)(?:^|[-_.])(?:issue|pr)[-_#]?\d+(?=$|[-_.])'),
     'Issue/PR 编号'),
    (re.compile(r'(?i)(?:^|[-_.])(?:f\d+[a-z]?\d*|a\d+[a-z]?\d*|'
                r'r\d+[a-z]?\d*|p\d+[a-z]?\d*)(?=$|[-_.])'),
     '审查/阶段代号'),
    (re.compile(r'(?i)(?:^|[-_.])v\d+(?:\.\d+)*(?=$|[-_.])'),
     '版本标记'),
    (re.compile(r'(?i)(?:^|[-_.])20\d{2}[-_.]?\d{2}[-_.]?\d{2}(?=$|[-_.])'),
     '日期'),
    (re.compile(r'(?i)§\s*\d+(?:\.\d+)*|终评|首审|复审|评审|契约第?[-_]?\d+行'),
     '评审/契约行号用语'),
]
ADR_DIR = ("docs", "decisions")
EXCLUDE_DIRS = ("third-party",)
README_MAX = 200


def main(argv=None):
    pub_root = Path(__file__).resolve().parents[2]
    tool = pub_root / "third-party" / "bbt-agent-toolkit" / "tools" / "check-docs" / "check_docs.py"
    if not tool.is_file():
        print("check_docs: 固定版本的 toolkit 检查器不可用，请核对 pub 版本并递归初始化子模块。",
              file=sys.stderr)
        return 2
    check_docs_main = runpy.run_path(str(tool))["main"]
    return check_docs_main(argv, readme_default=README_MAX, name_patterns=NAME_PATTERNS,
                           adr_dir=ADR_DIR, exclude_dirs=EXCLUDE_DIRS)


if __name__ == "__main__":
    sys.exit(main())
