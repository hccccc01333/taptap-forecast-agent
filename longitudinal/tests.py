"""纵向验证 · 冒烟测试（纯断言，不触网、不依赖 data/）。

覆盖：
    1. cohort 冻结：字段校验 / 重复 uid / 概率范围 / 指纹不可回改
    2. 标签窗口：T+12 事件 → h=7 silent、h=15/30/60 active；边界右闭
    3. 事件时间优先：晚采集的早事件仍按 event_ts 计入窗口
    4. unknown：窗口未到 / 无观察 / 采集失败 / 覆盖不完整
    5. 快照去重：同 event_id 跨快照只计一次，保留最早 observed_at
    6. 指标端点：AUC=1 / 常数 0.5 / Brier / P@K / Lift
    7. 调度：pending / due / overdue
    8. 端到端回放：snapshot → ingest → outcomes → evaluate，且双跑一致
     9. 覆盖口径 v2：仅行为面判完整性，关注/粉丝面 partial 不拖累；审计字段落盘
"""
from __future__ import annotations

import json
import tempfile
from pathlib import Path

import pandas as pd

from .cohort import freeze_cohort, load_cohort
from .common import DAY, fingerprint, to_iso, write_jsonl
from .evaluate import evaluate_longitudinal
from .outcomes import build_outcomes
from .raw_snapshots import ACTIVITY_SURFACES, _snapshot_status_activity, snapshot_from_raw
from .scheduler import build_schedule, due_windows
from .snapshots import (
    ingest_snapshots, make_coverage_record, snapshot_from_timeline, write_snapshot,
)

BASE = 1_700_000_000  # 2023-11-14


def _cohort(users: list[dict] | None = None, *, horizon: int = 30):
    users = users or [
        {"uid_hash": "h_a", "as_of_ts": BASE, "score": 0.8, "baseline_score": 40},
        {"uid_hash": "h_b", "as_of_ts": BASE, "score": 0.7, "baseline_score": 10},
    ]
    users = [dict(u, model_version=u.get("model_version") or "test_model") for u in users]
    return freeze_cohort(users, t0_ts=BASE, horizon_days=horizon, source="test")


def _coverage(uid: str, h: int, status: str = "ok", observed_at: int | None = None) -> dict:
    return make_coverage_record(
        uid, window_start=BASE, window_end=BASE + h * DAY,
        observed_at=BASE + h * DAY if observed_at is None else observed_at,
        status=status, snapshot_id=f"h{h}",
    )


# ── 1. cohort 冻结 ──────────────────────────────────────────

def test_cohort_freeze():
    c = _cohort()
    assert c["n_users"] == 2 and len(c["users"]) == 2
    assert c["fingerprint"] == fingerprint(c["users"])
    # 手工改分 → 指纹校验失败
    c2 = dict(c, users=[dict(c["users"][0], score=0.1), c["users"][1]])
    assert fingerprint(c2["users"]) != c["fingerprint"]

    with tempfile.TemporaryDirectory() as td:
        path = Path(td) / "cohort.json"
        freeze_cohort(_cohort()["users"], t0_ts=BASE, horizon_days=30, out=path)
        back = load_cohort(path)
        assert back["fingerprint"] == c["fingerprint"]

    def expect_error(rows, **kw):
        try:
            freeze_cohort(rows, t0_ts=BASE, **kw)
        except ValueError:
            return
        raise AssertionError("未按预期抛 ValueError")

    base = {"uid_hash": "h_x", "as_of_ts": BASE, "score": 0.5,
            "score_kind": "probability", "model_version": "m", "horizon_days": 30}
    expect_error([base, dict(base)])                       # 重复 uid
    expect_error([dict(base, score=1.2)])                  # 概率越界
    expect_error([dict(base, model_version="")])           # 缺模型版本
    expect_error([dict(base, score_kind="logit")])         # 非法 kind
    expect_error([dict(base, horizon_days=7)])              # 冻结视界不一致


# ── 2. 标签窗口 ────────────────────────────────────────────

def test_label_windows():
    c = _cohort([{"uid_hash": "h_a", "as_of_ts": BASE, "score": 0.8}])
    events = [{"event_id": "e12", "uid_hash": "h_a", "event_ts": BASE + 12 * DAY, "observed_at": BASE + 60 * DAY}]
    cov = [_coverage("h_a", h) for h in (7, 15, 30, 60)]
    labels = {
        h: build_outcomes(c, events, cov, horizon_days=h, evaluation_ts=BASE + 60 * DAY)[0]["label"]
        for h in (7, 15, 30, 60)
    }
    assert labels == {7: 1, 15: 0, 30: 0, 60: 0}

    # 边界：恰在 as_of 的事件不计；恰在 as_of+h 的事件计入（左开右闭）
    edge = _cohort([{"uid_hash": "h_e", "as_of_ts": BASE, "score": 0.5}])
    ev = [
        {"event_id": "e0", "uid_hash": "h_e", "event_ts": BASE, "observed_at": BASE + 30 * DAY},
        {"event_id": "e30", "uid_hash": "h_e", "event_ts": BASE + 30 * DAY, "observed_at": BASE + 30 * DAY},
    ]
    row = build_outcomes(edge, ev, [_coverage("h_e", 30)], horizon_days=30, evaluation_ts=BASE + 30 * DAY)[0]
    assert row["label"] == 0 and row["n_events"] == 1


# ── 3. 事件时间优先于采集时间 ──────────────────────────────

def test_event_time_not_observed_at():
    c = _cohort([{"uid_hash": "h_a", "as_of_ts": BASE, "score": 0.8}])
    # 事件发生在 T+12，但直到 T+60 才被采集到；30 天窗口的 coverage 是完整的
    events = [{"event_id": "e12", "uid_hash": "h_a", "event_ts": BASE + 12 * DAY, "observed_at": BASE + 60 * DAY}]
    cov = [_coverage("h_a", 30)]
    row = build_outcomes(c, events, cov, horizon_days=30, evaluation_ts=BASE + 60 * DAY)[0]
    assert row["status"] == "labeled" and row["label"] == 0


# ── 4. unknown 四种状态 ────────────────────────────────────

def test_unknown_states():
    c = _cohort([{"uid_hash": "h_a", "as_of_ts": BASE, "score": 0.8}])

    def one(cov, evaluation_ts, h=30):
        return build_outcomes(c, [], cov, horizon_days=h, evaluation_ts=evaluation_ts)[0]

    assert one([], BASE + 30 * DAY)["reason"] == "no_observation"
    assert one([_coverage("h_a", 30, "error")], BASE + 60 * DAY)["reason"] == "fetch_error"
    assert one([_coverage("h_a", 30, "incomplete", BASE + 20 * DAY)], BASE + 60 * DAY)["reason"] == "incomplete"
    assert one([_coverage("h_a", 30)], BASE + 20 * DAY)["status"] == "immature"
    # 不完整覆盖不能变成负样本
    row = one([_coverage("h_a", 30, "incomplete", BASE + 20 * DAY)], BASE + 60 * DAY)
    assert row["status"] == "unknown" and row["label"] is None


# ── 5. 快照去重 ────────────────────────────────────────────

def test_snapshot_dedupe():
    with tempfile.TemporaryDirectory() as td:
        root = Path(td) / "snapshots"
        ev = {"event_id": "e1", "uid_hash": "h_a", "event_type": "review",
              "event_ts": BASE + 12 * DAY, "observed_at": BASE + 20 * DAY,
              "source_surface": "feed_review", "snapshot_id": "s1"}
        write_snapshot(root, "s1", [ev], [_coverage("h_a", 30, "ok", BASE + 20 * DAY)])
        write_snapshot(root, "s2", [dict(ev, observed_at=BASE + 40 * DAY, snapshot_id="s2")], [])
        out = Path(td) / "merged"
        m = ingest_snapshots(root, out)
        assert m["n_events"] == 1
        rows = [json.loads(line) for line in (out / "events.jsonl").read_text(encoding="utf-8").splitlines()]
        assert rows[0]["observed_at"] == BASE + 20 * DAY  # 保留最早观察时间


# ── 6. 指标端点 ────────────────────────────────────────────

def test_evaluate_metrics():
    rows = [
        {"batch_id": "b1", "uid_hash": "u1", "score": 0.1, "score_kind": "probability",
         "baseline_score": 1.0, "status": "labeled", "label": 0, "reason": ""},
        {"batch_id": "b1", "uid_hash": "u2", "score": 0.2, "score_kind": "probability",
         "baseline_score": 2.0, "status": "labeled", "label": 0, "reason": ""},
        {"batch_id": "b1", "uid_hash": "u3", "score": 0.8, "score_kind": "probability",
         "baseline_score": 3.0, "status": "labeled", "label": 1, "reason": ""},
        {"batch_id": "b1", "uid_hash": "u4", "score": 0.9, "score_kind": "probability",
         "baseline_score": 4.0, "status": "labeled", "label": 1, "reason": ""},
        {"batch_id": "b1", "uid_hash": "u5", "score": 0.5, "score_kind": "probability",
         "baseline_score": 5.0, "status": "unknown", "label": None, "reason": "no_observation"},
    ]
    r = evaluate_longitudinal(rows, top_fracs=(0.25,))
    assert r["model"]["roc_auc"] == 1.0
    assert abs(r["model"]["brier"] - 0.025) < 1e-12
    assert r["precision_lift"][0]["precision_top"] == 1.0
    assert r["precision_lift"][0]["lift"] == 2.0
    assert r["coverage"]["n_labeled"] == 4 and r["coverage"]["n_unknown"] == 1
    assert r["delta_auc"]["delta"] == 0.0  # 基线单调同向 → AUC 相同

    # 常数分：AUC 0.5，Brier 0.25
    base = {"batch_id": "b2", "uid_hash": "", "score": 0.5, "score_kind": "probability",
            "baseline_score": 1.0, "status": "labeled", "reason": ""}
    const = [dict(base, uid_hash=f"c{i}", label=y) for i, y in enumerate([0, 0, 1, 1])]
    r2 = evaluate_longitudinal(const)
    assert r2["model"]["roc_auc"] == 0.5 and abs(r2["model"]["brier"] - 0.25) < 1e-12


# ── 7. 调度 ────────────────────────────────────────────────

def test_scheduler():
    c = _cohort()
    s0 = build_schedule(c, horizons=(7, 30), now_ts=BASE + 5 * DAY)
    assert [w["status"] for w in s0["horizons"]] == ["pending", "pending"]
    s1 = build_schedule(c, horizons=(7, 30), now_ts=BASE + 8 * DAY)
    assert s1["horizons"][0]["status"] == "due"
    assert due_windows(s1)[0]["horizon_days"] == 7
    s2 = build_schedule(c, horizons=(7,), now_ts=BASE + 20 * DAY)
    assert s2["horizons"][0]["status"] == "overdue"
    assert s2["horizons"][0]["scored"] is False
    assert build_schedule(c, horizons=(30,), now_ts=BASE)["horizons"][0]["scored"] is True


# ── 8. 端到端回放 ──────────────────────────────────────────

def test_replay_end_to_end():
    with tempfile.TemporaryDirectory() as td:
        td = Path(td)
        cohort = _cohort([
            {"uid_hash": "h_a", "as_of_ts": BASE, "score": 0.7, "baseline_score": 40},
            {"uid_hash": "h_b", "as_of_ts": BASE, "score": 0.8, "baseline_score": 10},
            {"uid_hash": "h_c", "as_of_ts": BASE, "score": 0.9, "baseline_score": 50},
        ])
        timeline = td / "timeline.jsonl"
        write_jsonl(timeline, [
            {"event_id": "e12", "uid_hash": "h_a", "event_type": "review",
             "event_ts": BASE + 12 * DAY, "time_kind": "exact", "source_surface": "feed_review"},
            {"event_id": "e70", "uid_hash": "h_b", "event_type": "post",
             "event_ts": BASE + 70 * DAY, "time_kind": "exact", "source_surface": "feed_moment"},
        ])
        index = td / "index.jsonl"
        write_jsonl(index, [
            {"uid_hash": "h_a", "fetched_at": BASE + 120 * DAY},
            {"uid_hash": "h_b", "fetched_at": BASE + 120 * DAY},
            {"uid_hash": "h_c", "fetched_at": BASE + 10 * DAY},  # 窗口未覆盖
        ])

        def build(out: Path):
            snap = out / "snapshots"
            snapshot_from_timeline(timeline, index, cohort, horizon_days=30, out_dir=snap)
            merged = out / "merged"
            ingest_snapshots(snap, merged)
            rows = build_outcomes(
                cohort,
                [json.loads(x) for x in (merged / "events.jsonl").read_text(encoding="utf-8").splitlines()],
                [json.loads(x) for x in (merged / "coverage.jsonl").read_text(encoding="utf-8").splitlines()],
                horizon_days=30, evaluation_ts=BASE + 120 * DAY,
            )
            return rows, evaluate_longitudinal(rows)

        rows1, r1 = build(td / "run1")
        rows2, r2 = build(td / "run2")
        assert rows1 == rows2 and json.dumps(r1, sort_keys=True) == json.dumps(r2, sort_keys=True)
        assert {r["uid_hash"]: r["status"] for r in rows1}["h_c"] == "unknown"
        assert [r["label"] for r in rows1 if r["uid_hash"] == "h_a"] == [0]
        assert [r["label"] for r in rows1 if r["uid_hash"] == "h_b"] == [1]
        assert r1["coverage"]["n_labeled"] == 2 and r1["model"]["roc_auc"] == 1.0


# ── 9. 原始增量快照 ────────────────────────────────────────

def test_raw_snapshots_merge_dedupe_and_coverage():
    """逐次抓取 → 快照：事件按 event_id 去重；窗口未覆盖 → unknown 而非沉默。"""
    def write_fetch(raw, uid, at, moments, coverage):
        folder = raw / "snapshots" / uid
        folder.mkdir(parents=True, exist_ok=True)
        rec = {
            "uid_hash": uid,
            "fetched_at": to_iso(at),
            "surfaces": {
                "detail": {"id": uid},
                "feed_moment": [
                    {"moment": {"id_str": f"{uid}_{name}", "publish_time": ts}}
                    for name, ts in moments
                ],
            },
            "errors": {},
            "coverage": coverage,
        }
        (folder / f"{at}.json").write_text(json.dumps(rec, ensure_ascii=False), encoding="utf-8")

    with tempfile.TemporaryDirectory() as td:
        raw = Path(td) / "raw"
        write_fetch(raw, "h_a", BASE + 2 * DAY, [("m1", BASE + 1 * DAY)],
                    {"detail": "ok", "feed_moment": "ok"})
        write_fetch(raw, "h_a", BASE + 9 * DAY,
                    [("m1", BASE + 1 * DAY), ("m2", BASE + 6 * DAY),
                     ("m_out", BASE + 8 * DAY)],  # 窗口外：不得入快照
                    {"detail": "ok", "feed_moment": "ok"})
        write_fetch(raw, "h_b", BASE + 3 * DAY, [("m3", BASE + 1 * DAY)],
                    {"detail": "ok", "feed_moment": "partial"})

        cohort = _cohort(horizon=7)
        snap_root = Path(td) / "snapshots"
        meta = snapshot_from_raw(raw, cohort, horizon_days=7, out_dir=snap_root,
                                 snapshot_id="raw_h7", now_ts=BASE + 20 * DAY)
        assert meta["n_fetches"] == 3 and meta["n_events"] == 3, meta

        events = [json.loads(x) for x in
                  (snap_root / "raw_h7" / "events.jsonl").read_text(encoding="utf-8").splitlines()]
        assert len({e["event_id"] for e in events}) == 3, events  # m1 跨抓取只保留一条
        assert not any(e["event_ts"] == BASE + 8 * DAY for e in events), "窗口外事件不得入快照"
        ha_m1 = [e for e in events if e["uid_hash"] == "h_a" and e["event_ts"] == BASE + DAY]
        assert len(ha_m1) == 1 and ha_m1[0]["observed_at"] == BASE + 2 * DAY, ha_m1

        coverage = [json.loads(x) for x in
                    (snap_root / "raw_h7" / "coverage.jsonl").read_text(encoding="utf-8").splitlines()]
        by_uid = {c["uid_hash"]: c for c in coverage}
        assert by_uid["h_a"]["status"] == "ok", by_uid
        assert by_uid["h_a"]["surfaces"] == {"detail": "ok", "feed_moment": "ok"}, by_uid
        assert by_uid["h_b"]["status"] == "incomplete", by_uid

        merged = Path(td) / "merged"
        ingest_snapshots(snap_root, merged)
        rows = build_outcomes(
            cohort,
            [json.loads(x) for x in (merged / "events.jsonl").read_text(encoding="utf-8").splitlines()],
            [json.loads(x) for x in (merged / "coverage.jsonl").read_text(encoding="utf-8").splitlines()],
            horizon_days=7, evaluation_ts=BASE + 20 * DAY,
        )
        status = {r["uid_hash"]: r["status"] for r in rows}
        assert status["h_a"] == "labeled", status
        assert status["h_b"] == "unknown", status  # 覆盖不完整 ≠ 沉默


def test_activity_only_coverage_rule():
    """v2 覆盖口径：只看有时间戳的行为面；关注/粉丝/资料面 partial 不算覆盖不足。"""
    assert set(ACTIVITY_SURFACES) == {"feed_review", "feed_moment", "wishlist", "badge"}

    cov_ok = {
        "feed_review": "ok", "feed_moment": "ok", "wishlist": "ok", "badge": "ok",
        "following_app": "partial", "following_user": "partial", "fans": "error",
        "detail": "ok", "favorite_app": "partial",
    }
    assert _snapshot_status_activity(cov_ok) == "ok"

    cov_partial = dict(cov_ok, feed_moment="partial")
    assert _snapshot_status_activity(cov_partial) == "incomplete"
    cov_error = dict(cov_ok, badge="error")
    assert _snapshot_status_activity(cov_error) == "error"
    assert _snapshot_status_activity({}) == "error"
    assert _snapshot_status_activity({"detail": "ok", "fans": "ok"}) == "error"

    import json as _json
    import tempfile as _tf
    from .common import to_iso as _to_iso
    with _tf.TemporaryDirectory() as td:
        raw = Path(td) / "raw"
        folder = raw / "snapshots" / "h_a"
        folder.mkdir(parents=True)
        rec = {
            "uid_hash": "h_a", "fetched_at": _to_iso(BASE + 20 * DAY),
            "surfaces": {"detail": {"id": "h_a"}, "feed_moment": [
                {"moment": {"id_str": "m1", "publish_time": BASE + DAY}}]},
            "errors": {},
            "coverage": {
                "detail": "ok", "feed_review": "ok", "feed_moment": "ok",
                "wishlist": "ok", "badge": "ok",
                "following_app": "partial", "following_user": "ok",
            },
        }
        (folder / f"{BASE + 20 * DAY}.json").write_text(
            _json.dumps(rec, ensure_ascii=False), encoding="utf-8")
        cohort = _cohort(horizon=7)
        snap_root = Path(td) / "snapshots"
        snapshot_from_raw(raw, cohort, horizon_days=7, out_dir=snap_root,
                          snapshot_id="raw_h7", now_ts=BASE + 20 * DAY)
        cov_rows = [_json.loads(x) for x in
                    (snap_root / "raw_h7" / "coverage.jsonl").read_text(encoding="utf-8").splitlines()]
        row = cov_rows[0]
        assert row["status"] == "ok", row
        assert row["activity_status"] == "ok", row
        assert row["status_all_surfaces"] == "incomplete", row
        assert row["surfaces"]["following_app"] == "partial", row

        merged = Path(td) / "merged"
        ingest_snapshots(snap_root, merged)
        rows = build_outcomes(
            cohort,
            [_json.loads(x) for x in (merged / "events.jsonl").read_text(encoding="utf-8").splitlines()],
            [_json.loads(x) for x in (merged / "coverage.jsonl").read_text(encoding="utf-8").splitlines()],
            horizon_days=7, evaluation_ts=BASE + 20 * DAY,
        )
        assert rows[0]["status"] == "labeled", rows


# ── 10. 边界 ────────────────────────────────────────────────

def test_boundaries():
    def expect_error(fn, *a, **kw):
        try:
            fn(*a, **kw)
        except ValueError:
            return
        raise AssertionError(f"{fn} 未按预期抛 ValueError")

    expect_error(freeze_cohort, [], t0_ts=BASE)
    expect_error(build_schedule, _cohort(), horizons=(0,))
    expect_error(ingest_snapshots, Path(tempfile.gettempdir()) / "no_such_snapshots", Path(tempfile.gettempdir()) / "x")
    expect_error(evaluate_longitudinal, [])


def main() -> int:
    tests = [v for k, v in sorted(globals().items()) if k.startswith("test_") and callable(v)]
    failed = 0
    for fn in tests:
        try:
            fn()
            print(f"[ok]   {fn.__name__}")
        except Exception as exc:  # noqa: BLE001 - 运行器需要收集所有失败
            failed += 1
            print(f"[FAIL] {fn.__name__}: {exc}")
    print(f"[done] {len(tests) - failed}/{len(tests)} 通过")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
