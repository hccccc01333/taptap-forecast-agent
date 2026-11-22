"""纵向评测：AUC / Brier / 校准 / Precision@K / Lift / Coverage / Drift。

只看真实回填的 labeled 样本；unknown 与 immature 只计入 coverage，
不进入任何准确率分母——否则「没观察到」会被误当成「没活动」。
"""
from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import pandas as pd

from silence_risk.evaluate import (
    calibration_table, cluster_bootstrap_auc_diff, metrics as base_metrics,
    precision_at_top, roc_auc,
)
from . import LONGITUDINAL_VERSION
from .common import write_json


def _safe_auc(y, score) -> float | None:
    try:
        return float(roc_auc(y, score))
    except ValueError:
        return None


def _coverage_counts(rows: list[dict]) -> dict:
    counts = {"labeled": 0, "immature": 0, "unknown": 0}
    reasons: dict[str, int] = {}
    for r in rows:
        status = r.get("status")
        counts[status] = counts.get(status, 0) + 1
        if status == "unknown":
            reasons[str(r.get("reason") or "unknown")] = reasons.get(str(r.get("reason") or "unknown"), 0) + 1
    total = len(rows)
    return {
        "n_cohort": total,
        "n_labeled": counts.get("labeled", 0),
        "n_immature": counts.get("immature", 0),
        "n_unknown": counts.get("unknown", 0),
        "labeled_rate": (counts.get("labeled", 0) / total) if total else 0.0,
        "unknown_reasons": dict(sorted(reasons.items())),
    }


def evaluate_longitudinal(
    outcomes: list[dict] | pd.DataFrame,
    *,
    top_fracs: tuple[float, ...] = (0.1, 0.2),
    n_boot: int = 1000,
    seed: int = 7,
    out_dir: Path | str | None = None,
) -> dict:
    df = outcomes.copy() if isinstance(outcomes, pd.DataFrame) else pd.DataFrame(outcomes)
    if df.empty:
        raise ValueError("outcomes 为空")
    coverage = _coverage_counts(df.to_dict("records"))
    labeled = df[df["status"] == "labeled"].copy()
    labeled["label"] = labeled["label"].astype(int)

    result: dict = {
        "longitudinal_version": LONGITUDINAL_VERSION,
        "coverage": coverage,
        "model": None,
        "baseline": None,
        "delta_auc": None,
        "precision_lift": [],
        "calibration": None,
        "by_batch": [],
        "notes": [],
    }
    if len(labeled) < 2 or labeled["label"].nunique() < 2:
        result["notes"].append("labeled 样本不足两类，跳过 AUC / Brier / 校准")
        if out_dir is not None:
            _write(result, None, out_dir)
        return result

    y = labeled["label"].to_numpy(dtype=int)
    score = labeled["score"].astype(float).to_numpy()
    probabilistic = bool(labeled["score_kind"].dropna().eq("probability").all())
    result["model"] = base_metrics(y, score, probabilistic=probabilistic, top_frac=top_fracs[0])

    for frac in top_fracs:
        p = float(precision_at_top(y, score, frac))
        pos_rate = float(y.mean())
        result["precision_lift"].append({
            "top_frac": float(frac),
            "precision_top": p,
            "lift": (p / pos_rate) if pos_rate else None,
        })

    if probabilistic:
        cal = calibration_table(y, score, bins=10)
        result["calibration"] = cal.to_dict("records")
        if out_dir is not None:
            path = Path(out_dir) / "calibration.csv"
            path.parent.mkdir(parents=True, exist_ok=True)
            cal.to_csv(path, index=False)

    baseline = labeled["baseline_score"].astype(float)
    if baseline.notna().all():
        result["baseline"] = base_metrics(y, baseline.to_numpy(), probabilistic=False, top_frac=top_fracs[0])
        groups = labeled["uid_hash"].astype(str).to_numpy()
        try:
            result["delta_auc"] = cluster_bootstrap_auc_diff(
                y, score, baseline.to_numpy(), groups, n_boot=n_boot, seed=seed,
            )
        except ValueError as exc:
            result["notes"].append(f"ΔAUC bootstrap 跳过：{exc}")
    else:
        result["notes"].append("baseline_score 不全，跳过基线对照")

    for batch, g in labeled.groupby("batch_id", sort=True):
        gy = g["label"].to_numpy(dtype=int)
        gs = g["score"].astype(float).to_numpy()
        result["by_batch"].append({
            "batch_id": str(batch),
            "n": int(len(g)),
            "pos_rate": float(gy.mean()),
            "roc_auc": _safe_auc(gy, gs),
        })
    if len(result["by_batch"]) >= 2:
        aucs = [b["roc_auc"] for b in result["by_batch"] if b["roc_auc"] is not None]
        rates = [b["pos_rate"] for b in result["by_batch"]]
        result["drift"] = {
            "auc_range": (max(aucs) - min(aucs)) if len(aucs) >= 2 else None,
            "pos_rate_range": max(rates) - min(rates),
        }

    if out_dir is not None:
        _write(result, result.get("calibration"), out_dir, already_written_cal=True)
    return result


def _write(result: dict, calibration, out_dir: Path | str, *, already_written_cal: bool = False) -> None:
    path = Path(out_dir)
    path.mkdir(parents=True, exist_ok=True)
    if calibration is not None and not already_written_cal:
        cal = pd.DataFrame(calibration)
        cal.to_csv(path / "calibration.csv", index=False)
    write_json(path / "metrics.json", result)


def format_summary(result: dict) -> str:
    cov = result["coverage"]
    lines = [
        f"cohort={cov['n_cohort']} labeled={cov['n_labeled']} ({cov['labeled_rate']:.1%}) "
        f"immature={cov['n_immature']} unknown={cov['n_unknown']}",
    ]
    if cov.get("unknown_reasons"):
        lines.append("unknown 原因：" + json.dumps(cov["unknown_reasons"], ensure_ascii=False, sort_keys=True))
    if result.get("model"):
        m = result["model"]
        lines.append(
            f"model AUC={m['roc_auc']:.3f} PR-AUC={m['pr_auc']:.3f} "
            f"P@{m['top_frac']:.0%}={m['precision_top']:.3f} "
            f"Brier={m['brier'] if m['brier'] is not None else 'n/a'}"
        )
    if result.get("baseline"):
        b = result["baseline"]
        lines.append(f"baseline AUC={b['roc_auc']:.3f} PR-AUC={b['pr_auc']:.3f}")
    if result.get("delta_auc"):
        d = result["delta_auc"]
        lines.append(
            f"ΔAUC={d['delta']:+.3f} 95%CI=[{d['ci_low']:+.3f}, {d['ci_high']:+.3f}] "
            f"P(>0)={d['frac_positive']:.2f}"
        )
    for item in result.get("precision_lift", []):
        lift = item["lift"]
        lines.append(f"P@{item['top_frac']:.0%}={item['precision_top']:.3f} lift={lift:.2f}" if lift is not None else "")
    return "\n".join(line for line in lines if line)


__all__ = ["evaluate_longitudinal", "format_summary"]
