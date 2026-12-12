# C++ 构建与测试约定（bbtools 家族）

本文只写 bbtools 家族的 C++ 文件、目标、标签与命令约定；具体构建命令和门禁以目标仓为准。通用参考：[C++ 机械格式](../../third-party/bbt-agent-toolkit/standards/cpp/format.md)、[增量构建与机器资源](../../third-party/bbt-agent-toolkit/agents/engineer/AGENTS.md#构建与机器资源)。

## 1 构建与格式

- 基础格式由当前仓库的 `.clang-format` 定义（pub 根配置可供采用，不自动覆盖消费仓配置），带文档注释的成员之间的空行 clang-format 无法强制，靠人工或提交前检查。`.editorconfig` 负责 UTF-8/LF 等文本约定。按项目格式检查改动行，不因功能改动顺手清洗全仓。
- 本地格式化和只读检查的命令见 [C/C++ 格式化工具](../../tools/format/README.md)。
- 新模块、示例和测试必须接入真实 CMake 目标；不引入新 warning。固定已验收的跨仓版本，依赖或构建门禁失败时不能改用更底层命令绕过保护。
- CI workflow 只编排，执行逻辑放在仓库已有的 `scripts/ci/`；系统安装不属于普通 C++ 改动的默认权限；任务确需调整 CI workflow 时遵循家族协作与门禁约定，在功能分支内随独立审查与 PR 呈交。

正例：先使用目标工程的 CMake 配置和 pin，再运行聚焦 target/CTest；配置失败就记录为配置失败。

反例：CMake 因依赖 pin 拒绝后，手抄 build.ninja 的编译参数直接调用编译器，然后把它说成完整构建通过。

## 2 测试接入

- 沿用项目已选测试框架；测试源通常位于 `tests/<module>/Test_<行为>.cc`，每个可独立构建为目标，CTest 名称按模块和行为注册。
- 按实际性质标记 `smoke`、`unit`、`integration`、`live`、`perf`，不把标签当作证据本身。CTest 名以模块为前缀时，标签和名称过滤同时生效，开发中可用 `ctest --test-dir build -L smoke -R '^<module>\.'` 只选某个模块的冒烟。
- 检查构建开关、CTest 注册集和 CI 执行路径；空过滤、缺失二进制、`Not Run` 或被管道吞掉的失败都不能算通过。用例怎么设计、何时运行，见 toolkit 的 [测试设计](../../third-party/bbt-agent-toolkit/agents/qa/references/test-design.md) 和 [测试执行](../../third-party/bbt-agent-toolkit/agents/qa/references/test-execution.md)。

## 3 复杂度工具

Review C++ 实现、接口或抽象变化时，可用复杂度打分器作辅助参考，不作门禁。见[评审用法与边界](../../tools/complexity/README.md#在-review-中使用)。

**做到什么程度算够**：新代码遵守仓库真实编译约定，所有权与线程边界可解释，公共头没有无意泄漏，依赖门禁没有被绕过，测试目标真实注册且验证范围写清。
