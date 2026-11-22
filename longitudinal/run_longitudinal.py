"""纵向验证 CLI：T0 冻结 → 多窗口快照 → 标签回填 → 评测 → 落盘。

四种模式：
    freeze   用已训练工件在 T0 打分并冻结队列（先冻结，再观察）
    replay   用历史时间线回放（今天即可离线验收全链路，不需要重新采集）
    raw      用采集器的逐次原始抓取生成快照（真实增量观察）
    snapshot 读取真实观察快照（真实采集落盘后运行；需本地重新查询映射）

示例：
    python -m longitudinal.run_longitudinal freeze --t0 2026-11-01
    python -m longitudinal.run_longitudinal replay --t0 2026-04-01
    python -m longitudinal.run_longitudinal raw --cohort data/processed/longitudinal/t0/cohort.json
    python -m longitudinal.run_longitudinal snapshot --cohort data/processed/longitudinal/t0/cohort.json
"""
from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path

from . import HORIZONS, LONGITUDINAL_VERSION, PRIMARY_HORIZON
from .cohort import (
    cohort_from_artifact, cohort_from_silence_predictions, freeze_cohort, load_cohort,
)
from .common import (
    DEFAULT_ROOT, PROJECT_ROOT, load_jsonl, parse_ts, sha256_file, to_iso, write_json,
)
from .evaluate import evaluate_longitudinal, format_summary
from .outcomes import build_outcomes
from .raw_snapshots import snapshot_from_raw
from .scheduler import build_schedule, due_windows
from .snapshots import ingest_snapshots, snapshot_from_timeline

TIMELINE = PROJECT_ROOT / "data" / "processed" / "user_features" / "timeline.jsonl"
INDEX = PROJECT_ROOT / "data" / "raw" / "user_profile" / "_index.jsonl"
MODEL = PROJECT_ROOT / "data" / "processed" / "silence" / "silence_model.pkl"
PREDICTIONS = PROJECT_ROOT / "data" / "processed" / "silence" / "silence_predictions.csv"
T0_ROOT = DEFAULT_ROOT / "t0"


def _manifest(result: dict, cohort: dict, schedule: dict, outputs: list[Path]) -> dict:
    return {
        "longitudinal_version": LONGITUDINAL_VERSION,
        "batch_id": cohort.get("batch_id"),
        "t0": to_iso(cohort["t0_ts"]),
        "horizon_days": cohort["horizon_days"],
        "cohort_fingerprint": cohort.get("fingerprint"),
        "schedule": schedule,
        "coverage": result["coverage"],
        "deterministic": True,
        "outputs": {
            p.name: {"bytes": p.stat().st_size, "sha256": sha256_file(p)}
            for p in outputs if p.exists()
        },
    }


def run_freeze(args: argparse.Namespace) -> int:
    """用已训练工件在 T0 对全体候选用户打分，冻结队列（此后只能观察，不能回改）。"""
    from silence_risk.artifact import SilencePredictor

    predictor = SilencePredictor.load(Path(args.model))
    t0 = parse_ts(args.t0) if args.t0 else predictor.default_as_of_ts()
    if t0 is None:
        print("[error] --t0 无法解析", file=sys.stderr)
        return 2
    records = load_jsonl(args.timeline)
    uids = sorted({str(r["uid_hash"]) for r in records if r.get("uid_hash")})
    rows, meta = cohort_from_artifact(
        predictor, records, uids, as_of_ts=t0, horizon_days=PRIMARY_HORIZON,
        model_version=args.model_version,
    )
    out_dir = Path(args.out)
    out_dir.mkdir(parents=True, exist_ok=True)
    cohort = freeze_cohort(
        rows, t0_ts=t0, horizon_days=PRIMARY_HORIZON, batch_id=args.batch_id,
        source="silence_artifact(freeze)", out=out_dir / "cohort.json",
    )
    artifact = meta["artifact_meta"]
    meta.update({
        "model_path": str(args.model),
        "model_sha16": sha256_file(args.model),
        "timeline": {"path": str(args.timeline), "n_records": len(records),
                     "sha256_16": sha256_file(args.timeline)},
        "cohort_fingerprint": cohort["fingerprint"],
        "n_users": cohort["n_users"],
    })
    write_json(out_dir / "freeze.json", meta)

    app = meta["applicability"]
    print(f"[ok] T0={to_iso(t0)}｜工件 {artifact.get('artifact_version')}"
          f"｜as_of={to_iso(artifact.get('as_of_ts'))}"
          f"｜训练样本 {artifact.get('n_train')}｜用户 {artifact.get('n_users')}")
    print(f"[info] 候选 {app['n_scored']}｜适用 {app['n_applicable']}"
          f"｜排除 {app['excluded'] or '无'}")
    print(f"[ok] 冻结 cohort {cohort['n_users']} 人（指纹 {cohort['fingerprint']}）→ {out_dir}")
    return 0


def run_replay(args: argparse.Namespace) -> int:
    t0 = parse_ts(args.t0)
    if t0 is None:
        print("[error] --t0 无法解析", file=sys.stderr)
        return 2
    out_dir = Path(args.out)
    out_dir.mkdir(parents=True, exist_ok=True)

    rows, src_meta = cohort_from_silence_predictions(
        args.predictions, t0_ts=t0, protocol=args.protocol,
        score_field=args.score_field, baseline_field=args.baseline_field,
        horizon_days=PRIMARY_HORIZON,
    )
    cohort = freeze_cohort(
        rows, t0_ts=t0, horizon_days=PRIMARY_HORIZON,
        batch_id=args.batch_id, source="silence_predictions(replay)",
        out=out_dir / "cohort.json",
    )
    schedule = build_schedule(cohort, horizons=tuple(args.horizons), now_ts=args.now_ts)
    write_json(out_dir / "schedule.json", schedule)

    snapshot_root = out_dir / "snapshots"
    snapshot_meta: list[dict] = []
    for h in args.horizons:
        snapshot_meta.append(snapshot_from_timeline(
            args.timeline, args.index, cohort, horizon_days=int(h),
            out_dir=snapshot_root, snapshot_id=f"replay_h{int(h)}",
        ))
    merged_dir = out_dir / "merged"
    ingest_manifest = ingest_snapshots(snapshot_root, merged_dir)

    outcomes = build_outcomes(
        cohort,
        load_jsonl(merged_dir / "events.jsonl"),
        load_jsonl(merged_dir / "coverage.jsonl"),
        horizon_days=PRIMARY_HORIZON,
        evaluation_ts=args.now_ts,
        out=out_dir / "outcomes.csv",
    )
    result = evaluate_longitudinal(
        outcomes, top_fracs=(args.top_frac, 0.2), n_boot=args.n_boot,
        seed=args.seed, out_dir=out_dir,
    )
    result["source"] = src_meta
    result["snapshots"] = snapshot_meta
    result["ingest"] = ingest_manifest
    write_json(out_dir / "metrics.json", result)
    outputs = [out_dir / "cohort.json", out_dir / "schedule.json", out_dir / "outcomes.csv",
               out_dir / "metrics.json", merged_dir / "_manifest.json"]
    write_json(out_dir / "_manifest.json", _manifest(result, cohort, schedule, outputs))

    print(format_summary(result))
    print(f"[ok] 产出：{out_dir}")
    return 0


def run_raw(args: argparse.Namespace) -> int:
    """真实增量观察：逐次原始抓取 → 多窗口快照 → 覆盖/标签 → 评测。"""
    out_dir = Path(args.out)
    out_dir.mkdir(parents=True, exist_ok=True)
    cohort = load_cohort(args.cohort)
    schedule = build_schedule(cohort, horizons=tuple(args.horizons), now_ts=args.now_ts)
    write_json(out_dir / "schedule.json", schedule)

    snapshot_root = out_dir / "snapshots"
    snapshot_meta: list[dict] = []
    for h in args.horizons:
        snapshot_meta.append(snapshot_from_raw(
            args.raw_dir, cohort, horizon_days=int(h), out_dir=snapshot_root,
            snapshot_id=f"raw_h{int(h)}", now_ts=args.now_ts,
        ))
    merged_dir = out_dir / "merged"
    ingest_manifest = ingest_snapshots(snapshot_root, merged_dir)
    outcomes = build_outcomes(
        cohort,
        load_jsonl(merged_dir / "events.jsonl"),
        load_jsonl(merged_dir / "coverage.jsonl"),
        horizon_days=PRIMARY_HORIZON,
        evaluation_ts=args.now_ts,
        out=out_dir / "outcomes.csv",
    )
    result = evaluate_longitudinal(
        outcomes, top_fracs=(args.top_frac, 0.2), n_boot=args.n_boot,
        seed=args.seed, out_dir=out_dir,
    )
    result["source"] = {"mode": "raw_snapshots", "raw_dir": str(args.raw_dir)}
    result["snapshots"] = snapshot_meta
    result["ingest"] = ingest_manifest
    write_json(out_dir / "metrics.json", result)
    outputs = [out_dir / "schedule.json", out_dir / "outcomes.csv",
               out_dir / "metrics.json", merged_dir / "_manifest.json"]
    write_json(out_dir / "_manifest.json", _manifest(result, cohort, schedule, outputs))
    print(format_summary(result))
    print(f"[ok] 产出：{out_dir}")
    return 0


def run_snapshot(args: argparse.Namespace) -> int:
    out_dir = Path(args.out)
    cohort = load_cohort(args.cohort)
    schedule = build_schedule(cohort, horizons=tuple(args.horizons), now_ts=args.now_ts)
    write_json(out_dir / "schedule.json", schedule)
    due = due_windows(schedule)
    if not due:
        print("[skip] 还没有到期的观察窗；先按 schedule.json 排期采集")
        return 0

    merged_dir = out_dir / "merged"
    ingest_manifest = ingest_snapshots(args.snapshots, merged_dir)
    outcomes = build_outcomes(
        cohort,
        load_jsonl(merged_dir / "events.jsonl"),
        load_jsonl(merged_dir / "coverage.jsonl"),
        horizon_days=PRIMARY_HORIZON,
        evaluation_ts=args.now_ts,
        out=out_dir / "outcomes.csv",
    )
    result = evaluate_longitudinal(outcomes, top_fracs=(args.top_frac, 0.2),
                                   n_boot=args.n_boot, seed=args.seed, out_dir=out_dir)
    result["ingest"] = ingest_manifest
    write_json(out_dir / "metrics.json", result)
    print(format_summary(result))
    print(f"[ok] 产出：{out_dir}")
    return 0


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    ap = argparse.ArgumentParser(description="纵向验证 · 公开行为活跃预测（longv0）")
    sub = ap.add_subparsers(dest="mode", required=True)

    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--out", default=str(DEFAULT_ROOT))
    common.add_argument("--horizons", type=int, nargs="+", default=list(HORIZONS))
    common.add_argument("--now-ts", type=int, default=None, help="评测时刻（缺省=当前时间；回放建议显式给）")
    common.add_argument("--top-frac", type=float, default=0.10)
    common.add_argument("--n-boot", type=int, default=1000)
    common.add_argument("--seed", type=int, default=7)

    rp = sub.add_parser("replay", parents=[common], help="离线回放：历史时间线模拟纵向观察")
    rp.add_argument("--t0", required=True, help="T0 冻结时刻（ISO 或秒）")
    rp.add_argument("--predictions", default=str(PREDICTIONS))
    rp.add_argument("--protocol", default="time_extrap")
    rp.add_argument("--score-field", default="score_logreg")
    rp.add_argument("--baseline-field", default="score_heuristic")
    rp.add_argument("--batch-id", default=None)
    rp.add_argument("--timeline", default=str(TIMELINE))
    rp.add_argument("--index", default=str(INDEX))

    sn = sub.add_parser("snapshot", parents=[common], help="真实观察快照：读取已落盘的 snapshots/")
    sn.add_argument("--cohort", required=True)
    sn.add_argument("--snapshots", required=True, help="快照根目录（含 events.jsonl / coverage.jsonl）")

    rw = sub.add_parser("raw", parents=[common],
                        help="原始增量抓取：按 windows 合并 snapshots/ 并生成纵向快照")
    rw.add_argument("--cohort", required=True)
    rw.add_argument("--raw-dir", default=str(PROJECT_ROOT / "data" / "raw" / "user_profile"))

    fz = sub.add_parser("freeze", help="用已训练工件在 T0 打分并冻结队列")
    fz.add_argument("--t0", default=None, help="T0（缺省=工件 as_of_ts）")
    fz.add_argument("--model", default=str(MODEL))
    fz.add_argument("--timeline", default=str(TIMELINE))
    fz.add_argument("--out", default=str(T0_ROOT))
    fz.add_argument("--batch-id", default=None)
    fz.add_argument("--model-version", default=None)
    return ap.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    if args.mode == "freeze":
        return run_freeze(args)
    if args.now_ts is None:
        args.now_ts = int(time.time())
    if args.mode == "replay":
        return run_replay(args)
    if args.mode == "raw":
        return run_raw(args)
    return run_snapshot(args)


if __name__ == "__main__":
    raise SystemExit(main())
