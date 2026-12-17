# AGENTS.md — bbtools-pub

## 定位

本仓是 bbtools 家族（`bbtools-coroutine`、`bbtools-infra`、`bbt-framework`）共用的家族约定、预设与专用检查工具仓，不再作为通用 Agent 启动总入口：在 `bbt-agent-toolkit` 的通用规范与引擎之上，本仓维护语言无关的家族协作与门禁（`docs/collaboration.md`）、家族唯一代码审查规则（`docs/review.md`）、按语言组织的 bbtools 家族写法与取值（`docs/<lang>/`），以及 `lint`、`format`、`check-docs`、`change-impact`、`complexity`、`git-hooks` 的家族规则、预设与入口。通用底层引擎沉淀到 `bbt-agent-toolkit`，单个仓库的私有规则、业务契约或运行时代码写回该仓自己。

各消费仓通过 submodule 或并列检出引用本仓；与消费仓自己的 `AGENTS.md` 或 `docs/` 冲突时以消费仓为准。

## 真源入口（按任务读取，不全量预载）

| 任务 | 入口 |
|---|---|
| 查家族协作、分支自治边界、提交与审查门禁 | [docs/collaboration.md](docs/collaboration.md) |
| 查或维护家族唯一代码审查规则 | [docs/review.md](docs/review.md) |
| 改规范正文、新增或调整专项 | [README.md](README.md) 的阅读路径与本文件「本仓特有规则」，再进入对应职责目录 |
| 改可组合 lint 规则、设计检查或 `review_prep.py` | [tools/lint/README.md](tools/lint/README.md) |
| 改本地 Git hooks 与 `review-gate` | [tools/git-hooks/README.md](tools/git-hooks/README.md) |
| 改复杂度打分器 | [tools/complexity/README.md](tools/complexity/README.md) |
| 维护 QA 选测入口与家族预设 | [tools/change-impact/README.md](tools/change-impact/README.md) |

## 本仓特有规则

- **职责与唯一真源**：本仓只写 bbtools 家族特有的稳定判断方式，不绑定单个消费仓；去掉家族专名仍成立的通用规则写进 toolkit，本仓只链接并写清覆盖或补充；容易模糊的规则补正例和反例。同一规则只留一个完整正文，其他地方用短句指向它；新增专项前先确认已有文件无法承载，不为目录完整预建空文件。过程日志、审查报告与测试输出留在仓外证据中。
- **变更与链接卫生**：改目录或文件名后同步 [README.md](README.md) 的路径，保证链接存在且引用方向只向下（见 README「先看引用方向」）。删掉会改变行为判断的约束时，在新正文或迁移说明中交代去向。遇到新 badcase 按 toolkit [修当前事实，不堆历史补丁](third-party/bbt-agent-toolkit/standards/general/documentation.md#p7) 修正唯一真源，不在规范正文里堆 Issue 号或阶段叙事。
- **固定版本引用**：消费仓引用本仓须固定到 `main` 已合入提交（见 [docs/collaboration.md](docs/collaboration.md)）；本仓引用 `third-party/bbt-agent-toolkit` 同理，只固定到 toolkit `main` 已合入的提交。
- **工具改动的验证**：改 lint 跑 `python3 -B -m unittest discover -s tools/lint/tests -v`；改 hooks 跑 `python3 -B -m unittest discover -s tools/git-hooks/tests -v`；改复杂度打分器跑 `python -m unittest discover -s tools/complexity/tests -v`（环境见其 README）。hooks 测试只在临时目录建自己的仓库和 bare remote，complexity 测试只用临时源码、报告和配置文件，都不碰真实远端。`lint` 与 `git-hooks` 单测已接入本仓 `.github/workflows/lint.yml` CI；`complexity` 单测目前仅本地运行。不把本地结果表述为 CI 结果。
- **纯文档改动的最低验证**：`git diff --check`、执行 `python3 -I tools/check-docs/check-bbtools-docs.py --root . --readme-max 200` 并核对站内 `#锚点` 存在。「读过规范」不算构建、测试或 Review 通过。

## 门禁

本仓遵循 [docs/collaboration.md](docs/collaboration.md) 的家族主干可逆边界、提交格式（Author 固定本机 `yqm-307`）、自驱独立审查、已有改动保护与远端回读要求，并补充本仓特有护栏：

- 删除或重命名已被消费仓引用的公开规范路径或工具入口、改变公共规则适用范围时，须自驱完成未参与实现者的独立审查并在 PR 中说明消费仓影响，停在 Merge 前交由用户把关。
