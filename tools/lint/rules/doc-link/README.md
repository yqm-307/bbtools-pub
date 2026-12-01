# Markdown 文件引用识别

`doc-link` 是 Git change 规则，用于检查本次改动的 Markdown 文件中的相对文件引用。目标文件不存在或 `#` 锚点没有对应标题时，规则输出人工复核候选。

规则只告警，不阻断提交或推送。它不判断链接内容是否正确，也不实现完整的 CommonMark 解析。

## 启用

把规则加入消费仓的 `commit.rules` 或 `push.rules`。规则级别只能设为 `warn` 或 `notice`。

```toml
[commit]
rules = ["doc-link"]

[rules.doc-link]
level = "warn"
```

规则读取 Git 提供的目标 tree，并检查本次改动中的 `.md` 文件。它不依赖工作区是否存在目标文件，因此可以检查提交或推送中的完整快照。

## 白名单

单行链接确认是有意保留时，在该行加入 `doc-link:allow`。

```markdown
[外部生成的文档](https://docs.example.com/generated/README.md) <!-- doc-link:allow -->
```

整份文件不参与检查时，在消费仓配置中加入 `scope.exclude`。白名单只应覆盖已经确认的例外，并保留原因。

## 锚点与解析边界

规则按 GitHub 风格生成标题锚点，支持重复标题的 `-1`、`-2` 后缀。它会跳过 fenced code block、行内代码和外部链接，支持百分号编码路径、转义括号和链接标题。

以下情况可能漏报或误报，遇到复杂 Markdown 应人工复核。

- 嵌套强调的极端组合
- HTML 块中的链接
- 参考链接的间接引用
- 链接目标中带未转义换行
- 反引号串的复杂配对

规则不内置 `third-party` 等仓库目录假设。子模块未初始化等环境差异会形成候选，由消费仓决定是否用白名单处理。

## 验证

从 pub 仓根运行定向回归。

```sh
python3 -m unittest discover -s tools/lint/tests -p 'test_doc_link.py' -v
```

规则源码和元数据位于同目录的 `main.py` 与 `meta.toml`。
