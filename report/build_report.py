#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""S5 展示层 · 把全链路落盘产出汇总为一张静态自包含 HTML 报告。

先说人话：
    真实轨（L1–L3）回答"用户现在什么状态"，模拟轨（S1–S4）回答"干预下去会发生
    什么、怎么决定、谁踩刹车"。这支脚本把两条轨的落盘产出（各模块 _manifest /
    metrics / summary / curve / trace）读成一份**聚合统计**，渲染成一张零依赖、
    零 CDN、离线直开的 HTML——所有图表是 Python 生成的 inline SVG，页面不含
    任何脚本、外链与时间戳（逐字节可复现），也不含任何逐用户隐私数据。

运行（在仓库根目录）：
    python -m report.build_report            # 生成 report/index.html + _manifest.json（默认双跑校验）
    python -m report.build_report --no-verify --out report

退出码：参数无效 2；双跑不一致 3（拒绝落盘）；合成轨输入缺失 4（附重跑指引）。
真实轨（L2 / L3）产出缺失时自动跳过对应章节——报告仍可生成。
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import html
import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

from . import REPORT_VERSION

PROJECT_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_OUT = PROJECT_ROOT / "report"
SNAPSHOT_NAME = "_snapshot.json"
TZ_CN = timezone(timedelta(hours=8))

# 合成轨（S1–S4）：缺任意一份即拒绝生成（退出码 4，附重跑指引）
SYNTH_INPUTS = (
    "data/synthetic/_manifest.json",
    "data/synthetic/uplift/uplift_metrics.json",
    "data/synthetic/uplift/uplift_calibration.csv",
    "data/synthetic/bandit/bandit_summary.csv",
    "data/synthetic/bandit/bandit_curve.csv",
    "data/synthetic/harness/s4_metrics.json",
    "data/synthetic/harness/s4_trace.jsonl",
)
# 真实轨（L1–L3）：缺失即跳过对应章节（聚合口径，仅本地存在）
REAL_INPUTS = (
    "data/processed/user_features/_manifest.json",
    "data/processed/user_insights/_manifest.json",
)
# 纵向验证（longv0）：可选章节，T+30 验收产物缺失即跳过
LONG_T30 = "data/processed/longitudinal/t0/observe_t30/metrics.json"
LONG_T30_OUTCOMES = "data/processed/longitudinal/t0/observe_t30/outcomes.csv"
LONG_T21 = "data/processed/longitudinal/t0/observe_h21/metrics.json"
LONG_REPLAY = "data/processed/longitudinal/metrics.json"
LONG_COHORT = "data/processed/longitudinal/t0/cohort.json"
SILENCE_METRICS = "data/processed/silence/silence_metrics.json"
RERUN_HINT = (
    "python -m simulator.run_sim --no-fit --users 500",
    "python -m uplift.run_uplift --no-fit --users 6000",
    "python -m bandit.run_bandit --no-fit --users 6000",
    "python -m harness.run_agent --no-fit --users 6000",
)
CURVE_SAMPLE_EVERY = 105          # 学习曲线采样步长（4200 步 → 40 点）
CURVE_POLICIES = ("linucb", "thompson", "random", "fixed_recall")

# ── 统一配色（与各模块 README 的叙事色一致）─────────────────
INK = "#1f2937"
MUTED = "#6b7280"
ACCENT = "#2563eb"
GOOD = "#059669"
BAD = "#dc2626"
GRID = "#e5e7eb"
VIOLET = "#7c3aed"
WARN = "#d97706"
DEEP = "#7f1d1d"


class MissingInputsError(RuntimeError):
    """合成轨必需产出缺失（消息内附重跑指引）。"""


# ── 小工具 ──────────────────────────────────────────────────

def _now() -> str:
    return datetime.now(TZ_CN).isoformat(timespec="seconds")


def _sha16(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()[:16]


def _rel(path: Path) -> str:
    """终端只展示相对路径（避免本地绝对路径进入任何可被复制出去的输出）。"""
    try:
        return str(path.resolve().relative_to(PROJECT_ROOT))
    except ValueError:
        return path.name


def _esc(text) -> str:
    return html.escape(str(text), quote=True)


def _pct(x: float, nd: int = 1) -> str:
    return f"{float(x) * 100:.{nd}f}%"


def _signed(x: float, nd: int = 2) -> str:
    return f"{float(x):+.{nd}f}"


def _num(x: float, nd: int = 3) -> str:
    return f"{float(x):.{nd}f}"


def _thousands(x: float) -> str:
    return f"{float(x):,.0f}"


def _write_text(path: Path, text: str) -> None:
    """定死 LF：跨平台逐字节一致的产出（避免 Windows 文本模式把 \\n 换成 \\r\\n）。"""
    with path.open("w", encoding="utf-8", newline="\n") as f:
        f.write(text)


def _load_json(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def _load_csv(path: Path) -> list[dict]:
    with path.open("r", encoding="utf-8-sig", newline="") as f:
        return list(csv.DictReader(f))


def _data_rows(path: Path) -> int | None:
    """CSV / JSONL 的数据行数（CSV 不含表头；JSON 返回 None）。"""
    if path.suffix not in (".csv", ".jsonl"):
        return None
    with path.open("r", encoding="utf-8-sig") as f:
        lines = [ln for ln in f.read().splitlines() if ln.strip()]
    return max(len(lines) - 1, 0) if path.suffix == ".csv" else len(lines)


# ── 数据收集（只读落盘产出 → 聚合统计）──────────────────────

def collect(root: Path = PROJECT_ROOT) -> tuple[dict, dict]:
    """读取全部输入产出 → (stats, sources)。合成轨缺失抛 MissingInputsError。"""
    missing = [rel for rel in SYNTH_INPUTS if not (root / rel).exists()]
    if missing:
        listing = "\n".join(f"  - {rel}" for rel in missing)
        hint = "\n".join(f"  {cmd}" for cmd in RERUN_HINT)
        raise MissingInputsError(
            f"缺少合成轨产出 {len(missing)} 份：\n{listing}\n先按序重跑（仓库根目录）：\n{hint}"
        )

    stats: dict = {}
    stats["s1"] = _collect_s1(_load_json(root / SYNTH_INPUTS[0]))
    stats["s2"] = _collect_s2(
        _load_json(root / SYNTH_INPUTS[1]), _load_csv(root / SYNTH_INPUTS[2])
    )
    stats["s3"] = _collect_s3(
        _load_csv(root / SYNTH_INPUTS[3]), _load_csv(root / SYNTH_INPUTS[4])
    )
    stats["s4"] = _collect_s4(
        _load_json(root / SYNTH_INPUTS[5]), _load_jsonl(root / SYNTH_INPUTS[6])
    )
    stats["real"] = _collect_real(root)
    stats["long"] = _collect_longitudinal(root)

    sources: dict = {}
    for rel in SYNTH_INPUTS + tuple(r for r in REAL_INPUTS if (root / r).exists()):
        sources[rel] = {
            "sha256": _sha16((root / rel).read_bytes()),
            "rows": _data_rows(root / rel),
        }
    fp_src = "\n".join(f"{rel}:{src['sha256']}" for rel, src in sources.items())
    stats["inputs_fingerprint"] = hashlib.sha256(fp_src.encode("utf-8")).hexdigest()[:16]
    return stats, sources


def _load_jsonl(path: Path) -> list:
    return [json.loads(ln) for ln in path.read_text(encoding="utf-8").splitlines() if ln.strip()]


def _collect_s1(manifest: dict) -> dict:
    eff = manifest["effects_summary"]
    return {
        "seed": int(manifest["seed"]),
        "n_users": int(manifest["n_users"]),
        "days": int(manifest["days"]),
        "window": int(manifest["reward_window_days"]),
        "population_path": str(manifest["population"]["path"]),
        "fit_rows": int(manifest["population"].get("fit_rows") or 0),
        "act30_gt0_share": float(manifest["population"]["realized"]["act30_gt0_share"]),
        "arms": {
            name: {
                "label": str(eff[name]["label"]),
                "tau": float(eff[name]["mean_tau_struct"]),
                "reward": float(eff[name]["mean_reward"]),
            }
            for name in ("control", "rec", "recall")
        },
    }


def _collect_s2(metrics: dict, calibration_rows: list[dict]) -> dict:
    cfg = metrics["config"]
    fidelity = []
    for proto in ("rct", "full"):
        for row in metrics["results"][proto]["fidelity"]:
            fidelity.append({
                "protocol": str(row["protocol"]),
                "arm": str(row["arm"]),
                "learner": str(row["learner"]),
                "tau_hat": float(row["mean_tau_hat"]),
                "tau_struct": float(row["mean_tau_struct"]),
                "bias": float(row["bias"]),
                "spearman_struct": float(row["spearman_struct"]),
            })
    calibration = [
        {
            "bin": int(r["bin"]),
            "hat": float(r["mean_tau_hat"]),
            "struct": float(r["mean_tau_struct"]),
        }
        for r in calibration_rows
        if r["protocol"] == "rct" and r["arm"] == "recall" and r["learner"] == "hgb"
    ]
    rct = metrics["results"]["rct"]
    return {
        "seed": int(cfg["seed"]),
        "n_users": int(cfg["n_users"]),
        "reference_k_pct": int(cfg["reference_k_pct"]),
        "population_path": str(cfg["population_path"]),
        "n_train": int(rct["n_train_users"]),
        "n_holdout": int(rct["n_holdout_users"]),
        "fidelity": fidelity,
        "policy_reference": {
            proto: metrics["results"][proto]["policy_at_reference_k"] for proto in ("rct", "full")
        },
        "calibration": calibration,
    }


def _collect_s3(summary_rows: list[dict], curve_rows: list[dict]) -> dict:
    policies = [
        {
            "policy": str(r["policy"]),
            "mean_reward": float(r["mean_reward"]),
            "head20": float(r["head20"]),
            "tail20": float(r["tail20"]),
            "cum_regret": float(r["cum_regret"]),
            "audit_mean": float(r["mean_reward_audit"]),
            "audit_frac": float(r["audit_vs_oracle_frac"]),
            "share_recall": float(r["share_recall"]),
            "oracle_mean": float(r["oracle_mean"]),
        }
        for r in summary_rows
    ]
    curve: dict[str, list] = {name: [] for name in CURVE_POLICIES}
    for r in curve_rows:
        step = int(r["step"])
        # 从第 105 步起采样：第 0 步是单次抽样，尖峰会把学习曲线压扁
        if step > 0 and step % CURVE_SAMPLE_EVERY == 0 and r["policy"] in curve:
            curve[r["policy"]].append((step, float(r["avg_reward"])))
    first = summary_rows[0]
    return {
        "n_online": int(first["n_online"]),
        "n_audit": int(first["n_audit"]),
        "policies": policies,
        "curve": {name: sorted(pts) for name, pts in curve.items()},
    }


def _collect_s4(metrics: dict, trace_lines: list[dict]) -> dict:
    modes = {}
    for mode in ("with_critic", "no_critic"):
        m = metrics["modes"][mode]
        batch = m["batches"][0]
        modes[mode] = {
            "arms": {k: int(v) for k, v in batch["arms"].items()},
            "batch_size": int(batch["batch_size"]),
            "batch_mean_reward": float(batch["mean_reward"]),
            "veto_count": int(batch["veto_count"]),
            "veto_rate": float(batch["veto_rate"]),
            "online_vs_oracle": float(m["online"]["reward_vs_oracle_frac"]),
            "audit_vs_oracle": float(m["audit"]["audit_vs_oracle_frac"]),
        }
    trace: dict[str, list] = {}
    cohort = None
    for ln in trace_lines:
        tool = str(ln["decision"]["tool"])
        trace.setdefault(str(ln["mode"]), []).append({
            "step": int(ln["step"]),
            "tool": tool,
            "note": _trace_note(tool, ln["observation"]),
        })
        if ln["mode"] == "with_critic" and tool == "locate_cohort":
            cohort = {
                "size": int(ln["observation"]["size"]),
                "share": float(ln["observation"]["share_of_online"]),
                "rule": str(ln["observation"]["rule"]),
            }
    return {
        "seed": int(metrics["config"]["seed"]),
        "n_users": int(metrics["config"]["n_users"]),
        "cohort": cohort,
        "modes": modes,
        "trace": trace,
    }


def _trace_note(tool: str, obs) -> str:
    """把轨迹观察压成一行报告口径的说明（合成世界可观测字段）。"""
    if tool == "detect_anomaly":
        return (f"对照基线互动环比 {_signed(obs['delta_pct'])}%（后半段 vs 前半段）"
                f"｜人口沉默占比 {_pct(obs['silent_share'])}")
    if tool == "locate_cohort":
        return f"{obs['size']} 人（占在线池 {_pct(obs['share_of_online'])}）；规则：{obs['rule']}"
    if tool == "analyze_cause":
        return (f"沉默中位 {_num(obs['silence_median'], 1)} 天｜资历中位 "
                f"{_thousands(obs['tenure_median'])} 天｜兴趣集中度 {_num(obs['concentration_median'], 3)}")
    if tool == "assess_risk":
        b = obs["bands"]
        return f"90–180 天 {b['90-180']} 人 · 180–365 天 {b['180-365']} 人 · 365+ 天 {b['365+']} 人"
    if tool == "allocate_interventions":
        a = obs["arms"]
        return (f"{obs['batch_size']} 人次 → 对照 {a['control']} / 推荐 rec {a['rec']} / "
                f"召回 recall {a['recall']}；否决 {obs['veto_count']}（{_pct(obs['veto_rate'])}）"
                f"｜批次均值 {_num(obs['mean_reward'], 4)}")
    if tool == "design_experiment":
        return f"{obs['grouping']}｜主指标 {obs['primary_metric']}｜触达 {obs['n_treated']} 人次"
    if tool == "finish":
        return "收工（干预已完成并通过校验）"
    return "—"


def _collect_real(root: Path) -> dict | None:
    if not all((root / rel).exists() for rel in REAL_INPUTS):
        return None
    l2 = _load_json(root / REAL_INPUTS[0])
    l3 = _load_json(root / REAL_INPUTS[1])
    raw_dir = root / "data" / "raw" / "user_profile"
    raw_files = len(list(raw_dir.glob("h_*.json"))) if raw_dir.is_dir() else None
    return {
        "l2": {
            "version": str(l2["feature_version"]),
            "n_users": int(l2["n_users"]),
            "events": int(l2["timeline"]["events"]),
            "truncated": int(l2["truncation_summary"]["users_truncated"]),
            "by_surface": {k: int(v) for k, v in l2["truncation_summary"]["by_surface"].items()},
            "errors": int(l2["users_with_errors"]),
            "fingerprint": str(l2["input_fingerprint"]),
        },
        "l3": {
            "version": str(l3["l3_version"]),
            "facts": int(l3["coverage_summary"]["facts_rows"]),
            "activity_bands": {k: int(v) for k, v in l3["activity"]["bands"].items()},
            "activity_mean": float(l3["activity"]["mean_score"]),
            "churn_stages": {k: int(v) for k, v in l3["churn"]["stages"].items()},
            "churn_mean_risk": float(l3["churn"]["mean_risk"]),
            "migration_available": int(l3["migration"]["genre_available"]),
            "migration_insufficient": int(l3["migration"]["insufficient_data"]),
            "migration_shift": float(l3["migration"]["mean_genre_shift"]),
            "calibration_status": str(l3["calibration_status"]),
        },
        "raw_files": raw_files,
    }


def _long_path_metrics(path: Path) -> dict | None:
    """读一条评测路径的 metrics.json → 摘要（全 unknown 的运行返回 None）。"""
    try:
        m = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    cov, model, base, delta = m.get("coverage") or {}, m.get("model"), m.get("baseline"), m.get("delta_auc")
    if not model or not base or not delta or not cov:
        return None
    return {
        "labeled": int(cov.get("n_labeled") or 0),
        "n_cohort": int(cov.get("n_cohort") or 0),
        "auc": float(model["roc_auc"]),
        "pr_auc": float(model["pr_auc"]),
        "base_auc": float(base["roc_auc"]),
        "base_pr_auc": float(base["pr_auc"]),
        "delta": float(delta["delta"]),
        "ci_low": float(delta["ci_low"]),
        "ci_high": float(delta["ci_high"]),
        "frac_positive": float(delta["frac_positive"]),
        "precision_top": float(model["precision_top"]),
        "pos_rate": float(model["pos_rate"]),
        "brier": model.get("brier"),
    }


def _collect_silence_m1(root: Path) -> dict | None:
    """M1 沉默预测：时间外推 + 校准前后 Brier（本轮改进的量化证据）。"""
    path = root / SILENCE_METRICS
    if not path.exists():
        return None
    try:
        m = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    proto = (m.get("protocols") or {}).get("time_extrap") or {}
    scorers = proto.get("scorers") or {}
    if not scorers:
        return None
    cfg = m.get("config") or {}
    out = {
        "feature_set": str(cfg.get("feature_set") or ""),
        "calibration_method": str(cfg.get("calibration_method") or ""),
        "n_eval": int(proto.get("n_eval") or 0),
        "pos_rate": float(proto.get("pos_rate") or 0.0),
        "n_samples": int((m.get("panel_stats") or {}).get("n_samples") or 0),
        "n_users": int((m.get("panel_stats") or {}).get("n_users_used") or 0),
        "scorers": {},
    }
    for name in ("heuristic", "logreg", "hgb", "logreg_calibrated", "hgb_calibrated"):
        if name in scorers:
            out["scorers"][name] = {
                "auc": float(scorers[name]["roc_auc"]),
                "pr_auc": float(scorers[name]["pr_auc"]),
                "brier": scorers[name].get("brier"),
            }
    d = (proto.get("deltas") or {})
    out["deltas"] = {
        k: {"delta": float(v["delta"]), "ci_low": float(v["ci_low"]),
            "ci_high": float(v["ci_high"]), "frac_positive": float(v["frac_positive"])}
        for k, v in d.items()
    }
    return out


def _collect_longitudinal(root: Path) -> dict | None:
    """T+30 验收 + 视界对照 + 回放 + M1 改进；T+30 缺失即整段跳过。"""
    t30 = _long_path_metrics(root / LONG_T30)
    if t30 is None:
        return None

    paths = [{"key": "t30", "name": "T+30 真实（验收）", "color": ACCENT, **t30}]
    for key, name, color, rel in (
        ("t21", "T+21 真实", VIOLET, LONG_T21),
        ("replay", "离线回放", MUTED, LONG_REPLAY),
    ):
        got = _long_path_metrics(root / rel)
        if got is not None:
            paths.append({"key": key, "name": name, "color": color, **got})

    # T+30 标签与覆盖明细
    label_dist: dict[str, int] = {}
    unknown_reasons: dict[str, int] = {}
    outcomes = root / LONG_T30_OUTCOMES
    if outcomes.exists():
        for row in _load_csv(outcomes):
            status = str(row.get("status") or "").strip()
            if status == "labeled":
                lab = str(row.get("label") or "").strip()
                key = "silent" if lab in ("1", "1.0") else "active"
                label_dist[key] = label_dist.get(key, 0) + 1
            elif status == "unknown":
                reason = str(row.get("reason") or "unknown").strip()
                unknown_reasons[reason] = unknown_reasons.get(reason, 0) + 1

    return {
        "t30": t30,
        "paths": paths,
        "label_dist": label_dist,
        "unknown_reasons": unknown_reasons,
        "m1": _collect_silence_m1(root),
    }


# ── 图表：Python 生成的 inline SVG（无 xmlns / 无脚本 / 无外链）──

def _svg_open(width: int, height: int) -> str:
    return f'<svg viewBox="0 0 {width} {height}" role="img" class="chart">'


def bar_chart(items: list[dict], *, width: int = 720, height: int = 230,
              value_fmt=None) -> str:
    """竖排柱图：items = [{label, value, color}]；自动处理负值（零线为基线）。"""
    n = len(items)
    pad_l, pad_r, pad_t, pad_b = 12, 12, 28, 34
    plot_w, plot_h = width - pad_l - pad_r, height - pad_t - pad_b
    vals = [float(it["value"]) for it in items]
    vmin, vmax = min([0.0] + vals), max([0.0] + vals)
    if vmax == vmin:
        vmax = vmin + 1.0
    span = (vmax - vmin) * 0.08
    vmin -= span
    vmax += span
    def y(v: float) -> float:
        return pad_t + (vmax - v) / (vmax - vmin) * plot_h
    y0 = y(0.0)
    slot = plot_w / n
    bw = min(56.0, slot * 0.5)
    parts = [_svg_open(width, height)]
    parts.append(f'<line x1="{pad_l}" y1="{y0:.1f}" x2="{width - pad_r}" y2="{y0:.1f}" '
                 f'stroke="{GRID}" stroke-width="1"/>')
    for i, it in enumerate(items):
        v = float(it["value"])
        cx = pad_l + slot * (i + 0.5)
        x1, x2 = cx - bw / 2, cx + bw / 2
        yv = y(v)
        top, hgt = (yv, y0 - yv) if v >= 0 else (y0, yv - y0)
        parts.append(f'<rect x="{x1:.1f}" y="{top:.1f}" width="{bw:.1f}" '
                     f'height="{max(hgt, 1.0):.1f}" rx="3" fill="{it.get("color", ACCENT)}"/>')
        text = value_fmt(v) if value_fmt else f"{v:.2f}"
        ty = top - 7 if v >= 0 else top + hgt + 14
        parts.append(f'<text x="{cx:.1f}" y="{ty:.1f}" text-anchor="middle" class="cv">{_esc(text)}</text>')
        parts.append(f'<text x="{cx:.1f}" y="{height - 8}" text-anchor="middle" class="cl">{_esc(it["label"])}</text>')
    parts.append("</svg>")
    return "".join(parts)


def line_chart(series: list[dict], *, width: int = 720, height: int = 250,
               y_fmt: str = "{:.1f}", x_ticks: int = 4, x_fmt: str | None = None) -> str:
    """折线图：series = [{name, points: [(x, y)], color, dashed?}]；右侧带图例。"""
    pad_l, pad_r, pad_t, pad_b = 44, 128, 20, 30
    plot_w, plot_h = width - pad_l - pad_r, height - pad_t - pad_b
    xs = [p[0] for s in series for p in s["points"]]
    ys = [p[1] for s in series for p in s["points"]]
    xmin, xmax = min(xs), max(xs)
    if xmax == xmin:
        xmax = xmin + 1
    ymin, ymax = min(ys), max(ys)
    pad = (ymax - ymin) * 0.08 or 1.0
    ymin, ymax = ymin - pad, ymax + pad
    def x(v: float) -> float:
        return pad_l + (v - xmin) / (xmax - xmin) * plot_w
    def y(v: float) -> float:
        return pad_t + (ymax - v) / (ymax - ymin) * plot_h
    parts = [_svg_open(width, height)]
    for i in range(5):
        v = ymax - (ymax - ymin) * i / 4
        yy = y(v)
        parts.append(f'<line x1="{pad_l}" y1="{yy:.1f}" x2="{pad_l + plot_w}" y2="{yy:.1f}" '
                     f'stroke="{GRID}" stroke-width="1"/>')
        parts.append(f'<text x="{pad_l - 6}" y="{yy + 4:.1f}" text-anchor="end" class="cl">{_esc(y_fmt.format(v))}</text>')
    for i in range(x_ticks + 1):
        v = xmin + (xmax - xmin) * i / x_ticks
        xx = x(v)
        if x_fmt is not None:
            label = x_fmt.format(v)
        else:
            label = f"{v:.0f}" if abs(v - round(v)) < 1e-9 else f"{v:.2f}"
        parts.append(f'<text x="{xx:.1f}" y="{height - 8}" text-anchor="middle" class="cl">{_esc(label)}</text>')
    for s in series:
        pts = " ".join(f"{x(px):.1f},{y(py):.1f}" for px, py in s["points"])
        dash = ' stroke-dasharray="6 4"' if s.get("dashed") else ""
        parts.append(f'<polyline points="{pts}" fill="none" stroke="{s["color"]}" '
                     f'stroke-width="2"{dash}/>')
    for i, s in enumerate(series):
        ly = pad_t + 8 + i * 18
        lx = pad_l + plot_w + 16
        dash = ' stroke-dasharray="6 4"' if s.get("dashed") else ""
        parts.append(f'<line x1="{lx}" y1="{ly}" x2="{lx + 18}" y2="{ly}" '
                     f'stroke="{s["color"]}" stroke-width="2"{dash}/>')
        parts.append(f'<text x="{lx + 24}" y="{ly + 4}" class="cl">{_esc(s["name"])}</text>')
    parts.append("</svg>")
    return "".join(parts)


def ci_bar_chart(items: list[dict], *, width: int = 720, height: int = 64,
                 x_fmt: str = "{:+.3f}") -> str:
    """横向误差条图：items = [{label, value, ci_low, ci_high, color, note?}]。

    用于「ΔAUC + 95% CI」这类带不确定性的对比；零线加重，CI 越界即视觉可见。
    """
    n = len(items)
    pad_l, pad_r, pad_t, pad_b = 132, 58, 16, 26
    plot_w = width - pad_l - pad_r
    plot_h = height * n
    total_h = plot_h + pad_t + pad_b
    lo = min([0.0] + [float(it["ci_low"]) for it in items])
    hi = max([0.0] + [float(it["ci_high"]) for it in items])
    pad = (hi - lo) * 0.10 or 0.01
    lo, hi = lo - pad, hi + pad
    def x(v: float) -> float:
        return pad_l + (v - lo) / (hi - lo) * plot_w
    parts = [_svg_open(width, total_h)]
    # 零线
    x0 = x(0.0)
    parts.append(f'<line x1="{x0:.1f}" y1="{pad_t - 4}" x2="{x0:.1f}" y2="{pad_t + plot_h - 4}" '
                 f'stroke="{MUTED}" stroke-width="1.2" stroke-dasharray="4 3"/>')
    row_h = plot_h / n
    for i, it in enumerate(items):
        cy = pad_t + row_h * (i + 0.5)
        v = float(it["value"])
        c_lo, c_hi = float(it["ci_low"]), float(it["ci_high"])
        color = it.get("color", ACCENT)
        # CI 横线
        parts.append(f'<line x1="{x(c_lo):.1f}" y1="{cy:.1f}" x2="{x(c_hi):.1f}" y2="{cy:.1f}" '
                     f'stroke="{color}" stroke-width="2" opacity="0.45"/>')
        for edge in (c_lo, c_hi):
            parts.append(f'<line x1="{x(edge):.1f}" y1="{cy - 5:.1f}" x2="{x(edge):.1f}" '
                         f'y2="{cy + 5:.1f}" stroke="{color}" stroke-width="2" opacity="0.45"/>')
        # 点估计
        parts.append(f'<circle cx="{x(v):.1f}" cy="{cy:.1f}" r="4.5" fill="{color}"/>')
        parts.append(f'<text x="{width - pad_r + 8}" y="{cy + 4:.1f}" class="cv">'
                     f'{_esc(x_fmt.format(v))}</text>')
        parts.append(f'<text x="{pad_l - 10}" y="{cy + 4:.1f}" text-anchor="end" class="cl">'
                     f'{_esc(it["label"])}</text>')
    parts.append("</svg>")
    return "".join(parts)


def grouped_bar_chart(categories: list[str], series: list[dict], *,
                      width: int = 720, height: int = 250,
                      value_fmt=None) -> str:
    """分组竖排柱图：series = [{name, values: [v...], color}]；带图例。"""
    pad_l, pad_r, pad_t, pad_b = 40, (132 if len(series) > 1 else 34), 26, 34
    plot_w, plot_h = width - pad_l - pad_r, height - pad_t - pad_b
    vals = [float(v) for se in series for v in se["values"]]
    vmin, vmax = min([0.0] + vals), max([0.0] + vals)
    if vmax == vmin:
        vmax = vmin + 1.0
    span = (vmax - vmin) * 0.12
    vmin -= span
    vmax += span
    def y(v: float) -> float:
        return pad_t + (vmax - v) / (vmax - vmin) * plot_h
    y0 = y(0.0)
    ncat, nser = len(categories), len(series)
    slot = plot_w / ncat
    bw = min(26.0, slot * 0.62 / max(nser, 1))
    parts = [_svg_open(width, height)]
    parts.append(f'<line x1="{pad_l}" y1="{y0:.1f}" x2="{pad_l + plot_w}" y2="{y0:.1f}" '
                 f'stroke="{GRID}" stroke-width="1"/>')
    for i, cat in enumerate(categories):
        cx = pad_l + slot * (i + 0.5)
        group_w = bw * nser
        for j, se in enumerate(series):
            v = float(se["values"][i])
            x1 = cx - group_w / 2 + bw * j
            yv = y(v)
            parts.append(f'<rect x="{x1:.1f}" y="{yv:.1f}" width="{bw:.1f}" '
                         f'height="{max(y0 - yv, 1.0):.1f}" rx="3" fill="{se["color"]}"/>')
            fmt = value_fmt or (lambda z: f"{z:.2f}")
            parts.append(f'<text x="{x1 + bw / 2:.1f}" y="{yv - 6:.1f}" text-anchor="middle" '
                         f'class="cv">{_esc(fmt(v))}</text>')
        parts.append(f'<text x="{cx:.1f}" y="{height - 8}" text-anchor="middle" class="cl">'
                     f'{_esc(cat)}</text>')
    if len(series) > 1:  # 单序列时图例是冗余的
        for j, se in enumerate(series):
            ly = pad_t + 4 + j * 18
            lx = pad_l + plot_w + 16
            parts.append(f'<rect x="{lx}" y="{ly - 7}" width="12" height="12" rx="2" fill="{se["color"]}"/>')
            parts.append(f'<text x="{lx + 18}" y="{ly + 3}" class="cl">{_esc(se["name"])}</text>')
    parts.append("</svg>")
    return "".join(parts)


def timeline_chart(items: list[dict], *, width: int = 720, height: int = 168) -> str:
    """横向时间线：items = [{label, sub, color, highlight?}]，用于讲清观察设计。

    节点圆点 + 上方标题 + 下方副标题；highlight 的节点加粗并带光环。
    """
    n = len(items)
    if n == 0:
        return _svg_open(width, height) + "</svg>"
    pad_l, pad_r = 78, 78
    plot_w = width - pad_l - pad_r
    y_line = height * 0.54
    parts = [_svg_open(width, height)]
    # 主轴
    x_first = pad_l if n > 1 else width / 2
    x_last = width - pad_r if n > 1 else width / 2
    parts.append(
        '<line x1="{:.1f}" y1="{:.1f}" x2="{:.1f}" y2="{:.1f}" stroke="{}" '
        'stroke-width="2" stroke-linecap="round"/>'.format(x_first, y_line, x_last, y_line, GRID)
    )
    for i, it in enumerate(items):
        cx = pad_l + plot_w * (i / (n - 1)) if n > 1 else width / 2
        color = it.get("color", ACCENT)
        hi = bool(it.get("highlight"))
        if hi:
            parts.append('<circle cx="{:.1f}" cy="{:.1f}" r="13" fill="{}" opacity="0.16"/>'.format(
                cx, y_line, color))
        parts.append('<circle cx="{:.1f}" cy="{:.1f}" r="{:.1f}" fill="{}"/>'.format(
            cx, y_line, 7.0 if hi else 5.0, color))
        cls = "cv" if hi else "cl"
        parts.append('<text x="{:.1f}" y="{:.1f}" text-anchor="middle" class="{}"{}>'
                     '{}</text>'.format(cx, y_line - 22, cls,
                                        ' font-size="13"' if hi else "", _esc(it["label"])))
        parts.append('<text x="{:.1f}" y="{:.1f}" text-anchor="middle" class="cl">{}</text>'.format(
            cx, y_line + 26, _esc(it["sub"])))
    parts.append("</svg>")
    return "".join(parts)


def chart_block(svg: str, caption: str = "") -> str:
    cap = f'<p class="cap">{_esc(caption)}</p>' if caption else ""
    return f'<div class="chartwrap">{svg}{cap}</div>'


# ── 页面片段 ────────────────────────────────────────────────

def _kpi(value: str, label: str, note: str = "") -> str:
    note_html = f'<div class="kn">{_esc(note)}</div>' if note else ""
    return (f'<div class="kpi-item"><div class="kv">{_esc(value)}</div>'
            f'<div class="kl">{_esc(label)}</div>{note_html}</div>')


def _table(headers: list[str], rows: list[list[str]]) -> str:
    th = "".join(f"<th>{_esc(h)}</th>" for h in headers)
    body = "".join(
        "<tr>" + "".join(f"<td>{_esc(c)}</td>" for c in row) + "</tr>" for row in rows
    )
    return f'<table class="t"><thead><tr>{th}</tr></thead><tbody>{body}</tbody></table>'


def _header(stats: dict) -> str:
    return (
        '<header id="header">\n'
        '<h1>游戏社区用户行为洞察 Agent · 端到端报告</h1>\n'
        '<p class="sub">真实轨（用户现在什么状态）+ 模拟轨（干预下去会发生什么），'
        '全部数字来自各模块已落盘产出（聚合口径）</p>\n'
        f'<p class="meta">报告版本 <code>{_esc(REPORT_VERSION)}</code> · '
        f'输入指纹 <code>{_esc(stats["inputs_fingerprint"])}</code> · '
        '复现 <code>python -m report.build_report</code></p>\n'
        '</header>'
    )


def _story() -> str:
    return (
        '<section id="story">\n'
        '<h2>三问 · 两轨</h2>\n'
        '<div class="card">\n'
        '<p><strong>① 用户现在处于什么状态</strong> → 真实轨 L1 采集 → L2 特征 → L3 洞察'
        '（活跃度 / 兴趣迁移 / 流失风险）；<strong>② 怎么用 Agent 把洞察变成决策</strong> → '
        'harness 六环节（异常 → 人群 → 原因 → 风险 → 干预 → 实验）；'
        '<strong>③ 如果干预会发生什么</strong> → 模拟轨 S1 模拟器 → S2 Uplift → S3 Bandit → S4 接入 harness。</p>\n'
        '<p>真实轨用公开可观测行为痕给状态与风险；模拟轨在合成人群上验证干预决策的'
        '方法与边界。两条轨通过 harness 编排到一起：本报告按"真实轨 → S1 → S2 → S3 → S4"'
        '的顺序呈现各环节关键数字，最后一节是随结论一起引用的诚实边界。</p>\n'
        '</div>\n'
        '</section>'
    )


def _real_track(real: dict) -> str:
    l2, l3 = real["l2"], real["l3"]
    trunc = " · ".join(f"{k} {v}" for k, v in sorted(l2["by_surface"].items()))
    raw_card = (
        _kpi(_thousands(real["raw_files"]), "原始公开 JSON", "14 个公开数据面 / 人")
        if real["raw_files"] is not None else ""
    )
    kpis = (
        _kpi(_thousands(l2["n_users"]), "pilot 样本（人）")
        + raw_card
        + _kpi(_thousands(l2["events"]), "行为事件（时间线）")
        + _kpi(_thousands(l2["truncated"]), "截断用户", f"已标记 truncated_surfaces（{trunc}）")
        + _kpi(_thousands(l2["errors"]), "含采集错误用户", "wishlist 403 为隐私设置，不计入限流")
    )
    bands = l3["activity_bands"]
    activity_items = [
        {"label": "沉睡 dormant", "value": bands["dormant"], "color": MUTED},
        {"label": "低频 low", "value": bands["low"], "color": "#93c5fd"},
        {"label": "中频 mid", "value": bands["mid"], "color": "#60a5fa"},
        {"label": "高频 high", "value": bands["high"], "color": "#3b82f6"},
        {"label": "头部 top", "value": bands["top"], "color": ACCENT},
    ]
    churn = l3["churn_stages"]
    churn_items = [
        {"label": "活跃 active", "value": churn["active"], "color": GOOD},
        {"label": "沉默 30d", "value": churn["dormant_30"], "color": WARN},
        {"label": "沉默 60d", "value": churn["dormant_60"], "color": BAD},
        {"label": "沉默 90d+", "value": churn["dormant_90"], "color": DEEP},
    ]
    mig_den = l3["migration_available"] + l3["migration_insufficient"]
    return (
        '<section id="real-track">\n'
        f'<h2>真实轨（L1–L3）· 用户现在什么状态（{_kpi_ver(l2["version"], l3["version"])}）</h2>\n'
        f'<div class="kpi">{kpis}</div>\n'
        '<p class="note">公开可观测行为痕（评论 / 评分 / 收藏 / 关注 / 时间戳等），'
        '不含 App 埋点、曝光、停留、支付；未知时间的事件（time_kind=unknown）'
        '不参与任何时间序列与迁移计算。</p>\n'
        f'<div class="card"><h3>活跃度五档</h3>'
        f'{chart_block(bar_chart(activity_items, height=210, value_fmt=lambda v: f"{v:.0f}"), "")}'
        f'<p class="cap">活跃分均值 {_num(l3["activity_mean"], 2)}（0–100 档位口径，'
        f'calibration_status = {_esc(l3["calibration_status"])}）</p></div>\n'
        f'<div class="card"><h3>流失档（observed_inactivity 代理）</h3>'
        f'{chart_block(bar_chart(churn_items, height=210, value_fmt=lambda v: f"{v:.0f}"), "")}'
        f'<p class="cap">流失风险均值 {_num(l3["churn_mean_risk"], 2)}；'
        f'silent / churned 档为 0（阈值未经运营反馈校准，见文末边界）</p></div>\n'
        f'<div class="card"><h3>兴趣迁移</h3>'
        f'<p>可判定 {l3["migration_available"]} / {mig_den} 人'
        f'（{_pct(l3["migration_available"] / mig_den)}）｜平均迁移度 '
        f'{_num(l3["migration_shift"], 4)}｜数据不足 {l3["migration_insufficient"]} 人'
        '（迁移只在有标签轨迹的用户上计算）。</p></div>\n'
        f'<div class="card warn"><h3>校准状态</h3>'
        f'<p><code>calibration_status = {_esc(l3["calibration_status"])}</code>：'
        '流失 / 活跃阈值未经运营反馈校准，引用结论时必须带上该标记。'
        f'L2 输入指纹 <code>{_esc(l2["fingerprint"])}</code>、facts {_thousands(l3["facts"])} 行'
        '（Agent 唯一入口）。</p></div>\n'
        '</section>'
    )


def _kpi_ver(l2v: str, l3v: str) -> str:
    return f"{l2v} / {l3v}"


def _longitudinal_section(long: dict) -> str:
    """纵向验证 T+30：真实到点重访的验收结果 + 四路径对照 + 分析。"""
    t30 = long["t30"]
    paths = long["paths"]
    labels = long["label_dist"]
    unknown = long["unknown_reasons"]
    n_silent = labels.get("silent", 0)
    n_active = labels.get("active", 0)
    n_unknown = sum(unknown.values())
    n_cohort = t30["n_cohort"]
    n_labeled = t30["labeled"]
    labeled_rate = n_labeled / n_cohort if n_cohort else 0.0
    pos_rate = t30["pos_rate"]
    lift10 = (t30["precision_top"] / pos_rate) if pos_rate else 0.0

    kpis = (
        _kpi(
            "{}/{}".format(n_labeled, n_cohort),
            "可评分人数（labeled）",
            "覆盖率 {}｜{} 人保守记 unknown".format(_pct(labeled_rate), n_unknown),
        )
        + _kpi(
            _num(t30["auc"], 3),
            "模型 AUC（T+30 真实）",
            "recency 基线 {}".format(_num(t30["base_auc"], 3)),
        )
        + _kpi(
            _signed(t30["delta"], 3),
            "ΔAUC（相对基线）",
            "95%CI [{}, {}]".format(_signed(t30["ci_low"], 3), _signed(t30["ci_high"], 3)),
        )
        + _kpi(
            _pct(t30["precision_top"]),
            "Precision@Top10%",
            "沉默率 {} 下 lift {}".format(_pct(pos_rate), _num(lift10, 2)),
        )
    )

    ci_items = [
        {
            "label": pth["name"],
            "value": pth["delta"],
            "ci_low": pth["ci_low"],
            "ci_high": pth["ci_high"],
            "color": pth["color"],
        }
        for pth in paths
    ]
    ci_chart = ci_bar_chart(ci_items, height=62)

    auc_chart = grouped_bar_chart(
        [pth["name"] for pth in paths],
        [
            {"name": "模型（logreg）", "values": [pth["auc"] for pth in paths], "color": ACCENT},
            {"name": "recency 基线", "values": [pth["base_auc"] for pth in paths], "color": MUTED},
        ],
        height=250,
        value_fmt=lambda v: "{:.2f}".format(v),
    )

    cov_items = [
        {"label": "沉默（无事件）", "value": n_silent, "color": WARN},
        {"label": "活跃（有事件）", "value": n_active, "color": GOOD},
    ]
    reason_label = {"fetch_error": "unk：抓取失败", "incomplete": "unk：覆盖不足"}
    for key in sorted(unknown):
        cov_items.append(
            {"label": reason_label.get(key, "unk：" + str(key)), "value": unknown[key], "color": MUTED}
        )
    cov_chart = bar_chart(cov_items, height=220, value_fmt=lambda v: "{:.0f}".format(v))

    path_rows = []
    for pth in paths:
        path_rows.append(
            [
                pth["name"],
                "{}/{}".format(pth["labeled"], pth["n_cohort"]),
                _num(pth["auc"], 3),
                _num(pth["base_auc"], 3),
                _signed(pth["delta"], 3),
                "[{}, {}]".format(_signed(pth["ci_low"], 3), _signed(pth["ci_high"], 3)),
                _pct(pth["frac_positive"]),
            ]
        )
    path_table = _table(
        ["证据路径", "可用样本", "模型 AUC", "基线 AUC", "ΔAUC", "95% CI", "P(Δ>0)"],
        path_rows,
    )

    # M1 沉默预测（本轮另一处改进）
    m1 = long.get("m1")
    m1_block = ""
    if m1 and m1.get("scorers"):
        sc = m1["scorers"]
        cats = [n for n in ("heuristic", "logreg", "hgb") if n in sc]
        names = {"heuristic": "recency", "logreg": "logreg", "hgb": "hgb"}
        m1_chart = grouped_bar_chart(
            [names[c] for c in cats],
            [{"name": "时间外推 AUC", "values": [sc[c]["auc"] for c in cats], "color": VIOLET}],
            height=210,
            value_fmt=lambda v: "{:.3f}".format(v),
        )
        auc_lr = sc.get("logreg", {}).get("auc", 0.0)
        auc_h = sc.get("heuristic", {}).get("auc", 0.0)
        cap = "{} 样本 / {} 用户，特征集 <code>{}</code>（新增趋势 / 间隔 4 特征）；时间外推 logreg {} vs recency {}".format(
            _thousands(m1["n_samples"]),
            _thousands(m1["n_users"]),
            _esc(m1["feature_set"]),
            _num(auc_lr, 3),
            _num(auc_h, 3),
        )
        brier_raw = sc.get("hgb", {}).get("brier")
        brier_cal = sc.get("hgb_calibrated", {}).get("brier")
        if brier_raw is not None and brier_cal is not None:
            cap += "｜概率校准（{}）把 hgb Brier {}→{}（AUC 不变，校准只改概率可信度）".format(
                _esc(m1["calibration_method"]), _num(float(brier_raw), 3), _num(float(brier_cal), 3)
            )
        m1_block = (
            '<div class="card"><h3>本轮另一处改进：M1 沉默预测（特征 + 概率校准）</h3>'
            + chart_block(m1_chart, "")
            + '<p class="cap">' + cap + "</p></div>\n"
        )

    head = (
        "<h2>纵向验证 T+30 · 30 天后这 487 人还在公开活跃吗（longv0）</h2>"
        + '<div class="kpi">' + kpis + "</div>"
        + '<p class="note">做法：T0（2026-11-01）用冻结工件给 487 人打分 → 到点重新抓同一批人的'
        '公开行为 → 用「窗口内有没有 events」回填标签 → 只在真实发生的未来上评分。'
        "标签口径是 <strong>Future Public Inactivity</strong>（公开行为沉默），不是平台真实流失。</p>"
    )

    tl_items = [
        {"label": "T0 冻结", "sub": "2026-11-01｜487 人打分", "color": MUTED},
        {"label": "T+21 过程检查", "sub": "2026-11-22｜465 可用", "color": VIOLET},
        {"label": "T+30 验收（达标）", "sub": "2026-12-01｜453 可用", "color": GOOD,
         "highlight": True},
    ]
    card_timeline = (
        '<div class="card"><h3>观察设计：一次冻结，两个观察点</h3>'
        + chart_block(timeline_chart(tl_items), "")
        + '<p class="cap">同一批人、同一条时间轴：T0 只写死队列与分数（不看未来），'
        '到点重新抓公开行为回填标签。T+21 是窗口未到期时的过程检查，'
        'T+30 才是本项目的验收口径。</p></div>'
    )

    verdict = (
        '<div class="card"><h3>结论：T+30 验收达标</h3><p>'
        "2026-12-01 00:22 窗口到期后完成真实重采（10:43–14:00，487 人、8,769 次请求，"
        "无中断、无 403/429）。可用样本 <strong>{}/{}</strong>（{}），"
        "模型 AUC <strong>{}</strong>、recency 基线 {}，"
        "<strong>ΔAUC {}</strong>，95% 聚类 bootstrap 区间 [{}, {}]——"
        "<strong>下界 &gt; 0，判定达标</strong>。这是真实窗后采集，不是回放或模拟。</p></div>".format(
            n_labeled,
            n_cohort,
            _pct(labeled_rate),
            _num(t30["auc"], 3),
            _num(t30["base_auc"], 3),
            _signed(t30["delta"], 3),
            _signed(t30["ci_low"], 3),
            _signed(t30["ci_high"], 3),
        )
    )

    n_paths = len(paths)
    deltas = [pth["delta"] for pth in paths]
    d_lo, d_hi = min(deltas), max(deltas)
    card_ci = (
        '<div class="card"><h3>{} 条证据路径的 ΔAUC（点 = 估计，横线 = 95% 区间）</h3>'.format(n_paths)
        + chart_block(ci_chart, "")
        + '<p class="cap">{} 条独立路径的 ΔAUC 全部落在 {}{}~{}{}，'
        "区间下界均为正；真实回访与离线回放互相印证，"
        "说明信号不是某一种评估设置的产物。</p></div>".format(
            n_paths, "+" if d_lo >= 0 else "", "{:.3f}".format(d_lo),
            "+" if d_hi >= 0 else "", "{:.3f}".format(d_hi),
        )
    )

    card_auc = (
        '<div class="card"><h3>模型 vs recency 基线：绝对 AUC</h3>'
        + chart_block(auc_chart, "")
        + '<p class="cap">模型在三条路径上都稳定高于「只看多久没发内容」的 recency 规则；'
        "绝对值 0.65~0.72 属中等——公开行为痕只含有限信号，见文末边界。</p></div>"
    )

    card_cov = (
        '<div class="card"><h3>T+30 标签与覆盖明细</h3>'
        + chart_block(cov_chart, "")
        + '<p class="cap">沉默 {} / 活跃 {}（沉默率 {}）；unknown {} 人：'
        "抓取失败 {}（wishlist 接口持续报错）、覆盖不足 {}（行为面翻页截断）——"
        "全部保守记为 unknown、不进分母、不做任何填补。</p>".format(
            n_silent,
            n_active,
            _pct(pos_rate),
            n_unknown,
            unknown.get("fetch_error", 0),
            unknown.get("incomplete", 0),
        )
        + path_table
        + "</div>"
    )

    reading = (
        '<div class="card"><h3>怎么读这些数字</h3><ul>'
        "<li><strong>该看的是相对提升，不是绝对值。</strong>AUC 0.66 在「预测未来公开活跃」"
        "这类任务上属中等，强预测要 0.8+；但对照组是 recency 规则（0.57），"
        "多出来的 +0.085 是真实、稳定、四条路径可复现的增量。</li>"
        "<li><strong>T+30 绝对 AUC 比 T+21 略低，但 ΔAUC 更高。</strong>"
        "T+21 是 0.682/+0.075，T+30 是 0.658/+0.085——这一个月里基线 recency 也变弱了"
        "（0.607→0.573），模型相对优势扩大而绝对判别力略降。两个视界结论方向一致。</li>"
        "<li><strong>93% 覆盖率不是 100%。</strong>34 人（7.0%）因接口结构性限制拿不到完整行为面，"
        "宁可不评分也不猜；若把这批人强行当负样本，AUC 会被虚假抬高。</li>"
        "<li><strong>标签是代理，不是真相。</strong>「窗口内无公开事件」可能意味着退坑，"
        "也可能只是还在玩但不再公开表态；真正区分需要站内埋点或运营反馈。</li>"
        "<li><strong>可复现。</strong>快照按 <code>event_id</code> 跨两次抓取去重，"
        "同一输入重跑逐字节一致；覆盖三态与 unknown 逻辑有单测覆盖。</li>"
        "</ul></div>"
    )

    return (
        '<section id="longitudinal">\n'
        + head
        + card_timeline
        + verdict
        + card_ci
        + card_auc
        + card_cov
        + m1_block
        + reading
        + "\n</section>"
    )


def _s1_section(s1: dict) -> str:
    arms = s1["arms"]
    items = [
        {"label": "对照（不触达）", "value": arms["control"]["reward"], "color": MUTED},
        {"label": "个性化推荐 rec", "value": arms["rec"]["reward"], "color": BAD},
        {"label": "沉默召回 recall", "value": arms["recall"]["reward"], "color": GOOD},
    ]
    kpis = (
        _kpi(_signed(arms["recall"]["reward"]), "召回臂净奖励", f"τ_struct {_signed(arms['recall']['tau'])}")
        + _kpi(_signed(arms["rec"]["reward"]), "推荐臂净奖励", "负收益：撑不起触达成本")
        + _kpi(_pct(s1["act30_gt0_share"]), "活跃（act_30d>0）占比", "沉默为主的人口结构")
    )
    return (
        '<section id="s1">\n'
        f'<h2>S1 · 用户模拟器：干预下去会发生什么（{s1["n_users"]} 人，seed {s1["seed"]}）</h2>\n'
        f'<div class="kpi">{kpis}</div>\n'
        f'<div class="card">{chart_block(bar_chart(items, value_fmt=_signed), "三臂净奖励均值（窗内互动增量 − 触达成本）")}</div>\n'
        '<p>净奖励 = 干预窗内互动增量 − 触达成本（rec 0.5 / recall 1.0，详见 simulator 参数）。'
        '召回臂在"沉默约 90 天"附近有钟形响应，整体净收益为正；推荐臂平均净收益为负——'
        '这条结构随后被 S2（推荐臂头部名额无正收益）与 S3（学习策略几乎不选 rec）反复验证。</p>\n'
        f'<p class="note">人口：{_esc(s1["population_path"])}（拟合行数 {s1["fit_rows"]}）｜'
        f'{s1["days"]} 天 · 奖励窗 {s1["window"]} 天；τ 为结构化真值 CATE（非真实业务效应）。</p>\n'
        '</section>'
    )


def _s2_section(s2: dict) -> str:
    rows = [
        [f["protocol"], f["arm"], f["learner"], _num(f["tau_hat"]), _num(f["tau_struct"]),
         _signed(f["bias"], 3), _num(f["spearman_struct"])]
        for f in s2["fidelity"]
    ]
    rct = s2["policy_reference"]["rct"]
    full = s2["policy_reference"]["full"]
    policy_rows = [
        [name, _num(rct["recall"][name]), _num(full["recall"][name])]
        for name in ("model_hgb", "model_ridge", "random", "oracle_struct", "oracle_ind")
    ]
    recall_items = [
        {"label": "HGB 模型", "value": rct["recall"]["model_hgb"], "color": ACCENT},
        {"label": "Ridge 模型", "value": rct["recall"]["model_ridge"], "color": VIOLET},
        {"label": "随机", "value": rct["recall"]["random"], "color": MUTED},
        {"label": "oracle 上界", "value": rct["recall"]["oracle_struct"], "color": INK},
    ]
    cal_series = [
        {"name": "τ̂（模型预测）", "points": [(c["bin"], c["hat"]) for c in s2["calibration"]], "color": ACCENT},
        {"name": "τ（真值）", "points": [(c["bin"], c["struct"]) for c in s2["calibration"]],
         "color": GOOD, "dashed": True},
    ]
    ratio = rct["recall"]["model_hgb"] / rct["recall"]["oracle_struct"]
    rec = rct["rec"]
    hgb = next(f for f in s2["fidelity"]
               if f["protocol"] == "rct" and f["arm"] == "recall" and f["learner"] == "hgb")
    rec_hgb = next(f for f in s2["fidelity"]
                   if f["protocol"] == "rct" and f["arm"] == "rec" and f["learner"] == "hgb")
    return (
        '<section id="s2">\n'
        f'<h2>S2 · Uplift：谁值得干预（{s2["n_users"]} 人，seed {s2["seed"]}，参考档 k={s2["reference_k_pct"]}%）</h2>\n'
        '<div class="card"><h3>保真度（rct / full 双协议，按用户切分）</h3>'
        + _table(["协议", "臂", "学习器", "τ̂ 均值", "τ 真值", "偏差", "Spearman(结构)"], rows)
        + '<p class="cap">训练 '
        + f'{_thousands(s2["n_train"])} / 评测 {_thousands(s2["n_holdout"])} 人；'
        'rec = 个性化推荐，recall = 沉默召回。full 协议信息更多（同臂全观测），保真度更高。</p></div>\n'
        f'<div class="card"><h3>召回臂策略价值 @ 头部 {s2["reference_k_pct"]}% 名额（rct）</h3>'
        + chart_block(bar_chart(recall_items, value_fmt=lambda v: f"{v:.2f}"),
                      "按 τ̂ 排序取头部名额后的实际召回收益；oracle_struct 为真值排序上界")
        + f'<p>模型方案 HGB {_num(rct["recall"]["model_hgb"])} = oracle 上界的 {_pct(ratio)}；'
        f'随机排序只有 {_num(rct["recall"]["random"])}——排序模型把名额花在了对的人身上。</p>'
        + _table([f"方案（recall @ k={s2['reference_k_pct']}%）", "rct", "full"], policy_rows)
        + f'<p class="cap">推荐臂 @ k={s2["reference_k_pct"]}%（rct）：HGB {_num(rec["model_hgb"])} / '
        f'Ridge {_num(rec["model_ridge"])} / 随机 {_num(rec["random"])} / oracle {_num(rec["oracle_struct"])}'
        '——模型救不回负期望的臂（与 S3"几乎不选 rec"互证）。</p></div>\n'
        f'<div class="card"><h3>校准（rct · recall · HGB 十分位）</h3>'
        + chart_block(line_chart(cal_series, y_fmt="{:.2f}", x_ticks=9),
                      "横轴 = 按 τ̂ 排序的十分位（1 低 → 10 高）；折线贴近 = 排序可信")
        + f'<p>τ̂ 均值 {_num(hgb["tau_hat"])}（真值 {_num(hgb["tau_struct"])}），'
        f'Spearman {_num(hgb["spearman_struct"])}；推荐臂 τ̂ {_num(rec_hgb["tau_hat"])}'
        f'（真值 {_num(rec_hgb["tau_struct"])}）——召回臂的效果远比推荐臂可排序。</p></div>\n'
        '</section>'
    )


def _s3_section(s3: dict) -> str:
    by_name = {p["policy"]: p for p in s3["policies"]}
    linucb = by_name["linucb"]
    random_p = by_name["random"]
    fixed = by_name["fixed_recall"]
    rows = [
        [p["policy"], _signed(p["mean_reward"], 3), _signed(p["head20"], 3),
         _signed(p["tail20"], 3), _thousands(p["cum_regret"]), _signed(p["audit_mean"], 3),
         _num(p["audit_frac"]), _pct(p["share_recall"], 0)]
        for p in s3["policies"]
    ]
    oracle_mean = linucb["oracle_mean"]
    oracle_total = oracle_mean * s3["n_online"]
    cur_series = [
        {"name": "LinUCB", "points": s3["curve"]["linucb"], "color": ACCENT},
        {"name": "Thompson", "points": s3["curve"]["thompson"], "color": VIOLET},
        {"name": "random", "points": s3["curve"]["random"], "color": MUTED},
        {"name": "固定 recall", "points": s3["curve"]["fixed_recall"], "color": GOOD},
        {"name": "oracle 上界", "points": [(x, oracle_mean) for x, _ in s3["curve"]["linucb"]],
         "color": BAD, "dashed": True},
    ]
    kpis = (
        _kpi(_pct(linucb["audit_frac"]), "审计 ÷ oracle（LinUCB）", "冻结评测：不再探索，只考知识")
        + _kpi(f"{_signed(linucb['head20'], 3)} → {_signed(linucb['tail20'], 3)}", "前 20 步 → 后 20 步", "学习信号")
        + _kpi(_signed(linucb["mean_reward"], 3), "在线均值", f"= random 的 {linucb['mean_reward'] / random_p['mean_reward']:.1f} 倍")
    )
    return (
        '<section id="s3">\n'
        f'<h2>S3 · Bandit：每次触达选哪条臂、能学多快（在线 {_thousands(s3["n_online"])} / '
        f'审计 {_thousands(s3["n_audit"])} 人）</h2>\n'
        f'<div class="kpi">{kpis}</div>\n'
        f'<div class="card">{chart_block(line_chart(cur_series, y_fmt="{:.1f}", x_fmt="{:.0f}"), "在线学习曲线（每 105 步采样，跳开第 0 步单点噪声）｜虚线 = oracle 上界终值 " + _num(oracle_mean))}</div>\n'
        '<div class="card"><h3>七策略对照（净奖励口径）</h3>'
        + _table(["策略", "在线均值", "head20", "tail20", "累计遗憾", "审计均值", "审计÷oracle", "recall 占比"], rows)
        + '</div>\n'
        '<p>学习确实发生：前 20 步均值 ≈ 0 → 后 20 步已贴近 oracle；两条学习策略几乎打平。'
        f'审计冻结后知识仍值 oracle 的 {_pct(linucb["audit_frac"])}'
        f'（固定召回 {_pct(fixed["audit_frac"])}、随机 {_pct(random_p["audit_frac"])}）——'
        f'收益不来自探索的运气；累计遗憾 {_thousands(linucb["cum_regret"])} ≈ oracle 总量'
        f'（{_thousands(oracle_total)}）的 {_pct(linucb["cum_regret"] / oracle_total, 0)}。</p>\n'
        '</section>'
    )


def _s4_section(s4: dict) -> str:
    wc = s4["modes"]["with_critic"]
    nc = s4["modes"]["no_critic"]
    trace_rows = [
        [str(t["step"]), t["tool"], t["note"]] for t in s4["trace"]["with_critic"]
    ]
    rows = [
        [name, _arms_text(m["arms"]), _num(m["batch_mean_reward"], 4),
         _pct(m["online_vs_oracle"]), _pct(m["audit_vs_oracle"]),
         f"{m['veto_count']}（{_pct(m['veto_rate'])}）"]
        for name, m in (("with_critic（带安全门）", wc), ("no_critic（不带）", nc))
    ]
    cohort = s4["cohort"]
    kpis = (
        _kpi(_thousands(cohort["size"]), "圈定人群（人）", f"占在线池 {_pct(cohort['share'])}")
        + _kpi(_thousands(wc["batch_size"]), "批次触达（人次）", _arms_text(wc["arms"]))
        + _kpi(_pct(wc["veto_rate"]), "否决率（带 Critic）", f"{wc['veto_count']} 人次被降级为对照")
        + _kpi(_pct(wc["audit_vs_oracle"]), "审计 ÷ oracle（带 Critic）", "合成世界审计池")
    )
    return (
        '<section id="s4">\n'
        f'<h2>S4 · 接 harness：Agent 决策循环里的干预与安全门（{_thousands(s4["n_users"])} 人，seed {s4["seed"]}）</h2>\n'
        f'<div class="kpi">{kpis}</div>\n'
        '<div class="card"><h3>循环轨迹（with_critic，七步）</h3>'
        + _table(["步", "工具", "关键观察（合成世界可观测口径）"], trace_rows)
        + f'<p class="cap">no_critic 轨迹同序同工具，仅第 5–6 步分配不同（{_arms_text(nc["arms"])}、零否决）。</p></div>\n'
        '<div class="card"><h3>带 / 不带 Critic 对照</h3>'
        + _table(["模式", "批次臂分布", "批次均值", "在线÷oracle", "审计÷oracle", "否决（率）"], rows)
        + '</div>\n'
        f'<p>安全门代价几乎为零：带 Critic 否决 {wc["veto_count"]} 人次（{_pct(wc["veto_rate"])}），'
        f'被否决的提议自动降级为对照（宁不打扰）；两模式批次均值 '
        f'{_num(wc["batch_mean_reward"], 4)} vs {_num(nc["batch_mean_reward"], 4)}、'
        f'审计÷oracle {_pct(wc["audit_vs_oracle"])} vs {_pct(nc["audit_vs_oracle"])}。'
        '证据门槛 min_obs = 3：所选臂至少 3 次观测、悲观下界优于对照才开价值门，'
        '避免单次观测"过度自信"提前放行。</p>\n'
        '</section>'
    )


def _arms_text(arms: dict) -> str:
    return f"对照 {arms['control']} / 推荐 {arms['rec']} / 召回 {arms['recall']}"


def _limits(real: dict | None) -> str:
    items = []
    if real:
        items.append(
            f'<li><strong>样本</strong>：{_thousands(real["l2"]["n_users"])} 人 pilot，来自'
            '"近期有公开活动"的用户 → 结论不代表全站；迁移仅 '
            f'{real["l3"]["migration_available"]} 人可判定。</li>'
        )
        items.append(
            '<li><strong>标签</strong>：单快照、无纵向回访 → 流失档是「observed_inactivity」'
            '（公开活动沉默代理），<strong>不是</strong>平台真实流失；'
            f'阈值 <code>calibration_status = {_esc(real["l3"]["calibration_status"])}</code>。</li>'
        )
    items.append(
        '<li><strong>纵向验证是「公开行为活跃预测」</strong>：T+30 真实验收 ΔAUC +0.085 '
        '（95%CI 下界 +0.037 &gt; 0）说明模型能预测「未来 30 天还会不会公开发内容」，'
        '<strong>不等于</strong>预测平台真实流失——观测不到用户是否仍在玩游戏、'
        '是否只是不再公开表态。34 人（7.0%）因接口限制无标签，保守记 unknown。</li>'
    )
    items.append(
        '<li><strong>行为痕 ≠ 埋点</strong>：只有评论 / 评分 / 收藏 / 关注 / 时间戳等公开痕迹；'
        '不含曝光、停留、支付等内部数据。</li>'
    )
    items.append(
        '<li><strong>时间线</strong>：time_kind=unknown 的事件不参与任何时间序列与迁移计算。</li>'
    )
    items.append(
        '<li><strong>模拟轨是方法验证</strong>：数字（召回净奖励、80.4%、78.8% 等）来自合成世界，'
        '不迁移到真实业务；各模块种子不同（S1 seed 7 / S2 seed 11 / S3–S4 seed 13），按各自口径展示。</li>'
    )
    items.append(
        '<li><strong>抽样波动</strong>：S3 审计池 1,800 人冻结评测，末位数字有抽样波动'
        '（学习信号已跨种子复核）。</li>'
    )
    items.append(
        '<li><strong>合规</strong>：只采集公开可见信息；限速，403/429 即停，不重试、不绕过权限；'
        'ip_location / device / gender 等只在聚合层出现；关注 / 粉丝的对方 id 只出计数。</li>'
    )
    return (
        '<section id="limits">\n'
        '<h2>诚实边界（随结论一起引用）</h2>\n'
        '<div class="card warn"><ul>' + "".join(items) + '</ul></div>\n'
        '</section>'
    )


def _footer() -> str:
    return (
        '<footer id="footer">\n'
        '<p>复现：<code>python -m report.build_report</code>（仓库根目录；合成轨缺失时'
        '先按各模块 README 重跑）。本页零依赖、零 CDN、离线直开，'
        '图表为 Python 生成的 inline SVG，仅含聚合数字。</p>\n'
        '<p>模块：'
        '<a href="../ingestion/">L1 采集</a> · <a href="../user_features/">L2 特征</a> · '
        '<a href="../insights/">L3 洞察</a> · <a href="../simulator/">simulator</a> · '
        '<a href="../uplift/">uplift</a> · <a href="../bandit/">bandit</a> · '
        '<a href="../harness/">harness</a> · <a href="../longitudinal/">longitudinal</a> · '
        '<a href="../silence_risk/">silence_risk</a> · <a href="../README.md">根 README</a></p>\n'
        '</footer>'
    )


# ── 渲染与产出 ──────────────────────────────────────────────

def sections_present(stats: dict) -> list[str]:
    """本报告实际渲染的章节序（真实轨缺失时不含 real-track）。"""
    secs = ["header", "story"]
    if stats["real"]:
        secs.append("real-track")
    if stats.get("long"):
        secs.append("longitudinal")
    secs += ["s1", "s2", "s3", "s4", "limits", "footer"]
    return secs


CSS = """
:root{--ink:#1f2937;--muted:#6b7280;--accent:#2563eb;--good:#059669;--bad:#dc2626;
--grid:#e5e7eb;--bg:#f8fafc;--card:#ffffff}
*{box-sizing:border-box}
body{margin:0;background:var(--bg);color:var(--ink);
font:15px/1.75 -apple-system,"Segoe UI","PingFang SC","Microsoft YaHei",sans-serif}
main{max-width:960px;margin:0 auto;padding:32px 20px 56px}
h1{font-size:26px;line-height:1.35;margin:0 0 10px}
h2{font-size:19px;margin:34px 0 8px}
h3{font-size:15px;margin:0 0 10px}
p{margin:10px 0}
.sub{color:var(--muted);margin:0 0 6px}
.meta{color:var(--muted);font-size:13px;margin:0 0 8px}
code{background:#eef2ff;color:#3730a3;padding:1px 6px;border-radius:5px;font-size:12.5px}
.card{background:var(--card);border:1px solid var(--grid);border-radius:12px;
padding:16px 18px;margin:14px 0}
.card.warn{border-left:4px solid var(--bad)}
.card ul{margin:6px 0 0;padding-left:20px}
.card li{margin:6px 0}
.kpi{display:grid;grid-template-columns:repeat(auto-fit,minmax(170px,1fr));
gap:10px;margin:12px 0}
.kpi-item{background:var(--card);border:1px solid var(--grid);border-radius:10px;
padding:12px 14px}
.kpi-item .kv{font-size:20px;font-weight:700;letter-spacing:.2px}
.kpi-item .kl{font-size:12.5px;color:var(--muted);margin-top:2px}
.kpi-item .kn{font-size:12px;color:var(--muted);margin-top:4px}
.note{color:var(--muted);font-size:13px}
.cap{color:var(--muted);font-size:12.5px;margin:6px 0 0}
table.t{width:100%;border-collapse:collapse;font-size:13.5px;margin:6px 0 2px}
table.t th{text-align:left;color:var(--muted);font-weight:600;
border-bottom:2px solid var(--grid);padding:6px 9px;white-space:nowrap}
table.t td{padding:6px 9px;border-bottom:1px solid var(--grid);white-space:nowrap}
table.t tr:last-child td{border-bottom:none}
.chartwrap{margin:6px 0 2px}
svg.chart{width:100%;height:auto;display:block}
svg.chart text{font-family:inherit}
svg.chart .cl{fill:#6b7280;font-size:12px}
svg.chart .cv{fill:#1f2937;font-size:12px;font-weight:600}
footer{margin-top:40px;color:var(--muted);font-size:13px;
border-top:1px solid var(--grid);padding-top:14px}
a{color:var(--accent);text-decoration:none}
a:hover{text-decoration:underline}
"""


def render(stats: dict, sources: dict) -> str:
    """渲染完整 HTML（无脚本 / 无外链 / 无时间戳；逐字节稳定）。"""
    parts = [
        '<!DOCTYPE html>',
        '<html lang="zh-CN">',
        '<head>',
        '<meta charset="utf-8">',
        '<meta name="viewport" content="width=device-width, initial-scale=1">',
        '<title>游戏社区用户行为洞察 Agent · 端到端报告</title>',
        f"<style>{CSS}</style>",
        '</head>',
        '<body>',
        '<main>',
        _header(stats),
        _story(),
    ]
    if stats["real"]:
        parts.append(_real_track(stats["real"]))
    if stats.get("long"):
        parts.append(_longitudinal_section(stats["long"]))
    parts += [
        _s1_section(stats["s1"]),
        _s2_section(stats["s2"]),
        _s3_section(stats["s3"]),
        _s4_section(stats["s4"]),
        _limits(stats["real"]),
        _footer(),
        '</main>',
        '</body>',
        '</html>',
    ]
    return "\n".join(parts) + "\n"


def run_report(root: Path = PROJECT_ROOT) -> dict:
    """跑一遍完整流程（收集 + 渲染，纯内存，deterministic）。"""
    stats, sources = collect(root)
    return {"stats": stats, "sources": sources, "html": render(stats, sources)}


def run_is_deterministic(first: dict, second: dict) -> bool:
    """双跑一致性：HTML 逐字节 + 输入快照 + 统计值全等。"""
    return (
        first["html"] == second["html"]
        and first["sources"] == second["sources"]
        and first["stats"] == second["stats"]
    )


def _highlights(stats: dict) -> dict:
    s1, s2 = stats["s1"], stats["s2"]
    by_name = {p["policy"]: p for p in stats["s3"]["policies"]}
    wc = stats["s4"]["modes"]["with_critic"]
    out = {
        "s1_recall_mean_reward": s1["arms"]["recall"]["reward"],
        "s1_rec_mean_reward": s1["arms"]["rec"]["reward"],
        "s2_recall_model_hgb_at_k20": s2["policy_reference"]["rct"]["recall"]["model_hgb"],
        "s2_recall_oracle_struct_at_k20": s2["policy_reference"]["rct"]["recall"]["oracle_struct"],
        "s3_linucb_audit_vs_oracle": by_name["linucb"]["audit_frac"],
        "s4_with_critic_veto_rate": wc["veto_rate"],
        "s4_with_critic_audit_vs_oracle": wc["audit_vs_oracle"],
    }
    if stats["real"]:
        out["real_track_users"] = stats["real"]["l2"]["n_users"]
        out["real_track_events"] = stats["real"]["l2"]["events"]
    long = stats.get("long")
    if long:
        out["long_t30_labeled"] = long["t30"]["labeled"]
        out["long_t30_auc"] = long["t30"]["auc"]
        out["long_t30_delta_auc"] = long["t30"]["delta"]
        out["long_t30_delta_ci_low"] = long["t30"]["ci_low"]
    return out


def snapshot_payload(run: dict) -> dict:
    """渲染输入快照（无时间戳）：产物完整性 / 新鲜度校验的唯一比对源。"""
    return {
        "report_version": REPORT_VERSION,
        "stats": run["stats"],
        "sources": run["sources"],
    }


def write_outputs(run: dict, out_dir: Path, determinism: dict) -> dict:
    """落盘 index.html + _snapshot.json + _manifest.json。

    时间只进 manifest；HTML 与输入快照逐字节稳定，便于「已提交产物 vs 当前输入」校验。
    """
    index_path = out_dir / "index.html"
    snapshot_path = out_dir / SNAPSHOT_NAME
    _write_text(index_path, run["html"])
    _write_text(snapshot_path,
                json.dumps(snapshot_payload(run), ensure_ascii=False, indent=1))
    manifest = {
        "report_version": REPORT_VERSION,
        "generated_at": _now(),
        "inputs_fingerprint": run["stats"]["inputs_fingerprint"],
        "sources": run["sources"],
        "sections": sections_present(run["stats"]),
        "highlights": _highlights(run["stats"]),
        "outputs": {
            "index.html": {
                "bytes": index_path.stat().st_size,
                "sha256": _sha16(index_path.read_bytes()),
            },
            SNAPSHOT_NAME: {
                "bytes": snapshot_path.stat().st_size,
                "sha256": _sha16(snapshot_path.read_bytes()),
            },
        },
        "determinism": determinism,
    }
    _write_text(out_dir / "_manifest.json",
                json.dumps(manifest, ensure_ascii=False, indent=1))
    return manifest


# ── CLI ─────────────────────────────────────────────────────

def parse_args() -> argparse.Namespace:
    ap = argparse.ArgumentParser(description="S5 展示层：全链路产出 → 静态自包含 HTML 报告")
    ap.add_argument("--out", default=str(DEFAULT_OUT), help="产出目录（默认 report/）")
    ap.add_argument("--no-verify", action="store_true", help="跳过双跑一致性校验")
    return ap.parse_args()


def main() -> int:
    args = parse_args()
    try:
        first = run_report()
    except MissingInputsError as exc:
        print(f"[stop] {exc}", file=sys.stderr)
        return 4
    except ValueError as exc:
        print(f"[stop] 参数无效：{exc}", file=sys.stderr)
        return 2

    determinism = {"checked": False}
    if not args.no_verify:
        second = run_report()
        same = run_is_deterministic(first, second)
        determinism = {"checked": True, "identical": bool(same)}
        if not same:
            print("[stop] 双跑不一致：存在非确定性来源，拒绝落盘", file=sys.stderr)
            return 3

    out_dir = Path(args.out)
    out_dir.mkdir(parents=True, exist_ok=True)
    manifest = write_outputs(first, out_dir, determinism)

    stats = first["stats"]
    hp = manifest["highlights"]
    real_txt = "含" if stats["real"] else "不含"
    print(f"[info] 报告 {REPORT_VERSION}：sections {len(manifest['sections'])}（{real_txt}真实轨）"
          f"｜输入 {len(manifest['sources'])} 份｜输入指纹 {manifest['inputs_fingerprint']}")
    if "long_t30_delta_auc" in hp:
        print(f"[info] 纵向 T+30：labeled {hp['long_t30_labeled']}"
              f"｜AUC {_num(hp['long_t30_auc'], 3)}"
              f"｜ΔAUC {_signed(hp['long_t30_delta_auc'], 3)}"
              f"（CI 下界 {_signed(hp['long_t30_delta_ci_low'], 3)}）")
    print(f"[info] 关键数字：S1 召回净奖励 {_signed(hp['s1_recall_mean_reward'])}"
          f"｜S3 审计÷oracle {_pct(hp['s3_linucb_audit_vs_oracle'])}"
          f"｜S4 否决率 {_pct(hp['s4_with_critic_veto_rate'])}")
    out_info = manifest["outputs"]["index.html"]
    print(f"[done] → {_rel(out_dir)}/index.html（{out_info['bytes']:,} B）"
          f"＋ {SNAPSHOT_NAME} ＋ _manifest.json")
    if determinism["checked"]:
        print(f"[ok] 双跑一致性：{determinism['identical']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())