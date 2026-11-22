"""结果回填：把「重新观察到的公开事件」变成多时间窗标签。

标签定义：y_h = 1{ (as_of, as_of+h] 内没有任何 exact 公开事件 }。
- 事件时间用 `event_ts`，不是采集时间 `observed_at`；
- 观察窗未到 / 没观察到 / 覆盖不足 / 采集失败 → unknown，绝不强行记 0；
- 覆盖完整且窗内无事件 → y=1（公开沉默），否则 y=0（公开活跃）。
"""
from __future__ import annotations

from pathlib import Path

from .common import DAY, parse_ts

OUTCOME_COLUMNS = (
    "batch_id", "uid_hash", "as_of_ts", "horizon_days", "window_end_ts",
    "status", "reason", "label", "n_events", "first_event_ts",
    "coverage_status", "coverage_observed_at", "score", "score_kind",
    "baseline_score", "baseline_score_kind", "model_version",
)


def _select_coverage(records: list[dict], as_of: int, window_end: int):
    """优先选完整覆盖该窗口且确实观察到窗尾的 ok 记录。"""
    candidates = [
        r for r in records
        if int(r.get("window_start", 0)) <= as_of and int(r.get("window_end", 0)) >= window_end
    ]
    ok = [r for r in candidates if r.get("status") == "ok" and int(r.get("observed_at", 0)) >= window_end]
    if ok:
        return min(ok, key=lambda r: int(r["observed_at"]))
    incomplete = [r for r in candidates if r.get("status") == "incomplete"]
    if incomplete:
        return max(incomplete, key=lambda r: int(r["observed_at"]))
    error = [r for r in candidates if r.get("status") == "error"]
    if error:
        return max(error, key=lambda r: int(r["observed_at"]))
    return None


def build_outcomes(
    cohort: dict,
    events: list[dict],
    coverage: list[dict],
    *,
    horizon_days: int | None = None,
    evaluation_ts: int | None = None,
    out: Path | str | None = None,
) -> list[dict]:
    by_uid: dict[str, list[dict]] = {}
    for ev in events:
        by_uid.setdefault(str(ev["uid_hash"]), []).append(ev)
    cov_by_uid: dict[str, list[dict]] = {}
    for cov in coverage:
        cov_by_uid.setdefault(str(cov["uid_hash"]), []).append(cov)

    if evaluation_ts is None:
        stamps = [parse_ts(c.get("observed_at")) for c in coverage]
        stamps += [parse_ts(e.get("observed_at")) for e in events]
        stamps = [s for s in stamps if s is not None]
        if not stamps:
            raise ValueError("缺少 coverage / events，无法确定 evaluation_ts")
        evaluation_ts = max(stamps)
    evaluation_ts = int(evaluation_ts)

    rows: list[dict] = []
    for user in cohort["users"]:
        h = int(horizon_days or user["horizon_days"])
        as_of = int(user["as_of_ts"])
        end = as_of + h * DAY
        base = {
            "batch_id": cohort.get("batch_id"),
            "uid_hash": user["uid_hash"],
            "as_of_ts": as_of,
            "horizon_days": h,
            "window_end_ts": end,
            "score": user.get("score"),
            "score_kind": user.get("score_kind"),
            "baseline_score": user.get("baseline_score"),
            "baseline_score_kind": user.get("baseline_score_kind"),
            "model_version": user.get("model_version"),
        }

        if evaluation_ts < end:
            rows.append({**base, "status": "immature", "reason": "window_not_elapsed",
                         "label": None, "n_events": 0, "first_event_ts": None,
                         "coverage_status": None, "coverage_observed_at": None})
            continue

        cov = _select_coverage(cov_by_uid.get(user["uid_hash"], []), as_of, end)
        if cov is None:
            rows.append({**base, "status": "unknown", "reason": "no_observation",
                         "label": None, "n_events": 0, "first_event_ts": None,
                         "coverage_status": None, "coverage_observed_at": None})
            continue
        if cov.get("status") != "ok" or int(cov.get("observed_at", 0)) < end:
            reason = "fetch_error" if cov.get("status") == "error" else "incomplete"
            rows.append({**base, "status": "unknown", "reason": reason,
                         "label": None, "n_events": 0, "first_event_ts": None,
                         "coverage_status": cov.get("status"),
                         "coverage_observed_at": int(cov.get("observed_at", 0))})
            continue

        in_window = [
            e for e in by_uid.get(user["uid_hash"], [])
            if as_of < int(e["event_ts"]) <= end
        ]
        in_window.sort(key=lambda e: int(e["event_ts"]))
        label = 1 if not in_window else 0
        rows.append({
            **base,
            "status": "labeled",
            "reason": "",
            "label": label,
            "n_events": len(in_window),
            "first_event_ts": int(in_window[0]["event_ts"]) if in_window else None,
            "coverage_status": cov.get("status"),
            "coverage_observed_at": int(cov.get("observed_at", 0)),
        })

    if out is not None:
        import pandas as pd
        path = Path(out)
        path.parent.mkdir(parents=True, exist_ok=True)
        pd.DataFrame(rows, columns=list(OUTCOME_COLUMNS)).to_csv(path, index=False)
    return rows


def load_outcomes(path: Path | str) -> list[dict]:
    import pandas as pd
    df = pd.read_csv(path)
    return df.to_dict("records")


__all__ = ["OUTCOME_COLUMNS", "build_outcomes", "load_outcomes"]
