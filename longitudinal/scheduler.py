"""观察计划：T0 + 7/15/30/60 天的确定性排期。

调度器只排期，不抓取；Agent 不决定重新抓谁，避免时间窗漂移与范围失控。
"""
from __future__ import annotations

import time

from .common import DAY, to_iso
from . import HORIZONS, LONGITUDINAL_VERSION, PRIMARY_HORIZON


def build_schedule(
    cohort: dict,
    *,
    horizons: tuple[int, ...] = HORIZONS,
    now_ts: int | None = None,
    grace_days: int = 3,
) -> dict:
    t0 = int(cohort["t0_ts"])
    now = int(now_ts if now_ts is not None else time.time())
    items: list[dict] = []
    for h in horizons:
        h = int(h)
        if h <= 0:
            raise ValueError(f"horizon 必须为正（当前 {h}）")
        window_end = t0 + h * DAY
        if now < window_end:
            status = "pending"
        elif now <= window_end + grace_days * DAY:
            status = "due"
        else:
            status = "overdue"
        items.append({
            "horizon_days": h,
            "window_start_ts": t0,
            "window_end_ts": window_end,
            "due_at": to_iso(window_end),
            "grace_days": int(grace_days),
            "status": status,
            "primary": h == PRIMARY_HORIZON,
            "scored": h == PRIMARY_HORIZON,  # P0：只有 30 天参与评分
        })
    return {
        "longitudinal_version": LONGITUDINAL_VERSION,
        "batch_id": cohort.get("batch_id"),
        "t0_ts": t0,
        "t0": to_iso(t0),
        "now_ts": now,
        "horizons": items,
    }


def due_windows(schedule: dict) -> list[dict]:
    """当前该执行（due / overdue）的观察窗；pending 不抓。"""
    return [w for w in schedule.get("horizons", []) if w["status"] in ("due", "overdue")]


__all__ = ["build_schedule", "due_windows"]
