# -*- coding: utf-8 -*-
"""零门槛 demo · 冒烟测试（纯断言，不联网、不依赖 data/）。

为什么单独测：
    `demo/run_demo.py` 是陌生人/Agent 接触本仓库的**第一入口**。
    它一旦坏掉，"60 秒验证" 就变成 "60 秒报错"，所以必须进 CI。

覆盖：
    1. 端到端可跑：合成数据走完 冻结 → 快照 → 合并 → 标签 → 评测
    2. 确定性：同参同种子双跑逐值一致
    3. 覆盖三态：labeled + unknown == 用户数；unknown 有明确原因
    4. 不填补：unknown 不进分母；对照口径算出的 AUC 与诚实口径不同
    5. 缺陷隔离：行为面 partial/error → unknown；非行为面 partial 不拖累
"""
from __future__ import annotations

import json
import tempfile
from pathlib import Path

from longitudinal.raw_snapshots import ACTIVITY_SURFACES, _snapshot_status_activity

from .run_demo import _fetch_record, _make_user, run_once

USERS = 60
SEED = 7


def _run() -> dict:
    with tempfile.TemporaryDirectory() as td:
        return run_once(users=USERS, seed=SEED, workdir=Path(td) / "run")


def test_end_to_end_runs():
    """1. 整条链路能跑完，并且产出了模型/基线/区间三组数字。"""
    r = _run()
    assert r.get("model") and r.get("baseline") and r.get("delta_auc"), r.keys()
    assert r["coverage"]["n_cohort"] == USERS
    assert 0.0 <= r["model"]["roc_auc"] <= 1.0
    assert r["delta_auc"]["ci_low"] <= r["delta_auc"]["delta"] <= r["delta_auc"]["ci_high"]


def test_deterministic():
    """2. 双跑逐值一致（同种子同参数）。"""
    a = _run()
    b = _run()
    strip = lambda d: {k: v for k, v in d.items() if not k.startswith("_")}  # noqa: E731
    assert json.dumps(strip(a), sort_keys=True, default=str) == \
           json.dumps(strip(b), sort_keys=True, default=str)


def test_coverage_tristate_partition():
    """3. 三态是完备划分：labeled + unknown == 队列，且 unknown 必须有原因。"""
    cov = _run()["coverage"]
    assert cov["n_labeled"] + cov["n_unknown"] == cov["n_cohort"]
    assert cov["n_immature"] == 0, "窗后观察不应再有 immature"
    reasons = cov["unknown_reasons"]
    assert sum(reasons.values()) == cov["n_unknown"]
    assert set(reasons) <= {"fetch_error", "incomplete", "no_observation"}, reasons
    assert cov["n_unknown"] > 0, "合成数据里注入了缺陷，应有 unknown 用来演示"


def test_unknown_not_imputed():
    """4. 不填补：诚实口径与「强行当沉默」口径的 AUC 不同，且两者都被记录。"""
    r = _run()
    assert "_honest_auc" in r and "_forced_auc" in r, r.keys()
    assert r["_forced_n"] > 0
    # 诚实口径就是评测报出的那一份
    assert abs(r["_honest_auc"] - r["model"]["roc_auc"]) < 1e-9
    assert abs(r["_forced_auc"] - r["_honest_auc"]) > 1e-6, "填补应当改变分数，否则演示无意义"


def test_defect_isolation():
    """5. 行为面缺陷 → unknown；非行为面 partial **不**拖累（v2 口径）。"""
    # 直接测判定函数：行为面 partial/error 必须降级
    assert _snapshot_status_activity({k: "ok" for k in ACTIVITY_SURFACES}) == "ok"
    assert _snapshot_status_activity(
        {**{k: "ok" for k in ACTIVITY_SURFACES}, "feed_moment": "partial"}) == "incomplete"
    assert _snapshot_status_activity(
        {**{k: "ok" for k in ACTIVITY_SURFACES}, "wishlist": "error"}) == "error"
    # 非行为面 partial 不影响
    assert _snapshot_status_activity(
        {**{k: "ok" for k in ACTIVITY_SURFACES}, "following_app": "partial"}) == "ok"

    # 合成记录本身的 coverage 也符合该口径
    user = _make_user(__import__("random").Random(1), 0)
    rec = _fetch_record(user, [(1793463759 + 86400, "review", 1000)], 1793463759 + 100,
                        "nonactivity")
    assert rec["coverage"]["following_app"] == "partial"
    assert _snapshot_status_activity(rec["coverage"]) == "ok", "非行为面截断不应拖累"


def main() -> int:
    tests = [v for k, v in sorted(globals().items()) if k.startswith("test_") and callable(v)]
    failed = 0
    for fn in tests:
        try:
            fn()
            print(f"[ok]   {fn.__name__}")
        except Exception as exc:  # noqa: BLE001 - 运行器需要收集所有失败
            failed += 1
            print(f"[FAIL] {fn.__name__}: {exc}")
    print(f"[done] {len(tests) - failed}/{len(tests)} 通过")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
