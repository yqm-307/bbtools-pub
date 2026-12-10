# C++ 构建与测试约定（bbtools 家族）

本文只写 bbtools 家族的 C++ 文件、目标、标签与命令约定；具体构建命令和门禁以目标仓为准。通用参考：[C++ 机械格式](../../third-party/bbt-agent-toolkit/standards/cpp/format.md)、[增量构建与机器资源](../../third-party/bbt-agent-toolkit/agents/engineer/AGENTS.md#构建与机器资源)。

## 1 构建与格式

- 基础格式由当前仓库的 `.clang-format` 定义（pub 根配置可供采用，不自动覆盖消费仓配置），带文档注释的成员之间的空行 clang-format 无法强制，靠人工或提交前检查。`.editorconfig` 负责 UTF-8/LF 等文本约定。按项目格式检查改动行，不因功能改动顺手清洗全仓。
- 本地格式化和只读检查的命令见 [C/C++ 格式化工具](../../tools/format/README.md)。
- 新模块、示例和测试必须接入真实 CMake 目标；不引入新 warning。固定已验收的跨仓版本，依赖或构建门禁失败时不能改用更底层命令绕过保护。
- CI workflow 只编排，执行逻辑放在仓库已有的 `scripts/ci/`；CI 修改和系统安装不属于普通 C++ 改动的默认权限。

正例：先使用目标工程的 CMake 配置和 pin，再运行聚焦 target/CTest；配置失败就记录为配置失败。

反例：CMake 因依赖 pin 拒绝后，手抄 build.ninja 的编译参数直接调用编译器，然后把它说成完整构建通过。

## 2 测试接入

- 沿用项目已选测试框架；测试源通常位于 `tests/<module>/Test_<行为>.cc`，每个可独立构建为目标，CTest 名称按模块和行为注册。
- 按实际性质标记 `smoke`、`unit`、`integration`、`live`、`perf`，不把标签当作证据本身。CTest 名以模块为前缀时，标签和名称过滤同时生效，开发中可用 `ctest --test-dir build -L smoke -R '^<module>\.'` 只选某个模块的冒烟。
- 检查构建开关、CTest 注册集和 CI 执行路径；空过滤、缺失二进制、`Not Run` 或被管道吞掉的失败都不能算通过。用例怎么设计、何时运行，见 toolkit 的 [测试设计](../../third-party/bbt-agent-toolkit/agents/qa/references/test-design.md) 和 [测试执行](../../third-party/bbt-agent-toolkit/agents/qa/references/test-execution.md)。

## 3 复杂度工具

Review C++ 实现、接口或抽象变化时，可用复杂度打分器作辅助参考，不作门禁。见[评审用法与边界](../../tools/complexity/README.md#在-review-中使用)。

## 4 局部条件覆盖与定向变异诊断（按需）

仅在改动涉及复杂复合布尔判定（如资格、容量、门禁条件）或关闭、取消、超时、部分写等高风险边界时按需使用；用于核实测试是否真能区分行为错误，不作全仓插桩、覆盖率百分比目标或提交门禁。

- **局部条件覆盖（GCC 14+）**：在独立 CMake 构建目录中仅对目标及对应测试加 `-O0 --coverage -fcondition-coverage` 编译运行（自包含单翻译单元也可用下列最小示例诊断，但直调编译器不替代第 1 节的真实 CMake 构建与测试证据）：

  ```sh
  g++ -std=c++17 -O0 --coverage -fcondition-coverage <target-and-test.cc> -o <bin>
  ./<bin>
  gcov --conditions --function-summaries --demangled-names <gcno-prefix-or-source>
  ```

  先看标准输出的函数级汇总 `Condition outcomes covered:`（避免测试里的 `assert` 干扰全文件百分比），再在生成的 `.gcov` 中逐行查看小写 `condition outcomes covered <k>/<n>` 与 `condition <N> not covered (true)` / `(false)` / `(true false)`，补齐缺失的真实行为用例并断言结果、状态或已处理字节数。条件覆盖不覆盖并发交错，竞态仍按 [并发测试方法](../../third-party/bbt-agent-toolkit/agents/qa/references/test-methods.md)（M9）用受控事件或屏障验证。
- **定向局部变异**：通用方法、隔离工作区与存活分类遵循 [变异测试](../../third-party/bbt-agent-toolkit/agents/qa/references/test-methods.md)（M12）。在 bbtools C++ 仓中，可结合上述条件覆盖在隔离构建副本里仅对高风险边界做 `1–3` 个最小变异并重跑对应 CTest 聚焦用例，只补可观察行为断言，实验完毕丢弃隔离副本。

正例：`ready && has_capacity` 的聚焦测试行覆盖已达 `100%`，`gcov --conditions` 标准输出显示该函数 `Condition outcomes covered:75.00% of 4`，`.gcov` 标出 `condition outcomes covered 3/4`（缺 `has_capacity` 为假）；补上「就绪但无容量」用例并断言拒绝后升至 `4/4`。

反例：为刷全仓覆盖率或变异率把测试断言绑定到私有字段和调用次数，或拿 `100%` 条件覆盖证明异步取消不存在竞态。

**做到什么程度算够**：新代码遵守仓库真实编译约定，所有权与线程边界可解释，公共头没有无意泄漏，依赖门禁没有被绕过，测试目标真实注册且验证范围写清。
