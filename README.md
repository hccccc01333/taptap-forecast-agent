# 游戏社区用户行为洞察 Agent

> 用**公开可观测行为痕**（publicly observable behavioral traces）给游戏社区用户建模：
> 活跃度 / 兴趣迁移 / 流失风险 → 输出可引用的 `facts` 契约 → 交给自研 Agent Harness 编排干预决策。

这是一个端到端打通的用户行为洞察系统：数据管道 → 特征工程 → 建模洞察 → Agent 工程。
技术侧重 **Agent 工程**（自研 Harness、决策循环、工具 / 校验 / 状态契约的设计与取舍），
数据与 ML 作为其落地运行的支撑。

## 1. 项目回答的三个问题

| # | 问题 | 对应模块 |
|---|---|---|
| ① | 用户**现在处于什么状态**？ | L1 采集 → L2 特征 → L3 洞察（活跃度 / 兴趣迁移 / 流失风险） |
| ② | 怎么用 **Agent** 把洞察变成决策？ | [harness/](./harness/) 六环节闭环：异常 → 分群 → 归因 → 风险 → 干预 → 实验；真实主链（facts → 干预队列 + 实验分组）+ 离线评测沙箱（策略效果验证）双轨；**洞察主链**（8 业务工具 + 模型驱动动态决策）+ [Agent 评测](./agent_eval/) |
| ③ | **如果干预**，会发生什么？ | 模拟环境轨（Roadmap S1–S5）：用户模拟器 → Uplift → Bandit → 接 Harness |

## 2. 一句话架构

```
真实数据轨（状态层）                          离线评测沙箱（策略效果验证，S1–S4）
┌──────────────────────────────┐             ┌──────────────────────────────────┐
│ L1 采集   TapTap 公开行为痕    │             │ S1 用户模拟器（生成器 + 响应函数） │
│ L2 特征   五维特征表 + 时间线   │             │ S2 Uplift 干预效果建模            │
│ L3 洞察   活跃 / 迁移 / 流失   │             │ S3 Bandit 策略学习                │
│          └→ facts.jsonl 契约  │             │ S4 接 harness 工具 + Critic       │
└───────────────┬───────────────┘             └───────────────┬──────────────────┘
                └──────────►  harness（自研 Agent Harness） ◄──┘
                    六环节：anomaly → cohort → cause → risk → intervention → experiment
```

**真实数据解决「用户现在是什么状态」，模拟环境解决「如果干预会发生什么」，Agent 把两者编排起来。**

分层承诺：L1 只存原始公开响应；L2 只压可复算特征与事件；L3 只出可引用的数字与标签（`facts.jsonl` 是 Agent 唯一入口）；
策略生成与决策循环归 harness。全程 deterministic + versioned（版本 / 锚点 / 输入指纹冻结在 `_manifest.json`，重跑逐字节一致）。

## 3. Quickstart

要求：Python ≥ 3.10；`pip install -r requirements.txt`

```bash
# 0) 演示 Agent Harness 主循环（离线：MockModel + 占位工具，无需数据）
python -m harness.loop

# 1) （可选）采集你自己的公开数据。需要浏览器里任取一个 TapTap webapiv2 请求的 X-UA，
#    与一个自定的哈希盐；两者通过环境变量或本地 .env 提供（不入库）：
#      TAPTAP_X_UA=xxx   TAPTAP_HASH_SALT=xxx
#    ① 种子池：从多款游戏评价里收公开用户 id（建议 5–8 款不同品类）
python ingestion/collectors/taptap/collect_seed_pool.py --app-ids <游戏id1>,<游戏id2>
#    ② 小批采集（先 5–10 人验证接口与限速，再日常慢跑）
python ingestion/collectors/taptap/run_batch.py --daily-users 10

# 2) 特征层（L2）：五维特征表 + 行为时间线
python user_features/extract_features.py
python user_features/extract_timeline.py

# 3) 洞察层（L3）：活跃度 / 兴趣迁移 / 流失风险 → facts 契约
python insights/app_tag_lookup.py
python insights/model_activity.py
python insights/model_churn.py
python insights/model_migration.py
python insights/build_facts.py

# 4) （M1）沉默预测正式版：公开行为痕 → 未来 30 天沉默风险，双协议评测 + 双跑校验（需先跑 2）
python -m silence_risk.run_silence
python -m silence_risk.tests                         # 手算面板 / 特征 / 协议完整性 / 无泄漏 / 确定性测试

# 5) 真实主链：L3 facts → Agent 六环节决策（干预队列 + 实验分组；需先跑 1–3）
python -m harness.run_real_agent --batch 50

# 6) （S1）用户模拟器：三臂干预实验 + 真值 CATE（离线可跑，不依赖任何数据文件）
python -m simulator.run_sim --no-fit --users 800     # 强制默认分布（公开仓路径）
python -m simulator.tests                            # 确定性 / 校准 / 边界测试

# 7) （S2）Uplift 干预效果建模：rct / full 双协议 + T-learner（离线可跑）
python -m uplift.run_uplift --no-fit --users 6000    # 训练 + 评测 + 落盘（默认双跑一致性校验）
python -m uplift.tests                               # 协议完整性 / 无泄漏 / 策略端点测试

# 8) （S3）Bandit 策略学习：LinUCB / Thompson + random / 固定臂 / oracle 参照（离线可跑）
python -m bandit.run_bandit --no-fit --users 6000    # 在线学习 + 审计冻结评测 + 落盘
python -m bandit.tests                               # 无泄漏 / 端点 / 学习信号测试

# 9) （S4）接 harness：Bandit 干预工具 + Critic 安全门，Agent 决策循环真调用（离线可跑）
python -m harness.run_agent --no-fit --users 6000    # 六环节 + 带/不带 Critic 双模式对照
python -m harness.tests                              # 零泄漏 / 门控 / 结构 / 真实主链 / 端到端测试

# 10) （P1）洞察主链：8 业务工具 + 模型驱动动态决策（需先跑 2–4 生成 facts 与沉默工件）
python -m harness.run_insight_agent                  # mock 模型 + 真实工件；默认双跑逐值对拍
python -m harness.run_insight_agent --model llm      # 真实模型（DeepSeek / OpenAI 兼容，需 LLM_API_KEY）

# 11) （P1）Agent 评测 v2：7 场景（正常 / 缺失 / 超时 / 目标不可达 / 冲突 / 错解释 / 越权）× mock / llm 双模式
python -m agent_eval.regression                      # mock 回归：双跑一致 + 声明式硬期望门槛
python -m agent_eval.regression --model llm --repeat 3   # 端到端：多次执行口径的任务成功率

# 12) （S5）展示层：全链路产出汇总为静态自包含 HTML 报告（离线直开，含双跑校验）
python -m report.build_report                        # 生成 report/index.html + _snapshot.json + _manifest.json
python -m report.tests                               # 自包含 / 数字对源 / 隐私扫描 / 产物新鲜度测试
python -m report.freshness                           # 已提交产物 vs 当前输入（CI 步骤；缺 data/ 时只校验产物完整性）

# 13) 纵向验证：T0 冻结 → 到点显式重查 → 快照回填（需先跑 1–4；重查需本地 uid 映射）
python -m longitudinal.run_longitudinal freeze       # 用重训工件冻结 T0 队列（当前 487 人）
python ingestion/collectors/taptap/refresh_cohort.py --cohort data/processed/longitudinal/t0/cohort.json --horizon-days 7   # dry-run
python -m longitudinal.run_longitudinal raw --cohort data/processed/longitudinal/t0/cohort.json --out data/processed/longitudinal/t0/observe
python -m longitudinal.tests                         # 11 组：冻结 / 窗口 / 事件时间 / unknown / 去重 / 调度 / 增量快照 / 覆盖口径 v2 / 端到端
```

> L2 / L3 需要本地产出的原始数据（`data/raw/user_profile/`）。
> **本仓库不包含任何真实用户数据**：原始采集与加工产出均不进公开仓（隐私 + 平台条款），
> 只保留代码与聚合校准结果；S1 模拟器的合成数据也不随仓分发——任何人可用
> `python -m simulator.run_sim --no-fit --seed <种子>` 离线重生成（逐字节可复现）。

## 4. 实测结果（2026-10-04 pilot 200 人；2026-11-01 扩采 1,000 人）

| 环节 | 产出 | 关键数字 |
|---|---|---|
| L1 采集 | 每人 14 个公开数据面原始 JSON | 1,000 人（原始 JSON 1,000 份）；截断 / 错误率见 L2 复核 |
| L2 特征 | `features.csv`（1,000 × 99，五维 `id_/act_/taste_/rel_/inf_`）+ `timeline.jsonl` | 31,362 个行为事件（`time_kind = exact / approx / unknown`）；截断 427 人（42.7%）、错误 68 人（6.8%） |
| L3 洞察 | `facts.jsonl`（Agent 唯一入口） | 1,000 行；活跃度五档 249/249/251/150/101；流失档 active 430 · d30 295 · **d60 43** · d90 207 · churned 2 · unknown 23；迁移可判定 89 人（8.9%） |
| 复现性 | 双跑逐字节一致；版本 / 锚点 / 输入指纹冻结 | `_manifest.json`（L2 / L3 各一份） |
| Harness | 六环节骨架 + facts 契约层 + **真实主链（facts→决策）** + **S4 真干预接入**（离线评测沙箱） | `python -m harness.run_real_agent --batch 50`（1,000 人 facts：`inactive_share` 25.2%（参考线 50%，`exceeds=False`）；人群 250 人（25.0%）；单批队列 50：control 13 / rec 34 / recall 3，剩 200 名额；实验 treatment 18 / holdout 19（候选 37）；双跑一致）/ `python -m harness.run_agent`（沙箱双模式演示：否决率 4.5%，审计得分 0.653 = oracle 的 65.3%） |
| S5 展示层 | [`report/index.html`](./report/index.html)（静态自包含，离线直开） | 9 节：真实轨 L1–L3（**1,000 人 / 31,362 事件**）+ S1–S4 关键数字（S4 否决率 4.5%）+ 诚实边界；双跑逐字节一致；`_snapshot.json` + [`report.freshness`](./report/freshness.py) 校验「已提交产物 vs 当前输入」 |
| M1 沉默预测 | [`silence_risk/`](./silence_risk/)：面板 → 特征 → 双协议评测（`silencev1`）｜概率校准（platt/isotonic）+ 趋势/间隔特征（`trunk_trend`） | **7,874 样本 / 880 用户**（index 11/23 刷新，较 11/6 的 7,490 多 384 锚点）。**评测报告**（trunk_trend）时间外推：logreg AUC **0.643** vs recency 0.568（ΔAUC **+0.075 [+0.046, +0.101]**）、hgb **0.629**（ΔAUC +0.061 [+0.033, +0.088]）→ M1 双模型达标。趋势特征贡献 logreg +0.020 / hgb +0.016（聚类 bootstrap 下界 > 0）；校准把 hgb Brier 0.249→0.239。**部署工件仍用 logreg/trunk**（保持 T0 冻结队列一致，评测与部署职责分离）。engagement 数字信号（score/ups/supports）经消融有害，未纳入 |
| Agent 洞察链（P1） | [`harness/run_insight_agent.py`](./harness/run_insight_agent.py) + [`agent_eval/`](./agent_eval/)（7 场景，v2） | mock 9 步 8 工具收工（1,000 人 facts → cohort 199 人 19.9% → 干预队列 20 人（control 0 / rec 18 / recall 2）→ 报告 n=199）；评测：7 场景硬期望通过率 **1.0**、严格任务成功率 **6/7**（负向场景 `tool_outage` 期望不达标＝正确行为：收工门拒放行 4 次、不虚报成功）、错误恢复 **4/4**、越权执行 **0**、双跑逐值一致 True |
| 纵向验证（longv0） | [`longitudinal/`](./longitudinal/)：T0 冻结 → 真实重查 → 窗口回填 | **T+30 真实验收（2026-12-01 窗尾后重采 487 人、8,769 请求）**：453/487 labeled（93.0%）、AUC **0.658** vs baseline 0.573、**ΔAUC +0.085 [+0.037, +0.133]**（下界 > 0 → 达标，P(>0)=0.999）；34 人保守记 unknown（12 wishlist 接口报错 + 22 翻页截断）。四路径一致：T+30 真实 +0.085 / T+21 真实 +0.075 / 离线回放 +0.081 / 沙盘 +0.079。仍是「公开行为活跃预测」，非平台真实流失 |

> 2026-11-01：S5 报告已重建，真实轨更新为 1,000 人 / 31,362 事件、S4 更新为最新工件（否决率 4.5%）；
> 同时新增 `_snapshot.json` 与 `report.freshness`（CI 产物完整性 / 本地新鲜度校验）。
> L3 已重跑对齐 1,000 人（facts 1,000 行；洞察主链已复跑为 1,000 人口径）；
> 沉默预测部署冻结为 logreg / trunk（hgb 保留离线挑战者，不部署）。
> 扩采期间网络抖动导致 68 人采集错误、427 人截断；L2 保留错误标记，样本口径为「落盘 1,000 人」。
> 上表 L1 / L2 / L3 / M1 / S5 / Harness / Agent 洞察链均为 1,000 人口径；
> P1 行（Agent 洞察链与评测）为 mock 模型口径（真实 LLM 端到端评测需自备 `LLM_API_KEY`）。

## 5. 诚实边界（随结论一起引用）

- **样本**：200 人 pilot 起步、当前扩采至 1,000 人，来自「近期发表过评价 / 动态」的用户，
  `recency_days` 中位 31.2 天 → 结论仍不代表全站；L2 截断 427 人（42.7%）、
  采集错误 68 人（6.8%），跨批分布漂移需随批复核。
- **流失标签**：命名 `observed_inactivity`（公开活动沉默代理），**不是**平台真实流失；
  阈值 `calibration_status = uncalibrated`（未经运营反馈校准）。`longitudinal/` 已接通
  「T0 冻结 → 到点重查 → 窗口回填」，已冻结 487 人队列并于 2026-11-22 完成全员真实重查
  （快照齐全、无 403/429），并于 **2026-12-01 窗尾后完成 T+30 真实验收**：453/487 labeled（93.0%）、AUC 0.658 vs baseline 0.573、ΔAUC +0.085 [+0.037, +0.133]，下界 > 0 → **纵向验收达标**。**但这仍是「公开行为活跃预测」，不是平台真实流失**——标签只反映「窗口内有无公开事件」，观测不到用户是否仍在玩游戏、是否只是不再公开发言；34 人（7.0%）因接口限制无标签，保守记 unknown 不填补；阈值未用运营反馈校准。
- **真实主链的干预臂**：来自启发式风险分档（`risk_band_heuristic_v0`，risk_score → recall / rec / control），
  **不是因果收益估计**；效果验证走离线评测沙箱（S1–S4）与实验框架，主指标（未来 30 天公开行为沉默率）待观察窗回填。
- **行为痕 ≠ 埋点**：只有发帖 / 评论 / 评分 / 收藏 / 关注 / 时间戳等公开痕迹；
  不含 App 埋点、曝光、停留、支付等内部数据——文中一律称「公开可观测行为痕」。
- **时间线**：`unknown` 时间的事件（如粉丝列表无时间戳）不参与任何时间序列 / 迁移计算。
- **合规**：只采集公开可见信息；限速，403/429 即停，不重试、不绕过权限；
  `ip_location` / `device` / `gender` 等只在聚合层出现；关注 / 粉丝的对方 id 只出计数。

## 6. 仓库结构

```
├── ingestion/collectors/taptap/        # 采集器（限速 / 断点续跑 / 403 不重试 / PII 哈希）
│   ├── crawl_user_profile.py           #   用户画像：14 个公开数据面（逐次快照 + coverage 三态）
│   ├── collect_seed_pool.py            #   种子池：多游戏评价 → 公开用户 id 池
│   ├── run_batch.py                    #   批次运行器：日预算慢跑 / 自动暂停 / 失败队列
│   ├── refresh_cohort.py               #   纵向显式重查：按排期 / 默认 dry-run / 只读本地映射
│   └── local_ids.py                    #   本地 uid 映射（仅本机，data/private/，不入库）
├── user_features/                      # 特征层：feature_dict 单一真源 + 特征表 + 时间线
├── insights/                           # 洞察层：活跃度 M1 / 迁移 M2 / 流失 M3 → facts 契约
├── harness/                            # 自研 Agent Harness：六组件骨架 + 真实主链（facts→干预队列/实验分组）+ 沙箱接入层（bandit 工具 + Critic）+ 洞察主链（8 业务工具 + LLM 动态决策）
├── agent_eval/                         # Agent 评测（P1）：7 场景任务集（v2：成功口径三档）+ 决策/安全/恢复指标 + mock / LLM 双模式回归
├── simulator/                          # S1 用户模拟器：合成人口 / 三臂效应 / 日步长配对环境 / 真值 CATE
├── uplift/                             # S2 Uplift：rct/full 双协议 + T-learner + 保真度/校准/策略价值评测
├── bandit/                             # S3 Bandit：部分反馈世界 + LinUCB/Thompson + 在线/审计两层评测
├── silence_risk/                       # M1 沉默预测：面板口径 + 多窗特征 + 双协议评测（外推验收 recency 基线）
├── longitudinal/                       # 纵向验证：T0 冻结预测 → 7/15/30/60 观察 → 真实事件回填标签
├── report/                             # S5 展示层：全链路产出 → 静态自包含 HTML 报告（零依赖 / 离线直开）
├── calibration/                       # 校准脚本 + 校准产出（聚合参数与报告；原始抓取不入库）
│   └── reddit_calibration.py          #   Reddit 公开数据 → 模拟器参数校准（分布锚点，非主锚）
└── data/                              # 本地数据域（不入库）：raw / processed
```

## 7. 扩采节奏（到 1000–2000 人）

```bash
python ingestion/collectors/taptap/collect_seed_pool.py --app-ids <多款游戏>
python ingestion/collectors/taptap/run_batch.py --daily-users 20 --target-total 2000
```

- 每日小批 + 请求限速；**403/429 自动暂停整批**（wishlist 的 403 属用户隐私设置，不计入）。
- 台阶 **500 / 1000 / 2000 人**：跨台阶时运行器会提示——此时暂停扩采，重跑 L2 / L3，
  复盘截断率（`truncated_surfaces`）与分布漂移（锚点冻结，跨批可比）。
- 当前状态：**已站稳 1,000 人台阶**（2026-11-01），L2 / L3 与全链路已按台阶复跑；
  下一台阶 2,000 人。

## 8. 纵向验证（longv0）

M1 回答「能否预测未来公开沉默」，`longitudinal/` 回答「时间真的过去后还准不准」。
验收目标只叫 **Future Public Activity Prediction（未来公开行为活跃预测）**，
不声称平台真实流失。

```powershell
# ① 用重训后的工件冻结 T0 队列（当前 487 人通过适用性）
python -m longitudinal.run_longitudinal freeze
# ② 到点显式重查（默认 dry-run；--confirm 才发请求）
python ingestion/collectors/taptap/refresh_cohort.py --cohort data/processed/longitudinal/t0/cohort.json --horizon-days 7
# ③ 合并逐次抓取 → 快照 → 标签
python -m longitudinal.run_longitudinal raw --cohort data/processed/longitudinal/t0/cohort.json --out data/processed/longitudinal/t0/observe
# ④ 离线回放（今天即可验收全链路）
python -m longitudinal.run_longitudinal replay --t0 2026-09-01 --now-ts 1793000000
python -m longitudinal.tests        # CI 已接入
```

| 硬规则 | 落地 |
|---|---|
| T0 冻结预测 | `cohort.json` 固化分数 / 模型版本 / 证据 + 指纹校验，事后改分即拒 |
| 事件时间 ≠ 采集时间 | 标签按 `event_ts` 落窗，`observed_at` 只记「哪天看到」 |
| 观测失败 ≠ 用户沉默 | `immature` / `no_observation` / `fetch_error` / `incomplete` 全部 `unknown`，不进分母 |
| 逐面覆盖三态 | 每个数据面 `ok / partial / error`；翻页截断 = `partial`，覆盖不足 = `unknown` |
| 覆盖口径 v2（activity-only） | 整体 `ok/incomplete/error` 只用有精确时间戳的行为面（评价 / 动态 / 愿望单 / 徽章）判定；关注 / 粉丝 / 收藏 / 资料面的 `partial` 不拖累（旧口径因 `following_app` 截断致全员不可评分）；原口径与新口径并列落盘供审计，标签定义不变 |
| 确定性观察计划 | `scheduler.py` 按 T0 + 7/15/30/60 天排期，Agent 不自行决定抓谁 |

**T0 冻结（2026-11-01T00:22:39+08:00，重训工件）**：候选 991 → 适用 **487 人**
（排除 `no_recent_activity` 441 / `history_too_short` 62 / `no_exact_events` 1），
指纹 `be076a9c9cc7db33`。冻结当时（2026-11-01）T+30 窗口未到期，outcomes 全为 `immature`、
不产生 AUC——**没等到窗口就不评分**（该纪律保持至今）。窗口已于 2026-12-01 00:22 到期，
验收结果见下方 T+30 段落。
> 2026-11-22 已完成 487 人真实重查（快照 487/487、无限速）；覆盖口径已修正为
> activity-only（仅有时间戳行为面判完整性，解决关注列表 partial 致全员不可评分缺陷）。
> **T+21 真实回访评测**（今天 11-23 距 T0 21.6 天，取最大可行 n=21；窗尾 11-22 00:22，
> 采集在窗后）：465/487 labeled（95.5%），沉默 302 / 活跃 151；AUC 0.682（baseline 0.607），
> ΔAUC **+0.075 [+0.022, +0.122]**；重抓 34 个 unknown 后补回 12 人，AUC 稳定（0.684→0.682）。
> 与离线回放（0.715 / +0.081）、沙盘（0.686 / +0.079）三路径一致，信号稳健。
> 剩余 22 unknown：13 wishlist 接口持续 error、9 行为面翻页截断（结构性限制，重抓无效）。
>
> **T+30 真实验收（2026-12-01 10:43–14:00 重采，窗尾 12-01 00:22 之后）**：
> 487 人、8,769 次请求、无中断无 403/429；30 天窗内 732 条事件（11-22 与 12-01 两次抓取按
> `event_id` 去重）。**453/487 labeled（93.0%）**，沉默 264 / 活跃 189（沉默率 58.3%）；
> **AUC 0.658（baseline 0.573）**，**ΔAUC +0.085 [+0.037, +0.133]**，P(>0)=0.999；
> P@10% 0.644 / Lift 1.11，P@20% 0.736 / Lift 1.26；Brier 0.230。
> unknown 34：12 人 `wishlist` 接口持续报错 + 22 人行为面翻页截断（`max_pages=5` 仍到底），
> 全部保守记 unknown、不进分母。
> 读数：T+30 绝对 AUC（0.658）略低于 T+21（0.682），但 ΔAUC 更高（+0.085 vs +0.075）——
> 因为这一个月基线 recency 也变弱（0.607→0.573），模型相对优势扩大。两视界方向一致。

**离线回放实测（T0 = 2026-09-01，1,000 人时间线）**：cohort 725 人、回填事件 1,968 条、
30 天口径 725/725 labeled；沉默率 78.3%；AUC 0.715（baseline 0.634），
ΔAUC **+0.081 [+0.032, +0.129]**；双跑逐字节一致。7/15/60 天只观察不评分。
详见 [longitudinal/README.md](./longitudinal/README.md)。

> 真实回访的硬前提是本地 `uid → uid_hash` 映射：已拍板**仅本地保存**
> `data/private/uid_map.jsonl`（`.gitignore` + 目录 0700 / 文件 0600 / Windows ACL 仅当前用户），
> 只存哈希对应关系与用途，不存画像；重查必须按排期显式执行（默认 dry-run，`--confirm` 才发请求），
> 不做「页面还能访问就自动追踪」。映射缺失即 `unknown`，不猜不补抓。
>
> 因此：**T+30 真实纵向验收已完成并达标**（ΔAUC +0.085，95%CI 下界 +0.037 > 0）。
> 但结论边界不变：这是公开行为活跃预测，不是平台真实流失；7% 用户无标签；阈值未校准。

## 9. Roadmap（v2：模拟环境轨）

| 步 | 内容 | 状态 |
|---|---|---|
| v1 | 真实轨 L1–L3 + harness 契约层（本仓现状） | ✅ |
| S1 | 用户模拟器：合成人口 + 三臂效应（对照 / 个性化推荐 / 沉默召回）+ 配对奖励 + 真值 CATE | ✅ 本仓 [simulator/](./simulator/) |
| S2 | Uplift 干预效果建模（标签来自模拟器真值，避免循环论证） | ✅ 本仓 [uplift/](./uplift/) |
| S3 | Bandit 策略学习（LinUCB / Thompson；在线 + 审计两层评测） | ✅ 本仓 [bandit/](./bandit/) |
| S4 | 接入 harness：Bandit 干预工具 + Critic 安全门（批量分配 / 保守下界门 / 真圈人） | ✅ 本仓 [harness/](./harness/) |
| S5 | 展示层：全链路产出汇总为静态自包含 HTML 报告 | ✅ 本仓 [report/](./report/) |

## 10. 数据来源与边界（三类角色的分工）

| 来源 | 角色 | 边界 |
|---|---|---|
| 本仓 L1 采集（TapTap 公开行为痕） | 真实状态层的唯一数据来源 | 仅本地落盘，不入公开仓 |
| `calibration/`（Reddit 公开数据分布校准） | 模拟器参数的**弱参考锚**（发帖 / 评论频率、用户原型等） | 跨平台、跨口径，不作主锚；原始抓取不入库 |
| 论文口径引用（如 1-9-90 参与结构） | 机制设计的外部合理性检查 | 仅作量级参考 |

## License

[MIT](./LICENSE)