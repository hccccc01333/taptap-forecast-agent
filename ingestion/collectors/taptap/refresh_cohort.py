#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""refresh_cohort.py —— 显式重查询冻结队列里的同一批用户（纵向观察窗采集）。

合规边界（与 local_ids.py 一致）：
    · 只读本地映射 data/private/uid_map.jsonl；不打印、不导出任何明文 user_id；
    · 必须显式传 --confirm 才会真正发请求（默认 dry-run，只打印将采集谁）；
    · 不做任何"页面仍可访问就自动追踪"的定时任务；由操作者按 schedule 执行；
    · 每次抓取都保留为新快照（不覆盖 latest），供 longitudinal.raw_snapshots 合并。

用法（仓库根目录；先看 dry-run）：
    python ingestion/collectors/taptap/refresh_cohort.py \
        --cohort data/processed/longitudinal/cohort.json --horizon-days 30 --limit 20
    # 确认后：
    python ingestion/collectors/taptap/refresh_cohort.py ... --confirm
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(Path(__file__).resolve().parent))

from crawl_user_profile import (  # noqa: E402
    DEFAULT_OUT, Client, process_user, resolve_salt, resolve_xua,
)
from local_ids import DEFAULT_MAP, load as load_mapping  # noqa: E402

DAY = 86400


def parse_args() -> argparse.Namespace:
    ap = argparse.ArgumentParser(description="按冻结队列显式重查询（纵向观察）")
    ap.add_argument("--cohort", required=True, help="cohort.json（含 users[].uid_hash / as_of_ts）")
    ap.add_argument("--map", default=str(DEFAULT_MAP), help="本地 uid 映射（仅本地）")
    ap.add_argument("--out-dir", default=str(DEFAULT_OUT))
    ap.add_argument("--env-file", default=str(PROJECT_ROOT / ".env"))
    ap.add_argument("--salt", default="")
    ap.add_argument("--horizon-days", type=int, default=30, help="只取该窗口已到期的用户")
    ap.add_argument("--limit", type=int, default=0, help="最多采集人数（0=全部）")
    ap.add_argument("--max-pages", type=int, default=5)
    ap.add_argument("--sleep", type=float, default=1.2)
    ap.add_argument("--now-ts", type=int, default=None)
    ap.add_argument("--confirm", action="store_true", help="确认真实发起请求（默认 dry-run）")
    return ap.parse_args()


def main() -> int:
    args = parse_args()
    now = int(args.now_ts if args.now_ts is not None else time.time())
    try:
        cohort = json.loads(Path(args.cohort).read_text(encoding="utf-8"))
    except (ValueError, OSError) as exc:
        print(f"[stop] 队列读取失败：{exc}", file=sys.stderr)
        return 2

    mapping = load_mapping(args.map)
    due: list[dict] = []
    unmapped = 0
    for user in cohort.get("users", []):
        uid_h = str(user.get("uid_hash") or "")
        as_of = int(user.get("as_of_ts") or 0)
        if not uid_h:
            continue
        if as_of + args.horizon_days * DAY > now:
            continue  # 窗口未到期，不采
        if uid_h not in mapping:
            unmapped += 1
            continue
        due.append({"uid_hash": uid_h, "as_of_ts": as_of})
    if args.limit > 0:
        due = due[: args.limit]

    print(f"[plan] 队列 {len(cohort.get('users', []))} 人｜窗口到期 {len(due) + unmapped} 人｜"
          f"可重查 {len(due)}｜无本地映射 {unmapped}（不猜、不追踪）")
    if not args.confirm:
        print("[dry-run] 未传 --confirm：只列出计划，不发请求")
        return 0
    if not due:
        print("[skip] 没有可重查的到期用户")
        return 0

    xua = resolve_xua(args.env_file)
    salt = resolve_salt(args.env_file, args.salt)
    if not xua or not salt:
        print("[stop] 缺少 TAPTAP_X_UA / TAPTAP_HASH_SALT（可用 --env-file）", file=sys.stderr)
        return 2

    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    index_path = out_dir / "_index.jsonl"
    client = Client(xua, args.sleep)
    ok = incomplete = error = 0
    for idx, user in enumerate(due, 1):
        uid_h = user["uid_hash"]
        uid = mapping[uid_h]["user_id"]
        print(f"[{idx}/{len(due)}] 重查 {uid_h} ...")
        summary = process_user(
            client, uid, salt, args.max_pages, out_dir, index_path,
            force=True, uid_map_path=Path(args.map),
        )
        print(f"    {summary.get('fetched_at')}｜覆盖 {summary.get('coverage')}")
        # 以最新抓取的整体覆盖粗略计数（逐窗精确状态由 raw_snapshots 判定）
        worst = "error" if any(v == "error" for v in (summary.get("coverage") or {}).values()) \
            else ("incomplete" if any(v == "partial" for v in (summary.get("coverage") or {}).values())
                  else "ok")
        if worst == "ok":
            ok += 1
        elif worst == "incomplete":
            incomplete += 1
        else:
            error += 1
    print(f"[done] 重查 {len(due)} 人：覆盖 ok {ok}｜partial {incomplete}｜error {error}；"
          f"请求 {client.calls}")
    print("[next] 用 longitudinal.run_longitudinal raw --cohort <cohort.json> 合并新快照")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
