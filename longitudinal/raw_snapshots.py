#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""raw_snapshots.py —— 把采集器的逐次原始抓取转成纵向快照。

先说人话：
    采集器每次抓取都会落一份 `data/raw/user_profile/snapshots/<uid_hash>/<时间>.json`；
    本模块按队列的观察窗（as_of → as_of+h）把这些"多次观察"合并成一份纵向快照：
      · 事件保留 event_ts（真实发生时间）与 observed_at（哪次采集看到的）；
      · 同一 event_id 跨快照去重，保留最早 observed_at；
      · 每个用户 × 每个数据面记录 ok / partial / error；
      · 观察终点早于窗口终点 → incomplete，结局必须是 unknown（不是沉默）；
      · 没有窗口后的抓取 → error，直接排除，不参与标签。

覆盖判定口径（activity-only，v2）：
     覆盖完整性只用「有精确时间戳的用户自身行为面」判定——
     ACTIVITY_SURFACES = feed_review / feed_moment / wishlist / badge。
     理由：这些面产生带 event_ts 的事件（评价 / 动态 / 愿望单 / 徽章），
     是判断「窗口内有无公开活动」的直接依据；而 following_app / fans /
     following_user / favorite_* / detail 等关注、粉丝、收藏、资料面与
     「用户自身是否活跃」无关（或只产 unknown 时间事件），
     其 partial 不应把整份快照判为 incomplete。改动前因人人皆有 following_app
     partial，导致 487 人全员 incomplete、无法评分（口径过严缺陷）。
     注意：被剔除的关注/粉丝面事件仍照常进入时间线用于判沉默，
     只是不再参与「覆盖是否完整」的判定——事件层与覆盖层分离。
     完整逐面状态仍原样写入 coverage.surfaces 供审计，另记
     activity_status 标明新口径下的结论（保留原口径作为审计对照）。

用法（仓库根目录）：
    python -m longitudinal.raw_snapshots --cohort data/processed/longitudinal/cohort.json \
        --horizon-days 30 --out data/processed/longitudinal/snapshots --snapshot-id raw_h30
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

from .common import DAY, parse_ts
from .snapshots import (
    make_coverage_record, make_event_record, write_snapshot,
)

PROJECT_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_RAW = PROJECT_ROOT / "data" / "raw" / "user_profile"
DEFAULT_OUT = PROJECT_ROOT / "data" / "processed" / "longitudinal" / "snapshots"

# 复用已验收的采集解析器（脚本目录，不在包内，故显式加入 sys.path）
_FEATURE_DIR = PROJECT_ROOT / "user_features"
if str(_FEATURE_DIR) not in sys.path:
    sys.path.insert(0, str(_FEATURE_DIR))
from extract_timeline import build_timeline  # noqa: E402

STATUSES = ("ok", "partial", "error")

# 覆盖判定口径 v2（activity-only）：只用「有精确时间戳的用户自身行为面」判完整性。
# 这些面在 user_features/extract_timeline.build_timeline 中产生带 event_ts 的 exact 事件，
# 是判断「观察窗内有无公开活动」的直接依据。
# 注意：following_user 虽也产 exact 事件，但属「关注列表」，按口径剔除；其事件仍进时间线。
ACTIVITY_SURFACES = ("feed_review", "feed_moment", "wishlist", "badge")


def _snapshot_status_activity(surfaces: dict[str, str]) -> str:
    """v2 口径：仅按行为面判定覆盖完整性；无任何行为面观测则保守判 error。

    - 全部行为面 ok                → ok
    - 任一行为面 partial           → incomplete（翻页截断，可能漏事件）
    - 任一行为面 error             → error（抓取失败）
    - 没有任何行为面被观测到       → error（无法判断，不猜）
    """
    if not surfaces:
        return "error"
    present = [surfaces[s] for s in ACTIVITY_SURFACES if s in surfaces]
    if not present:
        return "error"
    if any(v == "error" for v in present):
        return "error"
    if any(v == "partial" for v in present):
        return "incomplete"
    return "ok"


def _load_fetches(raw_dir: Path, uid_hash: str) -> list[dict]:
    """读一个用户的所有抓取；优先 snapshots/，回退到历史单文件。"""
    folder = raw_dir / "snapshots" / uid_hash
    files = sorted(folder.glob("*.json")) if folder.exists() else []
    if not files:
        latest = raw_dir / f"{uid_hash}.json"
        files = [latest] if latest.exists() else []
    out: dict[str, dict] = {}
    for file in files:
        try:
            record = json.loads(file.read_text(encoding="utf-8"))
        except (ValueError, OSError):
            continue
        ts = parse_ts(record.get("fetched_at"))
        if ts is None:
            continue
        record["_observed_at"] = int(ts)
        out.setdefault(record["fetched_at"], record)  # 同一时间只留一份
    return sorted(out.values(), key=lambda r: r["_observed_at"])


def _surface_status(record: dict) -> dict[str, str]:
    """每个数据面的覆盖状态：优先采集器新写的 coverage，旧文件从 errors 推导。"""
    coverage = record.get("coverage") or {}
    if coverage:
        return {str(k): (v if v in STATUSES else "error") for k, v in coverage.items()}
    return {str(k): ("error" if k in (record.get("errors") or {}) else "ok")
            for k in (record.get("surfaces") or {})}


def _snapshot_status(surfaces: dict[str, str]) -> str:
    if not surfaces:
        return "error"
    if all(v == "error" for v in surfaces.values()):
        return "error"
    if any(v in ("error", "partial") for v in surfaces.values()):
        return "incomplete"
    return "ok"


def snapshot_from_raw(
    raw_dir: Path | str,
    cohort: dict,
    *,
    horizon_days: int,
    out_dir: Path | str,
    snapshot_id: str | None = None,
    now_ts: int | None = None,
) -> dict:
    """按观察窗生成一份纵向快照（多抓取合并、事件去重、逐数据面覆盖）。"""
    raw_dir = Path(raw_dir)
    now = int(now_ts if now_ts is not None else time.time())
    sid = snapshot_id or f"raw_h{int(horizon_days)}"
    events: list[dict] = []
    coverage: list[dict] = []
    n_fetched = 0

    for user in cohort["users"]:
        uid = str(user["uid_hash"])
        as_of = int(user["as_of_ts"])
        end = as_of + int(horizon_days) * DAY
        fetches = [f for f in _load_fetches(raw_dir, uid)
                   if as_of <= f["_observed_at"] <= now]
        n_fetched += len(fetches)

        if not fetches:
            observed_at, status, surfaces = as_of, "error", {}
        else:
            latest = fetches[-1]
            observed_at = int(latest["_observed_at"])
            surfaces = _surface_status(latest)
            status_all = _snapshot_status(surfaces)  # 原口径：全部数据面（审计对照）
            status = _snapshot_status_activity(surfaces)  # v2 口径：仅行为面
            if observed_at < end and status != "error":
                status = "incomplete"  # 窗口还没走完

        seen: dict[str, int] = {}
        for fetch in fetches:
            for raw in build_timeline(fetch):
                rec = make_event_record(raw, observed_at=fetch["_observed_at"],
                                        snapshot_id=sid)
                if rec is None or not (as_of < rec["event_ts"] <= end):
                    continue
                prev = seen.get(rec["event_id"])
                if prev is None:
                    seen[rec["event_id"]] = len(events)
                    events.append(rec)
                elif rec["observed_at"] < events[prev]["observed_at"]:
                    events[prev] = rec  # 同一事件：保留最早被观察到的版本

        coverage.append(make_coverage_record(
            uid, window_start=as_of, window_end=end, observed_at=observed_at,
            status=status, snapshot_id=sid, surfaces=surfaces,
            status_all_surfaces=status_all if fetches else "error",
            activity_status=status,
        ))

    write_snapshot(out_dir, sid, events, coverage)
    return {
        "snapshot_id": sid,
        "horizon_days": int(horizon_days),
        "n_users": len(cohort["users"]),
        "n_fetches": n_fetched,
        "n_events": len(events),
        "status_counts": {s: sum(1 for c in coverage if c["status"] == s)
                          for s in ("ok", "incomplete", "error")},
    }


def parse_args() -> argparse.Namespace:
    ap = argparse.ArgumentParser(description="原始采集快照 → 纵向快照（多观察合并）")
    ap.add_argument("--cohort", required=True, help="队列文件（cohort.json）")
    ap.add_argument("--raw-dir", default=str(DEFAULT_RAW))
    ap.add_argument("--horizon-days", type=int, required=True)
    ap.add_argument("--out", default=str(DEFAULT_OUT))
    ap.add_argument("--snapshot-id", default=None)
    ap.add_argument("--now-ts", type=int, default=None, help="观察截止时间（默认当前时间）")
    return ap.parse_args()


def main() -> int:
    args = parse_args()
    try:
        cohort = json.loads(Path(args.cohort).read_text(encoding="utf-8"))
    except (ValueError, OSError) as exc:
        print(f"[stop] 队列读取失败：{exc}", file=sys.stderr)
        return 2
    if not cohort.get("users"):
        print("[stop] 队列为空或格式不正确", file=sys.stderr)
        return 2
    summary = snapshot_from_raw(
        args.raw_dir, cohort, horizon_days=args.horizon_days, out_dir=args.out,
        snapshot_id=args.snapshot_id, now_ts=args.now_ts,
    )
    print(json.dumps(summary, ensure_ascii=False, indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
