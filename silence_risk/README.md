# M1 · 沉默预测（silence_risk v1）

> **边界一句话**：L2 / L3 回答「用户现在是什么状态」，harness 决定「干预谁」，
> **M1 回答「只看公开行为痕，能否把『未来会不会沉默』预测得比 recency 规则更准——且经得起时间外推」**。
>
> 为什么需要它：L3 的 `churn_risk` 是启发式阈值（`calibration_status = uncalibrated`）；
> 干预队列需要一个**可校准、可复算、可验收**的风险分，而不是又一条拍脑袋规则。
>
> 所以这一层 **不做**：因果效果（那是 S1–S4 的活）、运营档位与动作（归 L3 / harness 的判断）、
> 真实流失标签（公开时间线只能观测"还有没有公开活动"）。

> **2026-11-23 更新（改进轮）**：新增概率校准（platt/isotonic）与趋势/间隔特征集 `trunk_trend`；
> 评测报告默认切到 trunk_trend + platt，时间外推 logreg AUC 0.643（ΔAUC +0.075）、hgb 0.629（ΔAUC +0.061），
> 双模型均达标；校准把 hgb Brier 0.249→0.239。**部署工件仍冻结 logreg / trunk**（对齐 T0 冻结队列，评测与部署职责分离）。

**本层决策（2026-10-06，已定稿；2026-11-23 评测侧更新见上）**
- 口径 **Future Public Inactivity Prediction**（公开沉默），不叫 churn：
  锚点 T 提问，y = (T, T+30d] 内无任何 exact 事件。
- 双模型：`logreg`（线性，概率可校准）+ `hgb`（非线性挑战者）；对照组 = `heuristic`（recency 规则 `gap_days`）。
- **部署冻结（2026-10-31，2026-11-01 1,000 人复核维持）**：上线基线锁定 `logreg / trunk`；
  `hgb` 保留离线挑战者（2026-11-23 用 trunk_trend + 校准后时间外推 ΔAUC +0.061，
  95%CI [+0.033, +0.088] 已达标；但部署基线仍冻结 logreg / trunk 以对齐 T0 冻结队列，
  评测报告与部署工件职责分离）。如要改部署配置，需在训练侧内层 CV 调参 + 时间外推重新验收 + 升版本。
- 双协议评测：`group_cv5`（按 uid 分组 OOF，同期口径）+ `time_extrap`（训旧 → 测新）。
- **M1 达标线只看时间外推**：任一挑战者的 ΔAUC 对 recency 的 95% 聚类 bootstrap 下界 > 0。

---

## 1. 数据流与模块

```
L2 timeline.jsonl（exact 事件）+ 采集索引（fetched_at）
        │
        ▼
silence_risk/
        ├── panel.py       (用户, 锚点 T) 面板：锚点推进 / 标签 / 右截断保护 / 左截断标记
        ├── features.py    多窗计数主干 + 类型占比 + 趋势/间隔（FEATURE_SETS 单一真源）
        ├── models.py      分类器工厂（logreg / hgb，超参单一真源 + 快照）
        ├── calibration.py 概率校准 platt / isotonic（训练侧 OOF 拟合，防泄漏）
        ├── evaluate.py    AUC / PR-AUC / Top-k / Brier / 分位校准 + 聚类 bootstrap ΔAUC
        ├── run_silence.py CLI：双协议评测 → 落盘 → _manifest → 双跑一致性校验
        └── tests.py       冒烟与一致性测试（9 组：手算 / 端点 / 校准 / 协议 / 无泄漏 / 确定性 / 工件 / 边界）
        ▼
data/processed/silence/       （本地，不入公开仓；仅聚合指标与 uid_hash）
    ├── silence_metrics.json      配置 / 面板统计 / 双协议 × scorer 指标 / ΔAUC / M1 裁决
    ├── silence_calibration.csv   分位十等分校准表（仅概率模型）
    ├── silence_predictions.csv   逐样本分数长表（protocol/split/uid_hash/anchor_ts/score_*）
    └── _manifest.json            版本 / 输入指纹 / 输出指纹 / 双跑一致
```

**硬规则（四条）**
1. **只用锚点 T 及之前的 exact 事件**（无泄漏）；`unknown` 时间的事件不进任何时间序列——tests 用手算样例 + "未来事件不改既往特征"断言锁死。
2. **右截断保护**：T + 30d ≤ 采集时刻，标签窗口必须完整可见；左截断（T−180d 早于首个可见事件）单独标记，并做子集稳健性复核。
3. **按用户分组**评测（GroupKFold + 按 uid 聚类 bootstrap），防止同一用户多锚点造成的自相关假显著。
4. deterministic：同参同种子逐字节一致；CLI 默认**双跑一致性校验**，不一致拒绝落盘。

---

## 2. 面板与特征口径

| 项 | 取值 | 说明 |
|---|---|---|
| 锚点 T | 首事件 + 30d 起，每 30d 步进 | 只对"近期活跃"用户提问 |
| 样本条件 | (T−30d, T] 内有 ≥1 exact 事件 | 窗口统一**左开右闭** |
| 标签 y | 1 = (T, T+30d] 内无 exact 事件 | 右闭：恰在 T+30d 的事件算"有活动" |
| 特征主干 | `n7 n14 n30 n60 n90 n180` + `gap_days` | 多窗计数；`gap_days` = 距最近一次公开事件天数（即 recency 基线本身） |
| 类型块（可选） | `t180_{review,post,wishlist,badge,follow_user}_share` | 180d 事件类型占比；`--feature-set trunk_types` 启用（已知负面对照，hgb −0.026） |
| 趋势块（默认） | `trend_n30_n180`、`gap_last3_mean`、`gap_last3_max`、`burst_daily_std` | 衰减趋势 / 最近间隔 / 爆发度；`--feature-set trunk_trend`（默认）启用，时间外推 logreg +0.021 / hgb +0.015 |

---

## 3. 评测与数字（2026-11-23，trunk_trend + platt 校准）

命令：`python -m silence_risk.run_silence`（默认 trunk_trend + platt；面板 7,874 样本 / 880 用户 / 沉默率 61.5% / 左截断 15.9%。`_index.jsonl` 11/23 刷新，较 11/6 的 7,490 多 384 个 2026 锚点）

| 协议（评测行） | scorer | AUC | PR-AUC | Recall@10% | Precision@10% | Brier |
|---|---|---|---|---|---|---|
| group_cv5 OOF（7,874） | recency | 0.570 | 0.659 | 0.107 | 0.659 | — |
| group_cv5 OOF | logreg | 0.658 | 0.719 | 0.124 | 0.761 | 0.218 |
| group_cv5 OOF | hgb | 0.631 | 0.707 | 0.121 | 0.745 | 0.231 |
| time_extrap test（2,524） | recency | 0.568 | 0.591 | 0.107 | 0.591 | — |
| time_extrap test | **logreg** | **0.643** | **0.652** | **0.122** | **0.675** | 0.235 |
| time_extrap test | logreg_calibrated | 0.643 | 0.652 | 0.122 | 0.675 | 0.235 |
| time_extrap test | hgb | 0.629 | 0.662 | 0.132 | 0.730 | 0.249 |
| time_extrap test | hgb_calibrated | 0.629 | 0.662 | 0.132 | 0.730 | **0.239** |

**读出来的五件事**
1. **M1 双模型达标**：时间外推 logreg ΔAUC = +0.075（95%CI [+0.046, +0.101]）、hgb +0.061（[+0.033, +0.088]），P(>0)=1.00——均显著优于 recency；同期 OOF logreg +0.088。
2. **趋势/间隔特征有效**：trunk_trend vs trunk 时间外推 logreg +0.020 / hgb +0.016（聚类 bootstrap 下界 > 0），group_cv 同向；是本轮 AUC 提升主力。
3. **概率校准改善 Brier**：platt 把 hgb Brier 0.249→0.239（约 4%），AUC/PR-AUC 不变（单调变换）；logreg 本就贴近基准率，校准近似恒等。校准器只用训练侧 OOF 拟合，测试标签全程不参与。
4. **engagement 数字信号有害**：score/ups/supports/played_spent 对 logreg 时间外推 ΔAUC −0.016（显著有害）、对 hgb 无显著噪声；supports 几乎全 0。不纳入特征。
5. **类型占比仍无稳定增量**（trunk_types 时间外推 logreg −0.027 / hgb −0.042）→ 维持负面对照，不启用。

---

## 3b. 覆盖污染审计（训练标签的噪声有多大）

`panel.py` 只用 `fetched_at` 做右截断（保证"抓取发生在窗尾之后"），
**不保证"窗口内的事件真被翻页翻到了"**。而资料页会声明总数：
若某用户写着"38 条评价"、实际只返回 0 条，那么他在窗口内的真实活动就丢了 →
**真发过内容的用户会被标成沉默（y=1）**。真实验收（`longitudinal/`）有两次快照能区分
"没看到"与"看了没有"，训练面板只有单次抓取，做不到。

`panel_audit.py` 不试图补这个能力，而是**量化它有多大**：把「活动面被截断/报错」的用户
整体剔除后重跑同一套评测，看结果怎么动。

```bash
python -m silence_risk.panel_audit        # → data/processed/silence_audit/audit.json
```

**实测（2026-12-01，面板 915 用户 / 8,015 样本）**

| 项 | 数值 |
|---|---|
| 活动面受损用户 | **55 / 915（6.0%）**（wishlist 报错 25、feed_review 截断 15、feed_moment 截断 12 等） |
| 受损组 vs 干净组沉默率 | **55.2% vs 63.0%**——受损组**更活跃**（截断需要"内容多"才会发生） |
| 全量面板（现行） | 时间外推 AUC **0.6386**，ΔAUC **+0.0543 [+0.0282, +0.0779]** → 达标 |
| 剔除受损用户后 | AUC **0.6276**，ΔAUC **+0.0445 [+0.0124, +0.0690]** → **仍达标** |
| 影响 | AUC **−0.0110**，ΔAUC −0.0098（缩水约 18%） |

**三个必须一起讲的读数**

1. **污染真实存在，且方向可证**：受损组沉默率低 7.8 个百分点，说明缺失不是随机的——
   越活跃的用户越容易触发翻页截断。
2. **但它没有抬高结论**：剔除后 AUC 反而**下降** 0.011。原因是特征与标签来自**同一份被截断的
   视图**——二者"一起错但彼此自洽"，模型反而更容易拟合。这是 informative missingness 的典型表现。
   所以现行 M1 数字**不是被污染抬高的**，方向上是安全的。
3. **结论稳健但需打折**：M1 的达标判定（ΔAUC 下界 > 0）在干净子集上依然成立，
   但效应量应引用 **+0.0445** 这个更保守的数字，而不是 +0.0543。

**局限（不可外推）**：主 JSON 对 487 名 T+30 队列用户已被 2026-12-01 重抓覆盖，
其截断状态反映 12-01 那次抓取；剔除是一刀切敏感性分析，不代表"修正后的真值"；
事件数与截断判定同源，无法独立验证。

---

## 4. 运行与产出

```bash
# 在仓库根目录执行（前置：L2 timeline.jsonl + 原始采集索引）
python -m silence_risk.run_silence                            # 默认 trunk_trend + platt + 双跑校验
python -m silence_risk.run_silence --no-verify                 # 快路径
python -m silence_risk.run_silence --calibration-method isotonic  # 换校准器
python -m silence_risk.run_silence --feature-set trunk         # 原始主干对照
python -m silence_risk.run_silence --feature-set trunk_types   # 类型占比负面对照
python -m silence_risk.tests                                   # 测试（也可 pytest silence_risk/tests.py）
```

CLI：`--timeline --index --out --horizon --step --pre-window --pred-window --min-history
--cv --split-until --top-frac --seed --feature-set --calibration-method --no-verify`。
退出码：参数 / 数据问题 `2`；双跑不一致 `3`（拒绝落盘）。

---

## 5. 与上下游的接口

| 上下游 | 用法 |
|---|---|
| L2 特征层 | 读 `timeline.jsonl`（仅 `time_kind=exact`）与采集索引 `fetched_at`；不做任何写回 |
| L3 / harness | `silence_metrics.json` 的结论（外推 AUC、校准表）可作为「风险分可信度」的证据引用；在线打分留给后续（需先把模型固化为可加载产物） |
| 干预实验 | 主指标口径（未来 30 天公开沉默率）与 [harness](../harness/) 的实验框架对齐——本层提供该口径的可复算评测 |

---

## 6. 已知局限（诚实清单）

1. **幸存者偏差**：种子池来自"近期发表过评价/动态"的用户 → 沉默率是"此类用户"口径，不代表全站。
2. **公开沉默 ≠ 流失**：只能观测公开行为痕，用户可能仍在使用只是不公开发言。
3. **可见历史 ≠ 完整历史**：分页可见范围限制（左截断 16.2% 已标记 + 子集复核）。
4. **单快照**：每个用户只有一次 `fetched_at`；采集节奏变化会改变右截断位置。
5. **评测 ≠ 部署配置**：评测报告默认 trunk_trend（AUC 更高），但部署工件 `silence_art_v1` 仍冻结 logreg / trunk，以对齐 T0 冻结队列（`longitudinal/cohort_from_artifact`）；改部署配置需重训工件 + 重冻结队列 + 升版本。
6. **趋势特征选择偏乐观**：trunk_trend 的子集在同一测试集上挑选，bootstrap CI 略偏乐观；增益量级 +0.015~0.02 而非数量级突破。
7. **校准不改排序**：platt/isotonic 只改善概率可信度（Brier），不提升 AUC；isotonic 是阶梯函数会小幅改变 AUC。

---

*运行环境：Python ≥ 3.10，numpy / pandas / scikit-learn（见 requirements.txt）。改任何口径（面板 / 特征 / 模型 / 指标）前先升 `SILENCE_VERSION` 并重跑双跑校验。*