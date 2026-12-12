# C++ 改动影响简报

[qa-brief.sh](qa-brief.sh) 从消费仓根目录调用 pub 随附的 [toolkit 引擎](../../third-party/bbt-agent-toolkit/tools/change-impact/README.md)，固定为 `test` 模式和 Markdown 输出。运行环境为 Linux（含 WSL）、`sh`、Python 3.11+ 和支持 `rev-parse --end-of-options` 的 Git（建议 2.30+）。

参数顺序为 `--base BASE --head HEAD [--rules FILE]`。默认使用 [cpp.toml](cpp.toml)；可在末尾指定消费仓的完整 TOML 文件（相对路径从消费仓根目录解析），**替换**默认预设，不合并。预设字段和静态解析边界见引擎说明。

在有父提交的仓库用 `sh third-party/bbtools-pub/tools/change-impact/qa-brief.sh --base HEAD^ --head HEAD` 自检。退出 `0` 只表示生成了简报。缺引擎、参数错误、无法解析提交或预设时退出 `2`；其他非零退出也不能当作无影响。未验证原生 Windows 和 macOS。
