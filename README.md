# 游戏社区用户行为洞察 Agent

**只用公开可观测的行为痕，预测一个游戏社区用户未来 30 天还会不会公开发内容——然后真的等了 30 天，回来用真实发生的事件验证它准不准。**

![Python](https://img.shields.io/badge/Python-3.10%2B-3776AB?logo=python&logoColor=white)
![Tests](https://img.shields.io/badge/tests-passing-22c55e)
![Reproducible](https://img.shields.io/badge/reproducible-byte--identical-22c55e)
![License](https://img.shields.io/badge/license-MIT-3b82f6)

**[▶ 打开在线报告（GitHub Pages，无需安装）](https://hccccc01333.github.io/game-churn-agent/)** —
真实轨 L1–L3 + 纵向验证 T+30 + 模拟轨 S1–S4，一张离线自包含页面。

<sub>

**[English version →](./README.en.md)** ｜ **[AGENTS.md](./AGENTS.md)（给 AI Agent 的操作说明）**

</sub>

> 「公开行为痕」= 发帖 / 评论 / 评分 / 收藏 / 关注 / 时间戳等**任何人都能看到**的痕迹。
> 不含 App 埋点、曝光、停留、支付——所以本项目从不声称预测「平台真实流失」，
> 只预测「**公开行为活跃**」。

![端到端报告](.screenshots/report-top.png)

---

## 一句话结论（真实到点验收，不是自评）

| 指标 | 结果 |
|---|---|
| 队列 | T0（2026-11-01）冻结 **487 人**，事后改分即拒（指纹校验） |
| 真实回访 | 2026-12-01 窗尾后重采 **487 人 / 8,769 次请求**，无中断、无 403/429 |
| 可评分 | **453 / 487（93.0%）**——34 人因接口限制**宁可不评分**，不猜 |
| 模型 AUC | **0.658**（recency 基线 0.573） |
| **ΔAUC** | **+0.085，95%CI [+0.037, +0.133]，下界 > 0 → 达标** |

## 为什么不是又一个「跑通就发」的 demo

**1. 真的等了 30 天回来验证。**
多数「用户流失预测」项目的 AUC 来自随机切分或回放。这个项目在 T0 把队列和分数写死、
不看未来，等窗口真正到期后重新抓同一批人，用**真实发生的事件**回填标签。

**2. 观测失败 ≠ 用户沉默——这是硬规则，不是免责声明。**
每个数据面记 `ok / partial / error`；结局分 `labeled / immature / unknown`
（`window_not_elapsed` / `no_observation` / `fetch_error` / `incomplete`）。
拿不到就记 `unknown`、不进分母。34 人（7%）全程没有被强行当负样本——
如果强行填补，AUC 会好看得多，但那是假的。

**3. 全链路可复现。**
版本 / 锚点 / 输入指纹冻结进 `_manifest.json`，重跑**逐字节一致**，CI 校验。
覆盖三态、标签窗口边界、无泄漏都有单测锁死。

![纵向验证 T+30](.screenshots/longitudinal-t30.png)

---

## 60 秒验证：不用凭证、不用数据、不用联网

本仓库的头条结论依赖"自采 487 人 + 等 30 天真实时间"，你无法在本地复现它——**但机器本身可以验**。

```bash
pip install -r requirements.txt
python -m demo.run_demo
```

用确定性合成数据完整走一遍：**T0 冻结 → 逐次抓取快照 → 合并去重 → 覆盖三态 → 标签回填 →
AUC / ΔAUC / 聚类 bootstrap → 双跑逐值一致**。约 2 秒跑完，输出像这样：

```
[info] 合成数据纵向验证：240 用户｜事件 167 条｜覆盖记录 240 条
[info] 覆盖三态：labeled 215 / unknown 25（{'fetch_error': 10, 'incomplete': 15}）
model AUC=0.843    baseline AUC=0.776
ΔAUC=+0.068 95%CI=[+0.013, +0.123] P(>0)=0.99
[lesson] 若把这 25 个 unknown 强行当成「沉默」：AUC 0.843 → 0.808（变化 -0.035）
[ok] 双跑逐值一致：True
```

> 数字是**合成的**，不要引用成真实结论。这一课是重点：把 unknown 强行填补后 AUC 变了 **-0.035**，
> 而换个缺陷结构它也可能变正——**方向不可控、又无法审计**，所以本仓库宁可不评分。

用 AI Agent 接手？读 [**AGENTS.md**](./AGENTS.md)：里面有操作顺序、全量测试命令、
改代码前必读的 7 条硬规则，以及"哪些命令本来就会失败（属正常）"。

## 其它纯离线模块（无需任何数据）

```bash
python -m harness.run_agent            # 自研 Agent Harness 主循环（MockModel，离线）
python -m simulator.run_sim --no-fit   # S1 用户模拟器：三臂干预 + 真值 CATE
python -m bandit.run_bandit --no-fit   # S3 Bandit 策略学习：LinUCB / Thompson
python -m harness.tests && python -m silence_risk.tests \
  && python -m longitudinal.tests && python -m demo.tests
```

真实数据轨（L1→L2→L3）需要自采公开数据，见下方 [完整 Quickstart](#完整-quickstart)。

---

## 项目回答的三个问题

| # | 问题 | 对应模块 |
|---|---|---|
| ① | 用户**现在处于什么状态**？ | L1 采集 → L2 特征 → L3 洞察（活跃度 / 兴趣迁移 / 流失风险）→ `facts.jsonl` 契约 |
| ② | 怎么用 **Agent** 把洞察变成决策？ | [harness/](./harness/) 六环节闭环 + 真实主链 + 洞察主链（8 业务工具 + 模型驱动动态决策）+ [Agent 评测](./agent_eval/) |
| ③ | **如果干预**，会发生什么？ | 模拟环境轨 S1 模拟器 → S2 Uplift → S3 Bandit → S4 接 Harness |

## 架构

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

分层承诺：L1 只存原始公开响应；L2 只压可复算特征与事件；L3 只出可引用的数字与标签
（`facts.jsonl` 是 Agent 唯一入口）；策略生成与决策循环归 harness。

---

## 实测结果

| 环节 | 产出 | 关键数字 |
|---|---|---|
| L1 采集 | 每人 14 个公开数据面原始 JSON | 1,000 人 |
| L2 特征 | `features.csv`（1,000 × 99，五维 `id_/act_/taste_/rel_/inf_`）+ `timeline.jsonl` | **31,362** 个行为事件；截断 427 人（42.7%）、错误 68 人（6.8%） |
| L3 洞察 | `facts.jsonl`（Agent 唯一入口） | 1,000 行；活跃度五档 249/249/251/150/101；流失档 active 430 · d30 295 · d60 43 · d90 207 |
| M1 沉默预测 | 面板 → 特征 → 双协议评测 | 时间外推 **AUC 0.643 vs recency 0.568**（ΔAUC +0.075 [+0.046, +0.101]） |
| **纵向验证 T+30** | T0 冻结 → 真实回访 → 窗口回填 | **453/487 可评分 · AUC 0.658 · ΔAUC +0.085 [+0.037, +0.133]** |
| Harness（真实主链） | facts → 干预队列 + 实验分组 | batch 50：control 13 / rec 34 / recall 3；双跑一致 |
| S4 接 harness | Bandit 工具 + Critic 安全门 | 否决率 **4.5%**，审计得分 = oracle 的 65.3% |
| Agent 评测 | 7 场景（正常/缺失/超时/不可达/冲突/错解释/越权）× mock / **真实模型** 双模式 | mock：硬期望 1.0 / 成功率 6/7 / 越权 0。**真实模型**（iceman-contributor-free）：成功率 **6/7**、事实复算 **51/51**、错误恢复 **4/4**、越权 **0**、坏参数 **0**；但**分析工具覆盖率仅 0.31** —— 见下方「对照实验」 |

---

## 纵向验证：这个项目最花时间的地方

验收目标只叫 **Future Public Activity Prediction（未来公开行为活跃预测）**，不声称平台真实流失。

```powershell
# ① T0 冻结：用工件给队列打分，写死分数 / 模型版本 / 证据
python -m longitudinal.run_longitudinal freeze
# ② 到点显式重查（默认 dry-run；--confirm 才发请求）
python ingestion/collectors/taptap/refresh_cohort.py \
    --cohort data/processed/longitudinal/t0/cohort.json --horizon-days 30 --confirm
# ③ 合并逐次抓取 → 快照 → 标签 → 评分
python -m longitudinal.run_longitudinal raw --cohort data/processed/longitudinal/t0/cohort.json
# ④ 离线回放（今天即可验收全链路，不用等 30 天）
python -m longitudinal.run_longitudinal replay --t0 2026-09-01 --now-ts 1793000000
```

| 硬规则 | 落地 |
|---|---|
| T0 冻结预测 | `cohort.json` 固化分数 / 模型版本 / 证据 + 指纹校验，事后改分即拒 |
| 事件时间 ≠ 采集时间 | 标签按 `event_ts` 落窗，`observed_at` 只记「哪天看到」 |
| 观测失败 ≠ 用户沉默 | `immature` / `no_observation` / `fetch_error` / `incomplete` 全部 `unknown`，不进分母 |
| 逐面覆盖三态 | 每面 `ok / partial / error`；翻页截断 = `partial`，覆盖不足 = `unknown` |
| 覆盖口径 activity-only | 只用**有精确时间戳的行为面**（评价/动态/愿望单/徽章）判整体覆盖；关注/粉丝面的截断不拖累（否则几乎人人不可评分）；原口径并列落盘供审计 |
| 确定性观察计划 | `scheduler.py` 按 T0 + 7/15/30/60 天排期，Agent 不自行决定抓谁 |

**三条相互独立的证据路径给出同一结论**（ΔAUC 都在 +0.075~+0.085，区间下界均为正）：

| 路径 | 可评分 | 模型 AUC | 基线 AUC | ΔAUC [95%CI] |
|---|---:|---:|---:|---|
| **T+30 真实回访（验收口径）** | 453/487 | **0.658** | 0.573 | **+0.085 [+0.037, +0.133]** |
| T+21 真实回访（窗口未到期时的过程检查） | 465/487 | 0.682 | 0.607 | +0.075 [+0.022, +0.122] |
| 离线回放（T0 = 2026-09-01） | 725/725 | 0.715 | 0.634 | +0.081 [+0.032, +0.129] |

> 有意思的细节：T+30 的**绝对 AUC 比 T+21 低**，ΔAUC 反而更高——这一个月里基线 recency
> 也变弱了（0.607→0.573）。模型相对优势扩大、绝对判别力略降。两个视界方向一致。

---

### 滚动验证：第二批队列已冻结（T1，2026-12-01）

一次 30 天成功不能证明长期稳定，所以现在开始滚动批次：

| 项 | 数值 |
|---|---|
| T0' | 2026-12-01T15:00:00+08:00（当日重采完成后冻结） |
| 队列 | **211 人**（候选 991；排除 `no_recent_activity` 779 / `no_exact_events` 1） |
| 指纹 | `c8c2b65cc8e5afa5` |
| 排期 | h7 12-08 / h15 12-16 / **h30 12-31（主视界）** / h60 2027-01-30 |
| 数据 | 为 T1 单独重建 timeline（33,199 事件，最新 12-01 11:54），不动 L2 已提交产物 |

> **为什么只有 211 人**：队列口径是「近 30 天有公开活动」，而到 12-01，T0 那 487 人里已有
> 相当部分在窗口内沉默了（这正是 T+30 测出的 58% 沉默率）。所以 T1 天然是**生存偏倚子集**——
> 能进 T1 的多是更持久的用户。这是滚动队列的固有性质，不是 bug：
> T1 检验的是**同一群体的时间外推稳定性**，不是新样本的泛化能力。

### 训练标签的覆盖污染：已量化

`silence_risk/panel.py` 只用 `fetched_at` 做右截断（保证抓取发生在窗尾之后），
**不保证窗口内的事件真被翻页翻到了**。而真实验收有两次快照能区分「没看到」与「看了没有」，
训练面板只有单次抓取，做不到——这是两套口径的真实差异。

`python -m silence_risk.panel_audit` 把它量化了（面板 915 用户 / 8,015 样本）：

| 项 | 数值 |
|---|---|
| 活动面受损用户 | **55 / 915（6.0%）** |
| 受损组 vs 干净组沉默率 | **55.2% vs 63.0%**——受损组更活跃（内容多才触发截断，缺失非随机） |
| 全量（现行） | AUC **0.639**，ΔAUC **+0.054 [+0.028, +0.078]** |
| 剔除受损用户 | AUC **0.628**，ΔAUC **+0.045 [+0.012, +0.069]** → **仍达标** |
| 影响 | AUC **−0.011**，效应量缩水约 18% |

> 反直觉但重要：**剔除"受污染"用户后 AUC 反而降了**。因为特征与标签来自**同一份被截断的视图**——
> 二者一起错但彼此自洽，模型反而更容易拟合（informative missingness）。
> 结论：现行 M1 数字**没有被污染抬高**，方向安全；但引用效应量应取更保守的 **+0.045**。

## Agent Harness 对照实验（36 题 × 8 架构）

自研 Harness 到底比"传统 ML + 固定工作流"强在哪？这个项目**不接受默认答案**，而是把它做成可证伪的实验。

- **协议先行**：[`bench/PROTOCOL.md`](./bench/PROTOCOL.md) 在任何一次正式评测前写定 ——
  8 个对照组的精确定义、5 项混淆变量控制、预注册主假设 **H1** 与反向假设 **H0′**、
  统计口径（配对 bootstrap + Holm）、以及**"全部不显著也要如实写"**的判定线。
- **36 道题的标注全部可程序化**：21 道 `exact`（期望值从 `facts.jsonl` **独立复算**）、
  6 道 `refusal`（问不存在的字段，**给出带单位数字即判错**）、9 道 `structural`（产物不变量）。
  刻意不复用被测代码路径，避免"用被测对象验证被测对象"。
- **8 个架构**：A01 固定工作流 / A02 单次分析 / A03 ReAct / A04 Plan-Execute /
  A05 自研 Harness / A06 +动态重规划 / A07 +证据反思 / A08 +冻结策略排序。

### 试点结果（真实模型，n=12×2 与 n=5×2，**CI 全部含 0，尚不足以定论**）

| 架构 | 总成功率 | 事实 | 拒答 | 结构 | 步数 | tokens |
|---|---:|---:|---:|---:|---:|---:|
| A01 固定规则工作流 | 0.67 | **0.00** | 1.00 | 1.00 | 1.0 | 0 |
| A02 单次 LLM 分析 | 0.67 | **1.00** | **1.00** | **0.00** | 1.0 | 20,478 |
| A03 ReAct | 0.54 | 0.75 | 0.75 | 0.12 | 1.3 | 16,821 |
| **A05 自研 Harness** | **0.75** | **1.00** | **1.00** | 0.25 | 2.0 | 31,091 |

只看**结构性题**（要求交付可校验产物，5 题 × repeat 2）：
A02 **0.00** ｜ A03 0.40 ｜ **A05 0.90**（token 13.9k / 13.3k / 34.1k）

### 结论：支持了我的反向假设 H0′，而不是主假设

> **Harness 的价值不在"答得更准"，而在"能交付 + 守契约"。**
>
> 纯问答（事实 / 拒答）上，**一次 LLM 调用 + 一份数据摘要就把自研 Harness 打平了**
> （都是 1.00），而且更便宜；但一旦要求产出可校验的交付物，单次分析直接 **0.00**，
> Harness **0.90** —— 代价是 2.4× token。
>
> 所以这个模块的正确定位是 **生产级安全编排**（契约校验 / 收工门 / 可审计），
> **不是"更聪明的分析器"**。

### 实验过程中修掉的两个度量缺陷

先怀疑度量，再怀疑模型 —— 这两次修正都改变了结论：

| 缺陷 | 现象 | 修法 | 修后 |
|---|---|---|---|
| **倾倒漏洞** | A01 把全部数字倒进答案，exact 判分"含期望值即对" → 拿满分 1.00、0 token | 不同数字 > 3 个即判"倾倒"，不算作答 | A01 事实正确率 1.00 → **0.00** |
| **参数契约未生效** | 模型传 `retain_holdout` 等未知参数触发 `TypeError`，整题中止（steps=0） | Harness 类架构拒绝未知参数（ToolError → 模型重试），ReAct 类忽略 | A05 结构性题 0.25 → **0.90** |

复现：

```bash
python -m bench.tests                                    # 11 组：任务集 / 判分器 / 架构 plumbing
python -m bench.run_bench --model mock                   # 管道验证（plumbing_only，不看能力结论）
python -m bench.run_bench --model llm --arms A01,A02,A03,A05 --per-kind 4 --repeat 2
```

---

## 关键设计取舍（Agent 工程的部分）

| 设计 | 为什么这么定 |
|---|---|
| **facts 契约是 Agent 唯一入口** | 六个环节只吃 `facts.jsonl` 的字段子集，不直接读原始 JSON——口径变更不污染决策层 |
| **工具契约 + 校验 + 状态机** | 每个工具声明必填字段与校验规则；校验不过 → 产物不落 `state.artifacts`（坏的结论宁可没有） |
| **收工门按目标交付物判定** | Agent 说「做完了」不算数，必须交付物齐全才放行；负向场景（工具故障）期望**不达标**才是正确行为 |
| **Critic 安全门** | 干预建议先过 Critic 再执行；S4 上否决率 4.5%，把「该拦的」拦住 |
| **未知时间的事件不进时间序列** | `time_kind=unknown`（如粉丝列表无时间戳）只做计数，不参与任何迁移 / 迁移计算 |
| **模拟轨与真实轨分离** | 合成世界的数字（净奖励、CATE）不迁移到真实业务，报告里分开标注 |

---

## 仓库结构

<details>
<summary>展开目录说明</summary>

```
├── ingestion/collectors/taptap/        # 采集器（限速 / 断点续跑 / 403 不重试 / PII 哈希）
│   ├── crawl_user_profile.py           #   用户画像：14 个公开数据面（逐次快照 + coverage 三态）
│   ├── collect_seed_pool.py            #   种子池：多游戏评价 → 公开用户 id 池
│   ├── run_batch.py                    #   批次运行器：日预算慢跑 / 自动暂停 / 失败队列
│   ├── refresh_cohort.py               #   纵向显式重查：按排期 / 默认 dry-run / 只读本地映射
│   └── local_ids.py                    #   本地 uid 映射（仅本机，data/private/，不入库）
├── user_features/                      # 特征层：feature_dict 单一真源 + 特征表 + 时间线
├── insights/                           # 洞察层：活跃度 M1 / 迁移 M2 / 流失 M3 → facts 契约
├── harness/                            # 自研 Agent Harness：六组件骨架 + 真实主链 + 沙箱接入 + 洞察主链
├── agent_eval/                         # Agent 评测：7 场景 + 决策/安全/恢复指标 + mock / LLM 双模式
├── simulator/                          # S1 用户模拟器：合成人口 / 三臂效应 / 真值 CATE
├── uplift/                             # S2 Uplift：rct/full 双协议 + T-learner + 保真度/校准
├── bandit/                             # S3 Bandit：LinUCB / Thompson + 在线 / 审计两层评测
├── silence_risk/                       # M1 沉默预测：面板口径 + 多窗/趋势特征 + 双协议 + 概率校准
├── longitudinal/                       # 纵向验证：T0 冻结 → 到点重查 → 窗口回填 → 评分
├── report/                             # S5 展示层：全链路产出 → 静态自包含 HTML（零依赖 / 离线直开）
├── demo/                               # 零门槛入口：合成数据 60 秒跑通纵向验证全链路
├── bench/                              # Agent Harness 对照实验：36 题 × 8 架构 + 程序化判分
├── calibration/                        # Reddit 公开数据 → 模拟器参数校准（分布锚点，非主锚）
└── data/                               # 本地数据域（不入库）：raw / processed
```

</details>

## 完整 Quickstart

<details>
<summary>展开：真实数据轨 L1→L2→L3 + 全部模块</summary>

```bash
pip install -r requirements.txt

# 0) Agent Harness 主循环（离线：MockModel + 占位工具，无需数据）
python -m harness.run_agent

# 1) （可选）采集公开数据。需要浏览器里任取一个 TapTap webapiv2 请求的 X-UA，
#    与一个自定的哈希盐；两者通过环境变量或本地 .env 提供（不入库）：
#      TAPTAP_X_UA=xxx   TAPTAP_HASH_SALT=xxx
python ingestion/collectors/taptap/collect_seed_pool.py --app-ids <多款游戏>
python ingestion/collectors/taptap/crawl_user_profile.py --limit 10   # 先小批验证

# 2) 特征层（L2）：五维特征表 + 行为时间线
python -m user_features.extract_features
python -m user_features.extract_timeline

# 3) 洞察层（L3）：活跃度 / 兴趣迁移 / 流失风险 → facts 契约
python -m insights.build_facts

# 4) M1 沉默预测：公开行为痕 → 未来 30 天沉默风险
python -m silence_risk.run_silence

# 5) 真实主链：L3 facts → Agent 六环节决策（干预队列 + 实验分组）
python -m harness.run_real_agent --batch 50

# 6-9) 模拟环境轨 S1–S4（均离线可跑）
python -m simulator.run_sim --no-fit --users 500
python -m uplift.run_uplift --no-fit --users 6000
python -m bandit.run_bandit --no-fit --users 6000
python -m harness.run_agent --no-fit --users 6000

# 10) 洞察主链：8 业务工具 + 模型驱动动态决策（需先跑 2–4）
python -m harness.run_insight_agent

# 11) Agent 评测 v2：7 场景 × mock / llm 双模式
python -m agent_eval.regression

# 12) S5 展示层：汇总为静态 HTML 报告（离线直开）
python -m report.build_report

# 13) 纵向验证（见上一节）
python -m longitudinal.run_longitudinal freeze
```

</details>

---

## 诚实边界（引用结论时请一起带上）

- **Harness 对照实验尚无统计结论**：试点 n=5~12、`temperature=0` 并不可复现（同一架构两次跑出不同结果），所有配对 CI 都含 0。上面那张表只能读作**方向**，不能写成"显著优于"。要写"显著"需全 36 题 × 8 架构 × `repeat≥3`。
- **样本**：1,000 人，来自「近期发表过评价 / 动态」的用户，`recency_days` 中位 31.2 天
  → **不代表全站**；L2 截断 427 人（42.7%）、采集错误 68 人（6.8%）。
- **标签是代理，不是真相**：`observed_inactivity` = 「窗口内无公开事件」。
  用户可能仍在玩游戏、只是不再公开发言——**这不是平台真实流失**；
  阈值 `calibration_status = uncalibrated`（未经运营反馈校准）。
- **7/15/60 天不参与评分**：P0 只验收 30 天，避免多视界挑选（multiple comparison）。
- **34 人（7.0%）无标签**：12 人 `wishlist` 接口持续报错、22 人翻页截断，保守记 `unknown`。
- **AUC 0.658 属中等**：强预测要 0.8+；价值在**相对基线的稳定增量**（+0.085，三路径可复现），
  不在绝对分数。想再往上需要站内埋点或运营反馈标签——公开痕迹能给的就这么多。
- **模拟轨是方法验证**：S1–S4 数字来自合成世界，不迁移到真实业务；各模块种子不同
  （S1 seed 7 / S2 seed 11 / S3–S4 seed 13），按各自口径展示，不做统一。
- **合规**：只采集公开可见信息；限速，403/429 即停，不重试、不绕过权限；
  `ip_location` / `device` / `gender` 等只在聚合层出现；关注 / 粉丝的对方 id 只出计数；
  `uid` 明文映射只在本机 `data/private/`（`.gitignore` 排除，永不入库）。

---

## English summary

A end-to-end **user-insights agent** over publicly observable behavioral traces from a
game community (TapTap). Pipeline: collectors → five-dimension features + event timeline →
insights (`facts.jsonl` contract) → a self-built **agent harness** (6-stage decision loop,
tool contracts with validation, critic gate, task-goal completion gate).

The part we care most about is **honest longitudinal validation**: a 487-user cohort was
frozen at T0 (2026-11-01) with scores written down and fingerprinted; the same users were
re-crawled after the 30-day window actually elapsed (2026-12-01, 8,769 requests, no rate-limit
hits). Result: **453/487 labelable (93.0%), AUC 0.658 vs recency baseline 0.573,
ΔAUC +0.085, 95% clustered-bootstrap CI [+0.037, +0.133]** — lower bound > 0.
34 users are left `unknown` rather than imputed. Labels mean *future public activity*,
**not** real platform churn. Everything is deterministic and byte-reproducible.

## License

[MIT](./LICENSE)
