# -*- coding: utf-8 -*-
"""报告产物完整性 / 新鲜度校验（可单独进 CI）。

两层校验：
  1. 完整性（无需 data/）：用已提交的 `_snapshot.json` 重新渲染，HTML 必须逐字节一致；
     `_manifest.json` 的 sources / highlights / sections / 输入指纹 / 输出哈希必须与
     快照和磁盘文件闭合。用来抓「只改 HTML 不重跑」「只提交一半产物」。
  2. 新鲜度（本地产出齐全时）：按当前 data/ 重新 collect，stats / sources 必须与快照
     完全一致；否则说明上游已重跑而报告没跟上，修复命令：`python -m report.build_report`。
     CI 公开仓不含 data/，只跑第 1 层；本地/带数据产出的 runner 会同时跑第 2 层。

运行：
    python -m report.freshness
退出码：0 = 通过（或本机缺少完整输入、已明确跳过新鲜度）；1 = 产物过期 / 不一致。
"""
from __future__ import annotations

import json
from pathlib import Path

from .build_report import (
    PROJECT_ROOT,
    REAL_INPUTS,
    SYNTH_INPUTS,
    _highlights,
    _sha16,
    collect,
    render,
    sections_present,
)

REPORT_DIR = PROJECT_ROOT / "report"
INDEX_NAME = "index.html"
MANIFEST_NAME = "_manifest.json"
SNAPSHOT_NAME = "_snapshot.json"


def _load_json(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def _canonical(obj) -> str:
    """JSON 往返会把 tuple 变成 list；比较前先做一次规范序列化。"""
    return json.dumps(obj, ensure_ascii=False, sort_keys=True)


def check(root: Path = PROJECT_ROOT, fresh: bool = True) -> dict:
    """返回 {issues, fresh_checked, missing_inputs}；issues 为空即通过。

    fresh=False 只做第 1 层完整性校验（CI 无 data/ 时也可执行）。
    """
    report_dir = root / "report"
    issues: list[str] = []
    missing_inputs = [
        rel for rel in SYNTH_INPUTS + REAL_INPUTS if not (root / rel).exists()
    ]

    try:
        snapshot = _load_json(report_dir / SNAPSHOT_NAME)
        manifest = _load_json(report_dir / MANIFEST_NAME)
        html = (report_dir / INDEX_NAME).read_text(encoding="utf-8")
    except (OSError, json.JSONDecodeError) as exc:
        return {
            "issues": [f"读取已提交产物失败：{exc}"],
            "fresh_checked": False,
            "missing_inputs": missing_inputs,
        }

    # ── 1) 完整性：快照 → HTML，manifest ↔ 快照 ↔ 文件 ──────────
    stats, sources = snapshot.get("stats"), snapshot.get("sources")
    if not isinstance(stats, dict) or not isinstance(sources, dict):
        issues.append("_snapshot.json 缺少 stats / sources")
        return {
            "issues": issues,
            "fresh_checked": False,
            "missing_inputs": missing_inputs,
        }

    if render(stats, sources) != html:
        issues.append("index.html 与 _snapshot.json 重新渲染结果不一致（产物被手改或快照未更新）")
    if manifest.get("report_version") != snapshot.get("report_version"):
        issues.append("_manifest.json 与快照的 report_version 不一致")
    if manifest.get("inputs_fingerprint") != stats.get("inputs_fingerprint"):
        issues.append("_manifest.json 与快照的 inputs_fingerprint 不一致")
    if manifest.get("sources") != sources:
        issues.append("_manifest.json 与快照的 sources 不一致")
    if manifest.get("sections") != sections_present(stats):
        issues.append("_manifest.json 与快照的 sections 不一致")
    if manifest.get("highlights") != _highlights(stats):
        issues.append("_manifest.json 与快照的 highlights 不一致")

    outputs = manifest.get("outputs") or {}
    for name in (INDEX_NAME, SNAPSHOT_NAME):
        info = outputs.get(name)
        path = report_dir / name
        if not isinstance(info, dict):
            issues.append(f"_manifest.json 缺少 {name} 的输出指纹")
            continue
        if not path.exists():
            issues.append(f"缺少已提交产物 {name}")
            continue
        if info.get("bytes") != path.stat().st_size:
            issues.append(f"{name} 字节数与 _manifest.json 不一致")
        if info.get("sha256") != _sha16(path.read_bytes()):
            issues.append(f"{name} sha256 与 _manifest.json 不一致")

    # ── 2) 新鲜度：当前 data/ vs 快照（缺输入时明确跳过）──────
    fresh_checked = bool(fresh and not missing_inputs)
    if fresh_checked:
        try:
            fresh_stats, fresh_sources = collect(root)
        except Exception as exc:  # noqa: BLE001 - CLI 需要把失败收成一条可读信息
            issues.append(f"当前输入收集失败：{exc}")
            fresh_checked = False
        else:
            if _canonical(fresh_stats) != _canonical(stats):
                issues.append(
                    "当前 data/ 的统计值与 _snapshot.json 不一致：报告未随上游重跑，"
                    "请执行 python -m report.build_report"
                )
            if _canonical(fresh_sources) != _canonical(sources):
                issues.append(
                    "当前 data/ 的输入指纹与 _snapshot.json 不一致：报告未随上游重跑，"
                    "请执行 python -m report.build_report"
                )
            if render(fresh_stats, fresh_sources) != html:
                issues.append("当前 data/ 重新渲染的 HTML 与已提交 index.html 不一致")

    return {
        "issues": issues,
        "fresh_checked": fresh_checked,
        "missing_inputs": missing_inputs,
    }


def main() -> int:
    result = check()
    if result["missing_inputs"]:
        print(f"[skip] 缺少 {len(result['missing_inputs'])} 份输入，无法校验「产物 vs 当前输入」新鲜度")
    elif result["fresh_checked"] and not result["issues"]:
        print("[ok]   已提交产物 vs 当前 data/ 输入：新鲜")
    for issue in result["issues"]:
        print(f"[FAIL] {issue}")
    if result["issues"]:
        return 1
    print("[ok]   已提交产物 vs _snapshot.json：完整、可复现")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
