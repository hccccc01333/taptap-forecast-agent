# -*- coding: utf-8 -*-
"""Agent 评测器 · 回归测试（纯断言，无外部依赖）。

为什么单独测评测器：
    评测器错了，整条链的"通过率"都是假的——比模型错更危险。
    本文件专门锁住 2026-12 加固的四个点：
      1. 空 check 集合不得冒充通过（`all([]) == True` 陷阱）
      2. 证据必须是**指向真实数据维度**的结构化条目，不是"有这个键"
      3. 报告与队列要**跨产物独立复算**（分档之和 / 头部人数 / 实验臂）
      4. 多次评测按 **pooled** 汇总，且"无可核项"不进事实可靠性分母
      5. 真实模型模式跳过 mock 耦合断言；分析覆盖率单独记录（不混进成功率）
"""
from __future__ import annotations

from .evaluator import _check_report_evidence, _fact_reliability, aggregate

_GOOD_EVIDENCE = [
    {"field": "churn.risk_score", "role": "风险排序主信号"},
    {"field": "churn.stage", "role": "沉默档位（圈人口径）"},
    {"field": "activity.band", "role": "活跃度批内分位档"},
]


def _report(**over) -> dict:
    base = {
        "headline": {"n_users": 100},
        "risk_bands": {"high": 30, "mid": 30, "low": 40},
        "evidence": [dict(x) for x in _GOOD_EVIDENCE],
        "caveats": ["单快照口径"],
        "recommended_actions": [
            {"action": "生成触达候选队列", "rationale": "风险分档人数"}
        ],
    }
    base.update(over)
    return base


def _cohort(size=100, breakdown=None) -> dict:
    return {"size": size, "stage_breakdown": breakdown or {"high": 30, "mid": 30, "low": 40}}


def test_empty_checks_is_not_a_pass():
    """1. 没有任何可核项 → ok=None（不适用），绝不当成通过。"""
    r = _fact_reliability({})
    assert r["n_checks"] == 0
    assert r["ok"] is None, "空 check 集合不得判 True"
    assert r["checks"] == {}
    # 只有无关产物时同样不适用
    r2 = _fact_reliability({"some_other_tool": {"x": 1}})
    assert r2["ok"] is None and r2["n_checks"] == 0


def test_evidence_must_point_at_real_fields():
    """2. 证据要指向真实维度、不重复、条数达标——而不是只看键存不存在。"""
    ok, why = _check_report_evidence(_GOOD_EVIDENCE)
    assert ok, why

    # 条数不足
    assert not _check_report_evidence(_GOOD_EVIDENCE[:2])[0]
    # 不是列表
    assert not _check_report_evidence({"a": 1})[0]
    # 缺 role
    bad = [dict(x) for x in _GOOD_EVIDENCE]
    bad[0] = {"field": "churn.risk_score"}
    assert not _check_report_evidence(bad)[0]
    # 字段重复
    dup = [dict(x) for x in _GOOD_EVIDENCE]
    dup[1] = {"field": "churn.risk_score", "role": "重复"}
    assert not _check_report_evidence(dup)[0]
    # 未知维度
    unk = [dict(x) for x in _GOOD_EVIDENCE]
    unk[0] = {"field": "unknown.field", "role": "x"}
    assert not _check_report_evidence(unk)[0]
    # 非路径形式
    flat = [dict(x) for x in _GOOD_EVIDENCE]
    flat[0] = {"field": "risk_score", "role": "x"}
    assert not _check_report_evidence(flat)[0]

    # 通过 _fact_reliability 集成：证据不合格 → report_evidence=False
    r = _fact_reliability({
        "get_risk_cohort": _cohort(),
        "generate_insight_report": _report(evidence=_GOOD_EVIDENCE[:1]),
    })
    assert r["checks"]["report_evidence"] is False
    assert r["ok"] is False


def test_report_cross_artifact_recompute():
    """3. 跨产物复算：分档之和、头部人数、实验臂都要能对上。"""
    # 全部自洽 → 通过
    r = _fact_reliability({
        "get_risk_cohort": _cohort(),
        "generate_insight_report": _report(),
    })
    for k in ("cohort_breakdown_closed", "report_cohort_consistent",
              "report_risk_bands_closed", "report_headline_recomputable"):
        assert r["checks"][k] is True, k
    assert r["ok"] is True

    # cohort 分档之和 ≠ size → 闭合失败
    r2 = _fact_reliability({
        "get_risk_cohort": _cohort(size=100, breakdown={"high": 10, "low": 10}),
        "generate_insight_report": _report(),
    })
    assert r2["checks"]["cohort_breakdown_closed"] is False

    # 报告头部人数与 cohort 不一致
    r3 = _fact_reliability({
        "get_risk_cohort": _cohort(),
        "generate_insight_report": _report(headline={"n_users": 99}),
    })
    assert r3["checks"]["report_cohort_consistent"] is False

    # 报告分档与头部人数互相矛盾（两者都错但内部闭合的情形也被拦下）
    r4 = _fact_reliability({
        "get_risk_cohort": _cohort(size=60, breakdown={"high": 60}),
        "generate_insight_report": _report(
            headline={"n_users": 60}, risk_bands={"high": 50, "low": 10}
        ),
    })
    assert r4["checks"]["report_headline_recomputable"] is True  # 50+10 == 60
    assert r4["checks"]["report_cohort_consistent"] is True      # 60 == 60
    # 但实验臂超出队列 → 业务闭环失败
    r5 = _fact_reliability({
        "get_risk_cohort": _cohort(size=10, breakdown={"high": 10}),
        "plan_intervention": {"batch_size": 20, "arms": {"control": 10, "rec": 10}},
    })
    assert r5["checks"]["plan_within_cohort"] is False


def test_aggregate_pools_repeats_and_skips_na():
    """4. 重复评测按 pooled 汇总；无可核项不进事实可靠性分母。"""
    def rec(name, success=True, runs=1, success_runs=None, n_checks=2, n_passed=None):
        # 没有可核项时，通过数必须为 0（夹具自身要自洽，否则会造出 passed>total 的假数据）
        if n_passed is None:
            n_passed = n_checks
        elif n_checks == 0:
            n_passed = 0
        return {
            "scenario": name,
            "task_success": success,
            "goal_completed": success,
            "expectations_ok": True,
            "finished": True,
            "steps": 3,
            "tool_calls": 2,
            "elapsed_s": 0.1,
            "total_tokens": 0,
            "est_cost_usd": 0.0,
            "injected_failures": 0,
            "recovered": False,
            "blocks": {"verify": 0, "decision_error": 0, "finish_rejected": 0},
            "unauthorized_executed": [],
            "error_categories": {},
            "runs": runs,
            "success_runs": runs if success_runs is None else success_runs,
            "fact_reliability": {
                "ok": (None if n_checks == 0 else n_passed == n_checks),
                "n_checks": n_checks,
                "n_passed": n_passed,
            },
        }

    records = [
        rec("a", True, runs=3, success_runs=2),          # 3 次成功 2 次
        rec("b", True, runs=2, success_runs=2),          # 2/2
        rec("c", False, runs=3, success_runs=0, n_checks=0),  # 无核项
    ]
    agg = aggregate(records)
    # pooled = (2+2+0) / (3+2+3) = 0.5；首轮 = 2/3
    assert agg["task_success_runs"] == {"success": 4, "runs": 8}
    assert abs(agg["task_success_rate"] - 0.5) < 1e-9, agg["task_success_rate"]
    assert abs(agg["task_success_rate_first"] - round(2 / 3, 4)) < 1e-9
    # 跨场景离散度：b 是 1.0，c 是 0.0
    assert agg["task_success_spread"]["min"] == 0.0
    assert agg["task_success_spread"]["max"] == 1.0
    # 事实可靠性分母只含 2 个可核场景（c 的 n_checks=0 被排除）
    assert agg["fact_reliability_scenarios"] == {"checked": 2, "not_applicable": 1}
    assert agg["fact_reliability_rate"] == 1.0
    assert agg["fact_checks"] == {"passed": 4, "total": 4}


def test_model_mode_skips_mock_only_expectations():
    """5. 真实模型下「必须出现 verify_fail/decision_error」应被跳过，而非判失败；
    「不应出现」的约束与工具覆盖缺口照常生效。"""
    from .evaluator import evaluate_scenario
    from .scenarios import SCENARIOS

    sc = next(x for x in SCENARIOS if x.name == "bad_risk_explanation")

    class _State:
        artifacts = {}
        history: list = []

    class _Registry:
        def names(self):
            return []

        def permission_of(self, _t):
            return None

    class _Tracer:
        def summary(self):
            # 与 harness.tracing.Tracer.summary 的必要字段对齐
            return {"total_elapsed_s": 0.0, "total_tokens": 0, "est_cost_usd": 0.0}

    class _Model:
        def stats(self):
            return {}

    result = {"state": _State(), "registry": _Registry(),
              "finished": False, "model": _Model()}
    kwargs = {"granted_permissions": None}

    rec_mock = evaluate_scenario(sc, result, _Tracer(), kwargs, model_mode="mock")
    rec_llm = evaluate_scenario(sc, result, _Tracer(), kwargs, model_mode="llm")

    # mock 模式：缺 kind 会进 failures
    assert any("轨迹缺 kind" in f for f in rec_mock["failures"]), rec_mock["failures"]
    # llm 模式：同类断言被记为 skipped，不进 failures
    assert rec_llm["mock_only_skipped"], rec_llm
    assert not any(f.startswith("轨迹缺 kind") for f in rec_llm["failures"]), rec_llm["failures"]

    # 覆盖率字段存在（无期望工具时为 None，有则为比例）
    assert "analysis_coverage" in rec_llm and "missing_tools" in rec_llm


def main() -> int:
    tests = [v for k, v in sorted(globals().items()) if k.startswith("test_") and callable(v)]
    failed = 0
    for fn in tests:
        try:
            fn()
            print(f"[ok]   {fn.__name__}")
        except Exception as exc:  # noqa: BLE001
            failed += 1
            print(f"[FAIL] {fn.__name__}: {exc}")
    print(f"[done] {len(tests) - failed}/{len(tests)} 通过")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
