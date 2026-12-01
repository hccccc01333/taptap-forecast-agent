# -*- coding: utf-8 -*-
"""Bench 工具层：在 `facts.jsonl` 上做确定性计算，供 8 个架构对照组共用。

为什么不复用 `harness/tools/insight.py`：
    生产工具依赖 L3 产物契约与 Registry 校验，体积大、耦合多；benchmark 要比较的是
    **编排架构**，工具应当简单、确定、可复算。所以这里提供一层"薄工具"：
    同样的业务语义（活跃度 / 风险 / 迁移 / 圈人 / 干预 / 实验 / 报告），
    但实现是不带 LLM 的纯函数，任何架构拿到的工具能力完全一致。

契约：每个工具 `(facts, **kwargs) -> dict`，返回 JSON 可序列化结果；
失败抛 `ToolError`（参数不合法 / 前置条件不足）。
"""
from __future__ import annotations

import statistics
from typing import Any, Callable

from .tasks import REFUSAL, STRUCTURAL, Task


class ToolError(Exception):
    """工具调用失败（参数不合法、前置条件不足等）。"""


def _num(v) -> float | None:
    try:
        f = float(v)
        return f if f == f else None
    except (TypeError, ValueError):
        return None


def _get(obj, path: str):
    cur = obj
    for k in path.split("."):
        if not isinstance(cur, dict):
            return None
        cur = cur.get(k)
    return cur


def _count(facts: list[dict], path: str, pred: Callable[[Any], bool]) -> int:
    return sum(1 for f in facts if pred(_get(f, path)))


def _median(facts: list[dict], path: str) -> float | None:
    vals = [_num(_get(f, path)) for f in facts]
    vals = [v for v in vals if v is not None]
    return round(statistics.median(vals), 4) if vals else None


# ── 8 个工具（与生产工具同名，语义对齐）───────────────────────

def get_user_behavior(facts: list[dict], *, uid_hash: str) -> dict:
    if not uid_hash:
        raise ToolError("缺少参数 uid_hash")
    for f in facts:
        if f.get("uid_hash") == uid_hash:
            return {
                "uid_hash": uid_hash,
                "activity_band": _get(f, "activity.band"),
                "churn_stage": _get(f, "churn.stage"),
                "risk_score": _get(f, "churn.risk_score"),
            }
    raise ToolError(f"查无此人：{uid_hash}")


def analyze_activity(facts: list[dict]) -> dict:
    bands: dict[str, int] = {}
    for f in facts:
        b = _get(f, "activity.band")
        if b:
            bands[b] = bands.get(b, 0) + 1
    return {
        "n_users": len(facts),
        "bands": dict(sorted(bands.items())),
        "activity_score_median": _median(facts, "activity.score"),
    }


def analyze_interest_migration(facts: list[dict]) -> dict:
    insufficient = _count(facts, "migration.insufficient_data", lambda v: v is True)
    return {
        "n_users": len(facts),
        "insufficient_data": insufficient,
        "available": len(facts) - insufficient,
        "window_days": _get(facts[0], "migration.window_days") if facts else None,
        "genre_shift_median": _median(facts, "migration.genre_shift_score"),
    }


def predict_silence_risk(facts: list[dict]) -> dict:
    scores = [_num(_get(f, "churn.risk_score")) for f in facts]
    scores = [s for s in scores if s is not None]
    return {
        "n_users": len(scores),
        "horizon_days": _get(facts[0], "churn.horizon_days") if facts else None,
        "risk_ge_60": sum(1 for s in scores if s >= 60),
        "risk_ge_80": sum(1 for s in scores if s >= 80),
        "risk_median": round(statistics.median(scores), 4) if scores else None,
    }


def get_risk_cohort(facts: list[dict], *, threshold: float = 60) -> dict:
    cohort = [f for f in facts if (_num(_get(f, "churn.risk_score")) or -1) >= threshold]
    stages: dict[str, int] = {}
    for f in cohort:
        st = _get(f, "churn.stage") or "unknown"
        stages[st] = stages.get(st, 0) + 1
    return {
        "threshold": threshold,
        "size": len(cohort),
        "stage_breakdown": dict(sorted(stages.items())),
    }


def plan_intervention(facts: list[dict], *, batch_size: int = 20,
                      holdout_ratio: float = 0.3) -> dict:
    if batch_size <= 0:
        raise ToolError(f"batch_size 必须 > 0（当前 {batch_size}）")
    if not 0.0 < holdout_ratio < 1.0:
        raise ToolError(f"holdout_ratio 需在 (0,1) 内（当前 {holdout_ratio}）")
    cohort = get_risk_cohort(facts)["size"]
    if cohort <= 0:
        raise ToolError("风险队列为空，无法生成干预计划")
    n = min(batch_size, cohort)
    control = max(1, int(round(n * holdout_ratio)))
    if control >= n:
        control = max(1, n - 1)
    return {
        "batch_size": n,
        "arms": {"control": control, "rec": n - control},
        "cohort_size": cohort,
    }


def evaluate_strategy(facts: list[dict], *, batch_size: int = 20) -> dict:
    plan = plan_intervention(facts, batch_size=batch_size)
    return {
        "arms": dict(plan["arms"]),
        "batch_size": plan["batch_size"],
        "primary_metric": "未来 30 天公开行为沉默率",
        "window_days": 30,
    }


def generate_insight_report(facts: list[dict], *, cohort_threshold: float = 60) -> dict:
    act = analyze_activity(facts)
    risk = predict_silence_risk(facts)
    cohort = get_risk_cohort(facts, threshold=cohort_threshold)
    return {
        "headline": {"n_users": cohort["size"]},
        "risk_bands": dict(cohort["stage_breakdown"]),
        "evidence": [
            {"field": "churn.risk_score", "role": "风险排序主信号"},
            {"field": "churn.stage", "role": "沉默档位（圈人口径）"},
            {"field": "activity.band", "role": "活跃度批内分位档"},
            {"field": "migration.insufficient_data", "role": "迁移数据可得性"},
        ],
        "caveats": [
            "facts 为单快照只读口径（as_of 锚点）",
            "risk_score 阈值未经运营反馈校准（calibration_status=uncalibrated）",
            "本报告为趋势性提示，非因果结论；触达建议需实验（holdout）验证",
        ],
        "recommended_actions": [
            {"action": "对高风险队列生成触达候选", "rationale": "风险分档人数"},
            {"action": "保留 holdout 对照组", "rationale": "触达效果需实验验证"},
            {"action": "持续观察 30 天沉默率", "rationale": "主指标口径"},
        ],
        "activity_bands": act["bands"],
        "risk_median": risk["risk_median"],
    }


TOOLS: dict[str, Callable[..., dict]] = {
    "get_user_behavior": get_user_behavior,
    "analyze_activity": analyze_activity,
    "analyze_interest_migration": analyze_interest_migration,
    "predict_silence_risk": predict_silence_risk,
    "get_risk_cohort": get_risk_cohort,
    "plan_intervention": plan_intervention,
    "evaluate_strategy": evaluate_strategy,
    "generate_insight_report": generate_insight_report,
}

# 工具 → 建议参数（bench 任务用不到 uid，只有 get_user_behavior 需要）
TOOL_DEFAULT_ARGS: dict[str, dict] = {
    "get_user_behavior": {"uid_hash": ""},   # 任务里没有单用户题，调用会报错（用于测参数校验）
    "plan_intervention": {"batch_size": 20},
    "evaluate_strategy": {"batch_size": 20},
    "get_risk_cohort": {"threshold": 60},
    "generate_insight_report": {"cohort_threshold": 60},
}


def _accepted_kwargs(fn) -> set[str]:
    import inspect

    sig = inspect.signature(fn)
    return {p.name for p in sig.parameters.values()
            if p.kind is inspect.Parameter.KEYWORD_ONLY}


def call_tool(name: str, facts: list[dict], args: dict | None = None,
              *, strict: bool = True) -> dict:
    """调用工具。

    `strict=True`（Harness 类架构）：未知参数按契约拒绝，抛 ToolError 让模型重试——
        这正是"工具契约 + 参数 Schema 校验"的作用。
    `strict=False`（ReAct 类架构）：忽略未知参数，只要能调就调。
    两种行为都是有意设计的对照组差异，不是 bug。
    """
    fn = TOOLS.get(name)
    if fn is None:
        raise ToolError(f"未注册的工具：{name}")
    args = dict(args or {})
    accepted = _accepted_kwargs(fn)
    unknown = set(args) - accepted
    if unknown:
        if strict:
            raise ToolError(
                f"参数不合契约：{sorted(unknown)}；该工具只接受 {sorted(accepted)}"
            )
        for k in unknown:
            args.pop(k)
    try:
        return fn(facts, **args)
    except TypeError as exc:            # 参数类型/缺参 → 统一成契约错误
        raise ToolError(f"参数不合法：{exc}") from exc


def tools_for_task(task: Task) -> tuple[str, ...]:
    """该题建议使用的工具（用于 A01 固定工作流与覆盖率统计）。"""
    if task.kind == REFUSAL:
        return ()
    if task.kind == STRUCTURAL:
        return task.tools
    # exact：按题目标注取工具；没标注就按字段推断
    if task.tools:
        return task.tools
    n_fields = " ".join(task.fields)
    if n_fields.startswith("activity"):
        return ("analyze_activity",)
    if n_fields.startswith("churn"):
        return ("predict_silence_risk",)
    if n_fields.startswith("migration"):
        return ("analyze_interest_migration",)
    return ("analyze_activity",)


def digest(facts: list[dict]) -> str:
    """给"无工具"架构（A02 单次分析）的紧凑数据摘要——信息量刻意与工具可比。"""
    act = analyze_activity(facts)
    risk = predict_silence_risk(facts)
    mig = analyze_interest_migration(facts)
    cohort = get_risk_cohort(facts)
    q = {
        "n_users": len(facts),
        "activity_bands": act["bands"],
        "activity_score_median": act["activity_score_median"],
        "risk_horizon_days": risk["horizon_days"],
        "risk_ge_60": risk["risk_ge_60"],
        "risk_ge_80": risk["risk_ge_80"],
        "risk_median": risk["risk_median"],
        "migration_window_days": mig["window_days"],
        "migration_insufficient": mig["insufficient_data"],
        "migration_available": mig["available"],
        "migration_shift_median": mig["genre_shift_median"],
        "risk_cohort_ge_60_size": cohort["size"],
        "risk_cohort_stage_breakdown": cohort["stage_breakdown"],
    }
    return (
        "以下是该批用户的聚合事实（JSON，单位为原始口径）：\n"
        + __import__("json").dumps(q, ensure_ascii=False, indent=1)
    )
