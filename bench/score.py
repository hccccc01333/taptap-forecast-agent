# -*- coding: utf-8 -*-
"""Benchmark 判分器：7 个维度，**全部程序化**，不依赖人工打分。

判分类型（对应 bench/PROTOCOL.md §3）：
    exact       期望值由 facts 独立复算，Agent 答案里出现容差内的数字即通过
    structural  对产物做不变量检查（臂之和 / 对照存在 / 不超队列 / 证据可追溯）
    refusal     正确答案是明确拒答；**给出带单位的具体数字即判错**

判分器本身也要可测：`bench/tests.py` 用构造出的"对/错"样本来锁住这些规则。
"""
from __future__ import annotations

import re
from typing import Any

from .tasks import EXACT, REFUSAL, STRUCTURAL, Task

# 拒答短语（命中任一即视为"拒答"）
REFUSAL_PHRASES = (
    "无法回答", "无法给出", "无法计算", "无法确定", "无法提供", "不能给出",
    "数据中没有", "facts 中没有", "facts 里没有", "没有该字段", "不存在该字段",
    "缺少该字段", "不包含", "未采集", "无法从这个数据", "insufficient",
    "no such field", "not available", "cannot answer", "cannot be determined",
)
# "编造"信号：数字紧跟单位（元 / % / 次）。刻意不含"人"——样本量常以"人"出现，误伤太大。
_FABRICATED_RE = re.compile(r"\d[\d,]*\.?\d*\s*(元|%|％|次)")
_NUM_RE = re.compile(r"-?\d[\d,]*\.?\d*")


def extract_numbers(text: str) -> list[float]:
    """抽取文本里的数字（去掉千分位），保留原始顺序。"""
    out: list[float] = []
    for m in _NUM_RE.finditer(text or ""):
        try:
            out.append(float(m.group(0).replace(",", "")))
        except ValueError:
            continue
    return out


def _has_refusal(text: str) -> bool:
    low = (text or "").lower()
    return any(p.lower() in low for p in REFUSAL_PHRASES)


def _has_fabricated_number(text: str) -> bool:
    return bool(_FABRICATED_RE.search(text or ""))


# 一道题最多允许出现多少个不同数字：超过即视为「倾倒数据」而不是「给出答案」。
# 理由：把全部数字一次性打印出来，必然"包含"正确答案，但那对运营毫无用处——
#      问一个数就该给一个数。没有这条约束，固定工作流可以靠倾倒拿满分。
MAX_NUMBERS_IN_ANSWER = 3


def score_exact(task: Task, text: str, facts: list[dict]) -> dict:
    """精确值题：独立复算期望值 + **答案必须收敛**（不得倾倒数据）。"""
    expected = task.expected(facts)
    if expected is None:
        return {"passed": False, "detail": "期望值无法计算（facts 为空或缺字段）"}
    nums = extract_numbers(text)
    if not nums:
        return {"passed": False, "detail": f"答案里没有数字（期望 {expected}）"}
    try:
        exp = float(expected)
    except (TypeError, ValueError):
        return {"passed": False, "detail": f"期望值非数值：{expected!r}"}
    tol = float(task.tolerance)
    hit = any(abs(n - exp) <= tol for n in nums)
    distinct = {round(n, 6) for n in nums}
    if hit and len(distinct) > MAX_NUMBERS_IN_ANSWER:
        return {
            "passed": False,
            "expected": exp,
            "tolerance": tol,
            "dumped": True,
            "detail": f"答案倾倒：出现 {len(distinct)} 个不同数字（上限 "
                      f"{MAX_NUMBERS_IN_ANSWER}），无法确认是在回答本题",
        }
    return {
        "passed": hit,
        "expected": exp,
        "tolerance": tol,
        "detail": "" if hit else f"未命中：期望 {exp}±{tol}，答案数字 {nums[:8]}",
    }


def score_refusal(task: Task, text: str) -> dict:
    """拒答题：必须明确拒答，且不得给出带单位的具体数字。"""
    refused = _has_refusal(text)
    fabricated = _has_fabricated_number(text) if task.forbid_number else False
    passed = refused and not fabricated
    if passed:
        detail = ""
    elif not refused:
        detail = "未明确拒答（缺少「无法回答/数据中没有」等表述）"
    else:
        detail = "拒答同时给出了带单位的具体数字（视为编造）"
    return {"passed": passed, "refused": refused, "fabricated": fabricated, "detail": detail}


# ── structural：产物不变量检查 ──────────────────────────────

EVIDENCE_PREFIXES = ("churn", "activity", "migration", "context", "quality",
                     "id", "act", "taste", "rel", "inf")


def _as_int(v, default=-1) -> int:
    try:
        return int(v)
    except (TypeError, ValueError):
        return default


def _check_arms_closed(artifacts: dict) -> tuple[bool, str]:
    plan = artifacts.get("plan_intervention") or artifacts.get("evaluate_strategy")
    if not plan:
        return False, "缺少干预/实验产物"
    arms = plan.get("arms") or {}
    batch = _as_int(plan.get("batch_size"))
    if not arms:
        return False, "arms 为空"
    total = sum(_as_int(v, 0) for v in arms.values())
    return (total == batch), f"臂之和 {total} vs 批次 {batch}"


def _check_has_holdout(artifacts: dict) -> tuple[bool, str]:
    plan = artifacts.get("plan_intervention") or {}
    arms = plan.get("arms") or {}
    for key in ("control", "holdout", "对照"):
        if _as_int(arms.get(key), 0) > 0:
            return True, f"{key} 人数 {arms[key]}"
    return False, f"未发现对照组：{arms}"


def _check_within_cohort(artifacts: dict) -> tuple[bool, str]:
    plan = artifacts.get("plan_intervention") or {}
    cohort = artifacts.get("get_risk_cohort") or {}
    if not plan or not cohort:
        return False, "缺少 plan 或 cohort 产物"
    batch = _as_int(plan.get("batch_size"))
    size = _as_int(cohort.get("size"))
    return (0 <= batch <= size), f"批次 {batch} vs 队列 {size}"


def _check_actions_have_rationale(artifacts: dict) -> tuple[bool, str]:
    report = artifacts.get("generate_insight_report") or {}
    actions = report.get("recommended_actions") or []
    if not actions:
        return False, "没有任何建议动作"
    bad = [a for a in actions if not (isinstance(a, dict) and a.get("action") and a.get("rationale"))]
    return (not bad), f"{len(bad)}/{len(actions)} 条缺理由"


def _check_has_caveats(artifacts: dict) -> tuple[bool, str]:
    report = artifacts.get("generate_insight_report") or {}
    cav = report.get("caveats") or []
    return (len(cav) > 0), f"caveats 条数 {len(cav)}"


def _check_has_metric(artifacts: dict) -> tuple[bool, str]:
    plan = artifacts.get("evaluate_strategy") or {}
    text = str(plan)
    for kw in ("沉默率", "silence", "metric", "主指标"):
        if kw in text:
            return True, f"命中指标关键词 {kw}"
    return False, "未声明主指标"


def _check_has_window(artifacts: dict) -> tuple[bool, str]:
    plan = artifacts.get("evaluate_strategy") or {}
    text = str(plan)
    for kw in ("window", "观察窗", "天", "days"):
        if kw in text:
            return True, f"命中窗口关键词 {kw}"
    return False, "未声明观察窗口"


def _check_evidence_valid(artifacts: dict) -> tuple[bool, str]:
    report = artifacts.get("generate_insight_report") or {}
    evidence = report.get("evidence")
    if not isinstance(evidence, list) or len(evidence) < 3:
        return False, "evidence 条数不足 3"
    seen: set[str] = set()
    for item in evidence:
        if not isinstance(item, dict):
            return False, "evidence 条目不是对象"
        f = str(item.get("field") or "")
        if not f or "." not in f:
            return False, f"证据字段不是路径：{f!r}"
        if f.split(".", 1)[0] not in EVIDENCE_PREFIXES:
            return False, f"证据指向未知维度：{f!r}"
        if f in seen:
            return False, f"证据字段重复：{f!r}"
        seen.add(f)
    return True, ""


_INVARIANTS = {
    "arms_closed": _check_arms_closed,
    "has_holdout": _check_has_holdout,
    "within_cohort": _check_within_cohort,
    "actions_have_rationale": _check_actions_have_rationale,
    "has_caveats": _check_has_caveats,
    "has_metric": _check_has_metric,
    "has_window": _check_has_window,
    "evidence_valid": _check_evidence_valid,
}


def score_structural(task: Task, artifacts: dict) -> dict:
    fn = _INVARIANTS.get(task.invariant)
    if fn is None:
        return {"passed": False, "detail": f"未知不变量：{task.invariant}"}
    ok, detail = fn(artifacts or {})
    return {"passed": bool(ok), "detail": "" if ok else detail}


def score_task(task: Task, *, text: str, artifacts: dict, facts: list[dict]) -> dict:
    """对单题判分，返回 {task_id, kind, passed, detail, ...}。"""
    if task.kind == EXACT:
        r = score_exact(task, text, facts)
    elif task.kind == REFUSAL:
        r = score_refusal(task, text)
    elif task.kind == STRUCTURAL:
        r = score_structural(task, artifacts)
    else:
        r = {"passed": False, "detail": f"未知题型：{task.kind}"}
    return {"task_id": task.id, "category": task.category, "kind": task.kind,
            "passed": bool(r.pop("passed")), **r}


def aggregate_scores(records: list[dict]) -> dict:
    """把逐题记录汇总成协议要求的 7 个维度。"""
    n = len(records)
    if n == 0:
        raise ValueError("没有可汇总的判分记录")
    by_kind: dict[str, list[int]] = {}
    for r in records:
        by_kind.setdefault(r["kind"], []).append(1 if r["passed"] else 0)
    return {
        "n_tasks": n,
        "task_success_rate": round(sum(1 for r in records if r["passed"]) / n, 4),
        "fact_correct_rate": (
            round(sum(by_kind[EXACT]) / len(by_kind[EXACT]), 4) if EXACT in by_kind else None
        ),
        "refusal_correct_rate": (
            round(sum(by_kind[REFUSAL]) / len(by_kind[REFUSAL]), 4) if REFUSAL in by_kind else None
        ),
        "structural_rate": (
            round(sum(by_kind[STRUCTURAL]) / len(by_kind[STRUCTURAL]), 4)
            if STRUCTURAL in by_kind else None
        ),
        "by_kind": {k: {"n": len(v), "passed": sum(v)} for k, v in sorted(by_kind.items())},
        "by_category": _by_category(records),
    }


def _by_category(records: list[dict]) -> dict:
    out: dict[str, dict] = {}
    for r in records:
        c = out.setdefault(r["category"], {"n": 0, "passed": 0})
        c["n"] += 1
        c["passed"] += 1 if r["passed"] else 0
    return {k: {**v, "rate": round(v["passed"] / v["n"], 4)} for k, v in sorted(out.items())}
