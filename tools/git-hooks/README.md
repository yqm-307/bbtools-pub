# 本地 Git hooks

Git 入口保持不变，规则已统一放入 `tools/lint/rules/`。Python 3.11+ 标准库，Linux/WSL；不改源码，不替代 CI、分支保护或发布审批。静态规则不联网、不调用模型；显式启用的 `jev-` 规则会联网请 Jev 判定，只告警、出错不阻塞，见 [Jev 判定规则](../lint/README.md#jev-判定规则)。

- `hooks/commit-msg` → `stages/commit/main.py`：读取提交消息与 index 快照。
- `hooks/pre-push` → `stages/push/main.py`：读取 Git 提供的实际推送对象。
- [lint 机制与扩展](../lint/README.md)：目录、meta、统一配置、规则范围、告警/阻断、超时与退出码的唯一说明。
- [本地 review gate](rules/review-gate/README.md)：推送前运行 lint、只读 pi review harness 和 JEV 准入判断。
- [推送与 review ticket](../lint/rules/review-ticket/README.md)：推送范围、凭据字段、生成与核验边界。

消费仓包装器可调用 `python3 -I tools/git-hooks/pinned_stage.py {commit,push} /path/to/trusted/toolkit [原阶段参数]`，使用调用仓已核对版本的 `tools/git-hooks/rule_process.py`。只替换规则子进程执行，不改变规则集合、推送范围、超时裁决或票据要求；指定引擎缺失时报错，不回退。原 stage 入口仍使用 pub，不接受从 Git 参数指定执行引擎。

## 本地启用

先检查消费仓已有 `core.hooksPath`，不要覆盖其他 hook 系统。

**推荐方式（消费仓包装器 + 固定 submodule）**：在消费仓提交 `.config/bbt-git-hooks/commit-msg` 与 `.config/bbt-git-hooks/pre-push` 包装脚本（调用本仓固定版本 `third-party/bbtools-pub/tools/git-hooks/stages/{commit,push}/main.py` 或上文 `pinned_stage.py`），然后执行：

```sh
git config --local core.hooksPath .config/bbt-git-hooks
```

包装器示例（`pre-push` 同理将 `commit` 改为 `push`；两个脚本均须赋予可执行权限 `chmod +x .config/bbt-git-hooks/{commit-msg,pre-push}` 并以 `100755` 权限入仓，否则 Git 会静默跳过）：

```sh
#!/usr/bin/env sh
set -eu
ROOT=$(git rev-parse --show-toplevel)
exec python3 -I "$ROOT/third-party/bbtools-pub/tools/git-hooks/stages/commit/main.py" "$@"
```

**临时/并列检出方式**：未引入仓内包装器时，可直接把 `core.hooksPath` 指向绝对路径的 pub 检出：

```sh
git config --local core.hooksPath /absolute/path/to/bbtools-pub/tools/git-hooks/hooks
```

以上均不会自动安装或改全局配置。普通 worktree 默认共享仓库配置；禁用时恢复原值，原来未设置才执行 `git config --local --unset core.hooksPath`。

## 配置兼容

原 `.config/bbt-git-hooks.toml`（`schema_version = 1`）无需修改；`commit.rules`、`push.rules`、`scope.exclude`、`format.binary` 与默认规则顺序继续有效。原 schema 1 缺省 commit 为 `whitespace → format → comment-form → template-layout`，缺省 push 为 `review-ticket → llm-review → format → secrets`，全部默认阻断。schema 1 虽允许在 `push.rules` 中写 `review-gate`（回退至全局 `timeout_seconds`，默认 60 秒），但生产启用建议升级到 schema 2 以单独配置 `[rules.review-gate].timeout_seconds`（见 [本地 review gate](rules/review-gate/README.md#启用与配置)）；已有依赖 `review-ticket` / `llm-review` 的旧配置仍可继续运行。

新增可组合 C++ 检查、每规则阈值与告警级别使用 [lint schema 2](../lint/README.md#一仓一份配置)，各仓只保留一份配置；工具不会自动迁移或开启新增规则。旧 `.config/bbt-precommit.toml` 不自动读取。

## 跳过规则

直接调用：

```sh
python3 -I <pub>/tools/git-hooks/stages/commit/main.py --skip-rules format,comment-form
```

Git 自动提交时，在 commit message 独立一行写 `--skip-rules comment-form`。支持重复参数、多行、逗号或空格分隔。`all` 选中该阶段全部规则。实际跳过的规则打印 `SKIP`；哪些规则可以跳过见 [lint 配置中的 `enforce_blocks`](../lint/README.md#一仓一份配置)。提交消息里的指令保留在历史中。`#` 注释和 scissors 线后的内容不作为指令。不能写 `git commit --skip-rules ...`。

commit 消息不会被 push hook 读取；手动 push 入口的 `--skip-rules` 只影响该次调用。Git 的 `--no-verify` 可以绕过本地 hook，这不是服务端安全机制。

## 本地回归

```sh
python3 -m unittest discover -s tools/git-hooks/tests -v
```

测试只在临时目录创建自有仓与本地 bare remote，不操作真实远端。本地结果不等于 CI 结果。
