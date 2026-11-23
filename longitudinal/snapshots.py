"""增量快照：事件与覆盖状态分开存，跨快照按事件 ID 去重。

硬规则：
- `event_ts`（事件真实发生时间）与 `observed_at`（采集到的时间）分开；
- 事件按 `event_id` 跨快照去重，晚发现不重复计数；
- 每个用户每个观察窗记录 coverage（ok / incomplete / error），
  覆盖不足不能当成「用户沉默」。
"""
from __future__ import annotations

import hashlib
from pathlib import Path

from . import LONGITUDINAL_VERSION
from .common import DAY, fingerprint, load_jsonl, parse_ts, sha256_file, to_iso, write_json, write_jsonl

EVENT_COLUMNS = ("event_id", "uid_hash", "event_type", "event_ts", "observed_at", "source_surface", "snapshot_id")
COVERAGE_COLUMNS = ("uid_hash", "window_start", "window_end", "observed_at", "status", "snapshot_id", "surfaces", "status_all_surfaces", "activity_status")


def stable_event_id(uid_hash: str, event_ts: int, event_type: str = "", target_id=None) -> str:
    raw = f"{uid_hash}|{int(event_ts)}|{event_type}|{target_id or ''}"
    return "ev_" + hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]


def make_event_record(raw: dict, *, observed_at: int, snapshot_id: str) -> dict | None:
    """把 L2 timeline 行转成快照事件；`unknown` 时间事件不进入纵向观测。"""
    if raw.get("time_kind") not in (None, "exact"):
        return None
    uid = str(raw.get("uid_hash") or "").strip()
    ts = parse_ts(raw.get("event_ts"))
    if not uid or ts is None:
        return None
    if int(ts) > int(observed_at):
        return None  # 不可能观察到未来事件
    eid = str(raw.get("event_id") or stable_event_id(uid, ts, str(raw.get("event_type") or ""), raw.get("target_id")))
    return {
        "event_id": eid,
        "uid_hash": uid,
        "event_type": str(raw.get("event_type") or ""),
        "event_ts": int(ts),
        "observed_at": int(observed_at),
        "source_surface": str(raw.get("source_surface") or ""),
        "snapshot_id": snapshot_id,
    }


def make_coverage_record(
    uid_hash: str, *, window_start: int, window_end: int, observed_at: int,
    status: str, snapshot_id: str, surfaces: dict | None = None,
    status_all_surfaces: str | None = None, activity_status: str | None = None,
) -> dict:
    if status not in ("ok", "incomplete", "error"):
        raise ValueError(f"coverage status 非法：{status!r}")
    rec = {
        "uid_hash": str(uid_hash),
        "window_start": int(window_start),
        "window_end": int(window_end),
        "observed_at": int(observed_at),
        "status": status,
        "snapshot_id": snapshot_id,
        "surfaces": dict(surfaces or {}),
    }
    # 覆盖口径审计对照（v2 activity-only）：原口径 vs 新口径
    if status_all_surfaces is not None:
        rec["status_all_surfaces"] = status_all_surfaces
    if activity_status is not None:
        rec["activity_status"] = activity_status
    return rec


def write_snapshot(
    out_dir: Path | str, snapshot_id: str, events: list[dict], coverage: list[dict],
) -> Path:
    """落一个观察快照目录；真实采集与离线回放共用同一格式。"""
    root = Path(out_dir) / snapshot_id
    write_jsonl(root / "events.jsonl", sorted(events, key=lambda r: (r["uid_hash"], r["event_ts"], r["event_id"])))
    write_jsonl(root / "coverage.jsonl", sorted(coverage, key=lambda r: (r["uid_hash"], r["window_end"], r["snapshot_id"])))
    return root


def snapshot_from_timeline(
    timeline_path: Path | str,
    index_path: Path | str,
    cohort: dict,
    *,
    horizon_days: int,
    out_dir: Path | str,
    snapshot_id: str | None = None,
) -> dict:
    """离线回放：用历史时间线模拟「在 as_of+h 那天重新观察」。

    只取 (as_of, observed_at] 内的事件；若采集终点早于窗口终点，
    coverage 标 incomplete，outcome 会得到 unknown 而不是负样本。
    """
    records = load_jsonl(timeline_path)
    fetched: dict[str, int] = {}
    for row in load_jsonl(index_path):
        ts = parse_ts(row.get("fetched_at"))
        if row.get("uid_hash") and ts is not None:
            fetched[row["uid_hash"]] = ts
    by_uid: dict[str, list[dict]] = {}
    for r in records:
        by_uid.setdefault(str(r.get("uid_hash") or ""), []).append(r)

    sid = snapshot_id or f"replay_h{int(horizon_days)}"
    events: list[dict] = []
    coverage: list[dict] = []
    for user in cohort["users"]:
        uid = user["uid_hash"]
        as_of = int(user["as_of_ts"])
        end = as_of + int(horizon_days) * DAY
        fetched_at = fetched.get(uid)
        if fetched_at is None:
            observed_at, status = as_of, "error"
        else:
            observed_at = min(end, fetched_at)
            status = "ok" if fetched_at >= end else "incomplete"
        for raw in by_uid.get(uid, []):
            rec = make_event_record(raw, observed_at=observed_at, snapshot_id=sid)
            if rec is not None and as_of < rec["event_ts"] <= observed_at:
                events.append(rec)
        coverage.append(make_coverage_record(
            uid, window_start=as_of, window_end=end, observed_at=observed_at,
            status=status, snapshot_id=sid, surfaces={"replay": status},
        ))
    write_snapshot(out_dir, sid, events, coverage)
    return {
        "snapshot_id": sid,
        "horizon_days": int(horizon_days),
        "n_events": len(events),
        "n_users": len(cohort["users"]),
        "status_counts": {s: sum(1 for c in coverage if c["status"] == s) for s in ("ok", "incomplete", "error")},
    }


def _find_snapshot_files(root: Path) -> tuple[list[Path], list[Path]]:
    return sorted(root.rglob("events.jsonl")), sorted(root.rglob("coverage.jsonl"))


def ingest_snapshots(root: Path | str, out_dir: Path | str) -> dict:
    """合并所有快照：事件按 event_id 去重（保留最早 observed_at）。"""
    root, out = Path(root), Path(out_dir)
    event_files, coverage_files = _find_snapshot_files(root)
    if not event_files and not coverage_files:
        raise ValueError(f"快照目录下没有 events.jsonl / coverage.jsonl：{root}")

    merged: dict[str, dict] = {}
    for path in event_files:
        for row in load_jsonl(path):
            eid = row.get("event_id")
            uid = row.get("uid_hash")
            ts = parse_ts(row.get("event_ts"))
            obs = parse_ts(row.get("observed_at"))
            if not eid or not uid or ts is None or obs is None:
                continue
            rec = {k: row.get(k) for k in EVENT_COLUMNS}
            rec["event_ts"], rec["observed_at"] = int(ts), int(obs)
            prev = merged.get(str(eid))
            if prev is None or rec["observed_at"] < prev["observed_at"]:
                merged[str(eid)] = rec

    coverage: list[dict] = []
    seen_cov: set[tuple] = set()
    for path in coverage_files:
        for row in load_jsonl(path):
            uid = str(row.get("uid_hash") or "")
            ws, we = parse_ts(row.get("window_start")), parse_ts(row.get("window_end"))
            obs = parse_ts(row.get("observed_at"))
            if not uid or ws is None or we is None or obs is None:
                continue
            rec = {k: row.get(k) for k in COVERAGE_COLUMNS}
            rec.update({"uid_hash": uid, "window_start": int(ws), "window_end": int(we), "observed_at": int(obs)})
            key = (uid, rec["window_start"], rec["window_end"], rec["observed_at"], rec["status"])
            if key not in seen_cov:
                seen_cov.add(key)
                coverage.append(rec)

    events = sorted(merged.values(), key=lambda r: (r["uid_hash"], r["event_ts"], r["event_id"]))
    coverage.sort(key=lambda r: (r["uid_hash"], r["window_end"], r["observed_at"], r["status"]))
    write_jsonl(out / "events.jsonl", events)
    write_jsonl(out / "coverage.jsonl", coverage)

    manifest = {
        "longitudinal_version": LONGITUDINAL_VERSION,
        "snapshot_inputs": [str(p.relative_to(root)) for p in event_files + coverage_files],
        "input_fingerprint": fingerprint([sha256_file(p) for p in event_files + coverage_files]),
        "n_events": len(events),
        "n_users": len({r["uid_hash"] for r in events}),
        "n_coverage_records": len(coverage),
        "duplicate_events_removed": sum(1 for p in event_files for _ in load_jsonl(p)) - len(events),
        "outputs": {
            "events.jsonl": {"bytes": (out / "events.jsonl").stat().st_size, "sha256": sha256_file(out / "events.jsonl")},
            "coverage.jsonl": {"bytes": (out / "coverage.jsonl").stat().st_size, "sha256": sha256_file(out / "coverage.jsonl")},
        },
    }
    write_json(out / "_manifest.json", manifest)
    return manifest


def snapshot_summary(path: Path | str) -> dict:
    events = load_jsonl(Path(path) / "events.jsonl")
    coverage = load_jsonl(Path(path) / "coverage.jsonl")
    return {
        "n_events": len(events),
        "n_users_events": len({r["uid_hash"] for r in events}),
        "n_coverage": len(coverage),
        "status_counts": {s: sum(1 for c in coverage if c.get("status") == s) for s in ("ok", "incomplete", "error")},
        "first_event": to_iso(min((r["event_ts"] for r in events), default=None)),
    }


__all__ = [
    "EVENT_COLUMNS", "COVERAGE_COLUMNS", "stable_event_id", "make_event_record",
    "make_coverage_record", "write_snapshot", "snapshot_from_timeline",
    "ingest_snapshots", "snapshot_summary",
]
