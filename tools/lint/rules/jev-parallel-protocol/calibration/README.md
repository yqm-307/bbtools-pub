# jev-parallel-protocol 校准

规则的问法（`protocol.QUESTION`）和阈值（`meta.toml` 的 `warn_pct = 60`、`review_pct = 30`）都来自这里的校准集。改问法、卡片字段（`protocol.Tree.card`）、候选口径（`MIN_METHODS`、`GENERIC`），或审计日志里的 `model` 变了，先重跑再合入。

| 文件 | 内容 |
|---|---|
| `build_cases.py` | 从固定提交重建 `cases.jsonl`，抽取与规则同一套代码 |
| `cases.jsonl` | 104 个样本：真实候选 74 对（重复 2、灰区 20、不是 52），派生 30 对 |
| `calibrate.py` | 用规则线上的问法回放，正反顺序各问一次，打印分组统计与阈值扫描 |
| `results.jsonl`（默认本目录且已 `.gitignore`，建议 `--out` 指向仓外） | 最近一次回放的逐条概率，不提交到本仓库 |

```sh
C=<放 bbtools 各仓的目录>
python3 -I build_cases.py --snap co-main=$C/bbtools-coroutine@c7124dd --snap co-442=$C/bbtools-coroutine@e85241b \
  --snap co-presignal-del=$C/bbtools-coroutine@efcdab3 --snap infra=$C/bbtools-infra@fda50f4 \
  --snap fw=$C/bbt-framework@ed4857f
OUT=/path/to/external-evidence/jev-parallel-protocol/results.jsonl
mkdir -p "$(dirname "$OUT")"
rm -f "$OUT" && python3 -I calibrate.py --out "$OUT"   # 约 210 次 jev ask；网关抖动后保留 OUT 可续跑
```

## 标注

- **重复**：只有 `WaitNode ~ CoPollEvent`（coroutine #442 引入，main 上仍在），两个版本各一条。
- **灰区**：`CoMutex`/`CoRWMutex`/`CoCond` 两两之间、`Buffer ~ EventRingBuffer`、`MongoDbResource ~ RedisNetResource`，以及 infra 各客户端都带 `_BeginClose` + `_WaitReleased` 的关闭状态机；是否该收编有争议，不计入误报或漏报。
- **不是**：其余真实候选，包括正常委托（`Context ~ Coroutine`）和同名接口。新增快照时，标注表之外的新候选先人工复核再提交。
- **派生**：从 10 个真实类造出改名并删方法的拷贝（`syn-light`、`syn-heavy`，算重复）和只转调原类的包装（`syn-wrapper`，算不是）。只用来看稳健性，阈值以真实样本为准。

## 问法怎么选的

2026-11-30 在同一批样本上比较了 11 套问法 × 4 种卡片内容（完整、去掉类说明、只留名字、附代码算的重合信息）× 正反两种顺序，共 1424 次请求，0 错误。同一请求重复两次的波动：均值 0.013–0.016，p95 0.05，最大 0.14。

- 选用 v7：五选一关系题，在 v1（四选一）上加 `shared_boilerplate`，把「各写一份关闭标志 + IsClosed」这类小约定和整套协议重写分开。真实「不是」与真实重复之间的间隔，完整卡片时 0.77、去掉类说明后 0.55，都是最大；v1 去掉类说明后只剩 0.20。
- 单个是非题、拆成几个是非题再组合、四档打分、中文版、不分方向的对称问法、问「维护者会不会合并」都更差，最后一种结果是反的。
- v1 只给名字时 AUC 从 1.00 降到 0.81，说明 Jev 在用抽出的事实，不只是看名字。附上代码算的重合信息没有提升，留给机械层筛候选。
- Jev 返回的 confidence 和 `shared_boilerplate` 概率都分不开灰区与「不是」，不参与判定。

## 当前结果

2026-11-30，`jev-1.14.0`（jev CLI 0.22.1），208 次请求，0 错误。s 为正反两次 `reimplements` 概率的较小值。

| 组 | n | 最低 | 最高 | s ≥ 0.6（告警） | s ≥ 0.3（含待人工） |
|---|---|---|---|---|---|
| 真实重复 | 2 | 0.78 | 0.79 | 2 | 2 |
| 真实灰区 | 20 | 0.00 | 0.47 | 0 | 1（`Buffer ~ EventRingBuffer`） |
| 真实不是 | 52 | 0.00 | 0.18 | 0 | 0 |
| 派生拷贝 | 20 | 0.53 | 0.96 | 17 | 20 |
| 派生包装 | 10 | 0.00 | 0.00 | 0 | 0 |

- **阈值**：真实样本在 0.5–0.7 之间怎么移命中数都不变。0.6 大致在灰区最高 0.47 与重复最低 0.78 的中点，离两侧至少 0.13，超过重复波动 p95 的两倍。没过 0.6 的 3 个派生拷贝（`CoApp` 两个、`MongoCollImpl` 一个，s 为 0.53–0.59）落在待人工区间，没有被丢掉。
- **顺序**：交换 A/B 后两次概率平均差 0.04，最大 0.31，所以取两次中的较小值。
- **耗时**：中位 0.6 秒，p95 11.7 秒（网关冷启动），所以单次调用超时设为 20 秒。
- **真实历史**：在 coroutine 的临时克隆里重放 #442（`e85241b`）的改动，commit hook 报 `CoPollEvent ~ WaitNode` 告警（s = 0.80）；重放它的前一个提交 `dc338e9`，结果 PASS。两次 hook 都退出 0。

## 边界

- 真实重复只有 WaitNode 一例（两个版本）。0.6 是现有证据下最稳的位置，还谈不上统计上可靠。以后每出现一个真实重复或误报，就加进 `build_cases.py` 的标注表，重建后回放。
- 只比较「类对类」：方法名全换掉的重写拿不到候选；`CoMutex` 绕开 `CoWaiter` 自维护等待队列这类更细的实现层重复，类对类比较时 s 只有 0.07–0.11，这条规则看不出来。
