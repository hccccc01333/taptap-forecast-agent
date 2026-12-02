#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""跑 Agent Harness 对照实验：36 题 × 8 架构，按 PROTOCOL.md 判分与统计。

用法（仓库根目录）：
    python -m bench.run_bench --model mock                     # 管道验证（不看能力结论）
    python -m bench.run_bench --model llm --arms A01,A03,A05 --limit 6
    python -m bench.run_bench --model llm --repeat 3           # 全量（很慢）

产出（默认 data/processed/bench/，本地不入库）：
    records.json   逐「架构 × 题」记录（判分 + 成本）
    summary.json   逐架构 7 维度汇总 + 预注册配对比较 + CI
"""
from __future__ import annotations

import argparse
import json
import random
import sys
import time
from pathlib import Path

from .arms import ARM_IDS, ARM_NAMES, run_arm
from .score import aggregate_scores, score_task
from .tasks import TASKS, load_facts
from .tools import TOOL_DEFAULT_ARGS  # noqa: F401  便于排错时手动调工具

PROJECT_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_OUT = PROJECT_ROOT / "data" / "processed" / "bench"

# 预注册的配对比较（PROTOCOL §1）
PREREGISTERED = (("A05", "A01"), ("A05", "A03"))


def parse_arms(text: str) -> list[str]:
    out = [a.strip().upper() for a in (text or "").split(",") if a.strip()]
    bad = [a for a in out if a not in ARM_IDS]
    if bad:
        raise ValueError(f"未知架构：{bad}（支持 {ARM_IDS}）")
    return out or list(ARM_IDS)


def build_model(mode: str):
    if mode == "mock":
        return None
    from harness.model import LLMAdapter      # 延迟导入：mock 模式不依赖 requests

    return LLMAdapter(json_mode=True, temperature=0.0, max_retries=4,
                      backoff=2.0, timeout=120)


def paired_bootstrap(a: list[int], b: list[int], *, n_boot: int = 10000,
                     seed: int = 7) -> dict:
    """配对差值的 bootstrap 区间（a、b 为同题下的 0/1 通过标记）。"""
    if len(a) != len(b) or not a:
        raise ValueError("配对样本需等长且非空")
    diffs = [x - y for x, y in zip(a, b)]
    point = sum(diffs) / len(diffs)
    rng = random.Random(seed)
    boots = []
    n = len(diffs)
    for _ in range(n_boot):
        s = sum(diffs[rng.randrange(n)] for _ in range(n))
        boots.append(s / n)
    boots.sort()
    lo = boots[int(0.025 * n_boot)]
    hi = boots[int(0.975 * n_boot) - 1]
    # 显著性 = 95%CI 不含 0（两个方向都算），并显式给出方向
    if lo > 0:
        verdict = "a_better"
    elif hi < 0:
        verdict = "b_better"
    else:
        verdict = "inconclusive"
    return {
        "n_pairs": n,
        "delta": round(point, 4),
        "ci_low": round(lo, 4),
        "ci_high": round(hi, 4),
        "frac_positive": round(sum(1 for d in boots if d > 0) / n_boot, 4),
        "significant": verdict != "inconclusive",
        "verdict": verdict,
    }


def _load_done(path: Path) -> tuple[list[dict], set]:
    """读已有 checkpoint，返回 (records, 已完成的 (arm,task,repeat) 集合)。"""
    if not path.exists():
        return [], set()
    out: list[dict] = []
    done: set = set()
    with path.open(encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                r = json.loads(line)
            except ValueError:
                continue          # 最后一行可能是被打断的半行，忽略
            out.append(r)
            done.add((r.get("arm"), r.get("task_id"), r.get("repeat")))
    return out, done


def run_bench(*, arms: list[str], tasks: list, facts: list[dict], model,
              max_steps: int, repeat: int, progress=print,
              checkpoint_path: Path | None = None,
              retry_errors: bool = False) -> dict:
    records: list[dict] = []
    done: set = set()
    if checkpoint_path is not None:
        records, done = _load_done(checkpoint_path)
        if retry_errors and records:
            kept = [r for r in records if not r.get("error")]
            dropped = len(records) - len(kept)
            if dropped:
                with checkpoint_path.open("w", encoding="utf-8") as f:
                    for r in kept:
                        f.write(json.dumps(r, ensure_ascii=False) + "\n")
                records = kept
                done = {(r.get("arm"), r.get("task_id"), r.get("repeat")) for r in kept}
                progress(f"[retry] 丢弃 {dropped} 条失败记录，将重跑")
        if done:
            progress(f"[resume] 已完成 {len(records)} 条记录，跳过对应组合")
    t_start = time.time()
    for arm in arms:
        progress(f"[arm] {arm} {ARM_NAMES[arm]} …")
        for i, task in enumerate(tasks, 1):
            for r in range(repeat):
                if (arm, task.id, r) in done:
                    continue
                res = run_arm(arm, task, facts, model=model, max_steps=max_steps)
                scored = score_task(task, text=res.answer, artifacts=res.artifacts, facts=facts)
                rec = {
                    "arm": arm, "task_id": task.id, "category": task.category,
                    "kind": task.kind, "repeat": r,
                    "passed": scored["passed"], "detail": scored.get("detail", ""),
                    "expected": scored.get("expected"),
                    "steps": res.steps, "tool_calls": res.tool_calls,
                    "tokens": res.tokens, "cost_usd": res.cost_usd,
                    "elapsed_s": res.elapsed_s, "error": res.error,
                }
                records.append(rec)
                done.add((arm, task.id, r))
                if checkpoint_path is not None:
                    with checkpoint_path.open("a", encoding="utf-8") as f:
                        f.write(json.dumps(rec, ensure_ascii=False) + "\n")
                        f.flush()
            if i % 6 == 0 or i == len(tasks):
                arm_recs = [x for x in records if x["arm"] == arm]
                rate = sum(1 for x in arm_recs if x["passed"]) / len(arm_recs)
                progress(f"       {i}/{len(tasks)} 题｜当前通过率 {rate:.1%}")

    # 逐架构汇总
    summary: dict[str, dict] = {}
    for arm in arms:
        recs = [x for x in records if x["arm"] == arm]
        agg = aggregate_scores(recs)
        cost = sum(x["cost_usd"] for x in recs)
        n_succ = sum(1 for x in recs if x["passed"])
        agg.update({
            "arm": arm, "name": ARM_NAMES[arm],
            "mean_steps": round(sum(x["steps"] for x in recs) / len(recs), 2),
            "mean_tool_calls": round(sum(x["tool_calls"] for x in recs) / len(recs), 2),
            "total_tokens": sum(x["tokens"] for x in recs),
            "total_cost_usd": round(cost, 6),
            "cost_per_success": (round(cost / n_succ, 6) if n_succ else None),
            "n_success": n_succ,
            "errors": sum(1 for x in recs if x["error"]),
        })
        summary[arm] = agg

    # 预注册配对比较
    comparisons: dict[str, dict] = {}
    for a, b in PREREGISTERED:
        if a not in arms or b not in arms:
            continue
        ra = {x["task_id"]: x["passed"] for x in records if x["arm"] == a}
        rb = {x["task_id"]: x["passed"] for x in records if x["arm"] == b}
        common = sorted(set(ra) & set(rb))
        if not common:
            continue
        comparisons[f"{a}_vs_{b}"] = paired_bootstrap(
            [int(ra[t]) for t in common], [int(rb[t]) for t in common]
        )

    return {
        "config": {"arms": arms, "n_tasks": len(tasks), "repeat": repeat,
                   "max_steps": max_steps,
                   "model": "mock" if model is None else getattr(model, "model", "llm")},
        "summary": summary,
        "comparisons": comparisons,
        "elapsed_s": round(time.time() - t_start, 1),
        "records": records,
    }


def format_report(result: dict) -> str:
    lines = []
    cfg = result["config"]
    lines.append(f"[info] 架构 {len(cfg['arms'])} 组｜题 {cfg['n_tasks']}｜repeat {cfg['repeat']}"
                 f"｜模型 {cfg['model']}｜max_steps {cfg['max_steps']}")
    if cfg["model"] == "mock":
        lines.append("[warn] mock 模式＝plumbing_only：只能验证管道与成本结构，"
                     "不能据此判断哪种架构更聪明（见 PROTOCOL §5）")
    lines.append(f"       {'架构':<6}{'名称':<20}{'成功率':>7}{'事实':>7}{'拒答':>7}{'结构':>7}"
                 f"{'步数':>6}{'工具':>6}{'tokens':>9}")
    for arm, s in result["summary"].items():
        def fmt(v):
            return "—" if v is None else f"{v:.2f}"
        lines.append(
            f"       {arm:<6}{s['name'][:18]:<20}{s['task_success_rate']:>7.2f}"
            f"{fmt(s.get('fact_correct_rate')):>7}{fmt(s.get('refusal_correct_rate')):>7}"
            f"{fmt(s.get('structural_rate')):>7}{s['mean_steps']:>6.1f}"
            f"{s['mean_tool_calls']:>6.1f}{s['total_tokens']:>9d}"
        )
    for pair, c in result["comparisons"].items():
        tag = {"a_better": "显著：前者更好", "b_better": "显著：后者更好",
               "inconclusive": "不显著（CI 含 0）"}[c.get("verdict", "inconclusive")]
        lines.append(
            f"[比较] {pair}：Δ成功率 {c['delta']:+.3f}"
            f" [95%CI {c['ci_low']:+.3f}, {c['ci_high']:+.3f}] → {tag}"
        )
    lines.append(f"[done] 耗时 {result['elapsed_s']}s")
    return "\n".join(lines)


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    ap = argparse.ArgumentParser(description="Agent Harness 对照实验（36 题 × 8 架构）")
    ap.add_argument("--arms", default=",".join(ARM_IDS), help="对照组，逗号分隔")
    ap.add_argument("--model", choices=("mock", "llm"), default="mock")
    ap.add_argument("--limit", type=int, default=0, help="只跑前 N 题（0=全部）")
    ap.add_argument("--kinds", default="", help="按题型筛选，逗号分隔：exact,refusal,structural")
    ap.add_argument("--per-kind", type=int, default=0,
                    help="每个题型各取前 N 题（0=不限）；用于缩小编制的可信子集")
    ap.add_argument("--repeat", type=int, default=1)
    ap.add_argument("--max-steps", type=int, default=6)
    ap.add_argument("--retry-errors", action="store_true",
                    help="把断点里带 error 的记录视为未完成并重跑（网络故障后必用）")
    ap.add_argument("--out", default=str(DEFAULT_OUT))
    return ap.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    try:
        arms = parse_arms(args.arms)
    except ValueError as exc:
        print(f"[stop] {exc}", file=sys.stderr)
        return 2
    if args.repeat < 1:
        print("[stop] --repeat 需 ≥ 1", file=sys.stderr)
        return 2

    try:
        facts = load_facts()
    except FileNotFoundError as exc:
        print(f"[stop] {exc}（判分与作答都需要 facts.jsonl）", file=sys.stderr)
        return 2

    tasks = list(TASKS)
    if args.kinds:
        want = {k.strip() for k in args.kinds.split(",") if k.strip()}
        bad = want - {"exact", "refusal", "structural"}
        if bad:
            print(f"[stop] 未知题型：{bad}", file=sys.stderr)
            return 2
        tasks = [t for t in tasks if t.kind in want]
    if args.per_kind > 0:
        picked: list = []
        for kind in ("exact", "refusal", "structural"):
            picked += [t for t in tasks if t.kind == kind][: args.per_kind]
        tasks = picked
    if args.limit:
        tasks = tasks[: args.limit]
    if not tasks:
        print("[stop] 筛选后没有题目", file=sys.stderr)
        return 2
    try:
        model = build_model(args.model)
    except Exception as exc:  # ModelConfigError 等
        print(f"[stop] 模型配置失败：{exc}", file=sys.stderr)
        return 2

    out_dir_pre = Path(args.out)
    out_dir_pre.mkdir(parents=True, exist_ok=True)
    ckpt = out_dir_pre / "records.jsonl"
    result = run_bench(arms=arms, tasks=tasks, facts=facts, model=model,
                       max_steps=args.max_steps, repeat=args.repeat,
                       checkpoint_path=ckpt, retry_errors=args.retry_errors)
    print(format_report(result))

    out_dir = Path(args.out)
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "records.json").write_text(
        json.dumps(result["records"], ensure_ascii=False, indent=1), encoding="utf-8")
    (out_dir / "summary.json").write_text(
        json.dumps({k: v for k, v in result.items() if k != "records"},
                   ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"[ok] → {out_dir}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
