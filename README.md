<p align="center">
  <img src=".screenshots/banner.png" width="900" alt="预测 TapTap 用户未来 30 天是否公开发内容">
</p>

<h1 align="center">TapTap Forecast Agent</h1>

<p align="center">
  <b>预测 TapTap 用户未来 30 天是否还会公开发内容，并输出高风险人群与干预队列。</b>
</p>

<p align="center">
  <img src="https://img.shields.io/badge/Python-3.10%2B-3776AB?logo=python&logoColor=white" alt="Python">
  <img src="https://img.shields.io/badge/tests-85%20passing-22c55e" alt="Tests">
  <img src="https://img.shields.io/badge/reproducible-byte--identical-22c55e" alt="Reproducible">
  <img src="https://img.shields.io/badge/license-MIT-3b82f6" alt="License">
  <a href="https://hccccc01333.github.io/taptap-forecast-agent/"><img src="https://img.shields.io/badge/report-live-8b5cf6" alt="Live report"></a>
</p>

<p align="center">
  <sub>只用公开可见行为痕（评价 / 动态 / 愿望单 / 徽章）· 拿不到的数据记 unknown、不填补 · 全链路逐字节可复现</sub>
</p>

<p align="center">
  <a href="https://hccccc01333.github.io/taptap-forecast-agent/"><b>▶ 在线报告</b></a> ·
  <a href="#60-秒验证">60 秒自己跑</a> ·
  <a href="#结果">结果</a> ·
  <a href="#诚实边界">边界</a> ·
  <a href="README.en.md">English</a>
</p>

---

## 它跟常见的「流失预测」有什么不同

| 常见做法 | 这个仓库 |
|---|---|
| 随机切分，报一个 AUC | T0 冻结分数，**等 30 天真实过去**，回访同一批 487 人再评分 |
| 缺失数据当负样本，样本凑满 | **34 人宁可不评分**，记 `unknown`，不进分母、不填补 |
| 只报一个平均值 | 逐面覆盖三态（`ok/partial/error`）+ 结局四态，**逐字节可复现** |
| 声称"我的架构更强" | 做了 36 题 × 8 架构对照实验，**主假设被自己证伪**（见下） |

## 结果

| 环节 | 数值 |
|---|---|
| 采集 | **1,000 人** · 每人 14 个公开数据面 |
| 特征 | 99 维特征 + **31,362** 条行为事件时间线 |
| **T+30 真实验收** | **453/487 可评分（93.0%）** · AUC **0.658**（recency 基线 0.573）· **ΔAUC +0.085 [+0.037, +0.133]**，下界 > 0 |
| 离线回放（对照） | 725/725 可评分 · AUC 0.715 · ΔAUC +0.081 [+0.032, +0.129] |
| 训练标签审计 | 6.0% 用户的行为面被截断；剔除后 AUC 0.628 / ΔAUC **+0.045 [+0.012, +0.069]**，结论不变但效应量该打折 |

> AUC 0.658 属中等 —— 强预测要 0.8+。这里值钱的是**相对基线的稳定增量**（三条独立路径
> 都在 +0.075~+0.085，区间下界全为正），不是绝对值。想再往上需要站内埋点或运营反馈标签。

<p align="center">
  <img src=".screenshots/report-top.png" width="760" alt="端到端报告首页（L1–L3 真实轨）">
  <br><sub>端到端报告首页（<a href="https://hccccc01333.github.io/taptap-forecast-agent/">在线可开</a>，全部数字来自已落盘产出）</sub>
</p>

## 60 秒验证

不需要凭证、不需要数据、不需要联网：

```bash
pip install -r requirements.txt
python -m demo.run_demo
```

用合成数据走完整条纵向验证链路（冻结 → 快照 → 去重 → 覆盖三态 → 标签 → AUC → 双跑一致），约 2 秒：

```
[info] 覆盖三态：labeled 215 / unknown 25（{'fetch_error': 10, 'incomplete': 15}）
model AUC=0.843    baseline AUC=0.776
ΔAUC=+0.068 95%CI=[+0.013, +0.123] P(>0)=0.99
[lesson] 若把这 25 个 unknown 强行当成「沉默」：AUC 0.843 → 0.808（变化 -0.035）
[ok] 双跑逐值一致：True
```

> 数字是**合成的**，别引用成结论。重点是最后那课：把 unknown 强行填补后 AUC 变了 **−0.035**，
> 换个缺陷结构它也可能变正 —— **方向不可控又无法审计，所以不填补**。

## 给 AI Agent 的执行说明

用 LLM 接手这个仓库？读 [**AGENTS.md**](./AGENTS.md)：60 秒验证路径、全量测试命令、
哪些命令本来就会失败（属正常）、改代码前的 7 条硬规则。

## 里面有什么

| 模块 | 做什么 |
|---|---|
| [`ingestion/`](./ingestion/) | TapTap 公开数据采集：限速 / 断点续跑 / 403 即停 / PII 哈希 |
| [`user_features/`](./user_features/) | 五维特征（`id_/act_/taste_/rel_/inf_`）+ 事件时间线 |
| [`insights/`](./insights/) | 活跃度 / 兴趣迁移 / 流失风险 → `facts.jsonl` 契约 |
| [`silence_risk/`](./silence_risk/) | 沉默预测：面板口径 + 多窗/趋势特征 + 概率校准 + 双协议评测 |
| [`longitudinal/`](./longitudinal/) | **纵向验证**：T0 冻结 → 真实回访 → 窗口回填 → 评分 |
| [`harness/`](./harness/) | 自研 Agent Harness：工具契约 / 校验 / 状态机 / 收工门 / Critic |
| [`agent_eval/`](./agent_eval/) | 7 场景 Agent 评测（决策 / 安全 / 恢复）× mock / 真实模型 |
| [`bench/`](./bench/) | **Agent Harness 对照实验**：36 题 × 8 架构 + 程序化判分 |
| [`demo/`](./demo/) | 零门槛入口：合成数据 60 秒跑通全链路 |
| [`report/`](./report/) | 静态自包含 HTML 报告（零依赖、离线直开） |

## Agent Harness 到底有没有用：我做了个能证伪自己的实验

协议写在 [`bench/PROTOCOL.md`](./bench/PROTOCOL.md)，**在跑任何一次正式评测前写定**（含反向假设与判定线）。
36 道题的答案全部可程序化判定：21 道 `exact`（期望值从 facts 独立复算）、
6 道 `refusal`（问不存在的字段，给数字即判错）、9 道 `structural`（产物不变量）。
**全量：36 题 × 8 架构 × 3 次重复 = 864 次执行，有效样本 860。**

| 架构 | 总成功率 | 事实 | 拒答 | 结构 | tokens/成功 |
|---|---:|---:|---:|---:|---:|
| A01 固定规则工作流 | 0.42 | **0.00** | 1.00 | 1.00 | 0 |
| A02 单次分析（不给工具） | 0.53 | **0.62** | 1.00 | **0.00** | **1,493** |
| A03 ReAct | 0.51 | 0.46 | 1.00 | 0.30 | 2,149 |
| A04 Plan-and-Execute | 0.59 | 0.57 | 0.72 | 0.56 | 2,348 |
| A05 自研 Harness | 0.70 | 0.49 | 1.00 | 1.00 | 3,241 |
| A06 Harness + 动态重规划 | 0.67 | 0.51 | 0.78 | 0.96 | 3,238 |
| **A07 Harness + 证据反思** | **0.77** | **0.63** | 0.94 | **1.00** | 3,393 |
| A08 Harness + 历史策略排序 | 0.66 | 0.46 | 0.83 | 1.00 | 3,418 |

配对比较（每题 3 次取多数；★ = 预注册，其余为探索性）：

| 比较 | Δ | 95%CI | 判定 |
|---|---:|---|---|
| ★ **A05 vs A01** | **+0.278** | [+0.139, +0.417] | **显著** |
| ★ A05 vs A03 | +0.167 | [0.000, +0.333] | 不显著 |
| **A07 vs A02** | **+0.222** | [+0.083, +0.389] | **显著** |
| **A07 vs A03** | **+0.222** | [+0.083, +0.361] | **显著** |
| A06 vs A05 | 0.000 | [−0.083, +0.083] | 无差异 |
| A08 vs A05 | 0.000 | [−0.083, +0.083] | 无差异 |

> **结论：起作用的不是"Harness 这个形态"，而是「工具契约 + 收工门 + 证据自检」这三件的组合。**
>
> 去掉自检（A05），事实正确率掉到 **0.49**，比不给工具的单次分析（0.62）**还差**；
> 加上自检（A07），回到 **0.63** 并保住结构性 **1.00** —— 它是唯一两个维度都不落后的架构，
> 且显著优于单次分析与 ReAct（各 +0.222）。
>
> 另外两个"更复杂"的增量（动态重规划、历史策略排序）相对 A05 的 Δ 都是 **0.000** ——
> 复杂度本身不加分。代价也要一起看：A07 每成功消耗 3,393 tokens，是 A02 的 **2.3 倍**。

> ⚠️ 复现须知：中途代理出现 `SSLEOFError`，A07 一度 108 次全灭、A08 失败 98 次。
> 若不检查 `error` 字段就直接汇总，会得出"A07 得 0 分"的**错误结论**——
> 网络故障会伪装成架构很差。仓库用 `--retry-errors` 把失败记录作废重跑（最终 864 条废 4 条）。

实验期间修掉两个度量缺陷（先怀疑度量再怀疑模型，修完结论方向就变了）：
答案倾倒漏洞（A01 靠打印全部数字拿满分，修后事实正确率 1.00 → **0.00**）、
工具参数契约失效（`TypeError` 中止整题，修后 A05 结构性题 0.25 → **0.90**）。

输出格式：

```bash
python -m bench.tests                                    # 11 组：任务集 / 判分器 / 架构 plumbing
python -m bench.run_bench --model mock                   # 管道验证（plumbing_only）
python -m bench.run_bench --model llm --repeat 3 --retry-errors   # 全量（约 4 小时）
```

## 诚实边界

- **标签是代理，不是真相**：`observed_inactivity` = 「窗口内无公开事件」。用户可能仍在玩 TapTap、
  只是不再公开发言 —— **这不是平台真实流失**；阈值 `calibration_status = uncalibrated`。
- **样本不代表全站**：1,000 人来自「近期发表过评价 / 动态」的用户，`recency_days` 中位 31.2 天；
  L2 截断 427 人（42.7%）、采集错误 68 人（6.8%）。
- **7.0% 用户无标签**：12 人 wishlist 接口持续报错 + 22 人翻页截断，保守记 `unknown`。
- **对照实验的显著性是有限的**：全量 36 题 × 3 次后，预注册的两对里只有
  A05 vs A01 显著（+0.278），A05 vs A03 仍卡在 CI 下界 0.000；A07 的优势（+0.222 vs A02/A03）
  虽显著但属**探索性比较、未做多重校正**。样本只有 36 题、单一模型，可检出效应约 ≥0.15。
- **行为痕 ≠ 埋点**：不含曝光 / 停留 / 支付等内部数据；合规上只读公开信息、限速、
  403/429 即停；明文 uid 映射只在本机 `data/private/`，永不入库。

<details>
<summary><b>完整数据链路与复现命令</b>（L1 → L2 → L3 → 纵向验证）</summary>

```bash
pip install -r requirements.txt

# 0) Agent Harness 主循环（离线，MockModel + 占位工具，不需要任何数据）
python -m harness.run_agent

# 1) 采集 TapTap 公开数据（需要浏览器里任取一个 webapiv2 请求的 X-UA + 自定哈希盐，
#    通过 .env 或环境变量提供：TAPTAP_X_UA / TAPTAP_HASH_SALT，均不入库）
python ingestion/collectors/taptap/collect_seed_pool.py --app-ids <多款游戏>
python ingestion/collectors/taptap/crawl_user_profile.py --limit 10   # 先小批验证

# 2) 特征层
python -m user_features.extract_features
python -m user_features.extract_timeline

# 3) 洞察层 → facts 契约
python -m insights.build_facts

# 4) 沉默预测（双协议 + 概率校准）
python -m silence_risk.run_silence

# 5) 纵向验证：T0 冻结 → 到点重查 → 窗口回填
python -m longitudinal.run_longitudinal freeze
python ingestion/collectors/taptap/refresh_cohort.py \
    --cohort data/processed/longitudinal/t0/cohort.json --horizon-days 30 --confirm
python -m longitudinal.run_longitudinal raw \
    --cohort data/processed/longitudinal/t0/cohort.json --now-ts <窗后时间>

# 6) 真实主链 / 洞察主链 / Agent 评测
python -m harness.run_real_agent --batch 50
python -m harness.run_insight_agent
python -m agent_eval.regression                      # mock
python -m agent_eval.regression --model llm --repeat 1   # 真实模型，需 LLM_API_KEY

# 7) 报告与全部测试
python -m report.build_report
python -m harness.tests && python -m silence_risk.tests && python -m longitudinal.tests
python -m agent_eval.tests && python -m bench.tests && python -m demo.tests && python -m report.tests
```

真实模型相关环境变量（`LLM_API_KEY` / `LLM_BASE_URL` / `LLM_MODEL` / `LLM_MAX_TOKENS` /
`LLM_EXTRA_HEADERS`）见 [AGENTS.md §1b](./AGENTS.md)。
</details>

## English

Forecast whether a **TapTap** user will still post publicly in the next 30 days, using only traces
anyone can see (reviews / moments / wishlist / badges). Unlike most churn write-ups, the cohort and
its scores were frozen at T0 and the **same 487 users were re-crawled after the 30-day window actually
elapsed**: 453/487 labelable (93.0%), AUC **0.658** vs recency baseline 0.573,
**ΔAUC +0.085 [+0.037, +0.133]**. Users we could not observe are kept `unknown`, never imputed.
The repo also ships a **36-task × 8-architecture ablation** of the agent harness — whose result
*falsified* our own main hypothesis. See [README.en.md](./README.en.md).

## License

[MIT](./LICENSE)
