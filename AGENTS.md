# AGENTS.md

给 AI Agent / LLM 的操作说明。人也可以看。**目标是：不问你问题、不编造数据，也能把仓库跑起来并验证。**

## 0. 先建立正确预期（重要）

- 本仓库的**头条结论**（T+30 真实回访、AUC 0.658、ΔAUC +0.085）依赖**自采 487 人 + 等 30 天真实时间**。
  **你无法在本地复现它**，任何模型也不能。不要假装复现了，也不要编造数据去凑这个数字。
- 你能验证的是**机器本身**：用合成数据跑通全链路，确认口径、去重、覆盖三态、标签窗口、bootstrap 都正确。
- 真实数据在 `data/`（`.gitignore` 排除），克隆后不存在。缺失属正常。

## 1. 60 秒验证（无凭证、无数据、无需联网）

```bash
pip install -r requirements.txt
python -m demo.run_demo
```

预期输出（合成数据，数值随 `--seed` 固定可复现）：

```
[info] 合成数据纵向验证：240 用户｜事件 167 条｜覆盖记录 240 条
[info] 覆盖三态：labeled 215 / unknown 25（{'fetch_error': 10, 'incomplete': 15}）
model AUC=0.843 ...
ΔAUC=+0.068 95%CI=[+0.013, +0.123] P(>0)=0.99
[lesson] 若把这 25 个 unknown 强行当成「沉默」：AUC 0.843 → 0.808（变化 -0.035）
[ok] 双跑逐值一致：True
```

**判定成功的标准**：出现 `双跑逐值一致：True`，且 `labeled + unknown == 用户数`。
数字本身是合成的，**不要**引用成真实结论。

## 1b. 用真实模型跑（需要 API key，缺省不跑）

`harness/model.py` 的 `LLMAdapter` 走 OpenAI 兼容 `/chat/completions`。环境变量：

| 变量 | 说明 |
|---|---|
| `LLM_API_KEY` | 必填，密钥 |
| `LLM_BASE_URL` | 端点（默认 DeepSeek） |
| `LLM_MODEL` | 模型 id |
| `LLM_MAX_TOKENS` | **reasoning 模型必须给足**，否则预算全用于思考、正文为空 |
| `LLM_EXTRA_HEADERS` | JSON 字符串；值写 `"$session"` 时每次调用生成唯一会话 id |

示例（opencode-go 网关需要会话头与浏览器 UA）：

```bash
export LLM_API_KEY=...                       # 不要写进仓库
export LLM_BASE_URL=https://opencode.ai/inference/go/openai/v1
export LLM_MODEL=iceman-contributor-free
export LLM_MAX_TOKENS=1500
export LLM_EXTRA_HEADERS='{"User-Agent":"Mozilla/5.0 ...","x-opencode-session":"$session","x-opencode-client":"opencode"}'
python -m agent_eval.regression --model llm --repeat 1 --out data/processed/agent_eval_llm
```

适配器会自动处理不支持 `response_format=json_object` 的网关（400 后去掉该字段重试，
并在 stats 里记 `json_mode_degraded=True`）。

**读结果时必须注意**：`task_success_rate` 只表示"交付物齐全"，不代表分析做全了。
真实模型可能抄近路（只调 risk cohort → 干预 → 报告，跳过用户级分析），
这要看 `analysis_coverage` 与 `missing_tools`。

## 2. 全量测试（CI 里跑的就是这些）

```bash
python -m longitudinal.tests      # 11 组：冻结 / 窗口 / 去重 / 覆盖三态 / unknown / 回放
python -m silence_risk.tests      # 9 组：面板 / 特征 / 校准 / 协议 / 无泄漏
python -m harness.tests           # 31 组：工具契约 / 校验 / 状态机 / 收工门
python -m report.tests            # 12 组：报告自包含 / 无隐私 / 逐字节可复现
python -m agent_eval.regression   # 7 场景 Agent 评测（mock 模式，无需 API key）
python -m bench.tests             # 11 组：36 题任务集 / 程序化判分器 / 8 架构 plumbing
```

全绿即仓库健康。任一失败请先看该模块 README，不要直接改断言。

## 2b. Agent Harness 对照实验（36 题 × 8 架构）

```bash
python -m bench.run_bench --model mock                        # 管道验证（plumbing_only）
python -m bench.run_bench --model llm --arms A01,A02,A03,A05 --per-kind 4 --repeat 2
```

**读结果前必读**：
- 协议在 [`bench/PROTOCOL.md`](./bench/PROTOCOL.md)。**先读判定线再读数字**，别倒着来。
- `mock` 模式的数字**只反映编排控制流**（`MockModel` 按候选清单轮转），不能用于能力结论。
- `temperature=0` 在真实网关上**不保证可复现**：同一架构两次跑会有出入。
  `repeat=1` 的差异基本是噪声，别拿它下判断。
- 已知结论方向：**Harness 的价值在"能交付 + 守契约"，不在"答得更准"**
  （纯问答上单次分析 A02 与 A05 打平且更便宜；结构性题 A02 0.00 vs A05 0.90）。

## 3. 纯离线可跑的模块（不碰 data/）

| 命令 | 作用 |
|---|---|
| `python -m harness.run_agent` | 自研 Agent Harness 主循环（MockModel + 占位工具） |
| `python -m harness.run_agent --no-fit --users 6000` | S4：Bandit 工具 + Critic 安全门接入 harness |
| `python -m simulator.run_sim --no-fit --users 500` | S1 用户模拟器：三臂干预 + 真值 CATE |
| `python -m uplift.run_uplift --no-fit --users 6000` | S2 Uplift：rct / full 双协议 |
| `python -m bandit.run_bandit --no-fit --users 6000` | S3 Bandit：LinUCB / Thompson |
| `python -m report.build_report` | S5 报告（需先有合成轨产出；真实轨缺失会自动跳过章节） |

## 4. 需要真实数据才能跑的（会失败，属正常）

`python -m user_features.extract_features`、`python -m insights.build_facts`、
`python -m silence_risk.run_silence`、`python -m longitudinal.run_longitudinal *`、
`python -m harness.run_real_agent`、`python -m report.build_report`（无真实轨时章节变少）。

这些读 `data/raw/` 与 `data/processed/`。**不要为了让它们跑通而伪造数据文件**——
伪造出的数字一旦进入 README 或报告，就是不可审计的错误结论。

## 5. 硬规则（改代码前必读）

1. **不做数据填补**。拿不到就记 `unknown`（`window_not_elapsed` / `no_observation` /
   `fetch_error` / `incomplete`），绝不进分母、绝不强行当负样本。`demo/run_demo.py` 里有一条
   对照演示，说明为什么填补的方向不可控。
2. **事件时间 ≠ 采集时间**。标签按 `event_ts` 落窗，`observed_at` 只记"哪天看到的"。
3. **特征无泄漏**：任一特征只能用锚点 `T` 及之前的 exact 事件。改特征请跑
   `python -m silence_risk.tests`（有"未来事件不改既往特征"的断言）。
4. **覆盖判定只看行为面**（`ACTIVITY_SURFACES`：评价 / 动态 / 愿望单 / 徽章）。
   关注 / 粉丝 / 收藏面的截断**不应**拖累整体覆盖——否则真实数据里几乎人人不可评分。
5. **确定性**：同参同种子逐字节一致。`run_silence` / `report.build_report` / `demo` 默认双跑校验，
   不一致会拒绝落盘。别引入时间戳、随机顺序、系统 locale 依赖。
6. **Python 3.10 兼容**：不要用 PEP 701 的 f-string 同引号嵌套（3.12+ 才支持）。
7. **隐私**：`data/private/` 存明文 uid 映射，永不入库；产出只允许出现 `uid_hash`。

## 6. 常见任务落点

| 想做什么 | 改哪里 |
|---|---|
| 加特征 | `silence_risk/features.py`（`FEATURE_SETS` 单一真源）+ 在 `tests.py` 加手算断言 |
| 换校准器 | `silence_risk/calibration.py`（`METHODS`）+ `run_silence.py` 的 `--calibration-method` |
| 改标签窗口 / 面板 | `longitudinal/outcomes.py`、`silence_risk/panel.py` |
| 改报告章节 / 图表 | `report/build_report.py`（`_collect_*` 取数、`*_chart` 画图、`_*_section` 渲染） |
| 改 Agent 决策 | `harness/`（`python -m harness.run_insight_agent`） |
