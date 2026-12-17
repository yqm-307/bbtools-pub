# 推送检查与审查凭据

## push 门禁与 review ticket

push 检查的是即将发布的范围，不是当前 HEAD：已有远端 ref 取 `旧远端 commit..目标`（旧对象本地不可读则拒绝，不自动 fetch）；新分支取目标中不在该远程已有分支里的提交，找不到远程或推送地址无法核实时按整个历史处理。多个 ref 任一不满足就终止 push；tag 解引用到 commit，指向非 commit 的 tag 拒绝；删除 ref 没有候选代码，打印 SKIP。

### ticket

review 完成后产出一份 JSON ticket，随仓库提交，路径 `.config/review-tickets/<YYYY-MM-DD>/<被审查 commit>.json`。ticket 里要写被审查的代码 commit 哈希，而提交 ticket 本身会产生新的哈希，所以 ticket 单独放在紧随其后的 commit 里；这个 commit 只能改 `.config/review-tickets/`，否则它自己就成了需要 ticket 的代码 commit。push 范围里只有 ticket 提交、没有代码提交时不再要求新的 ticket。

生成骨架（不会调用审查者，也不替你审查）：

```sh
python3 -I <pub>/tools/lint/rules/review-ticket/new.py --base <BASE> [--commit <SHA>]
```

骨架的 `result` 是 `pending`，并按配置里的 `attested` 规则预置 `checks`。审查者填写后，字段如下：

| 字段 | 要求 |
|---|---|
| `schema_version` | 固定 `1` |
| `date` | `YYYY-MM-DD`，与所在目录一致 |
| `commit` | 被审查的代码 commit，与文件名一致 |
| `base` | `commit` 的严格祖先；审查范围是 `base..commit` 的完整改动，不是只审最后一次提交 |
| `result` | `pass`、`fail` 或 `pending`；只有 `pass` 才继续校验，才允许 push |
| `reviewer`、`summary` | 非空：谁审的、结论与覆盖范围 |
| `checks[]` | 每项必填 `id`、`kind`、`status`（`pass` 才算通过）；`summary` 与 `evidence` 在 `llm-review` 检查项中强制要求非空 |

### 合并时看什么

`merge_review` 是该代码提交的合并清单，描述和理由用中文。PR 中有多次推送时，按对应代码提交查看票据，不另查提交消息。`result=pass` 表示推送材料符合要求，**不表示未修复的问题已经解决**。

| 分组 | 内容 | 合并前如何阅读 |
|---|---|---|
| `unresolved_p1` | `accept`：认可、待修 | 核对是否已有后续修复；认可不是修复证据 |
| `explained_p1` | `reject`：有依据地反驳；`wontfix`：属实但本次保留 | 区分「不成立」和「风险仍在」，由维护者判断是否接受理由 |
| `notes` | P2/P3，不要求处理理由 | 留作后续，不参与放行评分 |

三组都是数组，每条包含 `rule_id`、`priority`、`path`、`line`、`summary`；P1 另含 `decision` 和 `reason`。例如：

```json
{"unresolved_p1": [], "explained_p1": [{"rule_id":"R-104","priority":"P1","path":"src/Writer.cc","line":42,"summary":"写入后重试会产生重复记录","decision":"wontfix","reason":"旧格式没有请求号，当前无法安全去重；本次保留重复记录风险，请合并时确认。"}], "notes": []}
```

只认可推送对象中与代码提交匹配的票据。缺条目时，`review-gate` 列出待补项；核实后追加到正确分组，再单独提交票据。未发布的草稿可以改，目标分支上已经发布的票据不能覆盖、移动或删除。后续修复随新的代码提交另建票据，保留原清单供合并时对照。

"已发布"以被推远端跟踪引用与推送目标的共同历史为准：门禁先核对实际推送地址与跟踪引用来源完全一致（含拼写），再取每条 `refs/remotes/<remote>/*` 与推送 tip 的共同祖先作快照；同路径票据只要与快照版本完全相同，就是继承票据，不是本次新增的审查凭据，不要求其旧代码 commit 出现在推送目标的历史中——squash 合并主线后再合入功能分支就属此类，主线在合入后继续前进也不影响。继承票据可以随分支传播，但原地修改内容、移走或删除仍会拒绝推送；同一票据在共同历史里出现不同内容视为记录冲突，同样拒绝；合并后同一 commit 出现两份路径的票据也拒绝，票据的唯一性优先于继承豁免。相反，远端从未见过的票据一律按本次新增校验，commit 不在推送目标历史里的不接受。两类严格化各按各处理：fetchurl 与 pushurl 分离、直推 URL 或地址拼写不一致时，先用同一地址完成 fetch 与 push；本地跟踪引用落后于远端时，先 fetch 再重推。

`review-gate` 按票据逐条给 P1 评分：即便本轮复查没再次报出同一问题，也不能免评。若只推送首次补交的票据，检查票据和其中的 P1，不重复审查代码。旧票据没有发现时不要求补空分组；只启用旧的 `review-ticket`/`llm-review` 规则不会自动运行 JEV。

### 规则

- `review-ticket`（auto）：核对上表字段、`commit` 与代码 commit 一致、`base` 是严格祖先；任何非 `pass` 的检查项都会列在错误里。
- `llm-review`（attested）：`checks` 里要有 `id` 为 `llm-review` 的项，`kind=attested`、`status=pass`、`summary` 非空，`evidence.reviewer` 与 `evidence.scope`（覆盖的范围）非空。hook 不调用模型，只核对这份证据。
- `format`（auto）：对推送范围内改动的 C/C++ 文件现场运行 clang-format，不信任 ticket。
- `secrets`（auto）：用正则扫描推送范围的新增行：私钥块、AWS access key、GitHub token，以及 `password`、`secret`、`token`、`api_key` 一类的赋值（值需同时含字母和数字，占位符、`${...}` 和含括号的值不拦）。报告不回显匹配内容。覆盖面有限，会漏报也会误报；确认是误报时在该行写 `bbt-secrets:allow`。需要更强的检测时接入 gitleaks。

### 边界

- 没有机械手段证明 review 真的做过：`llm-review` 只保证 ticket 格式合格、证据字段齐全，靠审查者自觉与各仓 AGENTS 约束。
- amend、rebase 会改变代码 commit 的哈希，旧 ticket 随之找不到，需对新哈希重新审查并生成 ticket。
- 新分支且找不到远程或推送地址无法核实时，会要求整个历史里最新的代码 commit 有 ticket。
- Git 自身的 `--no-verify` 能绕过本地 hook；本工具不做服务端校验。

