# Safe C++ 通用安全规则迁移 · v1.5

通用规则和借用分析在 [toolkit 的 `tools/lint/`](../../../third-party/bbt-agent-toolkit/tools/lint/README.md) 维护。下文 `rules/` 和 `core/` 路径相对于该目录；兼容测试和复跑命令仍以 pub 为准。不要直接在 pub 的子模块工作树里修改规则。

## 修复指导是安全规则的交付条件

在规则旁定义 `guidance(zh)` 并传给 `Check`，字段见[修复指导](design-checks.md#如何阅读修复指导)。中英文共用代码，使用独立的最小例子，禁止把扫描得到的文本拼进示例。按真实意图区分修法，交代复制代价、失效条件与不适用情况，不建议绕过检查。让公共展示层负责证据、去重和格式，规则不直接打印。

QA 从实际报告提取错误例和所有推荐例，按 C++17 在独立函数中做语法检查，生成匹配的编译数据库并跑借用规则。错误例须命中本键，推荐例须完整解析、无候选；不执行示例。核对语言切换、同键多次命中和禁用时的输出，复跑下文借用专项。没有示例验证记录不算迁移完成。

## 第二批：按追加前后的元素身份划分

V04 取自 `bad/owner-25-emplace-ref-then-emplace.cpp` 的局部关系：用 C++17 标准 vector 和独立追加语句替代 `ownvec` 和循环，不计作原件命中。一次 `emplace_back` 对新返回的引用是来源，对更早取得的引用却可能是修改。要分别验证，不能简单忽略所有返回引用的调用。

V03 和 V05 是本地同族扩展，按[操作表](design-checks.md)与 B01 分开，避免同一借用和同一次追加被两个键重复报告。复跑 `python3 -B -m unittest discover -s tools/lint/tests -p 'test_design_vector_append.py' -v`，并保留第一批回归。

## 第一批：按借用来源和修改操作合并

固定来源同下。`bad/b06-pop-back.cpp` 直接验证 B06；`bad/owner-36` 的末元素引用归 B06，`bad/owner-02/03/04` 的 resize、reserve、clear 归 V02，均把自定义 `ownvec` 换为标准 vector 验证。`bad/owner-19` 只提炼局部 string 赋值到 S19；其余字符串方法为同族本地对照。普通赋值看目标是否是已跟踪的 owner，不按右值类型筛选，否则会漏掉字符赋值。显式成员调用 `s.operator=(…)` 不在内。

`good/g01/g17/g20` 是负对照。`bad/owner-01/20/25` 涉及循环、嵌套或 emplace 返回引用，暂不覆盖。编译单元解析成功不代表掌握了 `[[gsl::Owner]]` 契约。不要将标准容器对照记成原件检出。

同一族共用策略文件；每个新增键独立启用，设 `include_operation = True` 时修改节点必须是可由 `call_ref` 解析的调用。旧键不改变证据和指纹。范围见[使用说明](design-checks.md)，QA 复跑 `python3 -B -m unittest discover -s tools/lint/tests -p 'test_design_*borrow*.py' -v`。

相对试迁输入 v1 仅澄清两处：视图重绑只识别普通 `sv = …`，不含显式 `sv.operator=(…)`；验证两项完整覆盖需同时传 `--check B01 --check B22`，不筛选时其他禁用项也计入覆盖状态。

迁移的是静态行为，不是编译器或安全承诺。[固定上游](https://github.com/safe-c-project/safe-c/tree/19a12260d5981746c9125b0f1b85d2a18f81db62) 的 `safe-c-docs/safe-cxx.md` 给出借用模型；以下用例相对 `clang/utils/safe-cxx/spike/`。只解析，不运行危险程序。固定 toolkit 预设在 b01、g17、b22 上没有给出诊断；不是 clang-tidy 的能力上限。直接使用 fork 会同时限制其他语法，搬 Sema 会绑定编译器内部类型，因此以行为对照重建最窄检查。

## 从样板复跑

从 pub 根执行，需 PATH 内有可信 clangd（验证版本 23.1.0）。测试自行生成 C++17 对照及真实编译命令；独立项目的 ROOT 是源码目录，CFG 按[使用说明](design-checks.md)指向匹配编译数据库。

```sh
python3 -B -m unittest discover -s tools/lint/tests -p test_design_vector_borrow.py -v
python3 -B tools/lint/lint.py --root "$ROOT" --config "$CFG" --design --check B01 --format json
```

先检查 coverage.tus、missing_inputs 和 provenance 中的 borrows，再核对 findings。只看零命中会错过扫描失败：真实 Boost 用例 `Test_worker_stall.cc` 的函数声明缺范围，但函数体有位置；改按有体函数遍历才找到 `reports.front()`。缺数据库、无法确定执行路径等返回 2，已有命中要保留。仅有候选返回 0。

## 迁移一条

1. 用固定上游及 QA 对照界定同一对象、借用方式、可能失效的操作和使用点。先对照已有工具；等价则复用。参考 `rules/vector_borrow.py` 定义 `CHECKS`，类别 `clue`，声明 `BORROW_FLOW`。新模块还需在 toolkit 的 `rules/__init__.py` 中注册。
2. 使用 `borrow.scan(ctx, result, Policy)`。`owner(Var)` 判局部拥有者，`borrow(Var)` 与 `change(node)` 返回对应拥有者的声明地址或 None；用 `design_ast` 的类型和调用信息、`borrow.variable`，不要对源码做文本匹配。`message` 为英文格式串，提供 `{symbol}` 和 `{facts[change][line]}` 等位置。可重绑值设 `rebindable = True`，赋值终止旧关联、后续来源未建模记缺口；C++ 引用赋值不是重绑。
3. 共享层复用 Context 的 AST，关联 owner、borrow、change、use，保留首次修改，逐使用点报告。只覆盖同函数直接顺序语句及普通块；不推断容量、跨函数别名、延迟执行或分支合流。不能把 `const long& x = v[0]` 的转换临时量当原元素，也不能按行号推断 goto 绕过的修改。缺必要能力时带最小反例退回主线，不另建扫描器。
4. 运行下表专测，记录命令、版本、命中、缺口、耗时及重试。主线负责中文、使用说明和合跑；QA 独立确认单选与合跑结果一致且仅一次 clangd，审查者核实不夸大风险。不得通过修改验收样例消除差异。

## 候选表

| ID / 来源 | 保留的关系和诊断 | 反例与验收证据 | 唯一规则文件 / 状态 |
|---|---|---|---|
| B01 `design.vector-borrow-invalidation` · `bad/b01-push-back.cpp` | vector 下标或 front 引用跨 push_back 使用，可能重分配；先复制或重新取。reserve 后仍提示 | `good/g17-ref-reacquire.cpp`、值复制、遮蔽、不同对象不报；`tests/test_design_vector_borrow.py` | `rules/vector_borrow.py` · 样板 |
| B22 `design.string-view-invalidation` · `bad/b22-view-append.cpp` | 局部 std::string 直接借给 std::string_view，原串 += 后读旧视图可能失效；复制字符串或重新取视图 | QA 本地反例：追加后新建、另一字符串、按值复制不报；`tests/test_design_string_view_borrow.py`，别名 B22 | `rules/string_view_borrow.py` · 单条试迁 |

两项依赖同一 AST、声明身份和四点证据；都不证明运行时悬空。移动后使用和临时对象悬空优先现有 `bugprone-use-after-move`、`bugprone-dangling-handle`，不重复立项。协程相关项不在本批范围。

## 通用项收尾

- I01、U01 在 `rules/handle_borrow.py` 复用借用链，分别检查 vector 迭代器与 unique_ptr 借用。按标准库语义构造本地对照，不计为上游原件命中。
- L01 在 `rules/buffer_length.py` 比较两个局部字符串声明，复用编译数据库及 AST，不虚构借用或修改点。操作范围见[设计检查使用说明](design-checks.md)。
- 从 pub 根运行 `python3 -B -m unittest discover -s tools/lint/tests -p 'test_design_safety_remaining.py' -v`。移动后读取与临时字符串视图沿用 `review_prep.py` 的 clang-tidy 预设，不注册同义 `--check`。移动后先重新赋值，视图则应由寿命足够长的字符串承载。
