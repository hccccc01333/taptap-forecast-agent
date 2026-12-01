# -*- coding: utf-8 -*-
"""沉默预测 · 训练面板的覆盖污染审计（Coverage-aware panel audit）。

要回答的问题
------------
`panel.py` 只用 `fetched_at` 做右截断（保证「抓取发生在窗尾之后」），
**但它不保证「窗口内的事件真的被翻页翻到了」**。而分页可见范围有限：
某用户的资料页写着"38 条评价"，实际只返回 0~N 条（截断）。

后果的方向是确定的：截图丢的是**最旧**的事件，而标签窗口 (T, T+h] 正好落在
那一段 → **真发过内容的用户被标成沉默（y=1）**，阳性率被抬高、标签带噪。

已知口径差异（必须一起读）
--------------------------
真实验收 `longitudinal/outcomes.py` 用的是「两次快照 + 显式 observed_at」，
能区分「看了没有」和「没看到」；训练面板只有单次抓取，做不到。
本模块不去补这个能力，而是**量化这个差异有多大**：把「活动面被截断」的用户整体
剔除后重跑评测，看 AUC / ΔAUC 是否显著变化。

局限（不要外推）
----------------
1. 主 JSON 对 487 名 T+30 队列用户已被 2026-12-01 的重抓覆盖，因此这些用户的
   截断状态反映的是 **12-01 那次抓取**，不是其锚点当时的抓取；其余用户是最初抓取。
2. 剔除是「一刀切」：被剔除用户里也有标签正确的人，所以这是**敏感性分析**，
   不是「修正后的正确答案」。
3. 事件数与截断判定共用同一份公开数据，无法独立验证。

用法（仓库根目录）：
    python -m silence_risk.panel_audit
    python -m silence_risk.panel_audit --out data/processed/silence_audit
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

# 只有这四个面会产出进入时间线的事件，也只有它们能污染标签
ACTIVITY_SURFACES = ("feed_review", "feed_moment", "wishlist", "badge")
# 资料页声明的总数 → 对应数据面（与 user_features/extract_features.TRUNCATION_MAP 同源）
_COUNT_FOR_SURFACE = {
    "feed_review": "created_review_count",
    "feed_moment": "created_moment_count",
    "badge": "badges_count",
}

PROJECT_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_RAW = PROJECT_ROOT / "data" / "raw" / "user_profile"
DEFAULT_OUT = PROJECT_ROOT / "data" / "processed" / "silence_audit"


def _int(v) -> int:
    try:
        return int(v)
    except (TypeError, ValueError):
        return 0


def activity_degradation(raw_dir: Path) -> dict[str, list[str]]:
    """逐用户判定「活动面是否被截断/报错」→ {uid: [原因...]}；无问题的用户不出现在结果里。"""
    raw_dir = Path(raw_dir)
    out: dict[str, list[str]] = {}
    for path in sorted(raw_dir.glob("h_*.json")):
        uid = path.stem
        try:
            rec = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        surfaces = rec.get("surfaces") or {}
        errors = rec.get("errors") or {}
        reasons: list[str] = []
        for surface in ACTIVITY_SURFACES:
            if surface in errors:
                reasons.append(surface + ":error")
                continue
            stat_key = _COUNT_FOR_SURFACE.get(surface)
            if stat_key is None:
                continue
            stat = (surfaces.get("detail") or {}).get("stat") or {}
            total = stat.get(stat_key)
            if total is None:
                continue
            got = len(surfaces.get(surface) or [])
            if got < _int(total):
                reasons.append(surface + ":truncated")
        if reasons:
            out[uid] = reasons
    return out


def _summarize_uint(panel, uids: set[str]) -> dict:
    """一组用户在面板上的规模与沉默率（看缺失是否与活跃度有关）。"""
    import pandas as pd  # noqa: F401 - 保持与 panel 一致的依赖

    mask = panel["uid_hash"].isin(uids)
    sub = panel[mask]
    return {
        "n_users": int(sub["uid_hash"].nunique()) if len(sub) else 0,
        "n_samples": int(len(sub)),
        "silent_rate": round(float(sub["label"].mean()), 4) if len(sub) else None,
    }


def run_audit(*, raw_dir: Path, seed: int = 7, n_boot: int = 300) -> dict:
    """跑两臂：全量面板 vs 剔除「活动面受损」用户；返回对比结果。"""
    from .panel import PanelConfig, build_panel, load_jsonl
    from .run_silence import DEFAULT_INDEX, DEFAULT_TIMELINE
    from .run_silence import run_all

    degraded = activity_degradation(raw_dir)
    degraded_uids = set(degraded)

    timeline = load_jsonl(DEFAULT_TIMELINE)
    index = load_jsonl(DEFAULT_INDEX)
    cfg = PanelConfig()
    panel, _stats = build_panel(timeline, index, cfg)
    all_uids = set(panel["uid_hash"].unique())

    degraded_in_panel = degraded_uids & all_uids
    clean_uids = all_uids - degraded_uids

    arms = {}
    for name, exclude in (("all", None), ("clean", degraded_in_panel)):
        run = run_all(
            timeline_path=DEFAULT_TIMELINE,
            index_path=DEFAULT_INDEX,
            cfg=cfg,
            seed=seed,
            n_boot=n_boot,
            exclude_uids=exclude,
        )
        te = run["protocols"]["time_extrap"]
        gc = run["protocols"][f"group_cv{run['config']['cv']}"]
        arms[name] = {
            "n_users": int(run["stats"]["n_users_used"]),
            "n_samples": int(run["stats"]["n_samples"]),
            "excluded_users": len(exclude) if exclude else 0,
            "time_extrap": {
                "n_eval": te["n_eval"],
                "auc_logreg": te["scorers"]["logreg"]["roc_auc"],
                "auc_hgb": te["scorers"]["hgb"]["roc_auc"],
                "auc_baseline": te["scorers"]["heuristic"]["roc_auc"],
                "delta_logreg": te["deltas"]["logreg_vs_heuristic"],
            },
            "group_cv": {
                "n_eval": gc["n_eval"],
                "auc_logreg": gc["scorers"]["logreg"]["roc_auc"],
                "auc_baseline": gc["scorers"]["heuristic"]["roc_auc"],
            },
        }

    d_te = arms["clean"]["time_extrap"]["auc_logreg"] - arms["all"]["time_extrap"]["auc_logreg"]
    d_gc = arms["clean"]["group_cv"]["auc_logreg"] - arms["all"]["group_cv"]["auc_logreg"]
    return {
        "degradation": {
            "n_users_total": len(all_uids),
            "n_users_degraded": len(degraded_in_panel),
            "share_degraded": round(len(degraded_in_panel) / len(all_uids), 4) if all_uids else None,
            "by_reason": _count_reasons(degraded, degraded_in_panel),
            "degraded_panel": _summarize_uint(panel, degraded_in_panel),
            "clean_panel": _summarize_uint(panel, clean_uids),
        },
        "arms": arms,
        "impact": {
            "time_extrap_auc_delta": round(d_te, 4),
            "group_cv_auc_delta": round(d_gc, 4),
        },
        "caveats": [
            "主 JSON 对 487 名 T+30 队列用户已被 2026-12-01 重抓覆盖，其截断状态反映 12-01 那次抓取",
            "剔除是一刀切敏感性分析，不代表「修正后的正确答案」",
            "事件数与截断判定同源，无法独立验证",
        ],
    }


def _count_reasons(degraded: dict[str, list[str]], keep: set[str]) -> dict[str, int]:
    out: dict[str, int] = {}
    for uid, reasons in degraded.items():
        if uid not in keep:
            continue
        for r in reasons:
            out[r] = out.get(r, 0) + 1
    return dict(sorted(out.items(), key=lambda kv: -kv[1]))


def format_report(result: dict) -> str:
    d, a, im = result["degradation"], result["arms"], result["impact"]
    lines = [
        f"[info] 面板用户 {d['n_users_total']}｜活动面受损 {d['n_users_degraded']}"
        f"（{d['share_degraded']:.1%}）",
        "       受损原因：" + ("｜".join(f"{k} {v}" for k, v in d["by_reason"].items()) or "无"),
        f"[info] 受损组：样本 {d['degraded_panel']['n_samples']}"
        f"｜沉默率 {d['degraded_panel']['silent_rate']}"
        f"　干净组：样本 {d['clean_panel']['n_samples']}"
        f"｜沉默率 {d['clean_panel']['silent_rate']}",
    ]
    for name, label in (("all", "全量面板（现行）"), ("clean", "剔除受损用户")):
        arm = a[name]
        te, gc = arm["time_extrap"], arm["group_cv"]
        lines.append(
            f"[{name:<5}] {label}：用户 {arm['n_users']}｜样本 {arm['n_samples']}"
            f"｜时间外推 AUC {te['auc_logreg']:.4f}（基线 {te['auc_baseline']:.4f}）"
            f"｜同期 OOF AUC {gc['auc_logreg']:.4f}"
        )
        if name == "all":
            dl = te["delta_logreg"]
            lines.append(
                f"        ΔAUC {dl['delta']:+.4f} [{dl['ci_low']:+.4f}, {dl['ci_high']:+.4f}]"
            )
    lines.append(
        f"[结论] 剔除受损用户后：时间外推 AUC 变化 {im['time_extrap_auc_delta']:+.4f}"
        f"｜同期 OOF 变化 {im['group_cv_auc_delta']:+.4f}"
    )
    lines.append("[note] " + result["caveats"][0])
    return "\n".join(lines)


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    ap = argparse.ArgumentParser(description="训练面板的覆盖污染审计（敏感性分析）")
    ap.add_argument("--raw-dir", default=str(DEFAULT_RAW))
    ap.add_argument("--out", default=str(DEFAULT_OUT))
    ap.add_argument("--seed", type=int, default=7)
    ap.add_argument("--n-boot", type=int, default=300)
    return ap.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    try:
        result = run_audit(raw_dir=Path(args.raw_dir), seed=args.seed, n_boot=args.n_boot)
    except (ValueError, FileNotFoundError) as exc:
        print(f"[stop] 审计失败：{exc}", file=sys.stderr)
        return 2
    print(format_report(result))
    out_dir = Path(args.out)
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "audit.json").write_text(
        json.dumps(result, ensure_ascii=False, indent=1), encoding="utf-8"
    )
    print(f"[done] → {out_dir / 'audit.json'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
