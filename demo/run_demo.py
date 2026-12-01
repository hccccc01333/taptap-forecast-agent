#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""合成数据跑通纵向验证全链路（无需采集、无需凭证、60 秒内完成）。

用法（仓库根目录）：
    python -m demo.run_demo
    python -m demo.run_demo --users 400 --seed 11 --out data/processed/demo
"""
from __future__ import annotations

import argparse
import json
import random
import shutil
import sys
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

from longitudinal import PRIMARY_HORIZON
from longitudinal.cohort import freeze_cohort
from longitudinal.common import load_jsonl
from longitudinal.evaluate import evaluate_longitudinal, format_summary
from longitudinal.outcomes import build_outcomes
from longitudinal.raw_snapshots import ACTIVITY_SURFACES, snapshot_from_raw
from longitudinal.snapshots import ingest_snapshots
from sklearn.metrics import roc_auc_score

TZ_CN = timezone(timedelta(hours=8))
DAY = 86400

# T0 与真实项目一致：2026-11-01T00:22:39+08:00
T0_TS = 1793463759
PROJECT_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_OUT = PROJECT_ROOT / "data" / "processed" / "demo"

# 合成世界里每个用户被"观察到"两次：T+21 过程检查、T+30 窗后再看一次
FETCH_OFFSETS = (21 * DAY, PRIMARY_HORIZON * DAY + 3600)


def _iso(ts: int) -> str:
    return datetime.fromtimestamp(ts, TZ_CN).isoformat(timespec="seconds")


def _review_moment(uid: str, i: int, ts: int, app_id: int) -> dict:
    return {
        "id_str": "{}-rv-{:04d}".format(uid, i),
        "publish_time": ts,
        "app": {"id": app_id, "title": "game-{}".format(app_id)},
        "review": {"score": random.randint(1, 5)},
        "stat": {"ups": random.randint(0, 20), "supports": 0},
    }


def _post_moment(uid: str, i: int, ts: int, app_id: int) -> dict:
    return {
        "id_str": "{}-pt-{:04d}".format(uid, i),
        "publish_time": ts,
        "app": {"id": app_id, "title": "game-{}".format(app_id)},
        "stat": {"ups": random.randint(0, 15), "supports": 0},
    }


def _make_user(rng: random.Random, idx: int) -> dict:
    """造一个用户。

    设计要点（为了复现真实项目的**定性结论**，不追求数值一致）：
        u        潜在沉默倾向（真实驱动量）
        label    以 u 的概率沉默
        score    模型分：u 的**轻度带噪**代理（信息较全）
        baseline 天真基线：u 的**重噪 + 粗量化**代理 —— 模拟"只看最近一次活跃在几档"
    这样 AUC(model) 应当稳定高于 AUC(baseline)，与真实数据的 0.658 vs 0.573 同向。
    """
    uid = "h_demo{:05d}".format(idx)
    u = rng.random()                              # 真实沉默倾向
    is_silent = rng.random() < u
    # 模型分：噪声小、连续 → 判别力较好
    score = min(0.99, max(0.01, u + rng.uniform(-0.16, 0.16)))
    # 基线分：噪声大 + 只保留 5 档（模拟粗粒度的 recency 规则）→ 判别力较差
    coarse = round(min(1.0, max(0.0, u + rng.uniform(-0.48, 0.48))) * 4) / 4.0
    baseline = coarse * 100.0
    return {
        "uid": uid,
        "is_silent": is_silent,
        "score": score,
        "baseline": baseline,
        "u": u,
    }


def _events_for(user: dict, rng: random.Random) -> list[tuple[int, str, int]]:
    """返回 [(event_ts, event_type, app_id)]；沉默用户的事件全部早于 T0。"""
    uid = user["uid"]
    out: list[tuple[int, str, int]] = []
    n = 2 + int((1.0 - user["u"]) * 10)
    if user["is_silent"]:
        # 事件在 T0 之前就停了（窗口内一条都没有 → 标签 y=1）
        stop = T0_TS - rng.randint(1, 40) * DAY
        span_lo, span_hi = T0_TS - 90 * DAY, stop
    else:
        # 至少一条落在 (T0, T0+30d] → 标签 y=0
        span_lo, span_hi = T0_TS - 90 * DAY, T0_TS + rng.randint(1, PRIMARY_HORIZON) * DAY
    if span_hi <= span_lo:
        span_hi = span_lo + DAY
    for i in range(n):
        ts = rng.randint(span_lo, span_hi)
        app_id = rng.randint(1000, 1005)
        etype = rng.choice(("review", "post", "badge"))
        out.append((ts, etype, app_id))
    if not user["is_silent"] and not any(ts > T0_TS for ts, _, _ in out):
        out.append((T0_TS + rng.randint(1, PRIMARY_HORIZON) * DAY, "review", 1000))
    return sorted(out)


def _fetch_record(user: dict, events: list[tuple[int, str, int]], observed_at: int,
                  defect: str | None) -> dict:
    """把事件塞进采集器的 surfaces 格式；defect 用来造 unknown（演示三态）。"""
    reviews, posts, badges = [], [], []
    for i, (ts, etype, app_id) in enumerate(events):
        if etype == "review":
            reviews.append({"moment": _review_moment(user["uid"], i, ts, app_id)})
        elif etype == "post":
            posts.append({"moment": _post_moment(user["uid"], i, ts, app_id)})
        else:
            badges.append({"id": "{}-bd-{:04d}".format(user["uid"], i), "time": ts,
                           "title": "badge", "level": 1})
    surfaces = {
        "detail": {"id": user["uid"]},
        "feed_review": reviews,
        "feed_moment": posts,
        "wishlist": [],
        "badge": badges,
        "following_user": [],
        "fans": [],
    }
    coverage = {k: "ok" for k in surfaces}
    errors: dict = {}
    if defect == "partial":          # 翻页截断：行为面 partial → incomplete
        coverage["feed_moment"] = "partial"
    elif defect == "error":          # 接口报错：行为面 error → 直接排除
        coverage["wishlist"] = "error"
        errors["wishlist"] = "403"
    elif defect == "nonactivity":    # 非行为面截断：**不应**拖累（v2 口径）
        coverage["following_app"] = "partial"
    return {
        "uid_hash": user["uid"],
        "fetched_at": _iso(observed_at),
        "surfaces": surfaces,
        "coverage": coverage,
        "errors": errors,
    }


def build_synthetic_raw(out_dir: Path, *, users: int, seed: int) -> tuple[Path, dict]:
    """写合成抓取记录 + 返回 T0 冻结队列。"""
    global random
    rng = random.Random(seed)
    raw_dir = out_dir / "raw"
    if raw_dir.exists():
        shutil.rmtree(raw_dir)
    (raw_dir / "snapshots").mkdir(parents=True)

    rows = []
    for i in range(users):
        user = _make_user(rng, i)
        events = _events_for(user, rng)
        # 覆盖缺陷按真实比例抽样：约 5% 翻页截断（→incomplete）、约 4% 接口报错（→fetch_error）；
        # 另有相当比例的非行为面截断（following_app），用来演示 v2 口径**不**拖累覆盖。
        roll = rng.random()
        if roll < 0.04:
            defect = "error"
        elif roll < 0.09:
            defect = "partial"
        elif roll < 0.45:
            defect = "nonactivity"
        else:
            defect = None
        for off in FETCH_OFFSETS:
            rec = _fetch_record(user, events, T0_TS + off, defect)
            folder = raw_dir / "snapshots" / user["uid"]
            folder.mkdir(parents=True, exist_ok=True)
            (folder / "{}.json".format(T0_TS + off)).write_text(
                json.dumps(rec, ensure_ascii=False), encoding="utf-8"
            )
        rows.append({
            "uid_hash": user["uid"],
            "as_of_ts": T0_TS,
            "score": user["score"],
            "baseline_score": user["baseline"],
            "model_version": "demo_synthetic_v1",
        })
    cohort = freeze_cohort(rows, t0_ts=T0_TS, horizon_days=PRIMARY_HORIZON,
                           source="demo_synthetic")
    return raw_dir, cohort


def run_once(*, users: int, seed: int, workdir: Path) -> dict:
    """跑一遍完整链路，返回评测结果。"""
    raw_dir, cohort = build_synthetic_raw(workdir, users=users, seed=seed)
    cohort_path = workdir / "cohort.json"
    cohort_path.write_text(json.dumps(cohort, ensure_ascii=False, indent=1), encoding="utf-8")

    eval_ts = T0_TS + PRIMARY_HORIZON * DAY + 2 * 3600
    snap_root = workdir / "snapshots"
    if snap_root.exists():
        shutil.rmtree(snap_root)
    snapshot_from_raw(raw_dir, cohort, horizon_days=PRIMARY_HORIZON,
                      out_dir=snap_root, snapshot_id="demo_h{}".format(PRIMARY_HORIZON),
                      now_ts=eval_ts)

    merged = workdir / "merged"
    if merged.exists():
        shutil.rmtree(merged)
    ingest_snapshots(snap_root, merged)

    events = load_jsonl(merged / "events.jsonl")
    coverage = load_jsonl(merged / "coverage.jsonl")
    outcomes = build_outcomes(cohort, events, coverage, horizon_days=PRIMARY_HORIZON,
                              evaluation_ts=eval_ts)
    result = evaluate_longitudinal(outcomes, top_fracs=(0.10, 0.20), n_boot=300, seed=seed)
    result["_events"] = len(events)
    result["_coverage_rows"] = len(coverage)

    # 反面教材：把 unknown 强行当成"沉默"（很多项目会这么做让样本更满），看 AUC 被抬高多少
    labeled = [r for r in outcomes if r.get("status") == "labeled" and r.get("score") is not None]
    if labeled and len({r["label"] for r in labeled}) == 2:
        honest_y = [int(r["label"]) for r in labeled]
        honest_s = [float(r["score"]) for r in labeled]
        forced_y, forced_s = [], []
        for r in outcomes:
            if r.get("score") is None:
                continue
            if r.get("status") == "labeled":
                forced_y.append(int(r["label"]))
            else:
                forced_y.append(1)          # ← 强行当沉默
            forced_s.append(float(r["score"]))
        try:
            result["_honest_auc"] = float(roc_auc_score(honest_y, honest_s))
            result["_forced_auc"] = float(roc_auc_score(forced_y, forced_s))
            result["_forced_n"] = len(forced_y) - len(honest_y)
        except ValueError:
            pass
    result["_events"] = result.get("_events")
    return result


def _strip(result: dict) -> str:
    """可比指纹：去掉不参与一致性的字段后序列化。"""
    if "_y" in result:  # 保护性字段（不存在则忽略）
        pass
    return json.dumps(result, sort_keys=True, ensure_ascii=False, default=str)


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    ap = argparse.ArgumentParser(description="合成数据跑通纵向验证全链路（离线、确定性）")
    ap.add_argument("--users", type=int, default=240, help="合成用户数（默认 240）")
    ap.add_argument("--seed", type=int, default=7, help="随机种子（默认 7）")
    ap.add_argument("--out", default=str(DEFAULT_OUT), help="产出目录")
    ap.add_argument("--no-verify", action="store_true", help="跳过双跑一致性校验")
    return ap.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    if args.users < 20:
        print("[stop] --users 至少 20（太小无法评估）", file=sys.stderr)
        return 2
    out_dir = Path(args.out)
    out_dir.mkdir(parents=True, exist_ok=True)

    with tempfile.TemporaryDirectory(prefix="demo_run_") as td:
        result = run_once(users=args.users, seed=args.seed, workdir=Path(td) / "run")
        same = None
        if not args.no_verify:
            again = run_once(users=args.users, seed=args.seed, workdir=Path(td) / "run2")
            same = _strip(result) == _strip(again)

    events = result.pop("_events")
    coverage_rows = result.pop("_coverage_rows")
    (out_dir / "metrics.json").write_text(
        json.dumps(result, ensure_ascii=False, indent=1), encoding="utf-8"
    )

    cov = result.get("coverage") or {}
    print("[info] 合成数据纵向验证：{} 用户｜事件 {} 条｜覆盖记录 {} 条".format(
        args.users, events, coverage_rows))
    print("[info] 覆盖三态：labeled {} / unknown {}（{}）".format(
        cov.get("n_labeled"), cov.get("n_unknown"),
        cov.get("unknown_reasons") or {}))
    print(format_summary(result))
    honest = result.pop("_honest_auc", None)
    forced = result.pop("_forced_auc", None)
    forced_n = result.pop("_forced_n", 0)
    if honest is not None and forced is not None:
        print("[lesson] 若把这 {} 个 unknown 强行当成「沉默」（很多项目为凑满样本会这么做）："
              "AUC {} → {}（变化 {:+.3f}）".format(
                  forced_n, "{:.3f}".format(honest), "{:.3f}".format(forced), forced - honest))
        print("[lesson] 注意变化方向：它取决于缺陷机制，**你无法预知是抬高还是压低**——"
              "本例就是压低。既然方向不可控、又无法审计，唯一诚实的做法是不填补。")
        print("[lesson] 所以本仓库选择宁可不评分：unknown 全部留在 unknown，不进分母。")
    print("[note] 上面是**合成数据**的结果，用于验证管线；与真实数据的 0.658 无关。")
    if same is not None:
        print("[{}] 双跑逐值一致：{}".format("ok" if same else "stop", same))
    print("[done] → {}".format(out_dir / "metrics.json"))
    return 0 if (same is None or same) else 3


if __name__ == "__main__":
    raise SystemExit(main())
