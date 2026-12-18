# 协程跨仓约定（bbtools 家族）

**所属**：pub `docs/cpp/`，仅保留家族跨仓约定与工具入口（兼旧路径兼容说明）。协程用法、语法糖手册与异步语义已归 `bbtools-coroutine` 维护：

- 语法糖手册与已知缺口：`bbt/coroutine/syntax/SyntaxMacro.hpp`
- `bbt_co_async` / `bbt_co_bind` / `bbt_co_await` / `bbt_co_fire` 契约：`bbt/coroutine/syntax/Async.hpp` 与 `docs/guides/api-reference.md` §2
- 挂起漏标与生命周期检查（A01–A07、C01–C04）：`docs/guides/safety-check.md`

## 跨仓约定

- **按固定版本核对语法**：按消费仓实际固定的 `bbtools-coroutine` 版本查语法与契约，不凭印象或旧示例推断。新版协程语法（声明注解 `bbt_co_async T f()`、空标记 `bbt_co_await`、原生 `return`；延迟操作用 `bbt_co_bind` 并经 `bbt_co_await std::move(task).Run()` 或 `bbt_co_fire std::move(task)` 消费）以协程库真源为准；尚未迁移的旧版本消费仓沿用其固定版本写法。
- **公开与跨模块挂起标注**：可能挂起当前协程的公开或跨模块接口，声明与定义均宜标注 `bbt_co_async`，调用点宜写 `bbt_co_await`；只投递缓冲或只提交独立任务而不挂起当前协程的接口不标，实际同步且无预留挂起契约的实现不留多余标注（预留挂起能力的接口允许保留，审查判据见 [R-408](../review.md#r-408-公开与跨模块可挂起操作不得丢失异步契约)）。
- **同一意图优先使用语法糖**：语法糖表达不了时先核对 `SyntaxMacro.hpp`「已知缺口」；补齐前的临时直接调用，在调用处按 lint 豁免写法写明原因并指向对应缺口条目。

## 工具入口

- `coroutine-sugar`、`await-in-non-async`、`blocking-in-coroutine`、`async-implementation-style` 的启用与豁免：[可组合 lint](../../tools/lint/README.md#coroutine-sugar-的启用与豁免)
- 协程调用点排版：[C/C++ 格式化工具](../../tools/format/README.md#协程调用点排版)
- 语义级挂起与生命周期检查：见 `bbtools-coroutine` `docs/guides/safety-check.md`（使用 pub 固定的 toolkit `tools/lint/bbt_check.py` 与协程库插件）
- 栈上对象、真实函数帧和严格入口预算的分层复核：见 [R-411](../review.md#r-411-按执行栈归属复核大对象与动态栈分配) 和 [栈风险检查](../../tools/stack-usage/README.md)。
