#!/bin/sh
set -eu
here=$(CDPATH='' cd -- "$(dirname -- "$0")" && pwd)
toolkit="$here/../../third-party/bbt-agent-toolkit"
engine="$toolkit/tools/change-impact/change_impact.py"
if [ ! -f "$engine" ]; then
    if [ ! -f "$toolkit/AGENTS.md" ]; then
        printf '%s\n' '未找到完整的 toolkit 检出，请核对 pub 的递归子模块初始化状态。' >&2
    else
        printf '%s\n' '当前 toolkit 检出缺少影响简报引擎，请核对固定版本与检出内容。' >&2
    fi
    printf '%s\n' '简报不可用时按消费仓测试指南人工选测，不得跳测。' >&2
    exit 2
fi

rules="$here/cpp.toml"
if [ "$#" -eq 6 ] && [ "$5" = --rules ]; then
    rules=$6
elif [ "$#" -ne 4 ]; then
    printf '%s\n' '用法：qa-brief.sh --base BASE --head HEAD [--rules FILE]' >&2
    exit 2
fi
if [ "$1" != --base ] || [ "$3" != --head ]; then
    printf '%s\n' '请按 --base BASE --head HEAD 的顺序传入两个提交。' >&2
    exit 2
fi
exec python3 -EsB "$engine" --root . --base "$2" --head "$4" --rules "$rules" --mode test --format markdown
