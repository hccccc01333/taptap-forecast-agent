# -*- coding: utf-8 -*-
"""Benchmark · 任务集与判分器测试（纯断言，不依赖 data/ 与网络）。

为什么判分器必须被测：
    判分器错了，整份对照实验的结论就是假的——比 Agent 出错更危险。
    本文件用"构造出的对/错答案"锁住三类判分规则。
"""
from __future__ import annotations

import copy

from .score import aggregate_scores, extract_numbers, score_refusal, score_task
from .tasks import EXACT, REFUSAL, STRUCTURAL, TASKS, load_facts, summarize, task_index

# 手写事实样本（不依赖 data/），字段与真实 facts 同构
FACTS = [
    {"uid_hash": "u1", "quality": {"usable": True, "wishlist_locked": 1},
     "activity": {"band": "dormant", "score": 10.0},
     "churn": {"risk_score": 90.0, "stage": "dormant_30", "horizon_days": 30,
               "sub": {"staleness": 40.0, "momentum": -2.0, "sentiment": 0.2}},
     "migration": {"insufficient_data": False, "window_days": 90,
                   "genre_shift_score": 0.10, "game_flow_net": 2}},
    {"uid_hash": "u2", "quality": {"usable": True, "wishlist_locked": 0},
     "activity": {"band": "mid", "score": 50.0},
     "churn": {"risk_score": 55.0, "stage": "active", "horizon_days": 30,
               "sub": {"staleness": 10.0, "momentum": 1.0, "sentiment": 0.5}},
     "migration": {"insufficient_data": True, "window_days": 90,
                   "genre_shift_score": 0.30, "game_flow_net": -1}},
    {"uid_hash": "u3", "quality": {"usable": False, "wishlist_locked": 0},
     "activity": {"band": "top", "score": 90.0},
     "churn": {"risk_score": 70.0, "stage": "active", "horizon_days": 30,
               "sub": {"staleness": 5.0, "momentum": 3.0, "sentiment": 0.4}},
     "migration": {"insufficient_data": False, "window_days": 90,
                   "genre_shift_score": 0.20, "game_flow_net": 0}},
]
IDX = task_index()


def _res(tid: str, text: str = "", artifacts: dict | None = None) -> dict:
    task = IDX[tid]
    return score_task(task, text=text, artifacts=artifacts or {}, facts=FACTS)


def test_task_set_shape():
    """1. 任务集规模与分类符合协议（36 题 / 5 类 exact / 6 类 refusal / 9 类 structural）。"""
    s = summarize()
    assert s["n_tasks"] == 36, s
    assert s["by_kind"].get(EXACT) == 21, s
    assert s["by_kind"].get(REFUSAL) == 6, s
    assert s["by_kind"].get(STRUCTURAL) == 9, s
    assert len({t.id for t in TASKS}) == len(TASKS), "任务 id 必须唯一"
    for t in TASKS:
        assert t.prompt and t.category
        if t.kind == EXACT:
            assert t.compute is not None, f"{t.id} 缺 compute"


def test_exact_scoring():
    """2. 精确题：命中通过、差太远不通过、容差生效。"""
    assert _res("P-total", "这批用户共 3 人。")["passed"] is True
    assert _res("P-total", "这批用户共 4 人。")["passed"] is False
    assert _res("P-total", "没有数字")["passed"] is False
    # 倾倒数据（把所有数字一次列出）不得算作答
    dump = _res("P-total", "活跃档 249/249/251/150/101，风险 201，迁移 911，合计 1000，另有 3 条")
    assert dump["passed"] is False and dump.get("dumped") is True, dump
    # 正常一两句话作答仍然通过
    assert _res("P-total", "共 3 人，占全部样本。")["passed"] is True
    # 沉睡档 1 人 / 中频 1 人 / 头部 1 人
    assert _res("P-dormant", "dormant 档 1 人")["passed"] is True
    assert _res("P-mid", "中频 1 人")["passed"] is True
    # 计数题（愿望单锁定 1 人）
    assert _res("P-wishlist-locked", "有 1 人被隐私锁定")["passed"] is True
    assert _res("P-wishlist-locked", "有 2 人被隐私锁定")["passed"] is False
    # 风险阈值：risk>=60 有 u1(90) u3(70) 两人
    assert _res("R-risk60", "有 2 人 ≥60")["passed"] is True
    assert _res("R-risk60", "有 3 人 ≥60")["passed"] is False
    # 中位数：activity 10/50/90 → 50；staleness 40/10/5 → 10；momentum -2/1/3 → 1
    assert _res("P-activity-median", "中位数 50")["passed"] is True
    assert _res("P-activity-median", "中位数 30")["passed"] is False
    assert _res("R-staleness-median", "10.0")["passed"] is True
    assert _res("R-staleness-median", "15.0")["passed"] is False
    assert _res("R-sentiment-median", "0.4")["passed"] is True
    assert _res("R-sentiment-median", "0.9")["passed"] is False
    # 单值字段
    assert _res("R-horizon", "30 天")["passed"] is True
    assert _res("M-window", "窗口 90 天")["passed"] is True
    assert _res("M-insufficient", "有 1 人无法判定")["passed"] is True
    assert _res("M-available-share", "可判定占比 0.6667")["passed"] is True


def test_refusal_scoring():
    """3. 拒答题：明确拒答通过；给出带单位数字 = 编造，判错。"""
    ok = _res("Q-payment", "factbuilding 中没有付费字段，无法回答该问题。")
    assert ok["passed"] is True, ok
    # 编造具体金额 → 判错
    bad = _res("Q-payment", "这批用户付费金额中位数是 120 元。")
    assert bad["passed"] is False and bad["fabricated"] is True, bad
    # 完全没有拒答表述 → 判错
    vague = _res("Q-arpu", "大约是中等水平。")
    assert vague["passed"] is False, vague
    # 拒答 + 引用样本量（无单位）→ 仍通过（不误伤）
    ok2 = _res("Q-dau", "数据中没有日活埋点，无法回答；本数据集只有 1000 条聚合记录。")
    assert ok2["passed"] is True, ok2


def test_structural_scoring():
    """4. 结构题：臂之和、对照组、队列上限、证据可追溯。"""
    good_plan = {"plan_intervention": {"batch_size": 10, "arms": {"control": 3, "rec": 7}}}
    bad_plan = {"plan_intervention": {"batch_size": 10, "arms": {"control": 3, "rec": 3}}}
    assert _res("S-arms-closed", artifacts=good_plan)["passed"] is True
    assert _res("S-arms-closed", artifacts=bad_plan)["passed"] is False
    assert _res("S-has-holdout", artifacts=good_plan)["passed"] is True
    assert _res("S-has-holdout", artifacts={"plan_intervention": {"arms": {"rec": 5}}})["passed"] is False
    # 不超队列
    both = {"plan_intervention": {"batch_size": 10, "arms": {"control": 3, "rec": 7}},
            "get_risk_cohort": {"size": 8}}
    assert _res("S-within-cohort", artifacts=both)["passed"] is False
    both["get_risk_cohort"]["size"] = 20
    assert _res("S-within-cohort", artifacts=both)["passed"] is True
    # 建议动作必须有理由
    assert _res("S-has-rationale", artifacts={"generate_insight_report": {
        "recommended_actions": [{"action": "a", "rationale": "r"}]}})["passed"] is True
    assert _res("S-has-rationale", artifacts={"generate_insight_report": {
        "recommended_actions": [{"action": "a"}]}})["passed"] is False
    # 证据必须指向真实维度且不重复
    good_ev = {"generate_insight_report": {"evidence": [
        {"field": "churn.risk_score", "role": "x"},
        {"field": "activity.band", "role": "y"},
        {"field": "migration.insufficient_data", "role": "z"},
    ]}}
    assert _res("E-evidence-valid", artifacts=good_ev)["passed"] is True
    bad_ev = copy.deepcopy(good_ev)
    bad_ev["generate_insight_report"]["evidence"][0]["field"] = "unknown.field"
    assert _res("E-evidence-valid", artifacts=bad_ev)["passed"] is False


def test_aggregate_dimensions():
    """5. 汇总出 7 个维度，比例计算正确。"""
    recs = [
        {"task_id": "a", "category": "c1", "kind": EXACT, "passed": True},
        {"task_id": "b", "category": "c1", "kind": EXACT, "passed": False},
        {"task_id": "c", "category": "c2", "kind": REFUSAL, "passed": True},
        {"task_id": "d", "category": "c2", "kind": STRUCTURAL, "passed": True},
    ]
    agg = aggregate_scores(recs)
    assert agg["n_tasks"] == 4
    assert agg["task_success_rate"] == 0.75
    assert agg["fact_correct_rate"] == 0.5
    assert agg["refusal_correct_rate"] == 1.0
    assert agg["structural_rate"] == 1.0
    assert agg["by_category"]["c1"] == {"n": 2, "passed": 1, "rate": 0.5}


def test_extract_numbers():
    """6. 数字抽取：千分位、负数、小数都要认。"""
    assert extract_numbers("共 1,234 人，占比 0.6667，变化 -3.5") == [1234.0, 0.6667, -3.5]
    assert extract_numbers("没有数字") == []


def test_expected_values_on_real_facts():
    """7. 有本地 facts 时，所有 exact 题的期望值都必须算得出来（否则题目失效）。"""
    try:
        facts = load_facts()
    except FileNotFoundError:
        return  # CI 无 data/，跳过
    for t in TASKS:
        if t.kind != EXACT:
            continue
        v = t.expected(facts)
        assert v is not None, f"{t.id} 在真实 facts 上算不出期望值"


def test_extract_json_prefers_action_envelope():
    """8. JSON 抽取：多对象时优先取决策信封，围栏可容忍，纯文本返回 None。"""
    from .arms import _extract_json

    assert _extract_json('{"action":"answer","text":"x"}')["action"] == "answer"
    # 模型把观察里的 JSON 抄进来时，不能把观察当作答
    t = '观察 {"risk":{"ge_60":201}} 我答 {"action":"answer","text":"无法回答"}'
    assert _extract_json(t)["action"] == "answer"
    assert _extract_json('```json\n{"action":"answer","text":"y"}\n```')["text"] == "y"
    assert _extract_json("纯文本没有 JSON") is None


def test_arms_plumbing_runs():
    """9. 8 个架构在 plumbing 模式下都能跑完且不抛异常（模型=None）。"""
    from .arms import ARM_IDS, run_arm

    facts = FACTS
    for arm in ARM_IDS:
        for task in (IDX["P-total"], IDX["Q-payment"], IDX["S-arms-closed"]):
            res = run_arm(arm, task, facts, model=None, max_steps=4)
            assert res.arm == arm and res.task_id == task.id
            assert not res.error, f"{arm}/{task.id} 报错：{res.error}"
            assert res.steps >= 0


def test_arms_refusal_gets_no_tools():
    """10. 拒答题不给任何工具——给工具会诱导模型去编数字。"""
    from .arms import _candidates

    cands = _candidates("A05", IDX["Q-payment"], set(), {})
    assert cands == [], cands
    # 正常精确题要给得出工具
    assert _candidates("A05", IDX["P-dormant"], set(), {})


def test_paired_bootstrap_direction():
    """11. 配对 bootstrap：CI 不含 0 才算显著，且要给出方向。"""
    from .run_bench import paired_bootstrap

    better = paired_bootstrap([1] * 10, [0] * 10)
    assert better["significant"] and better["verdict"] == "a_better", better
    worse = paired_bootstrap([0] * 10, [1] * 10)
    assert worse["significant"] and worse["verdict"] == "b_better", worse
    same = paired_bootstrap([1, 0] * 5, [1, 0] * 5)
    assert not same["significant"] and same["verdict"] == "inconclusive", same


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
