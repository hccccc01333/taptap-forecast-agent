"""T0 冻结：把预测、模型版本与证据固化成不可回改的 cohort。

冻结后的新增信息只能用于结果验证，不能悄悄修改原预测。
"""
from __future__ import annotations

from pathlib import Path

import pandas as pd

from .common import (
    fingerprint, load_jsonl, parse_ts, read_json, write_json, day_key,
)
from . import LONGITUDINAL_VERSION, PRIMARY_HORIZON

COHORT_COLUMNS = (
    "uid_hash", "as_of_ts", "horizon_days", "score", "score_kind",
    "baseline_score", "baseline_score_kind", "model_version", "evidence",
)
SCORE_KINDS = ("probability", "risk_score")


def _to_row(raw: dict, *, t0_ts: int, horizon_days: int) -> dict:
    uid = str(raw.get("uid_hash") or "").strip()
    if not uid:
        raise ValueError("cohort 记录缺少 uid_hash")
    as_of = parse_ts(raw.get("as_of_ts", t0_ts))
    if as_of is None:
        raise ValueError(f"{uid}: 缺少 as_of_ts")
    h = int(raw.get("horizon_days", horizon_days))
    if h != horizon_days:
        raise ValueError(f"{uid}: horizon_days={h} 与本次冻结 {horizon_days} 不一致")
    try:
        score = float(raw["score"])
    except (KeyError, TypeError, ValueError) as exc:
        raise ValueError(f"{uid}: score 必须是数值") from exc
    if score != score or not (-1e18 < score < 1e18):
        raise ValueError(f"{uid}: score 非有限值")
    kind = str(raw.get("score_kind") or "probability")
    if kind not in SCORE_KINDS:
        raise ValueError(f"{uid}: score_kind 必须是 {SCORE_KINDS}，当前 {kind!r}")
    if kind == "probability" and not 0.0 <= score <= 1.0:
        raise ValueError(f"{uid}: 概率分数必须在 [0,1]，当前 {score}")
    baseline = raw.get("baseline_score")
    baseline = None if baseline in (None, "") else float(baseline)
    baseline_kind = str(raw.get("baseline_score_kind") or ("risk_score" if baseline is not None else ""))
    if baseline is not None and baseline_kind not in SCORE_KINDS:
        raise ValueError(f"{uid}: baseline_score_kind 非法：{baseline_kind!r}")
    model_version = str(raw.get("model_version") or "").strip()
    if not model_version:
        raise ValueError(f"{uid}: 缺少 model_version")
    evidence = raw.get("evidence") or {}
    if not isinstance(evidence, dict):
        raise ValueError(f"{uid}: evidence 必须是对象")
    return {
        "uid_hash": uid,
        "as_of_ts": int(as_of),
        "horizon_days": h,
        "score": round(score, 6),
        "score_kind": kind,
        "baseline_score": None if baseline is None else round(baseline, 6),
        "baseline_score_kind": baseline_kind,
        "model_version": model_version,
        "evidence": evidence,
    }


def freeze_cohort(
    rows: list[dict],
    *,
    t0_ts: int,
    horizon_days: int = PRIMARY_HORIZON,
    batch_id: str | None = None,
    source: str = "unknown",
    out: Path | str | None = None,
) -> dict:
    """冻结 cohort；同一 uid 只能出现一次，同参同输入逐字节一致。"""
    if horizon_days <= 0:
        raise ValueError(f"horizon_days 必须为正（当前 {horizon_days}）")
    t0 = parse_ts(t0_ts)
    if t0 is None:
        raise ValueError("t0_ts 缺失")
    users = [_to_row(r, t0_ts=t0, horizon_days=int(horizon_days)) for r in rows]
    seen: set[str] = set()
    for row in users:
        if row["uid_hash"] in seen:
            raise ValueError(f"cohort 出现重复 uid_hash：{row['uid_hash']}")
        seen.add(row["uid_hash"])
    users.sort(key=lambda r: r["uid_hash"])
    if not users:
        raise ValueError("cohort 为空：没有可用预测行")
    batch = batch_id or day_key(t0)
    fp = fingerprint(users)
    cohort = {
        "longitudinal_version": LONGITUDINAL_VERSION,
        "batch_id": batch,
        "t0_ts": int(t0),
        "horizon_days": int(horizon_days),
        "source": source,
        "n_users": len(users),
        "fingerprint": fp,
        "users": users,
    }
    if out is not None:
        write_json(out, cohort)
    return cohort


def load_cohort(path: Path | str) -> dict:
    cohort = read_json(path)
    if cohort.get("longitudinal_version") != LONGITUDINAL_VERSION:
        raise ValueError(f"cohort 版本不支持：{cohort.get('longitudinal_version')!r}")
    users = cohort.get("users") or []
    if len(users) != cohort.get("n_users"):
        raise ValueError("cohort n_users 与 users 长度不一致")
    if fingerprint(users) != cohort.get("fingerprint"):
        raise ValueError("cohort 指纹不匹配：文件可能被手工改过")
    return cohort


def cohort_from_predictions(
    path: Path | str,
    *,
    t0_ts: int,
    horizon_days: int = PRIMARY_HORIZON,
    source: str = "predictions",
) -> list[dict]:
    """通用 predictions 输入：CSV 或 JSONL，字段见 COHORT_COLUMNS。"""
    path = Path(path)
    if not path.exists():
        raise ValueError(f"predictions 不存在：{path}")
    if path.suffix.lower() == ".jsonl":
        rows = load_jsonl(path)
    else:
        rows = pd.read_csv(path).to_dict("records")
    return [dict(r, horizon_days=r.get("horizon_days", horizon_days)) for r in rows]


def cohort_from_silence_predictions(
    path: Path | str,
    *,
    t0_ts: int,
    protocol: str = "time_extrap",
    score_field: str = "score_logreg",
    baseline_field: str = "score_heuristic",
    horizon_days: int = PRIMARY_HORIZON,
) -> tuple[list[dict], dict]:
    """离线回放用：每个用户取 ≤T0 的最近一个锚点预测（不篡改分数）。"""
    path = Path(path)
    if not path.exists():
        raise ValueError(f"silence_predictions 不存在：{path}")
    df = pd.read_csv(path)
    required = {"protocol", "uid_hash", "anchor_ts", score_field}
    missing = required - set(df.columns)
    if missing:
        raise ValueError(f"silence_predictions 缺列：{sorted(missing)}")
    df = df[df["protocol"] == protocol].copy()
    if "split" in df.columns and (df["split"] == "test").any():
        df = df[df["split"] == "test"].copy()
    df = df[df["anchor_ts"] <= int(t0_ts)].copy()
    if df.empty:
        raise ValueError(f"T0={t0_ts} 之前没有 {protocol} 预测行")
    df = df.sort_values(["uid_hash", "anchor_ts"]).groupby("uid_hash", as_index=False).tail(1)
    rows: list[dict] = []
    for r in df.to_dict("records"):
        score = r.get(score_field)
        if pd.isna(score):
            continue
        baseline = r.get(baseline_field) if baseline_field in df.columns else None
        rows.append({
            "uid_hash": r["uid_hash"],
            "as_of_ts": int(r["anchor_ts"]),
            "horizon_days": int(horizon_days),
            "score": float(score),
            "score_kind": "probability",
            "baseline_score": None if pd.isna(baseline) else float(baseline),
            "baseline_score_kind": "risk_score",
            "model_version": f"silence_logreg_h{horizon_days}_{protocol}",
            "evidence": {
                "source": "silence_predictions.csv",
                "protocol": protocol,
                "split": r.get("split"),
                "anchor_ts": int(r["anchor_ts"]),
            },
        })
    meta = {"path": str(path), "protocol": protocol, "score_field": score_field,
            "baseline_field": baseline_field, "horizon_days": int(horizon_days)}
    return rows, meta


def cohort_from_facts(
    path: Path | str,
    *,
    t0_ts: int,
    horizon_days: int = PRIMARY_HORIZON,
    score_field: str = "churn.risk_score",
) -> tuple[list[dict], dict]:
    """L3 facts 适配：churn_risk 作为风险分（未校准，非概率）。"""
    rows_in = load_jsonl(path)
    rows: list[dict] = []
    for r in rows_in:
        if not (r.get("quality") or {}).get("usable", False):
            continue
        node = r
        for key in score_field.split("."):
            node = (node or {}).get(key)
        if node is None:
            continue
        recency = ((r.get("activity") or {}).get("sub") or {}).get("recency")
        rows.append({
            "uid_hash": r.get("uid_hash"),
            "as_of_ts": parse_ts(r.get("as_of")) or int(t0_ts),
            "horizon_days": int(horizon_days),
            "score": float(node),
            "score_kind": "risk_score",
            "baseline_score": None if recency is None else float(1.0 - float(recency)),
            "baseline_score_kind": "risk_score",
            "model_version": "l3_churn_heuristic_v0",
            "evidence": {"source": "user_insights/facts.jsonl", "facts_version": r.get("facts_version")},
        })
    meta = {"path": str(path), "score_field": score_field, "horizon_days": int(horizon_days)}
    return rows, meta


def cohort_from_artifact(
    predictor,
    records: list[dict],
    uids: list[str],
    *,
    as_of_ts: int,
    horizon_days: int = PRIMARY_HORIZON,
    model_version: str | None = None,
) -> tuple[list[dict], dict]:
    """用已冻结的 silence 工件在 T0 打分（不适用用户显式排除）。"""
    scored = predictor.score_records(records, as_of_ts=int(as_of_ts), uids=list(uids))
    rows: list[dict] = []
    excluded: dict[str, int] = {}
    for r in scored.to_dict("records"):
        if not r.get("applicable") or r.get("score") is None:
            reason = str(r.get("reason") or "unknown")
            excluded[reason] = excluded.get(reason, 0) + 1
            continue
        rows.append({
            "uid_hash": r["uid_hash"],
            "as_of_ts": int(as_of_ts),
            "horizon_days": int(horizon_days),
            "score": float(r["score"]),
            "score_kind": "probability",
            "baseline_score": None if r.get("gap_days") is None else float(r["gap_days"]),
            "baseline_score_kind": "risk_score",
            "model_version": model_version or f"silence_artifact_h{horizon_days}",
            "evidence": {
                "source": "silence_risk/artifact",
                "n_pre": int(r.get("n_pre") or 0),
                "gap_days": r.get("gap_days"),
            },
        })
    meta = {"as_of_ts": int(as_of_ts), "horizon_days": int(horizon_days),
            "artifact_meta": dict(getattr(predictor, "meta", {}) or {}),
            "applicability": {"n_scored": int(len(scored)), "n_applicable": len(rows),
                              "excluded": excluded}}
    return rows, meta


__all__ = [
    "COHORT_COLUMNS", "SCORE_KINDS", "freeze_cohort", "load_cohort",
    "cohort_from_predictions", "cohort_from_silence_predictions",
    "cohort_from_facts", "cohort_from_artifact",
]
