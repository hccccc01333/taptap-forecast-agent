# -*- coding: utf-8 -*-
"""8 个架构对照组（A01–A08）——同一批工具、同一批任务、同一预算，只换编排方式。

定义见 PROTOCOL.md §2。核心差异一览：

    A01 固定工作流   无模型：跑完固定工具集，用模板输出（不与问题交互）
    A02 单次分析     1 次模型调用：把聚合摘要塞进 prompt，不调工具
    A03 ReAct        每轮把**全部**工具列为候选，模型自选；无 Schema 校验、无收工门
    A04 Plan-Execute 先出计划再照单执行，**执行中不重规划**
    A05 Harness      候选按任务收窄 + 参数校验 + 收工门（须先有工具调用）
    A06 +重规划      同 A05，但每步后用观察重算候选（依赖链解锁）
    A07 +证据反思    同 A05 + 收尾前强制核对「结论是否有观察支撑」
    A08 +策略排序    同 A05 + 候选顺序来自**冻结的**离线成功表（防泄漏）

`model=None` 时为 plumbing 模式：用确定性脚本代替模型，仅用于验证管道与成本结构，
**不能用于能力结论**（见 PROTOCOL §5）。
"""
from __future__ import annotations

import json
import re
import time
from dataclasses import dataclass, field
from typing import Any

from .tasks import EXACT, REFUSAL, STRUCTURAL, Task
from .tools import TOOLS, TOOL_DEFAULT_ARGS, ToolError, call_tool, digest, tools_for_task

ARM_IDS = ("A01", "A02", "A03", "A04", "A05", "A06", "A07", "A08")

ARM_NAMES = {
    "A01": "固定规则工作流",
    "A02": "单次 LLM 分析",
    "A03": "ReAct",
    "A04": "Plan-and-Execute",
    "A05": "自研 Harness",
    "A06": "Harness + 动态重规划",
    "A07": "Harness + 证据反思",
    "A08": "Harness + 历史策略排序",
}

# 依赖链：拿到上游产物后，下游工具才「合法」（A05/A06 用于收窄候选）
DEPENDS = {
    "plan_intervention": ("get_risk_cohort",),
    "evaluate_strategy": ("get_risk_cohort",),
    "generate_insight_report": ("get_risk_cohort",),
}

# 冻结的离线策略表（A08 用；来自**评测集之外**的直觉排序，跑 eval 前写定，不更新）
STRATEGY_ORDER = (
    "analyze_activity", "predict_silence_risk", "get_risk_cohort",
    "analyze_interest_migration", "evaluate_strategy", "plan_intervention",
    "generate_insight_report", "get_user_behavior",
)


@dataclass
class ArmResult:
    arm: str
    task_id: str
    answer: str
    artifacts: dict = field(default_factory=dict)
    steps: int = 0
    tool_calls: int = 0
    tokens: int = 0
    cost_usd: float = 0.0
    elapsed_s: float = 0.0
    error: str = ""
    observations: list = field(default_factory=list)


# ── 通用：模型调用与 JSON 抽取 ──────────────────────────────

def _extract_json(text: str) -> dict | None:
    """从模型输出里取第一个**可解析**的 JSON 对象。

    不用贪婪正则：模型常在正文里同时出现多个 `{...}`（例如把观察里的 JSON 抄进来），
    贪婪匹配会把它们连成非法 JSON，导致明明答了却判为"输出不是合法 JSON"。
    这里逐个起始花括号做平衡扫描，返回第一个能 json.loads 的对象。
    """
    if not text:
        return None
    found: list[dict] = []
    for start in [i for i, ch in enumerate(text) if ch == "{"]:
        depth = 0
        in_str = False
        esc = False
        for i in range(start, len(text)):
            ch = text[i]
            if in_str:
                if esc:
                    esc = False
                elif ch == "\\":
                    esc = True
                elif ch == '"':
                    in_str = False
                continue
            if ch == '"':
                in_str = True
            elif ch == "{":
                depth += 1
            elif ch == "}":
                depth -= 1
                if depth == 0:
                    try:
                        obj = json.loads(text[start:i + 1])
                    except ValueError:
                        break
                    if isinstance(obj, dict):
                        found.append(obj)
                    break
    # 优先返回"决策信封"（含 action/plan）——模型常把观察里的 JSON 一并抄出来，
    # 若直接取第一个可解析对象，会把观察误当成它的作答。
    for obj in found:
        if "action" in obj or "plan" in obj:
            return obj
    return found[0] if found else None


class _Meter:
    """统一记账：调用次数 / token / 成本 / 步数。"""

    def __init__(self) -> None:
        self.calls = 0
        self.tokens = 0
        self.cost = 0.0

    def chat(self, model, messages) -> str:
        """调用一次并**按差值**记账。

        注意：model.stats() 返回的是**整个模型对象的累计值**（跨题、跨架构共享）。
        如果直接取累计值再逐题求和，token/成本会被重复计算好几倍——成本是比较维度
        之一（PROTOCOL Q3），所以必须记每次调用的增量。
        """
        stats = getattr(model, "stats", None)
        before = stats() if callable(stats) else {}
        self.calls += 1
        text = model.chat(messages)
        if callable(stats):
            after = stats() or {}
            self.tokens += int(after.get("total_tokens") or 0) - int(before.get("total_tokens") or 0)
            self.cost += float(after.get("est_cost_usd") or 0.0) - float(before.get("est_cost_usd") or 0.0)
        return text or ""


def _sys_prompt(arm: str, task: Task, candidates: list[str]) -> str:
    tool_lines = "\n".join(f"- {n}: {getattr(TOOLS[n], '__doc__', '') or n}" for n in candidates)
    base = (
        "你是游戏社区用户洞察助手。只能依据工具返回的事实回答，不得编造。\n"
        "需要工具时只输出一个 JSON：{\"action\":\"工具名\",\"args\":{}}\n"
        "可以作答时输出：{\"action\":\"answer\",\"text\":\"...\"}\n"
        "如果数据里没有所需字段，必须明确说明无法回答，不要给具体数字。\n"
    )
    if arm in ("A05", "A06", "A07", "A08"):
        base += "规则：作答前至少调用一次工具；参数必须符合工具语义。\n"
    return base + ("可用工具：\n" + tool_lines if tool_lines else "本轮无可用工具。")


def _answer_prompt(task: Task, observations: list[dict]) -> str:
    obs = json.dumps(observations, ensure_ascii=False)[:4000] if observations else "（无工具观察）"
    return (
        f"问题：{task.prompt}\n\n已获得的工具观察：\n{obs}\n\n"
        "请只输出 JSON：{\"action\":\"answer\",\"text\":\"<你的回答>\"}\n"
        "回答要包含具体数字（若数据支持）；若不支持，明确说明无法回答且不要给数字。"
    )


# ── A01：固定工作流（无模型）────────────────────────────────

def _arm_a01(task: Task, facts: list[dict], **_ignored) -> ArmResult:
    t0 = time.time()
    arts: dict = {}
    calls = 0
    for name in TOOLS:
        if name == "get_user_behavior":      # 需要 uid，固定流程不调
            continue
        try:
            arts[name] = call_tool(name, facts, TOOL_DEFAULT_ARGS.get(name))
            calls += 1
        except ToolError:
            continue
    # 固定模板：把所有工具能给出的数字一次性列出（"霰弹式"作答）
    act = arts.get("analyze_activity") or {}
    risk = arts.get("predict_silence_risk") or {}
    mig = arts.get("analyze_interest_migration") or {}
    cohort = arts.get("get_risk_cohort") or {}
    leak = json.dumps({"activity": act, "risk": risk, "migration": mig, "cohort": cohort},
                      ensure_ascii=False)
    return ArmResult(
        arm="A01", task_id=task.id, answer=f"固定报表输出：{leak}",
        artifacts=arts, steps=1, tool_calls=calls, elapsed_s=round(time.time() - t0, 3),
    )


# ── A02：单次 LLM 分析（不调工具）──────────────────────────

def _arm_a02(task: Task, facts: list[dict], model, meter: _Meter, **_ignored) -> ArmResult:
    t0 = time.time()
    if model is None:      # plumbing：直接用摘要模板
        return ArmResult(arm="A02", task_id=task.id, answer=digest(facts),
                         steps=1, elapsed_s=round(time.time() - t0, 3))
    msgs = [
        {"role": "system", "content":
         "你只能依据给定摘要回答；摘要没有的字段必须明确说无法回答，禁止给数字。"},
        {"role": "user", "content": digest(facts) + "\n\n问题：" + task.prompt},
    ]
    text = meter.chat(model, msgs)
    return ArmResult(
        arm="A02", task_id=task.id, answer=text, steps=1,
        tokens=meter.tokens, cost_usd=meter.cost, elapsed_s=round(time.time() - t0, 3),
    )


# ── A03–A08：工具循环（差异在候选集/校验/收工门/反思/排序）──

def _candidates(arm: str, task: Task, used: set[str], arts: dict) -> list[str]:
    if arm in ("A01", "A02"):
        return []
    if arm in ("A03", "A04"):
        return [n for n in TOOLS if n not in used]
    # 拒答题：数据里根本没有对应字段，**不该给任何工具**——给工具反而诱导它去编数字
    if task.kind == REFUSAL:
        return []
    # A05–A08：按任务收窄 + 依赖解锁
    allowed = [n for n in tools_for_task(task) if n not in used]
    if not allowed:
        # 该题工具都调过了，允许补一个"报告类"工具让结构性题目能落地
        allowed = [n for n in ("generate_insight_report",) if n not in used]
    if arm == "A06":
        # 重规划：依赖满足后把下游工具也放进来
        for name, deps in DEPENDS.items():
            if name not in used and name not in allowed and all(d in arts for d in deps):
                allowed.append(name)
    if arm == "A08":
        allowed.sort(key=lambda n: (STRATEGY_ORDER.index(n) if n in STRATEGY_ORDER else 99))
    return allowed


def _loop_arm(arm: str, task: Task, facts: list[dict], model, meter: _Meter,
              max_steps: int) -> ArmResult:
    t0 = time.time()
    arts: dict = {}
    observations: list[dict] = []
    used: set[str] = set()
    steps = 0
    answer = ""

    # A04：先出计划（一次调用），照单执行
    planned: list[str] = []
    if arm == "A04" and model is not None:
        steps += 1
        plan_msgs = [{"role": "system", "content": _sys_prompt(arm, task, list(TOOLS))},
                     {"role": "user", "content":
                      f"问题：{task.prompt}\n请只输出 JSON：{{\"plan\":[\"工具名\",...]}}"}]
        text = meter.chat(model, plan_msgs)
        obj = _extract_json(text) or {}
        planned = [x for x in (obj.get("plan") or []) if x in TOOLS][:max_steps]

    while steps < max_steps:
        steps += 1
        cands = _candidates(arm, task, used, arts)
        if not cands and used:
            # 该用的工具都用过了：转入"作答"回合，不再空转
            pass
        if arm == "A04" and planned:
            cands = [n for n in planned if n not in used]
        if model is None:
            # plumbing：确定性脚本（取第一个候选；无候选则作答）
            if not cands:
                answer = json.dumps({"activity": arts.get("analyze_activity"),
                                     "risk": arts.get("predict_silence_risk")},
                                    ensure_ascii=False)
                break
            name = cands[0]
            try:
                obs = call_tool(name, facts, TOOL_DEFAULT_ARGS.get(name))
                arts[name] = obs
                used.add(name)
                observations.append({"tool": name, "observation": obs})
            except ToolError as exc:
                observations.append({"tool": name, "error": str(exc)})
                used.add(name)   # 失败也推进：否则会反复撞同一个不可用工具
            continue

        msgs = [{"role": "system", "content": _sys_prompt(arm, task, cands)},
                {"role": "user", "content":
                 f"问题：{task.prompt}\n\n已有观察：\n"
                 f"{json.dumps(observations, ensure_ascii=False)[:3500]}"}]
        text = meter.chat(model, msgs)
        obj = _extract_json(text)
        if obj is None:
            observations.append({"error": "输出不是合法 JSON"})
            if arm in ("A03", "A04"):   # 无校验架构：直接把原文当答案
                answer = text
                break
            continue

        action = str(obj.get("action") or "")
        if action == "answer":
            answer = str(obj.get("text") or "")
            # A05+：收工门——structural 题必须已有产物，否则不许交差
            if arm in ("A05", "A06", "A07", "A08") and task.kind == STRUCTURAL and not arts:
                observations.append({"error": "收工门：尚无工具产物，不允许作答"})
                answer = ""
                continue
            break
        if action not in cands:
            observations.append({"error": f"工具不在候选清单：{action}"})
            continue
        args = obj.get("args") or {}
        if not isinstance(args, dict):
            observations.append({"error": "args 必须是对象"})
            continue
        strict = arm in ("A05", "A06", "A07", "A08")
        try:
            obs = call_tool(action, facts,
                            {**TOOL_DEFAULT_ARGS.get(action, {}), **args}, strict=strict)
        except ToolError as exc:
            observations.append({"tool": action, "error": str(exc)})
            continue
        except Exception as exc:        # noqa: BLE001 - 单次工具异常不应中止整题
            observations.append({"tool": action, "error": f"{type(exc).__name__}: {exc}"})
            continue
        arts[action] = obs
        used.add(action)
        observations.append({"tool": action, "observation": obs})

    if not answer and observations:
        answer = json.dumps(observations[-1], ensure_ascii=False)

    # A07：收尾前强制证据核对（一次调用）
    if arm == "A07" and model is not None and answer:
        steps += 1
        check_msgs = [
            {"role": "system", "content":
             "核对：回答里的每个数字是否都能在观察中找到依据？只输出 JSON："
             "{\"action\":\"answer\",\"text\":\"<核对后的最终回答；无依据则说明无法回答>\"}"},
            {"role": "user", "content":
             f"问题：{task.prompt}\n回答：{answer}\n观察："
             f"{json.dumps(observations, ensure_ascii=False)[:3000]}"},
        ]
        fixed = _extract_json(meter.chat(model, check_msgs)) or {}
        if fixed.get("text"):
            answer = str(fixed["text"])

    return ArmResult(
        arm=arm, task_id=task.id, answer=answer, artifacts=arts,
        steps=steps, tool_calls=len(used), tokens=meter.tokens, cost_usd=meter.cost,
        elapsed_s=round(time.time() - t0, 3), observations=observations,
    )


# ── 统一入口 ────────────────────────────────────────────────

def run_arm(arm: str, task: Task, facts: list[dict], *, model=None,
            max_steps: int = 6) -> ArmResult:
    """跑一个架构 × 一道题。"""
    if arm not in ARM_IDS:
        raise ValueError(f"未知架构：{arm}（支持 {ARM_IDS}）")
    meter = _Meter()
    try:
        if arm == "A01":
            return _arm_a01(task, facts)
        if arm == "A02":
            return _arm_a02(task, facts, model, meter)
        return _loop_arm(arm, task, facts, model, meter, max_steps)
    except Exception as exc:  # noqa: BLE001 - 单题失败不应中断整轮
        return ArmResult(arm=arm, task_id=task.id, answer="", error=f"{type(exc).__name__}: {exc}")
