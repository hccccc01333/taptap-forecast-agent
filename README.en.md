# TapTap Forecast Agent

**Forecast whether a TapTap user will still post publicly in 30 days — and output the at-risk cohort plus an intervention queue.**

![Python](https://img.shields.io/badge/Python-3.10%2B-3776AB?logo=python&logoColor=white)
![Tests](https://img.shields.io/badge/tests-85%20passing-22c55e)
![Reproducible](https://img.shields.io/badge/reproducible-byte--identical-22c55e)
![License](https://img.shields.io/badge/license-MIT-3b82f6)

<sub>Public traces only (reviews / moments / wishlist / badges) · unobservable users stay `unknown`, never imputed · byte-reproducible end to end</sub>

**[▶ Live report](https://hccccc01333.github.io/taptap-forecast-agent/)** ·
**[60-second demo](#verify-it-in-60-seconds-no-credentials-no-data-no-network)** ·
**[Results](#headline-result-a-real-out-of-time-check-not-a-self-reported-cv-score)** ·
**[Limitations](#honest-limitations-carry-these-with-the-numbers)** ·
[中文](./README.md)

> "Publicly observable traces" = posts / reviews / ratings / collections / follows / timestamps —
> anything a logged-out visitor can see. **No** in-app telemetry, impressions, dwell time or payments.
> So this project never claims to predict *platform churn*; it predicts **public activity**.

---

## Headline result (a real out-of-time check, not a self-reported CV score)

| | |
|---|---|
| Cohort | **487 users** frozen at T0 (2026-11-01); scores written down and fingerprinted — tampering is rejected |
| Re-crawl | after the 30-day window actually elapsed (2026-12-01): **487 users / 8,769 requests**, zero rate-limit hits |
| Labelable | **453 / 487 (93.0%)** — the remaining 34 are left `unknown`, not imputed |
| Model AUC | **0.658** (recency baseline 0.573) |
| **ΔAUC** | **+0.085, 95% clustered-bootstrap CI [+0.037, +0.133]** — lower bound > 0 |

## Why this isn't another "it runs, ship it" demo

**1. We actually waited the 30 days.**
Most churn-prediction numbers come from a random split or a replay. This project froze the cohort and
its scores at T0 (no peeking at the future), then re-crawled the *same* users after the window truly
elapsed and labelled them with events that had actually happened.

**2. Failed observation ≠ silent user — enforced in code, not in a disclaimer.**
Every surface records `ok / partial / error`; every outcome is `labeled / immature / unknown`
(`window_not_elapsed` / `no_observation` / `fetch_error` / `incomplete`). If we can't observe it, it
stays `unknown` and never enters the denominator. 34 users (7%) are never forced into a negative class.
Imputing them would move the AUC by ~0.035 — **in a direction you cannot predict or audit**.

**3. The whole pipeline is byte-reproducible.**
Versions, anchors and input fingerprints are frozen into `_manifest.json`; re-runs are byte-identical
and CI-enforced. Coverage tri-state, label-window boundaries and leakage are covered by unit tests.

![Longitudinal validation T+30](.screenshots/longitudinal-t30.png)

---

## Verify it in 60 seconds (no credentials, no data, no network)

The headline result needs 487 self-crawled users plus 30 real days — nobody can reproduce that locally.
**But the machinery can be verified.**

```bash
pip install -r requirements.txt
python -m demo.run_demo
```

Runs the full chain on deterministic synthetic data: **T0 freeze → incremental snapshot merge →
dedupe → coverage tri-state → label backfill → AUC / ΔAUC / clustered bootstrap → byte-identical re-run.**
About 2 seconds:

```
[info] 合成数据纵向验证：240 用户｜事件 167 条｜覆盖记录 240 条
[info] 覆盖三态：labeled 215 / unknown 25（{'fetch_error': 10, 'incomplete': 15}）
model AUC=0.843    baseline AUC=0.776
ΔAUC=+0.068 95%CI=[+0.013, +0.123] P(>0)=0.99
[lesson] 若把这 25 个 unknown 强行当成「沉默」：AUC 0.843 → 0.808（变化 -0.035）
[ok] 双跑逐值一致：True
```

> The numbers are **synthetic** — do not cite them as findings. The point is the last line before the
> check: imputing the unknowns moved the AUC by −0.035 here, and under a different defect structure it
> would move it the other way. Unpredictable and unauditable ⇒ don't impute.

Driving this with an AI agent? Read [**AGENTS.md**](./AGENTS.md) (Chinese): run order, full test
commands, the seven hard rules, and which commands are *expected* to fail without private data.

Other fully offline modules:

```bash
python -m harness.run_agent            # self-built agent harness loop (MockModel)
python -m simulator.run_sim --no-fit   # S1 user simulator: 3-arm experiment + ground-truth CATE
python -m bandit.run_bandit --no-fit   # S3 bandit policy learning (LinUCB / Thompson)
```

---

## What it does

| # | Question | Modules |
|---|---|---|
| ① | What state is the user in? | L1 crawl → L2 features → L3 insights (activity / interest migration / churn risk) → `facts.jsonl` contract |
| ② | How does an agent turn insight into decisions? | [harness/](./harness/) — 6-stage loop, real chain, insight chain (8 tools + model-driven planning), [agent_eval/](./agent_eval/) |
| ③ | What happens if we intervene? | Simulated track: S1 simulator → S2 uplift → S3 bandit → S4 wired into the harness |

```
Real track (state)                          Offline evaluation sandbox (policy value)
┌──────────────────────────────┐            ┌──────────────────────────────────┐
│ L1  crawl public traces       │           │ S1  user simulator (+ true CATE) │
│ L2  5-dim features + timeline │           │ S2  uplift modelling             │
│ L3  activity / migration /    │           │ S3  bandit policy learning       │
│     churn → facts.jsonl       │           │ S4  harness tools + critic gate  │
└───────────────┬───────────────┘           └───────────────┬──────────────────┘
                └──────────►  harness (self-built agent loop) ◄──┘
```

## Measured results

| Stage | Output | Key numbers |
|---|---|---|
| L1 crawl | 14 public surfaces per user | 1,000 users |
| L2 features | `features.csv` (1,000 × 99) + `timeline.jsonl` | **31,362** events; truncated 427 (42.7%), errors 68 (6.8%) |
| L3 insights | `facts.jsonl` (the agent's only entry point) | activity bands 249/249/251/150/101 |
| M1 silence model | panel → features → dual-protocol eval | time-extrapolation **AUC 0.643 vs recency 0.568** |
| **Longitudinal T+30** | freeze → real re-crawl → window backfill | **453/487 labelable · AUC 0.658 · ΔAUC +0.085 [+0.037, +0.133]** |
| Harness (real chain) | facts → intervention queue + experiment arms | batch 50: control 13 / rec 34 / recall 3 |
| S4 + critic gate | bandit tool behind a critic | veto rate **4.5%**, audit score = 65.3% of oracle |
| Agent eval | 7 scenarios (missing / timeout / unreachable / conflict / …) | hard-expectation pass **1.0**, unauthorized actions **0** |

<p align="center">
  <img src=".screenshots/report-top.png" width="760" alt="End-to-end report (real track L1–L3)">
  <br><sub>End-to-end report — also <a href="https://hccccc01333.github.io/taptap-forecast-agent/">served live</a>; every number is read from committed artifacts.</sub>
</p>

## Three independent evidence paths, same conclusion

| Path | Labelable | Model AUC | Baseline AUC | ΔAUC [95%CI] |
|---|---:|---:|---:|---|
| **T+30 real re-crawl (acceptance)** | 453/487 | **0.658** | 0.573 | **+0.085 [+0.037, +0.133]** |
| T+21 real re-crawl (interim check) | 465/487 | 0.682 | 0.607 | +0.075 [+0.022, +0.122] |
| Offline replay (T0 = 2026-09-01) | 725/725 | 0.715 | 0.634 | +0.081 [+0.032, +0.129] |

> Worth noting: T+30 has a **lower absolute AUC than T+21** but a **higher ΔAUC** — the recency baseline
> itself got weaker over that month (0.607 → 0.573). The model's relative edge widened while its
> absolute discrimination slipped slightly. Both horizons agree in direction.

---

## Agent-harness ablation (36 tasks × 8 architectures × 3 repeats)

A pre-registered protocol ([`bench/PROTOCOL.md`](./bench/PROTOCOL.md)): 8 controlled conditions,
36 tasks whose answers are **independently recomputable from `facts.jsonl`**
(21 exact / 6 refusal / 9 structural), and a fully programmatic scorer.
**864 executions, 860 valid.**

| Architecture | Task success | Fact | Refusal | Structural | tokens/success |
|---|---:|---:|---:|---:|---:|
| A01 fixed workflow | 0.42 | **0.00** | 1.00 | 1.00 | 0 |
| A02 single-shot LLM (no tools) | 0.53 | **0.62** | 1.00 | **0.00** | **1,493** |
| A03 ReAct | 0.51 | 0.46 | 1.00 | 0.30 | 2,149 |
| A04 Plan-and-Execute | 0.59 | 0.57 | 0.72 | 0.56 | 2,348 |
| A05 self-built harness | 0.70 | 0.49 | 1.00 | 1.00 | 3,241 |
| A06 harness + dynamic replanning | 0.67 | 0.51 | 0.78 | 0.96 | 3,238 |
| **A07 harness + evidence reflection** | **0.77** | **0.63** | 0.94 | **1.00** | 3,393 |
| A08 harness + strategy ordering | 0.66 | 0.46 | 0.83 | 1.00 | 3,418 |

Paired comparisons (per-task majority of 3; ★ = pre-registered, others exploratory):

| Comparison | Δ | 95%CI | Verdict |
|---|---:|---|---|
| ★ **A05 vs A01** | **+0.278** | [+0.139, +0.417] | **significant** |
| ★ A05 vs A03 | +0.167 | [0.000, +0.333] | not significant |
| **A07 vs A02** | **+0.222** | [+0.083, +0.389] | **significant** |
| **A07 vs A03** | **+0.222** | [+0.083, +0.361] | **significant** |
| A06 vs A05 | 0.000 | [−0.083, +0.083] | no difference |
| A08 vs A05 | 0.000 | [−0.083, +0.083] | no difference |

> **What actually helps is not "a harness" — it is the combination of
> tool contracts + a finish gate + evidence self-checking.**
>
> Drop the self-check (A05) and fact accuracy falls to **0.49** — *worse* than a single LLM call
> with no tools (0.62). Add it back (A07) and accuracy returns to **0.63** while structural
> deliverables stay at **1.00** — the only architecture that is not behind on either dimension.
> The two "more sophisticated" variants (dynamic replanning, strategy ordering) are **exactly
> zero** gain over A05. And the cost is real: A07 burns 2.3× the tokens per success of A02.

> ⚠️ Reproducibility note: mid-run the local proxy started returning `SSLEOFError` — A07 failed
> 108/108 and A08 98/108. Summarising without inspecting the `error` field would have produced
> "A07 scores 0.00", i.e. **a network outage masquerading as a bad architecture**. The runner now
> supports `--retry-errors`, which voids failed records and re-runs them (4 of 864 discarded).

Two measurement bugs were found and fixed during the study (suspect the metric before the model):
answer-dumping loophole (A01 scored 1.00 by printing every number; fixed → 0.00) and
tool-parameter contracts not enforced (`TypeError` aborted tasks; fixed → A05 structural 0.25 → 0.90).

## Honest limitations (carry these with the numbers)

- **Sample**: 1,000 users drawn from "recently posted a review or moment" — **not the whole platform**.
- **Labels are a proxy**: `observed_inactivity` = "no public event in the window". A user may still be
  playing and simply stop posting. Threshold is `calibration_status = uncalibrated`.
- **AUC 0.658 is moderate**: strong predictors need 0.8+. The value here is the *stable* +0.085 over a
  naive baseline, reproduced on three paths — not the absolute score. Going higher needs in-app
  telemetry or operator-labelled outcomes, which public traces cannot provide.
- **34 users (7.0%) have no label** (wishlist endpoint persistently errors / pagination truncation) and
  are kept as `unknown`.
- **7/15/60-day horizons are not scored**: only 30 days is the acceptance horizon, avoiding
  multiple-comparison cherry-picking.
- **Simulated track is method validation**: S1–S4 numbers come from a synthetic world and do not
  transfer to a real business.
- **Compliance**: public information only; rate-limited; stop on 403/429; no retries, no permission
  bypass. The plaintext uid mapping lives only on the operator's machine (`data/private/`, gitignored).

## Repository layout

```
├── ingestion/     collectors (rate limit / resumable / PII hashing / coverage tri-state)
├── user_features/ five-dimension features + event timeline
├── insights/      activity / migration / churn → facts contract
├── harness/       self-built agent harness: 6 stages, tool contracts, critic gate
├── agent_eval/    7-scenario agent evaluation (decision / safety / recovery metrics)
├── simulator/     S1 user simulator (latent effects + ground-truth CATE)
├── uplift/        S2 uplift modelling (rct / full protocols)
├── bandit/        S3 bandit policy learning (LinUCB / Thompson)
├── silence_risk/  M1 silence prediction (panel, features, calibration, dual protocol)
├── longitudinal/  T0 freeze → real re-crawl → window backfill → scoring
├── report/        S5 self-contained HTML report (zero deps, opens offline)
└── demo/          zero-friction entry: synthetic data, full chain in ~2s
```

## License

[MIT](./LICENSE)

---

<sub>中文版说明见 [README.md](./README.md)（内容更完整，含完整 L1→L3 数据轨 quickstart）。</sub>
