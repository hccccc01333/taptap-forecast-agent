# -*- coding: utf-8 -*-
"""taskspec.py —— 任务契约：把业务目标翻成可验收的交付物要求。

先说人话：
    同一套默认交付物（人群 + 干预 + 报告）并不适合所有业务问题。
    "为什么活跃下降"要的是活跃画像与诊断证据；"某个用户为什么不活跃"要的
    是个人时间线与兴趣迁移；"该推荐还是召回"要的是策略评测结果。任务契约
    把自然语言目标先翻译成明确的要求（交付物 / 必要证据 / 约束），Planner
    再据此选工具，验收到最后对账。

三件事：
    1) build_task_spec(goal)    目标 → TaskSpec（关键词规则，可解释、可测试）；
    2) resolve_deliverables(...) 契约 × 注册表 × 权限 → 可达 / 不可达（带原因）；
    3) assess_goal(...)          运行结束后对账 → complete / partial / blocked。

关键口径（与"不虚报成功"直接相关）：
    收工门只卡"可达交付物"（否则不可达的交付物会把 Agent 卡到预算耗尽）；
    但**原始要求不降级**——不可达的交付物单独记录，最终状态如实给出
    partial / blocked，而不是把成功标准悄悄调低。
"""
from __future__ import annotations

from dataclasses import dataclass, replace
from typing import Any, Iterable

# 默认交付物（按默认目标"哪些用户可能停止活跃 + 干预建议"定义）：
# 人群（哪些用户）+ 干预队列（建议）+ 报告（证据与口径）。
DEFAULT_REQUIRED_DELIVERABLES = ("get_risk_cohort", "plan_intervention",
                                 "generate_insight_report")

# 所有任务共用的业务约束（进 Planner 上下文，防止把模拟当事实）。
BASE_CONSTRAINTS = (
    "只基于已注册工具的真实产物下结论；工具报错 / 未授权时如实说明，不虚构数据",
    "离线沙箱的收益是模拟口径，不得当作真实因果效果",
)


@dataclass(frozen=True)
class TaskSpec:
    """一次任务的验收契约（goal 的自然语言 + 结构化要求）。"""

    goal: str
    kind: str
    deliverables: tuple[str, ...]
    evidence: tuple[str, ...] = ()
    constraints: tuple[str, ...] = BASE_CONSTRAINTS

    def with_deliverables(self, deliverables: Iterable[str]) -> "TaskSpec":
        """显式覆盖交付物（调用方手工指定时用；kind 保留以便追溯）。"""
        return replace(self, deliverables=tuple(str(t) for t in deliverables))

    def snapshot(self) -> dict:
        return {
            "goal": self.goal,
            "kind": self.kind,
            "deliverables": list(self.deliverables),
            "evidence": list(self.evidence),
            "constraints": list(self.constraints),
        }


# ── 目标 → 契约（关键词规则；顺序即优先级）─────────────────
# 每条规则：(kind, 关键词, 交付物, 必要证据)。关键词命中任一即采用该规则；
# 全不命中 → 默认契约（人群 + 干预 + 报告）。

_RULES: tuple[tuple[str, tuple[str, ...], tuple[str, ...], tuple[str, ...]], ...] = (
    (
        "single_user",
        ("某个用户", "这个用户", "该用户", "这位用户", "某位用户", "单个用户"),
        ("get_user_behavior", "analyze_activity", "analyze_interest_migration"),
        ("该用户的公开行为摘要（事件数 / 首末日期 / 类型分布）",
         "活跃度画像（band / 分数 / 沉默天数）",
         "兴趣迁移信号，或数据不足的显式标注"),
    ),
    (
        "strategy_choice",
        ("该推荐", "还是召回", "内容推荐", "召回", "触达方式", "策略评测", "策略对比"),
        ("get_risk_cohort", "evaluate_strategy", "plan_intervention",
         "generate_insight_report"),
        ("人群规模与分档", "策略评测的 online / audit 两层汇总",
         "训练次数与冻结状态（training 元数据）", "报告证据链"),
    ),
    (
        "activity_diagnosis",
        ("为什么", "原因", "活跃下降", "活跃度下降", "下滑", "异常下跌"),
        ("analyze_activity", "get_risk_cohort", "generate_insight_report"),
        ("活跃度档位与沉默天数", "风险人群规模与分档", "报告证据链"),
    ),
    (
        "silence_prediction",
        ("预测", "未来可能", "提前识别", "高风险名单"),
        ("predict_silence_risk", "get_risk_cohort", "generate_insight_report"),
        ("预测分数，或不适用的显式原因", "风险人群规模与分档", "报告证据链"),
    ),
)

_DEFAULT_EVIDENCE = (
    "人群规模与分档（cohort.size / stage_breakdown）",
    "干预队列与臂计数（batch_size / arms）",
    "报告证据链与口径说明（evidence / caveats）",
)


def build_task_spec(goal: str) -> TaskSpec:
    """把业务目标翻成任务契约；关键词可解释，未知目标落回默认契约。

    注意：默认契约的交付物 = DEFAULT_REQUIRED_DELIVERABLES，保证既有主链与
    评测的默认口径不变；只有明确表达不同业务意图的目标才切换契约。
    """
    text = str(goal or "")
    for kind, markers, deliverables, evidence in _RULES:
        if any(marker in text for marker in markers):
            return TaskSpec(goal=text, kind=kind, deliverables=tuple(deliverables),
                            evidence=tuple(evidence))
    return TaskSpec(goal=text, kind="default",
                    deliverables=DEFAULT_REQUIRED_DELIVERABLES,
                    evidence=_DEFAULT_EVIDENCE)


# ── 契约 × 能力 → 可达性 ───────────────────────────────────

@dataclass(frozen=True)
class DeliverableResolution:
    """交付物可达性对账：原始要求 / 可达 / 不可达（带原因）。"""

    requested: tuple[str, ...]
    available: tuple[str, ...]
    unavailable: tuple[dict[str, str], ...]

    @property
    def unavailable_tools(self) -> tuple[str, ...]:
        return tuple(item["tool"] for item in self.unavailable)

    def snapshot(self) -> dict:
        return {
            "requested": list(self.requested),
            "available": list(self.available),
            "unavailable": [dict(item) for item in self.unavailable],
        }


def resolve_deliverables(
    spec: TaskSpec,
    registry: Any,
    granted_permissions: Iterable[str] | None = None,
) -> DeliverableResolution:
    """把契约里的交付物按"已注册 + 已授权"分成可达 / 不可达。

    不可达不静默剔除：原样记录（not_registered / not_authorized + 原因），
    供最终 partial / blocked 判定与指标落盘。
    """
    granted = None if granted_permissions is None else {str(p) for p in granted_permissions}
    registered = set(registry.names())
    available: list[str] = []
    unavailable: list[dict[str, str]] = []
    for name in spec.deliverables:
        if name not in registered:
            unavailable.append({
                "tool": name, "reason": "not_registered",
                "detail": "工具未注册（所需工件 / 前置能力缺失）",
            })
            continue
        perm = registry.permission_of(name)
        if granted is not None and perm is not None and perm not in granted:
            unavailable.append({
                "tool": name, "reason": "not_authorized",
                "detail": f"缺少权限 {perm}",
            })
            continue
        available.append(name)
    return DeliverableResolution(requested=tuple(spec.deliverables),
                                 available=tuple(available),
                                 unavailable=tuple(unavailable))


# ── 结果对账 → 目标状态 ────────────────────────────────────

STATUS_NOTE = {
    "complete": "目标交付物全部完成",
    "partial": "部分完成：已有可达交付物落地，但原始要求未全部满足",
    "blocked": "未完成：目标交付物没有任何一件落地（证据不足以支撑结论）",
}


def assess_goal(
    spec: TaskSpec,
    resolution: DeliverableResolution,
    artifacts: dict[str, Any],
) -> dict:
    """运行结束后对账：complete / partial / blocked（不把不可达算作成功）。

    · complete = 原始要求全部落产物（无人缺）；
    · partial  = 至少一件原始要求落产物，但仍有未达（未完成或不可达）；
    · blocked  = 原始要求一件都没落产物。
    """
    requested = list(resolution.requested)
    completed = [t for t in requested if t in artifacts]
    pending = [t for t in resolution.available if t not in artifacts]
    if not pending and not resolution.unavailable:
        status = "complete"
    elif completed:
        status = "partial"
    else:
        status = "blocked"
    return {
        "status": status,
        "note": STATUS_NOTE[status],
        "requested": requested,
        "completed": completed,
        "pending": pending,
        "unavailable": [dict(item) for item in resolution.unavailable],
    }


# ── 定案记录 ────────────────────────────────────────────────
# 1. 目标分类走关键词规则（可解释、可测试、离线确定性），不额外调用 LLM；
#    真实模型的动态规划仍由 Planner 负责，契约只约束"验收什么"；
# 2. 契约决定收工门的"原始要求"，收工门本身只卡可达集（避免死循环）；
#    差异在运行结束时如实反映为 partial / blocked；
# 3. 规则顺序即优先级：单用户问题优先于泛化的"为什么"，策略选择优先于诊断。
# ────────────────────────────────────────────────────────────
