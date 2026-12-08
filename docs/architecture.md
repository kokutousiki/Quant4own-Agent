# 程序架构

> 一张图 + 一份「谁负责什么」的说明。图由 `python tools\make_architecture.py` 生成
> （`docs/architecture.svg` / `.png`），改布局只改脚本里的 `BOXES`/`EDGES`。

![程序架构](architecture.png)

---

## 1. 分层（自上而下）

| 层 | 目录 | 职责 | 不允许做的事 |
|---|---|---|---|
| 接入 / 展示 | `main.py`、`quant/ui/`、`quant/web/` | 9 个页面、手机只读 H5、单实例锁、后台任务线程 | 不直接改账本，一律走 `Engine` |
| 应用流水线 | `quant/live/engine.py`、`scheduler.py`、`intraday.py` | 把「行情 → 结算 → 快照 → 决策 → 校验 → 建单 → 执行 → 回填 → 对账」串起来 | 不自己算指标、不自己判断风控阈值 |
| 决策 | `quant/core/snapshot.py`、`quant/decision/` | 拼快照（数值全部算好）、调模型/规则、只产出目标权重 | 模型不许自己算数字，也不许输出超过约束的权重 |
| 风控（代码硬约束） | `quant/guard/` | 校验器、熔断、卖出规则（实盘与回测共用） | 不因「模型说可以」而放宽阈值 |
| 执行 / 账本 | `quant/broker/`、`quant/rpa/` | 四条通道、成交记账、订单状态机、对账 | 不产生「没有成交记录的持仓」 |
| 数据 / 记忆 | `quant/core/`、`quant/memory/` | 行情抓取与复权、盘中报价、新闻情绪、SQLite 四层记忆 | 不把合成数据写进真实缓存 |

---

## 2. 一次决策的数据流

```mermaid
flowchart LR
    A[08:30 行情更新<br/>DataHub.update] --> B[15:05/15:30 结算<br/>Engine.settle]
    B --> C[15:30 快照<br/>build_snapshot]
    C --> D{决策<br/>15:35 收盘 / 盘中实时}
    D -->|配了 Key| E[DeepSeek<br/>只出权重]
    D -->|没配/失败| F[规则基线<br/>decision/rules.py]
    E --> G[硬校验<br/>validator.validate]
    F --> G
    G -->|任一不过| R[整单拒绝<br/>维持原持仓 + 告警]
    G -->|通过| H[建单 make_orders<br/>100 股整手 · 先卖后买]
    H --> I[风控覆盖<br/>熔断强平/降仓取大]
    I --> J[09:35 执行<br/>broker.submit]
    J --> K[账本 apply_fill<br/>单事务：持仓+现金+流水]
    K --> L[回填成交 / 对账<br/>confirm_fill · reconcile]
    L --> B
```

> **两种决策口径**（`decision.mode`）：`close` 用最近一个已收盘交易日的日线，
> `live` 把现价当今天的收盘价重算（`features.live_row` + `build_snapshot(live_quotes=…)`）。
> 两者产出的快照结构一致，走同一个 `validator` / `RiskGuard` / `make_orders`，
> 落库时用 `decisions.mode` 区分；同一天可以同时存在两份。

对应的代码位置：

| 步骤 | 函数 | 关键约束 |
|---|---|---|
| 更新行情 | `Engine.update_market` → `DataHub.update` | 盘中半根 K 线不落盘；合成数据不入库 |
| 结算 | `Engine.settle` | `settled_day` 单调前进，补算历史不重复 +1 天 |
| 快照 | `build_snapshot` | 数值全部在 `features.feature_row` 算好；带 `data_quality` |
| 决策 | `DecisionAgent.decide` / `rules.decide` | 输出只有 `targets[{code,weight}]`，日预算熔断 |
| 校验 | `validator.validate` | 越界整单拒绝，不裁剪 |
| 建单 | `validator.make_orders` | 100 股整手；清仓不受调仓带限制；现金不足逐手缩减 |
| 执行 | `Engine.execute` → `Broker.submit` | 结果未知记 `submitted`，绝不记 `rejected` |
| 记账 | `Ledger.apply_fill` | 持仓 + 现金 + 成交流水在一个事务里 |

---

## 3. 订单状态机

```mermaid
stateDiagram-v2
    [*] --> pending: 决策/手工建单
    pending --> submitted: 报单成功（QMT/HTTP）
    pending --> sent: 机器人把键打出去了（柜台结果未知）
    pending --> rejected: 券商明确拒单
    pending --> cancelled: 人工撤单（未离开本机）
    pending --> partial: 部分成交
    partial --> partial: 继续成交（按剩余股数再报）
    partial --> filled: 累计成交 = 委托股数
    submitted --> partial: 券商回报部分成交
    submitted --> filled: 券商回报全部成交
    submitted --> cancelled: 券商确认撤单
    sent --> filled: 人工回填成交
    sent --> cancelled: 到券商核对后确认销账
    pending --> expired: 超过 5 个交易日未执行
    filled --> [*]
    rejected --> [*]
    cancelled --> [*]
    expired --> [*]
```

几条硬规则（都有回归测试）：

1. **`sent` / `submitted` 不会被 `execute()` 再发一次**——它们不在待执行集合里。
2. **终态不可复活**：`add_order` 的 upsert 只允许更新 `status='pending'` 的行。
3. **部分成交按剩余股数补报**，累计到委托股数才置 `filled`。
4. **撤销不撒谎**：券商没确认撤单，本地状态不改。

---

## 4. 每日时间表

```mermaid
gantt
    dateFormat HH:mm
    axisFormat %H:%M
    title 交易日常驻任务（调度器每 20 秒检查一次，每日每任务只跑一次）
    section 盘前
    决策兜底（缺才跑） :08:10, 10m
    更新行情           :08:30, 5m
    补生成订单         :08:40, 5m
    section 盘中
    执行订单           :09:35, 8m
    section 盘后
    收盘结算           :15:05, 5m
    计算信号           :15:10, 5m
    快照 + 当日K线复核 :15:30, 10m
    收盘后决策（等数据）:15:35, 70m
    section 夜间
    决策修复（缺/兜底）:18:05, 20m
```

> 决策不是固定 18:05，而是 **15:35 起等「当天 K 线到位」**：到位就跑；到 16:45
> 还没到就明确放弃并告警，交给次日 08:10 的兜底。18:05 只在「缺决策 / 被拒 /
> 上一版是规则兜底」时重跑——因为决策按 `(as_of, profile)` 唯一，重复跑只会
> 命中缓存，改单反而制造噪音。

---

## 5. 线程与锁

| 谁 | 干什么 | 与账本的关系 |
|---|---|---|
| Qt 主线程 | 界面刷新、点击、调度 tick | 只读；写操作提交给后台线程 |
| `ui/tasks.py::TaskManager` | 决策、执行、结算、对账、回测 | 通过 `Engine` 串行化 |
| `web/server.py`（ThreadingHTTPServer） | 手机端轮询 `/api/summary` | 只读估值，但估值里会「折算落账」→ 与结算共用 `Engine._ledger_lock` |
| 调度器 | 7 个定时任务 | 同 `Engine` 实例，与 UI 共用锁 |

三层保护，缺一不可：

1. `Engine._lock`：决策/执行序列化（同一时刻只有一次决策在跑）。
2. `Engine._ledger_lock`：估值/结算/折算/对账串行（它们都会读改写现金与持仓）。
3. `Store.batch()`：SQLite `BEGIN IMMEDIATE` … `COMMIT/ROLLBACK`，一次成交要么全成要么全滚。

---

## 6. 关键不变量（改代码前请先读）

| 不变量 | 位置 | 违反的后果 |
|---|---|---|
| 现金 + 持仓市值 = nav，且只在事务里变 | `Ledger.apply_fill`、`settle` | 账实背离、止损误判 |
| 订单终态不可回退 | `Store.add_order` 的 `WHERE status='pending'` | 重复真实委托 |
| 卖出股数 ≤ 持仓（账本说了算） | `Ledger.apply_fill` 的 `min(shares, held)` | 订单表与持仓表永久对不上 |
| 折算/除权每账本只生效一次 | `corporate_actions.applied_at` | 净值断层、假暴跌 |
| 持有天数按账本推进且单调 | `settled_day:{ledger}` | 同一天 +2 天 |
| 数据不足 → `ok=False`，不参与开仓 | `features.feature_row` | 半条均线产生信号 |
| 回测与实盘共用同一份风控/卖出判定 | `guard/circuit.py`、`guard/sell_rules.py`、`features.timing_cap` | 回测数字系统性优于实盘 |

---

## 7. 目录 → 模块

```
quant/
├── core/        pool 标的池 · data 行情缓存+复权 · sources 数据源 · quote 盘中报价
│                features 特征 · indicators 指标 · snapshot 快照 · news 情绪 · search_api 搜索
├── decision/    agent (DeepSeek) · rules (规则基线) · prompt_*.md
├── guard/       validator 硬约束 · circuit 熔断 · sell_rules 卖出判定（实盘/回测共用）
├── broker/      base (接口 + Ledger) · qmt · http_api · manual · paper · factory
├── live/        engine 流水线 · scheduler 调度 · intraday 盘中 · notify 告警
├── memory/      store (SQLite WAL + batch 事务) · schema.sql
├── backtest/    engine 规则回测（复用 guard/features）
├── review/      weekly 周度归因
├── rpa/         robot 键盘机器人 · keys 键序列
├── ui/          main_window · widgets · tasks · theme · pages/（9 个页面）
└── web/         server 手机端 HTTP · mobile.html
```

---

## 8. 重新生成这张图

```bat
python tools\make_architecture.py
```

输出 `docs/architecture.svg`（矢量，可放大）与 `docs/architecture.png`（1.6×，用于 README）。
改布局只需要改脚本顶部的 `BOXES`（每个框的坐标/标题/要点/颜色）和 `EDGES`（连线）。
