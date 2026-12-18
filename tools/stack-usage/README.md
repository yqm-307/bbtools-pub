# bbtools 栈风险检查

三层证据各答一个问题：`ast`（S01/S03）定位源码对象和动态分配；`frames`（S04）用 GCC 的真实构建产物排行单函数栈帧；`bundle` 还可呈现既有严格入口预算（S06）。不按对象大小替代真实帧，不按单帧推算整条调用链，覆盖缺口单列 S07。工具不自动加入 Git hook 或 CI 门禁。

## 前提

Python 3.11+；源码检查需可信 PATH 上的 clangd、匹配的编译数据库和 C++ 头文件；函数帧普查需 GNU C/C++ 编译器产出的 `.su`/`.o`。参考环境为 Linux x86_64、clangd 23.1、GCC 15。CMake 模块需要 3.15 以上；非 GNU 编译器不会追加选项。

`ast` / `frames` 默认使用 Git submodule `third-party/bbt-agent-toolkit`。固定版本尚不含对应命令时，使用 `--toolkit-root "$TOOLKIT"` 显式指向含栈检查的可信 toolkit 检出；不要从被检查源码或配置中发现工具。`bundle` 只读报告，不需要 toolkit。

## 查源码对象与动态分配

以下从 pub 仓根运行。`ROOT`、`CDB` 分别是源码目录、与目标配置对应的 `compile_commands.json`。可重复用 `--tu` 指定相对路径；要保存报告就加 `--format json`，即使退出 `2` 也可检查已取得的证据：

```sh
python3 -IB tools/stack-usage/stack_audit.py ast --toolkit-root "$TOOLKIT" \
  --root "$ROOT" --cdb "$CDB" --format json > stack-ast.json
```

| 执行栈归属 | S01 候选阈值（精确 `>=`） |
|---|---|
| 已知协程可达 | 低 `256 B`、常规 `512 B`、高 `1024 B` |
| 未知（无插件也是未知） | 常规 `512 B`、高 `1024 B` |
| 有独立证据的非协程上下文 | `2048 B` |

若有与被扫描契约头匹配、安装在扫描树外的可信协程插件，可加 `--plugin /absolute/install/plugin.json`。缺少 `bbt_co_async` 不是原生线程栈的证据；被协程调用的同步 helper 仍可能在协程栈上执行。S03 不按大小过滤。S01 是估计线索；先考虑删除复制、缩短生命周期，再考虑原地堆分配或堆容器。

## 按构建配置查函数帧

目标自己的 CMakeLists 在定义目标后调用采集函数（`BBTOOLS_PUB` 指向可信的 pub 检出）：

```cmake
include("${BBTOOLS_PUB}/tools/stack-usage/bbt_stack_usage.cmake")
bbt_stack_usage_enable(my_target)
```

配置时加 `-DBBT_STACK_USAGE_AUDIT=ON`；默认关。只对指定目标的 GNU 源文件追加 `PRIVATE` 选项 `-Wframe-larger-than=1024`、`-Wstack-usage=1024`、`-fstack-usage`，不改变优化、LTO 或依赖目标选项。GCC 警告边界为 `>`；以下普查边界为 `>=`。在不同目录构建 Debug 和 Release；多配置生成器应选指定目标的配置子目录，不要扫混合目录。`--top` 只限制静态排行，两类动态帧始终单列。

```sh
python3 -IB tools/stack-usage/stack_audit.py frames --toolkit-root "$TOOLKIT" \
  --build-dir "$DEBUG_BUILD" --build-config Debug --format json > stack-frames.json
```

`dynamic` 的字节数不是上界，`dynamic,bounded` 是编译器报告的上界。缺少 `.su`、陈旧 `.su`、不可解析记录或配置混用时先查 S07；干净构建后再比对。普查不证明所有目标开启了采集，时间戳检查也不是产物身份证明。

## 汇总与退出码

`ast` 与 `frames` 的 JSON 可直接用作 bundle 输入；也接受相应 toolkit 原生 JSON。`--frames-report` 可重复传入，不跨配置混排。`--budget-report` 指向既有 `stack_budget.py analyze --output` 的 JSON，不要求另运行一个预算引擎。

```sh
python3 -IB tools/stack-usage/stack_audit.py bundle --ast-report stack-ast.json \
  --frames-report stack-frames.json --budget-report stack-budget.json --format json
```

bundle 至少指定一份报告。没有请求的层不视为已检查。AST 报告的 `checks` 至少要列出 `S01` 或 `S03`；只启用一条就只显示该规则。已完成的 AST 报告还必须包含 `stack_coverage` 的 TU、编译命令和布局计数。缺失这些字段或严格预算的顶层状态与入口状态矛盾时，报告 `S07/REPORT_INPUT`。

原生报告原样保存在 `reports`。S07 的 `gaps` 摘要列出布局未知、编译命令缺失、AST 上下文准备或查询失败、产物缺失/陈旧、未闭合预算调用边等；挂起效果 `A07` 留在原报告中。严格预算保留 `WITHIN_MODEL` / `EXCEEDS` / `UNKNOWN` / `STALE` / `UNSUPPORTED` / `ERROR`，包括 `EXCEEDS` 同时伴随的 `critical_path` 与 `unknown_edges`。

`0` 表示所选层完成（可以有候选告警）；`1` 保留严格入口预算的 `EXCEEDS`；`2` 表示任一所选层输入错误或报告不完整，优先于 `1`。仅有严格预算的 `EXCEEDS` 同时带未知边时仍退出 `1`，未知边列在 S07；不会改变预算的原状态或证据。

本地可用上述三个入口复核报告。轻量普查不覆盖运行时采样、外部库帧或递归/间接路径；同配置增量回归和大值参数/捕获另行处理。
