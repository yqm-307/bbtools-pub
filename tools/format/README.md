# C/C++ 格式化工具

[format-cpp.py](format-cpp.py) 使用目标 Git 仓库的 `.clang-format` 或 `_clang-format`，统一格式化和只读检查。需要 Python 3.9+、Git 和 clang-format（默认要求 `23.1.3`，可用环境变量 `CLANG_FORMAT`、`CLANG_FORMAT_VERSION` 覆盖可执行文件和版本）。

从消费仓根目录执行：

```sh
# 格式化改动的 C/C++ 文件（含未跟踪文件）
python3 third-party/bbtools-pub/tools/format/format-cpp.py

# 只读检查全部已跟踪的 C/C++ 文件
python3 third-party/bbtools-pub/tools/format/format-cpp.py --check --all

# 只读检查暂存的 C/C++ 内容
python3 third-party/bbtools-pub/tools/format/format-cpp.py --check --staged
```

有参数的长函数签名整行放不下、clang-format 只把 `const` 或 `override` 挤到下一行时，工具对该签名改为左括号后换行、每个参数一行，`) const` 或 `) override` 留在一起。短签名不强制换行；无参函数没有参数可拆，保留 clang-format 的排版。写入、`--check`、`--staged` 与 pub 的 `format` hook 共用此规则；直接运行裸 `clang-format` 不含这一步。

在 pub 自身使用时，脚本路径为 `tools/format/format-cpp.py`。`--check` 不写文件或暂存区，发现格式差异时返回非零。工具跳过 `third-party/`，不覆盖目标仓配置。

## 协程调用点排版

工具默认按以下规则整理协程语法糖排版，无需配置 lint：

- 启动协程或注册事件读作 **启动前缀 + 空格 + 完整的 C++ lambda**，前缀实参不拆开，从 `[` 起按 lambda 排版；无参也显式补 `()`，无参空体写 `bbtco [](){};`（不改普通 lambda）。`bbtco_ref`、`bbtco_defer` 的宏已提供捕获和参数，调用处只跟代码块：

```cpp
bbtco_noexcept(&ok) [state]() { /* … */ };
bbtco_desc("read") [fd]() { /* … */ };
bbtco_ev_r(fd) [state](int fd, short ev) { /* … */ };
```

- 表达式前留一个空格：`bbt_co_await Read()`、`bbt_co_await std::move(task).Run()`、`bbt_co_fire std::move(task)`；不为了排版额外加括号。函数式写法如 `bbt_co_bind(f)`、`bbtco_wait_for(...)`、`bbtco_sleep(ms)`、`bbtco_make_*()` 不加这一格；`bbtco_yield;` 的分号前也不加。（`coroutine_spacing.py` 仍对旧宏 `bbt_co_return` 保留空格兼容，以服务尚未迁移的旧版本消费仓，不代表新版协程库仍有该宏。）
- 预处理器的 `#` 会把实参拼写变成字符串内容；因此不对宏定义、字面量、注释或 `clang-format off` 区域做协程改写。对包住协程语法、可能是函数式宏的调用，保留其括号内的原文，不根据名字大小写猜测能否字符串化。
- 工具不展开条件编译。若 `#if` 将前缀、捕获列表和函数体拆到不同分支，不跨指令猜测应在哪里插入 `()`；请在源码中显式写出参数列表。

独立固定 toolkit 的消费仓可传 `--toolkit-root third-party/bbt-agent-toolkit`（放在其他参数前），以该版本的 Git 文件选择和检查引擎执行本仓 `cpp_format.format_source`。此参数仅由受信的调用脚本提供，不从 lint 配置读取。旧命令保持独立可用。
