# 可组合 lint

规则独立于 Git 阶段；同一 C++ 检查用于全量存量清单和 hook 改动文件。Python 3.11+ 标准库，无安装依赖，不改源码、不自动启用 hook 或接入 CI。静态规则不联网、不调用模型；`kind = "jev"` 的规则经本机 `jev` CLI 联网请 Jev 判定，只告警、出错不阻塞。`review-gate` 是独立的 `git-push` 门禁，它通过临时配置调用只读 `pi` harness，并由 JEV 对结构化 review 结果做准入判断，见 [本地 review gate](../git-hooks/rules/review-gate/README.md)。告警是人工复核候选，不是缺陷判决。

## 快速接入

**先跑只读扫描，不改配置或 hook。** 已固定 `bbtools-pub` submodule 的仓库，在消费仓根目录运行：

```sh
python3 -B third-party/bbtools-pub/tools/lint/lint.py --root .
```

非 bbtools 仓库的通用 C/C++ 检查请直接使用固定版 toolkit 的 `tools/lint/bbt_check.py`；需要独立运行本目录脚本时把路径换成固定版本 pub 的 `tools/lint/lint.py`。仅扫描时，目标无需是 Git 仓库。建议固定到 pub `main` 已合入的版本。`--root` 可以改成实际的手写源码目录，避免首次把第三方代码、构建输出也扫进去；报告和排除路径都相对于该目录。没有找到 `.config/lint.toml` 且未传 `--config` 时使用默认扫描规则；旧 `.config/bbt-git-hooks.toml` 不会被这条命令自动读取。默认扫描不需要 clang-format。

**先固定扫描范围和规则，再决定是否设为门禁。** 新仓可先在 `.config/lint.toml` 写 `schema_version = 2` 和一个 `[scan]` 的 `rules` 列表。已有 schema 1 hook 的仓库可以保持原样试扫；要接入新规则，再把现有配置迁到 schema 2，显式保留实际启用的阶段、规则顺序与排除项。不要同时保留两个配置文件，也不要整份照搬 [bbtools 配置示例](config.example.toml)：退役符号、排除路径和审查规则是采用方的策略。如何接到本地 Git，见 [Git hooks](../git-hooks/README.md#本地启用)。

**接入 CI 时先决定要检查什么。** 消费仓可在 checkout 到固定的 pub 版本后运行同一全量命令。退出 `0` 仍可能有告警，退出 `2` 表示扫描未完整完成；只接命令退出码不会把告警变成阻断。先在代表性目录确认覆盖情况，再决定哪些规则要进必过检查。仓库可复用不等于语言通用：目前全量源码扫描面向 C/C++，`coroutine-sugar` 等家族规则按需显式启用。

## 入口与布局

```sh
python3 tools/lint/lint.py --root /path/to/source --config tools/lint/config.example.toml
python3 tools/lint/lint.py --root /path/to/source --config tools/lint/config.example.toml --format json
```

```text
lint/
├── lint.py                 全量扫描与 --design 入口
├── review_prep.py          变更范围的只读审查候选预筛入口（按 docs/review.md 分组）
├── check_report.py         规则报告校验辅助
├── cmake_deps.py           CMake 目标依赖与环查询（通用工具，计划迁往 toolkit）
├── gen_co_change.py        历史共变导出脚本（co-change 配套，计划迁往 toolkit）
├── config.example.toml     消费仓配置示例
├── docs/                   设计检查等专题说明
├── core/
│   ├── configuration.py    配置校验与规则参数
│   ├── registry.py         按目录发现规则、加载 meta 与检查
│   ├── cpp.py              C++ 词法模型、直接成员与作用域线索
│   ├── scanner.py          唯一的注释词法扫描与形态检查实现
│   ├── scan.py             共用扫描、抑制、覆盖诊断与报告
│   ├── hook.py             index/推送对象到源文件检查的适配
│   ├── layout.py           Git tree 的顶层目录与 gitlink 模式
│   ├── jev.py              Jev CLI 调用与审计日志公共封装
│   └── design*.py          设计检查加载、测量、报告与诊断渲染
└── rules/
    ├── _template/          新 C++ 规则模板
    ├── _design/            家族设计检查模块（如 hidden-suspension）
    └── <id>/               meta.toml + main.py（可含规则私有辅助脚本）
```

Git 入口保留在 `tools/git-hooks/hooks/`；阶段目录只保留入口，规则全部放在本目录。Git 范围、ticket 与历史配置名在 Git 适配层处理，C++ 核心不内置仓名、协议名或项目排除项。`format` 在 commit/push 共用一份实现。

全量模式读取工作区 `.h/.hh/.hpp/.hxx/.c/.cc/.cpp/.cxx`，不跟随源码软链接。文本 stdout 为 `file:line rule warn message`，stderr 为覆盖摘要；JSON 包含有效配置、逐项命中、按规则计数、候选计数、覆盖缺口计数、排除文件、抑制数量及解析不完整文件。规则元数据的 `report_class` 默认为 `candidate`，覆盖类规则显式写 `report_class = "coverage"`。`counts` 保留全部诊断条目，`candidate_counts` 排除覆盖类规则，`coverage_counts` 只记录覆盖类规则。路径相对 `--root`；计数是诊断条目数，不是缺陷数。

退出码：默认全量扫描 **0** 表示未检测到扫描覆盖错误，即使有告警也不返回 1；**2** 表示输入/配置错误、无源码或解析不完整，不是通过。`--review-evidence --format json` 供 `review-gate` 采集候选快照的词法审查证据（范围与覆盖处理见 [review-gate 审查哪份代码](../git-hooks/rules/review-gate/README.md#审查哪份代码)）。hook **0** 表示没有阻断项（可以有 WARN/NOTE），**1** 表示存在 fatal/error 级违规，**2** 表示工具/配置/解析错误；错误不能用 warn 降级。hook 按配置顺序执行：fatal 级违规首错即停，error 级违规记为未通过、继续执行其余规则、结尾统一报告并退出 1；warn 打印逐条诊断并放行，notice 只打印一行简注并放行，两者都不能称为 PASS。

hook 违规级别（`[rules.<id>].level`，默认 `fatal`）：

| level | 违规时行为 | 用途 |
|---|---|---|
| `fatal` | 首错即停，退出 1 | 必须立即处理的确定性检查（格式、密钥等） |
| `error` | 记为未通过，继续跑完其余规则，结尾统一报告，退出 1 | 阻断提交但希望一次看全所有违规 |
| `warn` | 逐条打印诊断，放行 | 人工复核候选 |
| `notice` | 一行简注（规则名与条数），放行 | 低优先候选，只提示存在感 |

工具/配置/解析错误始终是退出码 2，不属于任何 level、不能降级。schema 1 的旧配置不接受 level，仍按各规则的既有默认级别运行。`header-implementation` 在两种 schema 下默认 `warn`。schema 2 可以显式选 `notice`、`warn`、`error` 或 `fatal`。

hook 的 C++ 候选规则默认扫描本次改动文件的完整内容：commit 使用 index 冻结 tree，push 使用实际推送对象和旧远端/新分支边界；不读未暂存源码，不扫描无改动文件。声明 `hook_interface = "git-change"` 的 C++ 规则（清单见下文「规则协议与扩展」）在 hook 中仅检查本次新增/修改行（或多行声明相交范围），不放大存量行。头实现配对也基于同一 Git tree。既有 `comment-form` 仍只检查与新增/修改行相交的注释，`secrets` 仍只查新增行，`template-layout` 仍只查新增路径，其他既有检查的范围不变。

## 设计检查（显式启用，只报告）

`--design` 从 pub 固定的 [toolkit](../../third-party/bbt-agent-toolkit/tools/lint/README.md) 加载 AST 后端、检查契约和 11 项通用安全规则；使用前须在 pub 仓根运行 `git submodule update --init -- third-party/bbt-agent-toolkit`（缺少依赖退出 2，普通词法扫描无需此依赖）。消费仓应将 `[design]` 段放入独立的审查配置，不要写进旧 hook 自动发现的配置。

```sh
python3 tools/lint/lint.py --root /path/to/fixed-snapshot --config /path/to/design.toml --design --lang zh --format diagnostic
python3 tools/lint/lint.py --root /path/to/fixed-snapshot --config /path/to/design.toml --design --check design.caller-maintains-owner-state --format json
```

- `--toolkit-root /path/to/trusted/toolkit` 只替换词法扫描与测量引擎（要求含 `tools/lint/core/{source_scan,design_measure}.py` 及支持 `config_load(path, preset=...)` 的 `tools/complexity`，R2 复用 toolkit 侧复杂度引擎并保留 pub 预设）；不从被扫描目录发现引擎。
- 完整的检查键清单、配置结构、clangd/CDB 边界、报告状态、退出码与扩展插件示例统一见 [设计检查使用说明](docs/design-checks.md)。

## 一仓一份配置

新配置为仓根 `.config/lint.toml`，完整示例见 [config.example.toml](config.example.toml)。全量入口缺省从 `--root` 向上查找它，或用 `--config` 显式指定。已有 schema 1 的仓库见 [Git hook 配置兼容](../git-hooks/README.md#配置兼容)；也可在旧 `.config/bbt-git-hooks.toml` 直接升级为 schema 2，但全量入口须用 `--config` 显式指定旧路径。两份配置并存时，hook 报错而不合并；全量入口仍只读取一份配置。无配置的 hook 保持既有默认规则，新 schema 未写的 hook 阶段默认为空。

| 键 | 意义 |
|---|---|
| `schema_version = 2` | 新配置版本；原 schema 1 由 Git 适配层按原默认值转换 |
| `timeout_seconds = 60` | hook 每个规则子进程超时；超时终止整个进程组 |
| `enforce_blocks = true` | 当 `--skip-rules` 选中本阶段的任一阻断项时，commit 或 pre-push 拒绝此次操作；默认 `false`，允许跳过选中的规则。 |
| `[[retired]]` | `path` 为仓内路径 glob，`symbols` 为本作用域已经确认退役的 ASCII 标识符数组。按仓维护。 |
| `[scan].rules` | 全量启用的 C++ 规则 ID，顺序执行；省略时从 meta 的 `default_enabled` 发现 |
| `[commit].rules` / `[push].rules` | 各阶段启用的规则 ID 数组；不存在阶段绑定目录 |
| `[rules.<id>].level` | `fatal`（默认）/`error`/`warn`/`notice`，只影响 hook 违规，不改变全量告警模式；语义见上文级别表 |
| `[rules.<id>].options` | 覆盖规则 meta 中的正整数阈值；未知阈值拒绝 |
| `[rules.<id>].timeout_seconds` | 可选正整数，只覆盖该规则的 hook 子进程超时（秒）；未设时回落到顶层 `timeout_seconds` |
| `[scope].exclude` | 路径 glob 数组，缩小源码检查范围；既有 whitespace/secrets 保留原范围 |
| `[layout]` | `allowed_roots` / `allowed_gitlinks` 为精确路径数组，只被 new-root 和 third-party-layout 读取；默认空，启用对应规则时不可为空 |
| `[[exclude]]` | `rule/path/symbol/reason` 四个非空字符串，按符号抑制 C++ 候选；T000 不可抑制 |
| `[format].binary` | clang-format 可执行文件路径；不自动安装，不修改消费仓格式配置 |

数组整体替换，未知键、类型错误、重复 ID、缺失规则、非法 meta 都报错。路径和符号使用 `fnmatchcase`，`*` 可跨 `/`；无符号诊断用 `symbol = "*"`。hook 路径相对仓根，全量相对 `--root`，两种跑法希望完全相同的排除范围时应扫描仓根。只有 `rules.<id>` 参数表不代表启用；启用由运行模式的 rules 数组决定。

示例中的 proto/测试路径和 `kRpcV2*` 公开常量排除是 bbtools 消费策略，不在框架或规则中写死。纯值记录、配置快照不能按 `*State`、`*Options` 一概放行，应按实际职责配置例外并写理由。

## 规则协议与扩展

### commit 与 pre-push 的阻断项、告警项

[示例配置](config.example.toml) 在两个阶段都运行 whitespace、format、comment-form、template-layout、retired-symbol 和 header-implementation。前三项按现有范围检查。template-layout 拦截新增的旧式路径。推送额外执行 review-gate 和 secrets。采用前核对本仓排除路径、退役名与原有检查，迁移到单一配置并启用两个 Git 入口。

- **阻断**。retired-symbol 只在 `[[retired]].path` 匹配的手写 C/C++ 文件逐行检查本次新增或改动的物理行。匹配完整标识符，跳过字符串、注释和 include 路径。显式路径独立于 `scope.exclude`，使已列入退役范围的测试接缝也能被检查。宏拼接、跨行拼写和文档迁移需要另行验收。
- **头文件实现候选**。`header-implementation` 在 hook 中只报告与新增或修改行相交的函数定义。证据、例外和配置见[机械评审候选](#机械评审候选)。
- **运行边界**。提交看暂存对象，推送看各目标树相对基线的净变更。工具和配置错误保持退出码 2。规则集读取本地工作区配置，Git 的 `--no-verify` 仍可绕过客户端。托管端强制合入需要独立的 required check。

### 本地 review gate

`review-gate` 只在 `git-push` 阶段运行：Pi 在候选快照中审查代码、给出严重等级；JEV 只给审查材料打分；本地门禁核对分数和[合并清单](rules/review-ticket/README.md#合并时看什么)。P0 必须修复，P1 按票据逐条处理，P2/P3 只记录。启用方式、评分条件与失败处理以[推送审查说明](../git-hooks/rules/review-gate/README.md)为准。

### Jev 判定规则

两类检查意图不同，不互相补位：静态规则（`auto`/`attested`）离线、确定、可复现，覆盖不到的报「未覆盖」；`jev` 规则先由代码找候选、抽事实，再请 [Jev](https://docs.typesafe.ai/primitives)（TypeSafe System One 决策模型）对候选给概率，结论有波动，需要联网。默认关闭，规则 ID 统一以 `jev-` 开头。

- **只告警**。`kind = "jev"` 的级别只能是 `warn`/`notice`，接口只能是 `git-change`/`git-push`，不进 `scan.rules`。Jev 只判代码给出的候选，不放行其他规则，也不替代人工审查。
- **出错不阻塞**。Jev 不可用、超时、答复不合法，以及规则进程超时、崩溃、报告不合法，都打印 `ERROR <rule>（jev，未阻塞）：…` 并在结尾汇总，退出码由其余规则决定；出错不会被当成零命中。规则报告可在 `problems` 之外带非空字符串数组 `errors`，列出未判定的条目。
- **调用与审计**。规则复用 `core/jev.py`，经 `jev ask` 调用，密钥与网关由 CLI 管理，本仓不读写凭据。每次调用向 `<git common dir>/bbt-lint/jev.jsonl` 追加请求哈希、模型版本、答案、耗时与错误，供回放。
- **只在本地或 review 时跑**。CI 不配网关密钥，不把 jev 规则加进 CI 或 required check。改问法、卡片字段，或 Jev 升级后，先重跑该规则的校准再合入。

`jev-parallel-protocol`（同协议平行实现）：本次改动涉及的类与另一文件的类共用至少 `min_shared = 3` 个非通用方法名、且互不继承时，把两边的协议卡片（方法表、阶段枚举、每个方法用到的阶段与调用）按正反两种顺序各问 Jev 一次「二者是什么关系」，取 `reimplements` 概率的较小值 s。s ≥ `warn_pct = 60`% 告警，`review_pct = 30`% ≤ s < 60% 标为待人工，其余不报。每次最多判定 `max_pairs = 8` 对，单次调用 `call_timeout = 20` 秒，超出的对记 error。方法名全换掉的重写拿不到候选，宏和模板可能漏抽。问法与阈值的来源、校准结果见 [calibration](rules/jev-parallel-protocol/calibration/README.md)。

```toml
[commit]
rules = ["whitespace", "format", "jev-parallel-protocol"]

[rules.jev-parallel-protocol]
level = "warn"
```

### 目录布局规则（默认关闭）

new-root 和 third-party-layout 比较 base 与目标 tree 的目录形态，不读工作区，也不内置任何仓名、顶层目录或 gitlink 白名单：允许项全部来自配置。两者都是 `git-change` 规则，只能加入 `commit.rules` 或 `push.rules`，加入 `scan.rules` 按非 C++ 规则返回 2。

- **new-root**。顶层目录取每个非顶层文件路径的首段，以及顶层 gitlink 本身；目标 tree 相对 base 新增、且不在 `layout.allowed_roots` 中的顶层目录各报一条。已有目录内的新增、修改、删除不报，因此首次创建约定目录由配置放行，日常在存量目录里加减文件不受影响。
- **third-party-layout**。本次改动涉及 `third-party` 本身或 `third-party/` 下的路径时，只有「路径在 `layout.allowed_gitlinks` 中、且目标 tree 里该路径是 gitlink（160000）」才放行；新增普通文件、放进未登记的 gitlink、把 gitlink 换成普通目录都会报到该路径。删除不在检查范围：消失的路径不再出现在目标 tree 里。
- **配置校验**。启用某条规则但 `[layout]` 对应名单缺失或为空时按配置错误处理（退出码 2），不会静默通过；名单只接受精确路径，`allowed_roots` 必须是不含 `/` 的顶层名，`allowed_gitlinks` 必须指向 `third-party` 或它内部的路径。

```toml
[commit]
rules = ["whitespace", "format", "comment-form", "template-layout", "new-root", "third-party-layout"]

[layout]
allowed_roots = ["tooling", "third-party"]
allowed_gitlinks = ["third-party/example-dep"]
```

不启用时无需写 `[layout]`：schema 1 的旧配置和没列这两个 ID 的 schema 2 配置行为不变，默认 `allowed_roots`、`allowed_gitlinks` 都是空数组，只有启用对应规则才要求非空。

### 仅告警的启发式 Git 规则（`doc-link` / `co-change`）

两条 `git-change` 规则默认关闭，仅支持 `warn`/`notice`，不进 `scan.rules`：

- `doc-link`：检查本次改动的 Markdown 相对文件引用与 `#锚点`，规则、白名单与内联豁免见 [doc-link 说明](rules/doc-link/README.md)。
- `co-change`：读取 `.config/co-change.json`（由下文 [gen_co_change.py](#历史共变导出co-change-配套) 导出），当改动涉及历史强共变文件而未同步改动关联文件时提示复核；默认阈值 `min_degree = 50`、`min_shared = 4`、`max_changed = 20`。

每个目录的 `meta.toml` 必填字符串：`id`（等于目录名，配置和机器输出用）、`name`（报告里给人看的短名，全局唯一）、`description`（一句说明，写清命中条件）、`interface`、`kind`、`fix`、`docs`（仓库内规范路径）。三者职责不重叠：`id` 不改名、不翻译，`name` 不重复、不带判断词，`description` 不复述 `name`。ID 匹配 `[A-Za-z][A-Za-z0-9-]*`。可选键：`hook_interface`（目前支持 `"git-change"`）、布尔 `default_enabled`（默认 `false`）、`report_class`（默认 `"candidate"`，覆盖诊断写 `"coverage"`）以及 `[options]` 正整数默认阈值。推荐统一键顺序：`id → name → description → interface → hook_interface → kind → fix → docs → default_enabled → report_class → [options]`。缺项、多余键、非法值均拒绝。

- `interface = "cpp"`：`main.py` 导出 `check(source, options)`，返回或 yield `(行号, 消息, 符号)`；行号从 1 开始，无符号用空字符串。两种入口调用同一函数。`source` 提供 `path/text/code/pairs/classes/line(offset)/top_classes()/variable_comments()/in_body(offset)/exists(path)`；`code` 已屏蔽字符串、注释和预处理行。不可变源码、词法信息与目录存在性由 core 提供，不要自行重读工作区文件。
- `hook_interface = "git-change"`：仅用于具备 `cpp` 接口但还需在 hook 中保留按改动行/声明范围过滤的规则。快照调用 `check(source, options)`，hook 执行该规则脚本。目前 `header-implementation`、`coroutine-sugar`、`nested-type-alias`、`await-in-non-async`、`blocking-in-coroutine` 采用此接口。
- `interface = "git-change"`：兼容既有空白、格式、注释形态、模板路径和目录布局检查，stdin JSON 提供 `config/base/tree` 或 push `updates`；通过 `staged.contexts()` 取得改动范围。
- `interface = "git-push"`：ticket、审查证据、密钥等既有推送检查，需要推送上下文，不伪造全量源码扫描的证据。Git 专用规则不加入 `scan.rules`；加入会返回 2。
- `kind = "auto"` 表示现场检查，`attested` 表示只核对提交的证据，不执行实际审查，`jev` 表示请 Jev 判定，只告警、出错不阻塞，见 [Jev 判定规则](#jev-判定规则)。

Git 专用脚本通过返回 0；违规退出 1，并在 stdout 输出一个 JSON 对象：`code`（`E-` 开头大写错误码）、非空字符串数组 `problems`、可选 `fix`；`jev` 规则还可带 `errors`。可复用 `runner.report()` / `RuleFail`。工具错误退出 2；以 1 退出却没有合法报告仍是 ERROR。C++ 规则无需重复这层进程协议，由适配器处理。目录内代码是受信任本地插件，不是沙箱；除 `jev` 规则经 `core/jev.py` 请求 Jev 外，不要联网，也不要修改源码或启动脱离进程组的后台任务。全量入口在本进程加载 C++ 检查；hook 用独立进程隔离并限制运行时间。

新增一条规则不改 runner：

1. 复制 `rules/_template/` 到 `rules/my-rule/`，把 meta 的 id 改为 `my-rule`，填写 name、description、修法和文档路径。
2. 在 `main.py` 填写 `check(source, options)`；需要阈值时只在同目录 meta 的 `[options]` 定义默认值。
3. 配置数组加一行/一个 ID：全量加到 `scan.rules`，hook 加到 `commit.rules` 或 `push.rules`；用 `[rules.my-rule] level = "error"` 选择阻断但继续执行其余规则，`"warn"`/`"notice"` 选择放行。新增目录不会自动开启 hook。C++ 规则放进 hook 前先确认改动文件不含条件编译或复杂宏：解析不完整时 hook 返回 2，`warn` 不能降级。

## C++ 候选规则

阈值筛选候选，不定义新的强制代码规范。T201/T202 属于家族审美，其余 T1xx/T3xx/T4xx/T5xx/T6xx 是 C++ 通用结构线索，T000 是覆盖诊断。

| ID | 名字 | 线索与默认阈值 |
|---|---|---|
| T000 | 解析覆盖 | 不可读、预处理宏/分支、未分类成员、未闭合词法或括号等；始终保留，不可禁用/抑制 |
| T101 | 公开可变状态 | 直接非静态字段数 `> fields = 10` **且存在公开可变字段**；struct 默认 public、class 默认 private；公开操作多但字段全私有不报；const/constexpr 字段不作为公开可变字段 |
| T102 | 外部状态锁 | 同一行的 lock_guard/unique_lock/scoped_lock 使用 `.mu`/`->mutex` 等成员；无法证明是外部所有者 |
| T201 | 变量注释形态 | 只看函数体外、紧贴简单变量声明上方的注释；普通 `/* */`，`short_comment_chars = 48` 以内单行；跳过函数体、行内和行尾注释 |
| T202 | 简短注释内容 | 短变量注释内容人工复核，`short_comment_chars = 48`；**默认关闭，不建议自动删除**，特殊值/范围/顺序/所有权/寿命约束必须保留。设计检查 `design.comment-restates-code` 还会在 AST 可用时记录所属类型/函数的接口注释和变量使用点附近注释，作为“外围说明已覆盖”的候选证据 |
| T301 | 超大文件 | 文件总行数 `> file_lines = 1000`，包括空行和注释，不证明多职责 |
| T302 | 文件类型命名 | 头文件 stem 不匹配任何顶层 class/struct；职责命名也可能合理 |
| T303 | 实现配对头 | 实现无同目录同 stem 头文件；不做跨 TU 符号配对 |
| T304 | 头文件职责 | 头文件有多个类型、数据成员、类外 constexpr 与自由接口；不理解职责 |
| T401 | 静态转发壳 | 无字段类的全部操作都是 static 单调用内联定义，至少 `forwarders = 2`；不判断 ABI 或适配价值 |
| T501 | 历史版本命名 | 标识符含大写 V 加数字；不查字符串、注释、数字值，不自动改名 |
| T601 | 测试接缝 | 生产范围标识符含 ForTest/TestAccess/for_test/test_inject；不追踪匿名测试全局状态 |
| `nested-type-alias` | 深层模板类型 | 普通扫描默认启用；显式配置 `[scan].rules` 时仅运行列出的规则；筛查普通声明里显式写出的深层模板类型，不展开别名，不检查 `using`/`typedef` 的定义；见 [类型别名：命名与评审](../../docs/cpp/naming-and-types.md#类型别名命名与评审)；支持 `bbt-lint: ignore[-next-line] nested-type-alias` 与 `NOLINT` |
| `coroutine-sugar` | 协程语法糖 | 按标识符筛查协程低层调用（Scheduler、Coroutine、同步原语、async 内部接口）候选；默认关闭；启用方式、语法缺口与豁免见 [coroutine-sugar 的启用与豁免](#coroutine-sugar-的启用与豁免) |
| `await-in-non-async` | 非 async 函数内 await | 词法预筛：具名 C++ 函数体内出现 `bbt_co_await` 但声明未标记 `bbt_co_async`（支持新式 `bbt_co_async T` 与旧式 `bbt_co_async(T)`，豁免 lambda、`bbtco_ref`/`bbtco_defer`、`bbtco_main`、`main`）；默认关闭；跨函数/间接挂起判定由 `bbtools-coroutine` Clang 检查器（A01–A07）承担；对应 [R-408](../../docs/review.md) |
| `blocking-in-coroutine` | 协程路径阻塞线程原语 | 筛查 `std::this_thread::sleep_*`、`::sleep`、`usleep`、`nanosleep` 等会阻塞 worker 线程的调用；默认关闭；对应 [R-409](../../docs/review.md) |
| `nested-struct-in-class` | 复杂类内嵌结构体 | 候选规则：筛查 `class` 内嵌且含成员函数、继承、访问控制区段或字段数 `>= min_fields = 4` 的 `struct`/`class`，供人工核对是否应抽至模块 `detail/` 支撑头；默认关闭，推荐用于 `scan` 与 `review_prep.py`（写入 hook 时默认 `warn`）；对应 [R-208](../../docs/review.md) |
| `func-naming` | 函数命名 | 人工复核候选：首词不在允许动词表、复杂词可换简单词、口语/占位词、词数超过 `max_words = 6` 四类；豁免构造/析构、运算符、main、全大写宏调用、override/final 与标准库兼容接口名（比较不分大小写，`Size`/`PushBack`/`owns_lock` 同款放行）；单词惯用名（`size`、`count`、`close`、`ready` 等只有一个词就能达意的访问器/状态词）与 `As`/`From`/`To` 开头的转换函数不报首词；默认关闭，加入 `[scan].rules` 或 hook 阶段 rules 启用；词表在 `rules/func-naming/main.py` 维护，语义正文见 `third-party/bbt-agent-toolkit/standards/general/naming.md`「函数名先说行为」一节 |

`func-naming` 的覆盖上限：词法提取不展开宏，含续行 `#define` 的文件跳过自由函数提取（漏报不报假），单行宏调用、复杂声明符与已发布公开 API 按人工复核处理；实参被完全屏蔽的对象初始化（如 `static Metrics g_metrics("name")`）与函数声明词法上不可区分，可能误报。误报用 `[[exclude]]` 按符号抑制；path/symbol 都是 fnmatch glob 且 `*` 可跨 `/`，三个常用写法：

```toml
# 测试/示例目录整体不参与命名复核
[[exclude]]
rule = "func-naming"
path = "tests/**"
symbol = "*"
reason = "测试用例名按场景描述，不按动词+对象约束"

# 项目家族前缀（后面接的部分本身合规）
[[exclude]]
rule = "func-naming"
path = "*"
symbol = "Hook_*"
reason = "Hook_ 家族前缀是对系统调用的同名封装，命名由拦截契约固定"

# libc 同名拦截入口所在的文件
[[exclude]]
rule = "func-naming"
path = "src/net/Hook.cc"
symbol = "*"
reason = "socket/close/usleep 等 libc 同名拦截函数是已发布符号，不可改名"
```

### coroutine-sugar 的启用与豁免

- **启用**：`coroutine-sugar` 默认关闭（`default_enabled = false`）。消费仓按需在 `.config/lint.toml` 中将其加入 `[scan].rules` 或 `[commit]`/`[push]` 的 `rules`（hook 中采用 `hook_interface = "git-change"`，仅检查新增/修改行）；协程核心实现或确实需要直调低层原语的目录可在 `[scope].exclude` 或 `[[exclude]]` 中按路径排除。
- **已知语法糖缺口与行级豁免**：当前 `SyntaxMacro.hpp` 尚无对应形态的合法场景包括：需要指定目标 `Processer`（`RegistCoroutineTaskOn`）、显式栈大小（`RegistCoroutineTask`）、或读取底层 `YieldUntilFd*` 状态码。确认属实缺口时，在调用行上一行使用块注释豁免并写明理由：
  - `/* bbt-lint: ignore-next-line coroutine-sugar -- 需要指定目标 Processer */`
  - 或同行/上一行使用 `NOLINT(coroutine-sugar)` / `NOLINTNEXTLINE(coroutine-sugar)`。
- **兼容说明**：规则模式中保留 `MakeAsyncOperation`、`AwaitHelper`、`AsyncReturn` 等旧内部符号，仅用于兼容仍固定旧版 `bbtools-coroutine` 的消费仓。

## 机械评审候选

在独立的 `review-config.toml` 中显式启用所需检查。未配置时，这三条规则均不进入默认扫描或 hook。

```toml
schema_version = 2

[scan]
rules = ["async-implementation-style", "type-role", "header-implementation"]
```

```sh
python3 -B <pub>/tools/lint/lint.py \
  --root <fixed-source-root> \
  --config <review-config.toml> \
  --format json
```

| 规则 | 可核对的触发事实与复核动作 |
|---|---|
| `async-implementation-style` | 在可辨认的 `bbt_co_async T Name(...)`（亦兼容旧式 `bbt_co_async(T) Name(...)`）定义中发现显式 `bbt_co_bind(...)` 调用，定位到绑定标识符。普通 `if`、`if constexpr`、循环和 `switch` 分支会递归检查。核对是否需要惰性执行、保存任务后再经 `.Run()` / `bbt_co_fire` 消费、detached 提交、参数或 owner 保活。若代码只需要在当前协程中顺序执行，再考虑直接写 `bbt_co_await` 与原生 `return`。复杂宏、条件编译和无法确定边界的代码按覆盖缺口处理，不猜测。 |
| `type-role` | 在具名 `struct` 定义上报告直接证据，例如 `private section`、`member function`、`constructor`、`destructor`、`virtual function` 和 `base class`。定位到 `struct` 关键字。结合类型实际职责判断是否需要封装状态、行为或生命周期。仅声明公开字段的记录和只有静态操作的类型不会触发，`class` 不参与此检查。 |
| `header-implementation` | 定位到接口头中可辨认的定义体起始行。沿用模板体及普通函数的分支、循环、锁和分配等线索。`__T` 实现头、`constexpr` / `consteval` 函数和无非平凡线索的普通 getter 可保留。评估是否需要实现可见性或有意采用 header-only，合理的例外可按符号登记。 |

报告沿用 JSON schema 1。每条 `findings` 的 `rule` 是稳定 ID，`file` 相对 `--root`，`line` 从 1 开始，`symbol` 为词法提取的函数名或类型名，`message` 记录上表的触发事实及复核动作。用这些字段定位局部源码，按消费仓适用范围和实际例外决定修复、登记例外或关闭候选。全量扫描退出 `0` 允许有候选，`2` 表示工具错误或覆盖不完整。

局部例外在定位行的上一行写 `// bbt-lint: ignore-next-line <rule> -- <reason>`，理由至少含一个非空白字符。范围较大的例外用 `[[exclude]]`，填写 `rule`、`path`、`symbol` 和 `reason`。`coverage.suppressed` 统计配置排除的候选，局部标记在生成候选前生效。

快照检查跳过条件编译区域及跨预处理指令的定义。宏体、复杂签名、匿名类型和无法归属的边界可能漏报。async 检查遍历函数直接作用域和常见控制块，跳过嵌套 callable 与其他调用参数。类型检查只观察直接成员和基类拼写，类型名不参与触发判定。hook 中 `header-implementation` 保留既有词法覆盖行为，另两条规则沿用 C++ hook 的 `T000` 覆盖错误语义。启用后默认 `warn`，消费仓可在 schema 2 中用 `[rules.<id>].level` 选择其他 hook 级别。

## 变更审查候选预筛（`review_prep.py`）

派发独立审查前，可在消费仓根目录运行只读差异预筛，把本次 `base..head` 的词法候选与可选固定版 toolkit `clang-tidy` 差异诊断按 [家族审查规则](../../docs/review.md) 的 `R-xxx` 编号汇总输出，不阻断提交也不改工作树：

```sh
python3 -IB third-party/bbtools-pub/tools/lint/review_prep.py \
  --root . --base origin/main --head HEAD \
  [--compile-db build] --format markdown
```

- 自动读取目标仓 `.config/lint.toml` 的 `[scope].exclude` 与 `[[exclude]]`；声明级规则（`type-role`、`T101`、`T401`、`nested-struct-in-class`、`header-implementation`）在改动行落入对应类型/函数体范围内即保留候选，语句级规则仅保留改动行。
- 传入 `--compile-db` 时调用固定版 toolkit 的 `clang_tidy_diff.py` 并归并到 `R-401`；未传 `--compile-db` 或存在未覆盖文件/编译错误时显式记入「覆盖缺口」，绝不伪装通过。

## CMake 目标依赖查询（扇入、扇出与环）

本脚本为语言/项目无关的通用查询工具，当前暂留本仓，后续计划迁往 `bbt-agent-toolkit`。改动公共 CMake 模块或调整构建边界前，可用纯标准库脚本只读查询目标的直接消费者（扇入）、直接依赖（扇出）和跨模块依赖环（SCC，含闭环见证），不触发构建也不修改仓库：

```sh
# 静态解析 CMakeLists.txt 与 *.cmake（不求值 if()/option() 和变量）
python3 -B <pub>/tools/lint/cmake_deps.py \
  --root /path/to/repo \
  --target my::net \
  --exclude 'tests/*' --exclude 'examples/*' \
  --exclude-target '*_header_selfcheck' \
  --format json

# 或基于固定配置的 CMake --graphviz 导出查询精确目标图
python3 -B <pub>/tools/lint/cmake_deps.py \
  --graphviz build/deps.dot \
  --format text
```

- 直接依赖与传递依赖分开输出；`${VAR}`、生成器表达式 `$<...>`、裸链接标志和未声明节点显式记入 `unresolved_edges`，不静默吞掉。
- 默认退出码：`0` 表示查询完成（含存在环的只读报告），`2` 表示输入缺失、格式无效或 `--target` 不存在；显式传 `--fail-on-cycle` 时检出环返回 `1`。
- 静态解析模式不展开 CMake 宏/函数或条件分支，精确依赖图以固定配置的 `--graphviz` 为准；高扇入本身不是缺陷，仅用于界定受影响消费者与回归范围。

## 历史共变导出（`co-change` 配套）

本脚本为通用 Git 共变导出工具，当前暂留本仓，后续计划迁往 `bbt-agent-toolkit`。`co-change` 规则（固定 `warn/notice`，不阻断提交）消费仓库内的 `.config/co-change.json`（`schema_version = 1`）。可用 [gen_co_change.py](gen_co_change.py) 生成该导出：

```sh
python3 -B <pub>/tools/lint/gen_co_change.py \
  --repo /path/to/repo \
  --backend auto \
  -o /path/to/repo/.config/co-change.json
```

- `--backend auto`（默认）在 `PATH` 存在 `gitfault` 时调用 `gitfault`，缺失时自动回退纯 Python 标准库 `git log` 统计（无需额外安装依赖）。
- `git` 后端默认跳过 merge、超过 `--max-files-per-commit`（默认 `20`）的大提交、纯重命名（`R100`）以及 `HEAD` 中已删除文件，耦合度采用对称 Dice 系数 `2 * shared / (revs[a] + revs[b])`；与 `gitfault` 输出同一消费 schema。

## 覆盖边界与验证

这是词法启发式，不展开宏、不做完整 C++ 语义解析、继承分析、预处理求值或编译数据库解析。未检测出的复杂声明仍可能漏计，`partial_files` 为空也不是 AST 完整性证明。初始化器、属性、函数指针、匿名类型、模板特化、复杂运算符、const 别名及注释归属尤其需要人工复核。函数体边界按花括号上下文推断；复杂宏可能无法识别。T101 的字段数包含私有字段，但触发必须有公开可变字段。T202 即使开启也只列人工候选。

规则语义变更须经独立审查；本地运行不等于 CI 或合入门禁通过。本仓单测入口（二者均已接入本仓 `.github/workflows/lint.yml` CI）：

```sh
python3 -B -m unittest discover -s tools/lint/tests -v
python3 -B -m unittest discover -s tools/git-hooks/tests -v
```

测试只使用自有临时仓与本地 bare remote，不访问真实远端；不把存量扫描或扩展示例当成完整规则回归。
