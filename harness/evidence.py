# -*- coding: utf-8 -*-
"""evidence.py —— 证据感知的上下文管理（完整保存，按任务相关度送入上下文）。

先说人话：
    Planner 早年为了省 Token，把工具产物压成 ~200 字、近步观察压成 ~160 字；
    但关键统计（分布 / 分数 / 队列结构）一旦被截掉，模型就没法比较两个信号。
    证据管理的做法是"存完整的，送相关的"：
      · 每条工具结果完整保存在 EvidenceStore（含来源 / 群体 / 数据时间 / 版本）；
      · 每轮只把与任务契约相关的证据摘要送进模型上下文（数值不截断、长列表限项）；
      · 模型可主动 recall_evidence 重新读取任一历史结果（完整观察 + 元数据）；
      · 同工具同群体的两次已验证结果不一致 → 标记冲突，收工前必须重新核对。

定位：这是上下文构造层，不改工具实现、不改 Planner 的白名单语义。
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any, Iterable, Mapping

# 各工具的核心字段（摘要时优先保留；数值 / 布尔一律不截断）
CORE_KEYS: dict[str, tuple[str, ...]] = {
    "get_user_behavior": ("found", "n_exact_events", "first_event_date",
                          "last_event_date", "gap_days", "top_event_types"),
    "analyze_activity": ("band", "score", "percentile", "gap_days"),
    "analyze_interest_migration": ("insufficient_data", "genre_shift_score",
                                   "genre_from", "genre_to"),
    "predict_silence_risk": ("applicable", "reason", "score", "n_pre"),
    "get_risk_cohort": ("cohort_id", "criteria", "size", "stage_breakdown",
                        "share_of_usable"),
    "plan_intervention": ("cohort_id", "batch_size", "arms", "policy",
                          "rule_version", "stream_remaining"),
    "evaluate_strategy": ("policy", "mean_reward_audit", "audit_regret",
                          "audit_vs_oracle_frac", "training"),
    "generate_insight_report": ("scope", "headline", "recommended_actions",
                                "evidence", "caveats"),
}

# 数据时间锚点（按优先级取第一个非空字段）
_TIME_KEYS = ("as_of", "last_event_date", "generated_at")


def _scope_of(obs: Mapping[str, Any]) -> str:
    """证据归属群体：单用户 = uid_hash，人群 = cohort_id，其余 = community。"""
    for key in ("uid_hash", "cohort_id"):
        value = obs.get(key)
        if isinstance(value, str) and value:
            return value
    return "community"


def _data_time(obs: Mapping[str, Any]) -> Any:
    for key in _TIME_KEYS:
        value = obs.get(key)
        if value not in (None, ""):
            return value
    return None


def _fingerprint(tool: str, obs: Mapping[str, Any]) -> str:
    """冲突比对口径：只看核心字段（数值 / 结构），不看无关元数据。"""
    keys = CORE_KEYS.get(tool) or tuple(obs)
    core = {k: obs.get(k) for k in keys}
    return json.dumps(core, sort_keys=True, ensure_ascii=False, default=str)


def _compact(value: Any, *, max_items: int = 4, max_str: int = 80) -> Any:
    """压缩长列表 / 长字符串；数值、布尔、None 原样保留（不被截断误伤）。"""
    if isinstance(value, str):
        return value if len(value) <= max_str else value[:max_str] + "…"
    if isinstance(value, list):
        head = [_compact(v, max_items=max_items, max_str=max_str)
                for v in value[:max_items]]
        if len(value) > max_items:
            head.append(f"…(+{len(value) - max_items})")
        return head
    if isinstance(value, dict):
        return {str(k): _compact(v, max_items=max_items, max_str=max_str)
                for k, v in value.items()}
    return value


@dataclass(frozen=True)
class EvidenceItem:
    """一条完整工具结果 + 可追溯元数据。"""

    step: int
    tool: str
    verified: bool
    observation: dict
    scope: str
    query: str = ""  # 调用参数指纹：区分"同一工具的不同问法"（如两次策略评测）
    provenance: dict = field(default_factory=dict)

    def digest(self) -> dict:
        keys = CORE_KEYS.get(self.tool)
        src = self.observation if keys is None else {k: self.observation.get(k) for k in keys}
        return _compact(src)

    def snapshot(self) -> dict:
        return {
            "step": self.step, "tool": self.tool, "verified": self.verified,
            "scope": self.scope, "query": self.query,
            "provenance": dict(self.provenance),
            "observation": self.observation,
        }


class EvidenceStore:
    """完整证据存储 + 相关度摘要 + 冲突检测 + 主动回查。"""

    def __init__(self, versions: dict[str, Any] | None = None,
                 max_items: int = 40) -> None:
        self.versions = dict(versions or {})
        self.max_items = max_items
        self._items: list[EvidenceItem] = []

    # ── 写入与查询 ──────────────────────────────────────────

    def record(self, *, step: int, tool: str, observation: Any,
               verified: bool, args: Any = None) -> EvidenceItem | None:
        """保存一条完整观察（仅结构化对象；超量按 FIFO 丢弃最旧记录）。"""
        if not isinstance(observation, Mapping):
            return None
        obs = dict(observation)
        query = "" if args is None else json.dumps(args, sort_keys=True, ensure_ascii=False,
                                                   default=str)
        item = EvidenceItem(
            step=step, tool=tool, verified=bool(verified), observation=obs,
            scope=_scope_of(obs), query=query,
            provenance={
                "tool": tool, "scope": _scope_of(obs), "query": query,
                "data_time": _data_time(obs), "versions": dict(self.versions),
            },
        )
        self._items.append(item)
        if len(self._items) > self.max_items:
            self._items = self._items[-self.max_items:]
        return item

    def has_items(self) -> bool:
        return bool(self._items)

    def items(self, tool: str | None = None, *,
              verified_only: bool = False) -> list[EvidenceItem]:
        return [i for i in self._items
                if (tool is None or i.tool == tool) and (i.verified or not verified_only)]

    def latest(self, tool: str) -> EvidenceItem | None:
        for item in reversed(self._items):
            if item.tool == tool:
                return item
        return None

    def recall(self, tool: str | None = None, scope: str | None = None) -> dict:
        """主动回查：返回完整观察 + 来源 / 数据时间 / 版本（供模型核对）。"""
        picked = [i for i in self._items
                  if (tool is None or i.tool == tool)
                  and (scope is None or i.scope == scope)]
        if not picked:
            return {"error": "没有可回查的历史结果", "tool": tool, "scope": scope}
        return {
            "tool": tool, "scope": scope,
            "items": [i.snapshot() for i in picked[-5:]],
            "note": "以下是完整历史观察；请据来源 / 数据时间 / 版本判断是否可用",
        }

    # ── 冲突检测 ──────────────────────────────────────────

    def conflicts(self) -> list[dict]:
        """同工具同群体的**最近两次已验证结果**不一致 → 冲突（需重新核对）。

        只看最近两次：再次回查 / 重跑得到与前一次一致的结果即视为已解决。
        """
        groups: dict[tuple[str, str, str], list[EvidenceItem]] = {}
        for item in self.items(verified_only=True):
            groups.setdefault((item.tool, item.scope, item.query), []).append(item)
        out: list[dict] = []
        for (tool, scope, query), group in groups.items():
            if len(group) < 2:
                continue
            prev, last = group[-2], group[-1]
            fp_prev, fp_last = _fingerprint(tool, prev.observation), _fingerprint(tool, last.observation)
            if fp_prev != fp_last:
                out.append({
                    "tool": tool, "scope": scope, "query": query,
                    "steps": [prev.step, last.step],
                    "differing_digest": {
                        "previous": prev.digest(), "latest": last.digest(),
                    },
                })
        return out

    def conflicts_note(self) -> str:
        conflicts = self.conflicts()
        if not conflicts:
            return ""
        parts = [f"{c['tool']}@{c['scope']}（第 {c['steps'][0]} / {c['steps'][1]} 步）"
                 for c in conflicts]
        return ("证据冲突（需重新核对）：" + "；".join(parts)
                + "。请用 recall_evidence 回查完整结果，或换工具重新验证；"
                  "未解决前收工将被拒绝。")

    # ── 上下文摘要（相关度优先 + 字预算）─────────────────────

    def render(self, spec: Any = None, *, budget_chars: int = 900) -> str:
        """把证据压成"· 工具@步（来源｜数据时间｜版本）：核心字段"的短行。

        排序：任务契约交付物优先，其次其余已验证结果；按字预算截断——
        预算再紧也只丢整条，不会把某条的关键数值截成一半。
        """
        focus = tuple(getattr(spec, "deliverables", ()) or ())
        latest_by_tool: dict[str, EvidenceItem] = {}
        for item in self.items(verified_only=True):
            latest_by_tool[item.tool] = item
        ordered: list[EvidenceItem] = []
        for tool in focus:
            if tool in latest_by_tool:
                ordered.append(latest_by_tool.pop(tool))
        ordered.extend(latest_by_tool.values())
        if not ordered and not self.conflicts():
            return "（暂无）"

        lines: list[str] = []
        used = 0
        for item in ordered:
            versions = item.provenance.get("versions") or {}
            ver = "/".join(str(v) for v in versions.values() if v)
            line = (
                f"· {item.tool}@第{item.step}步（来源 {item.scope}｜"
                f"数据时间 {item.provenance.get('data_time') or '未标注'}｜"
                f"版本 {ver or '未标注'}）："
                f"{json.dumps(item.digest(), ensure_ascii=False, default=str)}"
            )
            if lines and used + len(line) > budget_chars:
                break
            lines.append(line)
            used += len(line)
        conflict = self.conflicts_note()
        if conflict:
            if used + len(conflict) <= budget_chars or not lines:
                lines.append(conflict)
            else:  # 冲突优先级高于普通证据：挤掉最后一条也要显示
                lines[-1] = conflict
        return "\n".join(lines) if lines else "（暂无）"

    # ── 指标 ──────────────────────────────────────────────

    def stats(self, spec: Any = None) -> dict:
        full_chars = sum(len(json.dumps(i.observation, ensure_ascii=False, default=str))
                         for i in self._items)
        context = self.render(spec) if spec is not None else ""
        return {
            "n_items": len(self._items),
            "n_verified": len(self.items(verified_only=True)),
            "n_tools": len({i.tool for i in self._items}),
            "n_conflicts": len(self.conflicts()),
            "full_chars": full_chars,
            "context_chars": len(context),
            "compression": round(len(context) / full_chars, 4) if full_chars else None,
        }


# ── 定案记录 ────────────────────────────────────────────────
# 1. 证据完整保存，上下文按"交付物相关度 + 字预算"取整条摘要；不按字符截断
#    单条结果（避免"分数只显示到小数点前"这类致命丢失）；
# 2. 冲突口径 = 同工具同群体最近两次已验证结果的核心字段不一致；重跑一致即解决；
# 3. 回查走内置动作 recall_evidence（Planner 注入候选、loop 直接执行），
#    不计入业务工具预算，也不产生 artifacts；
# 4. 版本口径 = harness / toolset / 模型名，随每条证据冻结。
# ────────────────────────────────────────────────────────────
