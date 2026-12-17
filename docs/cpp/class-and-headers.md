# C++ 头文件与类布局约定（bbtools 家族）

**所属**：pub `docs/cpp/`，bbtools 家族特有取值；头文件与公共边界的通用判断见 `third-party/bbt-agent-toolkit/standards/cpp/style.md`，本文只写覆盖或补充。

## 1 头文件与公共边界

- 公开类型有可定位的 `.hpp`；内聚小类型可以共处，不因类数机械拆文件。存在非内联实现时配 `.cc`，接口与命名空间、目录保持一致。
- 公共边界（不泄漏内部类型、文档承诺与实现一致）按通用规范，见 `third-party/bbt-agent-toolkit/standards/cpp/style.md`「状态与公开契约」。
- 头文件使用 `#pragma once`，include 按对应头、标准库、项目公共头、子模块头组织；避免依赖传递 include 让调用者“碰巧能编译”。
- 声明与实现拆分的家族取值：非模板的非平凡实现建议放 `.cc`；模板实现放同目录的 `__TXxx.hpp`（不用 `impl/` 目录或 `*Impl.hpp`），由主头末尾包含；复杂实现保持类体外定义，让类体可当接口目录读。何时 header-only、何时保留编译单元按通用规范。
- Doxygen 函数族示例：`examples/FunctionFamily.hpp`（同族函数的 Doxygen 分组，与 `comments.md` §2 对应）；类布局示例：`examples/ClassLayout.hpp` 与 `examples/ClassLayout.cc`（两文件可配对编译）；模板实现示例见 [R-203](../review.md#r-203-模板实现使用专用实现头)。
- **`struct` 与 `class` 的家族取值**：`struct` 建议只承载纯数据（公开字段，可带默认成员初始化；不声明成员函数、构造/析构、基类或非公开区段）；需要成员函数、不变式或访问控制时用 `class`（目标仓对值语义轻量操作另有约定时以目标仓为准）。机械线索见 lint `type-role`。
- **文件级语义分块与 `detail/` 聚合**：头文件按「职责说明与 include → 命名空间与前置声明 → 公共别名（`using`/`typedef`）、`enum`、常量 → 公共类声明 → `detail` 前置声明与测试接缝」固定语义分块；实现文件按「对应头与依赖头 → 文件级常量与匿名辅助函数 → 私有支撑类型 → 成员函数实现 → 测试接缝」分块。复杂 `class` 不宜内嵌承担状态机、生命周期、并发、资源收口或独立职责的辅助 `struct`/`class`；此类非核心辅助类型聚入同模块 `detail/` 支撑头（按模块或主题命名，如按主题命名的支撑头或 `detail/<Module>Utils.{hpp,cc}`，不机械一 `struct` 一文件，不跨模块堆放无关工具），让核心类头一眼可读；仅在单个 `.cc` 内部使用、头文件完全不出现的私有类型，可留在该 `.cc` 的「私有支撑类型」块。

## 2 类的声明布局

类体按三个块排列，块之间空一行；每个块内按语义、功能聚合，功能组之间空一行。目标是有条理、分块适当（不密集、不离散）。

1. `public:` 写给使用者看的接口。先放构造、析构、拷贝、移动；再放功能接口，按功能聚合，一族函数共用一个注释（见 `comments.md` §2）。构造需要隐藏时不放这里。
2. `private:` 内部功能接口，如 `HookXxx`。需要隐藏的构造、析构也放这里。
3. `private:` 成员变量单独一个块，按功能聚合，组间空一行，例如进度控制相关的 `progress`、`data` 放一起，与 `is_flag` 之类的空一行隔开。

```cpp
class T {
public:
    T() {}

    /**
     * @brief 使用初始容量构造对象。
     *
     * @param capacity 初始容量。
     */
    explicit T(size_t capacity);

    ~T() {}

public:
    size_t Progress() const { return m_progress; }
    void Run();

private:
    void HookXxx();

private:
    size_t m_progress{0};

    /* 关闭后仍保留当前进度。 */
    bool m_is_flag{false};

    /*
     * 复杂状态的所有权和失效条件写在成员上方，避免把重要约束压缩到行尾。
     */
    ProgressData m_data;
};
```

## 3 接口易用性的家族示例

易用接口与谨慎抽象的通用边界见 `third-party/bbt-agent-toolkit/standards/cpp/style.md`「状态与公开契约」，宏的通用边界见 `third-party/bbt-agent-toolkit/standards/cpp/advanced.md`「宏」。本仓补充：

- 运算符重载的家族实例：`net::Buffer` 的 `<<`、`>>`。
- 宏的家族前缀取值：`bbt_` / `BBTATTR_`（如声明注解 `bbt_co_async`、`BBTATTR_*`）；公开宏的展开文档要求按 toolkit 通用规范。
- 协程宏说明：`bbt_co_async`（检查注解）与 `bbt_co_await`（空标记）均不隐藏控制流，漏标由协程库检查器发现；`bbtco_wait_for`、`bbtco_yield`、`bbtco_defer` 等把挂起或作用域退出封装在宏里的协程语法糖属于文档化例外，契约以所用 `bbtools-coroutine` 版本的 `syntax/SyntaxMacro.hpp`、`syntax/Async.hpp` 与 `docs/guides/api-reference.md` 为准，不推广到其他宏。
