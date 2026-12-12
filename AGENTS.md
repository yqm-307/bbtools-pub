# AGENTS.md — bbtools-pub

## 定位

本仓是 bbtools 各仓共用的家族约定与本地工程工具：在 bbt-agent-toolkit 的通用规范（`third-party/bbt-agent-toolkit` 的 `AGENTS.md`、`standards/` 与角色方法 `agents/`）之上，维护语言无关的家族协作与门禁规范（`docs/collaboration.md`）、按语言组织的 bbtools 家族写法与取值（`docs/<lang>/`），以及复杂度打分器和本地 Git hooks。不承载单个仓库的私有规则、业务契约或运行时代码。

各消费仓（`bbtools-coroutine`、`bbtools-infra`、`bbt-framework`）通过 submodule 或并列检出引用本仓；与消费仓自己的 `AGENTS.md` 或 `docs/` 冲突时以消费仓为准。

## 真源入口（按任务读取，不全量预载）

| 任务 | 入口 |
|---|---|
| 查家族协作、分支自治边界、提交与审查门禁 | [docs/collaboration.md](docs/collaboration.md) |
| 查或维护家族唯一代码审查规则 | [docs/review.md](docs/review.md) |
| 改规范正文、新增或调整专项 | [README.md](README.md) 的阅读路径与「维护规则」，再进入对应职责目录 |
| 改本地 Git hooks | [tools/git-hooks/README.md](tools/git-hooks/README.md) |
| 改复杂度打分器 | [tools/complexity/README.md](tools/complexity/README.md) |
| 维护 QA 选测入口与家族预设 | [tools/change-impact/README.md](tools/change-impact/README.md) |
| 开工与测试前核对依赖、分支、是否 latest | [README.md](README.md)「开工与测试前的核对」 |

## 本仓特有规则

- 本仓只写 bbtools 家族特有的约定：语言无关的家族协作与门禁放 `docs/collaboration.md`，按语言组织的代码约定放 `docs/<lang>/`，均不绑定某个消费仓；去掉家族专名仍成立的通用规则写进 toolkit，本仓只链接并写清覆盖或补充；容易模糊的规则补正例和反例。仓库私有规则写回该仓自己的 `AGENTS.md`。
- 同一规则只留一个完整正文，其他地方用短句指向它；新增专项前先确认已有文件无法承载。改目录或文件名后，同步 `README.md` 的路径，并检查链接都存在、引用方向只向下（见 README「先看引用方向」）。
- 消费仓无论用 submodule 还是并列检出，都只能引用本仓 `main` 已合入的提交（submodule 固定到该提交）；未合入的改动和工作树未提交内容不能被引用，也不能当作规范证据。本仓引用 toolkit 同理：submodule 只固定到 toolkit `main` 已合入的提交。
- 工具改动的验证：改 hooks 跑 `python3 -m unittest discover -s tools/git-hooks/tests -v`；改复杂度打分器跑 `python -m unittest discover -s tools/complexity/tests -v`（环境见其 README）。hooks 测试只在临时目录建自己的仓库和 bare remote，complexity 测试只用临时源码、报告和配置文件，都不碰真实远端。工具未接入 CI 前，不把本地结果表述为 CI 结果。
- 纯文档改动的最低验证：`git diff --check` 加链接存在性检查。「读过规范」不算构建、测试或 Review 通过。

## 门禁

本仓遵循 [docs/collaboration.md](docs/collaboration.md) 的家族主干可逆边界、提交格式（Author 固定本机 `yqm-307`）、自驱独立审查、已有改动保护与远端回读要求，并补充本仓特有护栏：

- 删除或重命名已被消费仓引用的公开规范路径或工具入口、改变公共规则适用范围时，须自驱完成未参与实现者的独立审查并在 PR 中说明消费仓影响，停在 Merge 前交由用户把关。
