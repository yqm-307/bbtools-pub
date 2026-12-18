# bbtools 共用开发规范（根路由）

本仓提供 bbtools 家族约定与共享检查工具。通用语言规范和角色提示词由 `bbt-agent-toolkit` 维护，本仓通过 submodule 固定到 toolkit `main` 已合入的提交。项目契约、启用哪些检查以及哪些检查阻断合入，由消费仓自己定义。

| 你要做什么 | 从这里开始 |
|---|---|
| 查家族协作、分支自治边界、提交与审查门禁 | [家族协作与门禁](docs/collaboration.md) |
| 查代码审查规则与编号清单（唯一真源） | [家族代码审查规则](docs/review.md) |
| 按任务引用编码、设计或构建约束 | [四类约束](#四类约束) |
| 查角色提示词或工作流 | [角色提示词与工作流](#角色提示词与工作流) |
| QA 为一次 C++ 改动选择聚焦用例 | [用改动影响简报选测](docs/cpp/build-and-test.md#用改动影响简报选测) |
| 跑格式、lint 或复杂度检查 | [本地工程工具](#本地工程工具) |
| 给消费仓接入 Git hook 或 CI 检查 | [接入门禁](#接入门禁) |

## 先看引用方向

引用只能向下，不得反向：

1. 根 `README.md` 指向本仓家族特有规范与工具入口；通用部分指向 `third-party/bbt-agent-toolkit/AGENTS.md`、`standards/` 与 `agents/`。
2. 本仓入口只指向自己目录中的文件。
3. 同一规则只留一个完整正文，其他地方用短句说明适用层级，不复制整段。
4. 下游仓引用上游时指向上游根路由（消费仓引 `third-party/bbtools-pub/README.md`），不固定上游内部的职责目录；上游内部路径变动只改上游根路由。以下上游声明为**稳定入口**的路径可直接引用（消费仓穿透引用 `third-party/bbt-agent-toolkit/` 属过渡态，待消费仓改直连 toolkit 后收敛）：
   - 规范：`docs/collaboration.md`、`docs/review.md`、`docs/cpp/{README,comments,naming-and-types,class-and-headers,build-and-test,coroutine}.md`
   - 格式与文档：`.clang-format`、`tools/format/format-cpp.py`、`tools/check-docs/check-bbtools-docs.py`
   - 检查与钩子：`tools/lint/{lint.py,README.md,review_prep.py,rules/review-ticket/README.md}`、`tools/complexity/{complexity.py,README.md,config.example.toml}`、`tools/git-hooks/{README.md,stages/*/main.py,pinned_stage.py,tests}`
   - 栈风险检查：`tools/stack-usage/{README.md,stack_audit.py,bbt_stack_usage.cmake}`

## 选择一条阅读路径

### 四类约束

四类按任务选用，不是必须读完的一套提示词。引用其中一类，不等于采用其他类或某个角色；下列指向 `third-party/bbt-agent-toolkit/` 的转发项属过渡入口，消费仓也可直接固定并引用 toolkit。

| 类别 | 什么时候读 | 正文入口 |
|---|---|---|
| **bbtools 系列仓库编码约束** | 在 bbtools 系列仓写代码，需要确定家族特有的命名、错误返回、类声明布局、协程跨仓约定（用法与语义见 `bbtools-coroutine` 调用手册）或注释排版。 | [bbtools 家族 C++ 约定](docs/cpp/README.md)，按主题选文件。 |
| **C++ 通用编码约束** | 决定 C++ 代码怎么写，例如 RAII、值语义、智能指针、头文件、Doxygen 或格式；不规定 bbtools 的具体取值。 | toolkit：[C++ 写法](third-party/bbt-agent-toolkit/standards/cpp/style.md)、[文档注释](third-party/bbt-agent-toolkit/standards/cpp/documentation.md)、[格式](third-party/bbt-agent-toolkit/standards/cpp/format.md)。 |
| **通用 OOP 设计约束** | 设计或评审对象职责、状态、依赖、接口契约与生命周期；判断不依赖某种语言的语法。 | toolkit 的 [规范索引](third-party/bbt-agent-toolkit/standards/README.md)、[工程设计](third-party/bbt-agent-toolkit/standards/general/design.md) 和 [所有权与并发](third-party/bbt-agent-toolkit/standards/general/ownership-and-concurrency.md)。 |
| **工程构建约束** | 核对构建基线、依赖、编译目标、测试注册或验证结果。 | 先按目标仓的构建与测试入口。bbtools 家族另见 [构建与测试约定](docs/cpp/build-and-test.md)；通用的增量构建、并发和超时做法，目前见 toolkit 的 [Engineer「构建与机器资源」](third-party/bbt-agent-toolkit/agents/engineer/AGENTS.md#构建与机器资源)，还没有独立的通用构建规范。 |

在消费仓的规则入口或任务说明里，写清**何时读取、读取固定版本中的哪个文件、哪些本地约束优先**。例如：在 bbtools 仓改普通 C++ 值类型，读通用 C++ 写法和家族命名约定；如果还涉及对象职责或所有权变化，再读对应的 OOP 设计专项。非 bbtools 仓可直接固定并引用 toolkit，无需引入 pub。只挂链接不会让宿主自动加载；必需规则读不到时，暂停依赖它的步骤并报出路径。

### 角色提示词与工作流

[toolkit 角色入口](third-party/bbt-agent-toolkit/agents/README.md) 提供 architect、engineer、qa、reviewer 的独立身份与接入方式；[工作流](third-party/bbt-agent-toolkit/agents/workflow.md) 说明如何分工与验收。角色说明「谁怎么干活」，上面的四类约束说明「这项工作按什么规则做」，可分别引用。

## 维护规则

本仓维护规则、测试验证与发布门禁统一见仓根 `AGENTS.md`。

## 本地工程工具

本仓保留 bbtools 家族规则、预设与专用入口；通用底层引擎以 `bbt-agent-toolkit` 为归宿（部分工具仍在向 toolkit 迁移过渡期）：

- [C/C++ 格式化工具](tools/format/README.md)：按目标仓格式配置与 bbtools 协程调用点排版约定检查暂存区或全仓，也可格式化改动文件；初次使用建议先用 `--check`，不改源码和暂存区。
- [文档检查](tools/check-docs/README.md)：调用 toolkit 检查本地链接，并应用 bbtools 家族的文档命名、ADR 编号与根 `README.md` 长度预设。
- [改动影响简报](tools/change-impact/README.md)：调用 toolkit 引擎并附加 bbtools 家族预设；查 QA 入口参数与退出码。
- [可组合 lint：快速接入](tools/lint/README.md#快速接入)：面向 bbtools C/C++ 仓的规则集合与统一配置（非 bbtools 项目可直接用 toolkit 的 `tools/lint/bbt_check.py`）；变更范围的审查候选预筛入口见 `tools/lint/review_prep.py`（含可选固定版 toolkit `clang-tidy` 差异检查）。
- [复杂度打分器](tools/complexity/README.md#环境与最短使用路径)：结构扫描、语义证据评分、基线与 ignore；`--root` 指向目标仓，用于 Review 辅助，不作为门禁。首次运行先确认 Python 和 lizard 版本。
- [栈风险检查](tools/stack-usage/README.md)：按家族阈值检查自动对象和动态栈分配，按构建配置普查 GCC 栈帧，并汇总既有入口预算与覆盖缺口。
- [本地 Git hooks](tools/git-hooks/README.md)：保留 commit/push 入口、消费仓包装器用法及旧配置兼容；规则与配置机制统一见 [lint](tools/lint/README.md)。

## 接入门禁

- **Git hook**：从 [本地 Git hooks](tools/git-hooks/README.md) 查 commit/push 接入和旧配置兼容。从 [lint 配置说明](tools/lint/README.md#一仓一份配置) 查如何在消费仓选择规则、阈值、排除项和阻断级别。规则独立目录、共用检查核心，不绑定消费仓。
- **CI**：从消费仓自己的 workflow 和 `scripts/ci/` 查实际运行的检查与必过项。pub 提供工具入口，不替消费仓启用 CI；本地 hook 结果不是 CI 或合入门禁的结果。

## 门禁

家族共用的分支自治边界、Merge 红线、提交与自驱独立审查规则见 [家族协作与门禁](docs/collaboration.md)；维护本仓前另读仓根 `AGENTS.md` 核对本仓特有维护约束。
