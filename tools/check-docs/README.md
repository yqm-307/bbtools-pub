# bbtools 文档检查

由 toolkit 检查本地链接。此入口选择 bbtools 家族的命名约定、`docs/decisions/` 的 ADR 编号检查、`third-party/` 的扫描排除和仓根 `README.md` 默认上限 200 行（仅约束仓根 `README.md`，不限子目录 README）。调用方可以沿用现有的 `--root` 和 `--readme-max`。

消费仓递归初始化已锁定的子模块后，可从仓库根运行：

```sh
python3 -I third-party/bbtools-pub/tools/check-docs/check-bbtools-docs.py --root . --readme-max 200
```

需要 Python 3.9 或更新版本及包含 `tools/check-docs/` 的固定 toolkit 版本。退出码：`0` 通过、`1` 存在文档违规、`2` 参数错误或缺少 toolkit 检查器。CI 接入由消费仓维护。

文件名规则改编自 Apache-2.0 授权的 `bbt-framework` 文档检查器。本入口将这些规则作为 toolkit 的输入。[源文件](https://github.com/yqm-307/bbt-framework/blob/ed4cedf8e661a71332923948a5bd08796e674de6/scripts/ci/check_docs.py) · [Apache-2.0](LICENSE)
