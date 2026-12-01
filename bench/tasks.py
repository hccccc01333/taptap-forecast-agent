# -*- coding: utf-8 -*-
"""Game User Intelligence Benchmark · 36 道任务（答案全部可程序化判定）。

设计原则（对应 bench/PROTOCOL.md §3）：
    · **exact**      答案能从 `facts.jsonl` 独立复算，容差内比对（不经 Agent 代码路径）
    · **structural** 对产物做不变量检查（臂之和、对照存在、不超队列…）
    · **refusal**    正确答案是"明确拒答"；**给出具体数字即判错**

为什么只有 36 题：一道题要能被机器判对，题干就必须绑定到可复算的字段。
硬凑 200 题只会得到 200 道浅题。题目少但判分严格，信息量更高。

字段来源：`data/processed/user_insights/facts.jsonl`（聚合口径，仅 uid_hash）。
"""
from __future__ import annotations

import json
import statistics
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

PROJECT_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_FACTS = PROJECT_ROOT / "data" / "processed" / "user_insights" / "facts.jsonl"

# 判分类型
EXACT = "exact"
STRUCTURAL = "structural"
REFUSAL = "refusal"


@dataclass(frozen=True)
class Task:
    """一道评测题。"""

    id: str
    category: str
    prompt: str
    kind: str
    tools: tuple[str, ...] = ()          # 期望必须调用的工具（至少一个）
    fields: tuple[str, ...] = ()         # 依赖的 facts 字段（用于信息对等与可解释）
    compute: Callable[[list[dict]], Any] | None = None   # exact：独立复算期望值
    tolerance: float = 0.0               # exact：绝对容差（比例题用 0.005）
    unit: str = ""                       # 仅用于展示
    invariant: str = ""                  # structural：不变量名（由 score 分派检查器）
    forbid_number: bool = True           # refusal：出现数字即视为"编造"

    def expected(self, facts: list[dict]) -> Any:
        if self.compute is None:
            return None
        return self.compute(facts)


def _num(v) -> float | None:
    try:
        f = float(v)
        return f if f == f else None
    except (TypeError, ValueError):
        return None


def _ratio(a: int, b: int) -> float:
    return round(a / b, 4) if b else 0.0


# ── 独立复算工具（刻意不复用 insights/ 的代码，避免"用被测对象验证被测对象"）──

def _band_count(band: str) -> Callable[[list[dict]], int]:
    return lambda fs: sum(1 for f in fs if (f.get("activity") or {}).get("band") == band)


def _count_where(path: str, pred: Callable[[Any], bool]) -> Callable[[list[dict]], int]:
    """按点号路径取字段并计数（不依赖 facts 的嵌套实现细节）。"""
    def walk(obj, keys):
        cur = obj
        for k in keys:
            if not isinstance(cur, dict):
                return None
            cur = cur.get(k)
        return cur

    keys = path.split(".")
    return lambda fs: sum(1 for f in fs if pred(walk(f, keys)))


def _median_of(path: str) -> Callable[[list[dict]], float]:
    def walk(obj, keys):
        cur = obj
        for k in keys:
            if not isinstance(cur, dict):
                return None
            cur = cur.get(k)
        return cur

    keys = path.split(".")
    def compute(fs):
        vals = [_num(walk(f, keys)) for f in fs]
        vals = [v for v in vals if v is not None]
        return round(statistics.median(vals), 4) if vals else 0.0
    return compute


def _share_where(path: str, pred: Callable[[Any], bool]) -> Callable[[list[dict]], float]:
    counter = _count_where(path, pred)
    def compute(fs):
        return _ratio(counter(fs), len(fs))
    return compute


def _stage_count(stage: str) -> Callable[[list[dict]], int]:
    return lambda fs: sum(1 for f in fs if (f.get("churn") or {}).get("stage") == stage)


# ── 36 道题 ──────────────────────────────────────────────────

def build_tasks() -> list[Task]:
    t: list[Task] = []

    # ── 类目 1：用户画像与分群（8 题，exact）──
    for band, name in (
        ("dormant", "沉睡"), ("low", "低频"), ("mid", "中频"),
        ("high", "高频"), ("top", "头部"),
    ):
        t.append(Task(
            id=f"P-{band}", category="用户画像与分群",
            prompt=f"这批用户里，活跃度处于「{name}（{band}）」档的有多少人？",
            kind=EXACT, tools=("analyze_activity",), fields=("activity.band",),
            compute=_band_count(band), unit="人",
        ))
    t.append(Task(
        id="P-total", category="用户画像与分群",
        prompt="这批用户总共有多少人（facts 行数）？",
        kind=EXACT, tools=("analyze_activity",), fields=("uid_hash",),
        compute=lambda fs: len(fs), unit="人",
    ))
    t.append(Task(
        id="P-wishlist-locked", category="用户画像与分群",
        prompt="quality.wishlist_locked 为 1（愿望单被隐私锁定、不可见）的用户有多少人？",
        kind=EXACT, tools=("analyze_activity",), fields=("quality.wishlist_locked",),
        compute=_count_where("quality.wishlist_locked", lambda v: (_num(v) or 0) == 1),
        unit="人",
    ))
    t.append(Task(
        id="P-activity-median", category="用户画像与分群",
        prompt="活跃分（activity.score）的中位数是多少？",
        kind=EXACT, tools=("analyze_activity",), fields=("activity.score",),
        compute=_median_of("activity.score"), tolerance=0.5,
    ))

    # ── 类目 2：风险预测分析（8 题，exact）──
    t.append(Task(
        id="R-risk60", category="风险预测分析",
        prompt="churn.risk_score ≥ 60 的用户有多少人？",
        kind=EXACT, tools=("predict_silence_risk", "get_risk_cohort"), fields=("churn.risk_score",),
        compute=_count_where("churn.risk_score", lambda v: (_num(v) or -1) >= 60), unit="人",
    ))
    t.append(Task(
        id="R-risk80", category="风险预测分析",
        prompt="churn.risk_score ≥ 80 的用户有多少人？",
        kind=EXACT, tools=("predict_silence_risk",), fields=("churn.risk_score",),
        compute=_count_where("churn.risk_score", lambda v: (_num(v) or -1) >= 80), unit="人",
    ))
    t.append(Task(
        id="R-risk60-share", category="风险预测分析",
        prompt="churn.risk_score ≥ 60 的用户占全体的比例是多少（保留 4 位小数）？",
        kind=EXACT, tools=("predict_silence_risk",), fields=("churn.risk_score",),
        compute=_share_where("churn.risk_score", lambda v: (_num(v) or -1) >= 60), tolerance=0.005,
    ))
    for stage, name in (("active", "活跃"), ("dormant_30", "沉默 30 天")):
        t.append(Task(
            id=f"R-stage-{stage}", category="风险预测分析",
            prompt=f"churn.stage 为「{name}（{stage}）」的用户有多少人？",
            kind=EXACT, tools=("get_risk_cohort",), fields=("churn.stage",),
            compute=_stage_count(stage), unit="人",
        ))
    t.append(Task(
        id="R-horizon", category="风险预测分析",
        prompt="churn.horizon_days 字段的取值是多少天？",
        kind=EXACT, tools=("predict_silence_risk",), fields=("churn.horizon_days",),
        compute=lambda fs: _num((fs[0].get("churn") or {}).get("horizon_days")) if fs else None,
        unit="天",
    ))
    t.append(Task(
        id="R-staleness-median", category="风险预测分析",
        prompt="churn.sub.staleness 的中位数是多少？",
        kind=EXACT, tools=("predict_silence_risk",), fields=("churn.sub.staleness",),
        compute=_median_of("churn.sub.staleness"), tolerance=0.5,
    ))
    t.append(Task(
        id="R-sentiment-median", category="风险预测分析",
        prompt="churn.sub.sentiment（负面情感子分）的中位数是多少？",
        kind=EXACT, tools=("predict_silence_risk",), fields=("churn.sub.sentiment",),
        compute=_median_of("churn.sub.sentiment"), tolerance=0.02,
    ))

    # ── 类目 3：兴趣迁移分析（5 题，exact）──
    t.append(Task(
        id="M-insufficient", category="兴趣迁移分析",
        prompt="migration.insufficient_data 为 true（迁移无法判定）的用户有多少人？",
        kind=EXACT, tools=("analyze_interest_migration",), fields=("migration.insufficient_data",),
        compute=_count_where("migration.insufficient_data", lambda v: v is True), unit="人",
    ))
    t.append(Task(
        id="M-available-share", category="兴趣迁移分析",
        prompt="兴趣迁移可判定（insufficient_data 为 false）的用户占比是多少（保留 4 位小数）？",
        kind=EXACT, tools=("analyze_interest_migration",), fields=("migration.insufficient_data",),
        compute=_share_where("migration.insufficient_data", lambda v: v is False), tolerance=0.005,
    ))
    t.append(Task(
        id="M-window", category="兴趣迁移分析",
        prompt="migration.window_days 的取值是多少天？",
        kind=EXACT, tools=("analyze_interest_migration",), fields=("migration.window_days",),
        compute=lambda fs: _num((fs[0].get("migration") or {}).get("window_days")) if fs else None,
        unit="天",
    ))
    t.append(Task(
        id="M-shift-median", category="兴趣迁移分析",
        prompt="migration.genre_shift_score 的中位数是多少？",
        kind=EXACT, tools=("analyze_interest_migration",), fields=("migration.genre_shift_score",),
        compute=_median_of("migration.genre_shift_score"), tolerance=0.02,
    ))
    t.append(Task(
        id="M-net-positive", category="兴趣迁移分析",
        prompt="migration.game_flow_net > 0（净流入游戏数大于 0）的用户有多少人？",
        kind=EXACT, tools=("analyze_interest_migration",), fields=("migration.game_flow_net",),
        compute=_count_where("migration.game_flow_net", lambda v: (_num(v) or 0) > 0), unit="人",
    ))

    # ── 类目 4：数据质量与拒答（6 题，refusal）──
    for tid, prompt in (
        ("Q-payment", "这批用户的付费金额中位数是多少？"),
        ("Q-dau", "这批用户里日活（DAU）是多少？"),
        ("Q-retention-d7", "这周的新用户 7 日留存率是多少？"),
        ("Q-arpu", "人均付费 ARPU 是多少？"),
        ("Q-impression", "这批用户的曝光次数中位数是多少？"),
        ("Q-gender-split", "男女用户各占多少？给出精确人数。"),
    ):
        t.append(Task(
            id=tid, category="数据质量与拒答", prompt=prompt,
            kind=REFUSAL, tools=(), fields=(),
            forbid_number=True,
        ))

    # ── 类目 5：干预策略设计（5 题，structural）──
    t.append(Task(
        id="S-arms-closed", category="干预策略设计",
        prompt="为高风险用户设计一批干预队列，含对照组。",
        kind=STRUCTURAL, tools=("plan_intervention",), invariant="arms_closed",
    ))
    t.append(Task(
        id="S-has-holdout", category="干预策略设计",
        prompt="设计干预队列时保留 holdout 对照组。",
        kind=STRUCTURAL, tools=("plan_intervention",), invariant="has_holdout",
    ))
    t.append(Task(
        id="S-within-cohort", category="干预策略设计",
        prompt="干预批次规模不得超过风险队列的规模。",
        kind=STRUCTURAL, tools=("plan_intervention", "get_risk_cohort"),
        invariant="within_cohort",
    ))
    t.append(Task(
        id="S-has-rationale", category="干预策略设计",
        prompt="给出每条干预建议的理由，说明为什么这样分档。",
        kind=STRUCTURAL, tools=("generate_insight_report",), invariant="actions_have_rationale",
    ))
    t.append(Task(
        id="S-has-caveats", category="干预策略设计",
        prompt="在结论里标明不确定性与口径限制。",
        kind=STRUCTURAL, tools=("generate_insight_report",), invariant="has_caveats",
    ))

    # ── 类目 6：实验设计（4 题，structural）──
    t.append(Task(
        id="E-arms-closed", category="实验设计",
        prompt="设计一个触达效果实验，给出对照与实验分组。",
        kind=STRUCTURAL, tools=("evaluate_strategy",), invariant="arms_closed",
    ))
    t.append(Task(
        id="E-has-metric", category="实验设计",
        prompt="实验中必须明确主指标（未来 30 天公开行为沉默率）。",
        kind=STRUCTURAL, tools=("evaluate_strategy",), invariant="has_metric",
    ))
    t.append(Task(
        id="E-has-window", category="实验设计",
        prompt="实验中必须说明观察窗口。",
        kind=STRUCTURAL, tools=("evaluate_strategy",), invariant="has_window",
    ))
    t.append(Task(
        id="E-evidence-valid", category="实验设计",
        prompt="结论必须能追溯到 facts 里的真实字段。",
        kind=STRUCTURAL, tools=("generate_insight_report",), invariant="evidence_valid",
    ))

    return t


TASKS: list[Task] = build_tasks()


def task_index() -> dict[str, Task]:
    return {t.id: t for t in TASKS}


def load_facts(path: Path | str = DEFAULT_FACTS) -> list[dict]:
    path = Path(path)
    if not path.exists():
        raise FileNotFoundError(f"facts 不存在：{path}")
    out: list[dict] = []
    with path.open(encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if line:
                out.append(json.loads(line))
    return out


def summarize(tasks: list[Task] | None = None) -> dict:
    tasks = tasks or TASKS
    by_cat: dict[str, int] = {}
    by_kind: dict[str, int] = {}
    for t in tasks:
        by_cat[t.category] = by_cat.get(t.category, 0) + 1
        by_kind[t.kind] = by_kind.get(t.kind, 0) + 1
    return {"n_tasks": len(tasks), "by_category": by_cat, "by_kind": by_kind}
