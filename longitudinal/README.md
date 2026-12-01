# 纵向验证 · Future Public Activity Prediction（longv0）

> **边界一句话**：M1 解决「能不能预测未来公开沉默」，`longitudinal/` 解决
> **「这个预测在真实时间流逝后还准不准」**——T0 冻结预测，按日历重新观察同一批用户，
> 用真实发生的公开事件回填标签。
>
> 验收目标只叫 **Future Public Activity Prediction（未来公开行为活跃预测）**。
> 公开行为痕看不到 App 埋点、支付与站外行为，**不声称平台真实流失 / 留存**。

**四条硬规则**

1. **T0 冻结**：预测分数、模型版本、证据在 `cohort.json` 里一次写死；`load_cohort` 用指纹校验，
   事后改一个分数就会被拒。新增信息只能用于验证，不能回改原预测。
2. **`event_ts` ≠ `observed_at`**：事件真实发生时间决定落在哪个标签窗；
   采集时间只决定「哪天看到」。晚发现的旧事件按 `event_ts` 计，不按抓取时间计。
3. **观测失败 ≠ 用户沉默**：窗口未到 → `immature`；没观察 → `no_observation`；
   采集失败 → `fetch_error`；覆盖不完整 → `incomplete`。以上全部 `unknown`、`label=None`，
   绝不进准确率分母，更不会被当成负样本。
4. **观察计划由确定性调度器管理**：`scheduler.py` 按 T0 + 7/15/30/60 天排期，Agent 只做分析与解释，
   不自行决定重新抓谁，避免观察窗漂移与范围失控。

---

## 1. 数据流与模块

```
cohort.json（T0 冻结：uid_hash / as_of_ts / score / model_version / evidence）
        │
        ▼
longitudinal/
        ├── cohort.py       T0 冻结 / 指纹校验 + 四类适配（silence_predictions / facts / artifact / 通用 CSV）
        ├── scheduler.py    确定性排期：pending / due / overdue；只有 30 天参与评分
        ├── snapshots.py    增量快照：事件与 coverage 分开存，跨快照按 event_id 去重
        ├── raw_snapshots.py 原始逐次抓取 → 纵向快照：多观察合并 / 事件去重 / 逐数据面 ok|partial|error
        ├── outcomes.py     多窗口标签回填（30 天为主）；unknown 四态显式区分
        ├── evaluate.py     AUC / Brier / 校准 / P@K / Lift / Coverage / Drift（聚类 bootstrap）
        ├── run_longitudinal.py  CLI：freeze（工件打分冻结）/ replay（离线回放）/ raw（原始增量）/ snapshot（读取快照）
        └── tests.py        11 组冒烟：冻结 / 标签窗口 / 事件时间 / unknown / 去重 / 指标 / 调度 / 原始快照 / 覆盖口径 v2 / 端到端双跑
        ▼
data/processed/longitudinal/
    ├── t0/                T0 冻结队列（freeze 模式；cohort.json + freeze.json）
    │   └── observe/       该队列的观察产物（schedule / snapshots / merged / outcomes / metrics）
    ├── cohort.json       （replay 模式）T0 冻结预测（含指纹）
    ├── schedule.json     7/15/30/60 观察排期
    ├── snapshots/        每个视界一份 events.jsonl + coverage.jsonl
    ├── merged/           去重后的事件与覆盖记录 + _manifest.json
    ├── outcomes.csv      逐用户逐窗口结果（labeled / immature / unknown）
    ├── metrics.json      覆盖率 / AUC / Lift / ΔAUC / 校准 / by_batch / drift
    └── _manifest.json    版本 / cohort 指纹 / 排期 / 覆盖率 / 输出指纹
```

采集器侧（每次抓取都新增，不覆盖）：

```
data/raw/user_profile/
    ├── snapshots/<uid_hash>/<YYYYmmddTHHMMSS>.json   每次抓取的不可变原始响应
    ├── <uid_hash>.json                              历史单文件（兼容读；新采集会覆盖它）
    └── _index.jsonl                                 采集索引：snapshot / coverage（逐数据面三态）
```

> `_index.jsonl` 是**按抓取追加**的审计日志（同一用户多次观察就会有多行，这是预期行为）；
> 纵向合并只读 `snapshots/`，不依赖 index 去重。旧数据的 1,063 行 = 1,000 人 + 历史重复抓取。

---

## 2. 标签口径（30 天为主视界）

| 项 | 取值 |
|---|---|
| 标签 | `y = 1{(as_of, as_of+h] 内没有任何 exact 公开事件}`，1 = 公开沉默 |
| 视界 | 30 天为**主视界**（与 M1 验收口径一致）；7/15/60 天**只观察、不评分** |
| 窗口边界 | 左开右闭：恰在 `as_of` 的事件不计，恰在 `as_of+h` 的事件计入 |
| 覆盖判定 | 优先取覆盖窗口且 `observed_at >= window_end` 的 `ok` 记录；否则 `incomplete` / `fetch_error` / `no_observation` |
| 覆盖口径 v2（activity-only） | `ok/incomplete/error` 只用**有精确时间戳的用户自身行为面**判定：`feed_review` / `feed_moment` / `wishlist` / `badge`；关注 / 粉丝 / 收藏 / 资料面（`following_app` / `following_user` / `fans` / `favorite_*` / `detail`）的 `partial` 不再拖累整体覆盖 |
| 事件去重 | `event_id = hash(uid_hash, event_ts, event_type, target_id)`；跨快照保留最早 `observed_at` |

**为什么改覆盖口径（v2）**：旧口径要求全部 14 个数据面都 `ok` 才算覆盖完整，但
`following_app`（关注游戏列表）翻页截断极常见（本次采集几乎人人 `partial`），
导致 487 人全部 `incomplete`、无法评分——这是**口径过严缺陷**，不是数据问题。
判断「窗口内有无公开活动」只需能观察到带 `event_ts` 的用户自身行为（评价 / 动态 /
愿望单 / 徽章），关注与粉丝列表与「用户是否活跃」无关。修正后本次采集可评分样本
从 0 提升到 453 人（`ok`）；12 人 `error` / 22 人 `incomplete` 仍归 `unknown`，保守性保留。

> 口径分离：被剔除的关注 / 粉丝面事件**仍照常进入时间线**用于判沉默（如 `follow_user`
> 事件算活跃），只是不再参与「覆盖是否完整」的判定。完整逐面状态仍原样写入
> `coverage.surfaces` 供审计，并新增 `status_all_surfaces`（旧口径）与
> `activity_status`（新口径）两个字段并列落盘，便于对照。此改动**不改变标签定义**，
> 也不宣称平台真实流失——验收目标仍是 Future Public Activity Prediction（未来公开行为活跃预测）。

---

## 3. 运行

```powershell
# ① T0 冻结：用重训后的工件在当前观测终点打分，队列与分数一次写死
python -m longitudinal.run_longitudinal freeze

# ② 到点显式重查（默认 dry-run；确认后才发请求，每次都落新快照）
python ingestion/collectors/taptap/refresh_cohort.py --cohort data/processed/longitudinal/t0/cohort.json --horizon-days 7
python ingestion/collectors/taptap/refresh_cohort.py --cohort data/processed/longitudinal/t0/cohort.json --horizon-days 7 --confirm

# ③ 合并逐次抓取 → 快照 → 标签（窗口未到 = immature，不猜）
python -m longitudinal.run_longitudinal raw --cohort data/processed/longitudinal/t0/cohort.json --out data/processed/longitudinal/t0/observe

# ④ 离线回放：用历史时间线模拟「到点重新观察」，今天即可验收全链路
python -m longitudinal.run_longitudinal replay --t0 2026-09-01 --now-ts 1793000000

# 测试（不触网、不依赖 data/；CI 已接入）
python -m longitudinal.tests
```

**T0 冻结实测（工件 as_of = 2026-11-01T00:22:39+08:00；输入 31,362 事件）**

| 项 | 数值 |
|---|---|
| 工件 | `silence_art_v1`（logreg / trunk，7,490 样本 / 845 用户） |
| 候选用户 | 991（时间线里出现过的 uid_hash） |
| 适用 | **487 人**（近 30 天有公开活动，且历史 ≥ 30 天） |
| 排除 | `no_recent_activity` 441 / `history_too_short` 62 / `no_exact_events` 1 |
| 冻结产物 | `data/processed/longitudinal/t0/cohort.json`（指纹 `be076a9c9cc7db33`）+ `freeze.json` |

> 冻结时窗口尚未到期（T+7 = 2026-11-08，T+30 = 2026-12-01）。此时运行 `raw`，
> outcomes 全部为 `immature`、AUC 跳过——这是**正确行为**：没有等到观察窗，就不评分。

**回放实测（T0 = 2026-09-01，1,000 人时间线）**

| 项 | 数值 |
|---|---|
| cohort | 725 人（`time_extrap` test 侧且锚点 ≤ T0） |
| labeled / immature / unknown | 725 / 0 / 0（30 天窗口全部被 `fetched_at` 覆盖） |
| 回填事件 | 1,968 条（330 人），跨快照去重 1,474 条 |
| 60 天窗口覆盖 | ok 572 / incomplete 153 → 这 153 人在 30 天口径下仍完整，仅 60 天观察不完整 |
| 沉默率 | 78.3% |
| model AUC / PR-AUC | 0.715 / 0.877 |
| Precision@10% / Lift | 0.889 / 1.13 |
| baseline（recency）AUC | 0.634 |
| ΔAUC（95% 聚类 bootstrap） | **+0.081 [+0.032, +0.129]**，P(>0)=1.00 |
| 双跑一致性 | cohort / schedule / outcomes / metrics / merged 逐字节一致 |

> 读数：在**真实时间流逝的标签**上，模型仍显著优于 recency；但这是**回放**——
> 用已采集的历史时间线模拟到点观察，不是「等 30 天再重新抓一遍」。

**T+30 真实回访验收（2026-12-01 14:00 采集；窗尾 2026-12-01T00:22:39）**

这是**真正的到点重访**：T0 冻结后用同一批 487 人重抓一遍，观察时点确实落在窗尾之后。

| 项 | 数值 |
|---|---|
| 采集 | 2026-12-01 10:43–14:00，487 人、8,769 次请求，无中断、无 403/429 |
| 快照 | 每人 11-22 与 12-01 两次抓取，按 `event_id` 去重后 30 天窗内 **732 条事件** |
| labeled / unknown | **453 / 34**（labeled 率 **93.0%**） |
| unknown 原因 | `fetch_error` 12（wishlist 接口持续报错）+ `incomplete` 22（行为面翻页截断） |
| 标签分布 | 沉默 264 / 活跃 189（沉默率 58.3%） |
| model AUC / PR-AUC | **0.658** / 0.685 |
| baseline（recency）AUC | 0.573 |
| **ΔAUC（95% 聚类 bootstrap）** | **+0.085 [+0.037, +0.133]**，P(>0)=0.999 |
| Precision@10% / Lift | 0.644 / 1.11；P@20% 0.736 / Lift 1.26 |
| Brier | 0.230 |

**四条路径的一致性（核心结论）**

| 路径 | labeled | model AUC | baseline AUC | ΔAUC [95%CI] |
|---|---:|---:|---:|---|
| **T+30 真实回访（本行，验收口径）** | 453/487 | **0.658** | 0.573 | **+0.085 [+0.037, +0.133]** |
| T+21 真实回访（11-22 补充） | 465/487 | 0.682 | 0.607 | +0.075 [+0.022, +0.122] |
| 离线回放（T0=09-01） | 725/725 | 0.715 | 0.634 | +0.081 [+0.032, +0.129] |
| what-if 沙盘 | 453 | 0.686 | 0.607 | +0.079 [+0.027, +0.132] |

> **验收判定：达标。** M1 口径要求「ΔAUC 对 recency 的 95% 聚类 bootstrap 下界 > 0」，
> 本次为 **+0.037 > 0**，P(>0)=0.999，且是真实窗后采集，不是回放或沙盘。
>
> 一个诚实的细节：T+30 的**绝对 AUC（0.658）低于 T+21（0.682）**，但 **ΔAUC 更高**
> （+0.085 vs +0.075）——因为这一个月里基线 recency 也变弱了（0.607→0.573）。
> 也就是说模型相对优势扩大、绝对判别力略降；两个视界结论方向一致。

---

## 4. 重新查询映射（合规决策）

原始 L1 只落 `uid_hash`，**不含明文用户 ID**。要重查「同一批人」，必须有一份本地映射，
这是纵向验证的硬前提；合规上按以下最小方案执行（已拍板）：

| 项 | 决策 |
|---|---|
| 保存位置 | 固定 `data/private/uid_map.jsonl`，**只在本机**；`.gitignore` 已排除，永不入公开仓 |
| 内容最小化 | 仅 `uid_hash` / `user_id` / `salt_fp` / `recorded_at` / `purpose`；不存昵称、画像、行为 |
| 权限 | POSIX：目录 `0700`、文件 `0600`；Windows：`icacls` 仅当前用户可读写（首次写入时收紧一次） |
| 写入时机 | 仅在采集成功后追加（失败只告警，不落映射）；哈希盐沿用原 `.env`，`salt_fp` 可核对 |
| 使用边界 | 不做「页面还能访问就自动追踪」；重查必须按 `schedule.json` 显式执行，默认 dry-run，`--confirm` 才发请求 |
| 缺失处理 | 映射缺失 → 计入 `unmapped`，**不猜、不追踪、不补抓**；该用户观察状态保持 `unknown` |

> 当前已回填 1,000 人（从原始 `surfaces.detail.id` 校验哈希后回填，不依赖外部名单）。

---

## 5. 诚实边界

- **T+30 真实验收已完成并达标**：2026-12-01 窗尾后完成 487 人真实重查（8,769 请求，无 403/429），
  453/487 labeled（93.0%）、AUC 0.658 vs baseline 0.573、**ΔAUC +0.085 [+0.037, +0.133]**，
  下界 > 0 → 达标。四路径（T+30 真实 / T+21 真实 / 回放 / 沙盘）ΔAUC 均为 +0.075~+0.085，
  互相印证。**但这仍是「公开行为活跃预测」，不是平台真实流失**：标签只是「窗口内有无公开事件」，
  观测不到用户是否还在玩游戏、是否只是不发内容；阈值仍未用运营反馈校准。
- **覆盖口径 v2 不改变验收性质**：修正为「仅行为面判覆盖」是为了修掉关注列表
  `partial` 导致的全员不可评分缺陷；它只影响 coverage 判定，不改标签定义，也不
  把「公开行为活跃预测」升格成平台真实流失。窗口到期前的模拟评测仅用于走通链路，
  不是最终验收结论。
- **T+21 是过程证据，T+30 才是验收口径**：11-23 那次按 n=21 评测（窗尾 11-22 00:22）是因当时
  30 天窗未到期；12-01 窗尾到期后已用 n=30 重跑并达标，T+21 数据仅作为视界敏感性对照保留。
- **34 人（7.0%）无标签**：12 人 `wishlist` 接口持续报错（隐私设置/接口限制，重抓两次均失败）、
  22 人行为面翻页截断（`max_pages=5` 仍到底）。这些**保守记为 unknown、不进分母**，不做任何填补。
- **回放 ≠ 真实回访**：回放能验证整条流水线的口径、去重、覆盖与指标，但无法验证
  「30 天后平台上的公开面还抓不抓得到」（掉号、隐私设置、限流）。
- **样本选择偏差**：cohort 来自「近期有公开活动」的种子池用户，沉默率 78.3% 偏高；
  回放里 100% labeled 是因为采集时点已晚于窗口尾，真实观察不会这么整齐。
- **7/15/60 天不参与评分**：P0 只验收 30 天，避免多视界挑选（multiple comparison）。
- **合规**：重新观察沿用 L1 的限速与 403/429 即停策略；不重试、不绕过权限。
