#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""本地重查询映射：uid_hash ↔ user_id（仅本地，不入公开仓）。

合规决策（本项目拍板，写进代码而不是口头约定）：
  1. 只保存"哈希 ↔ 平台公开 user_id"一列映射，外加采集时间与盐指纹；
     不保存昵称、设备、联系方式等任何额外标识。
  2. 固定落在 data/private/uid_map.jsonl；data/private/ 已加入 .gitignore，
     目录 0700、文件 0600（POSIX）；Windows 用 icacls 停用继承并只授当前用户。
  3. 映射只用于"同一批人的后续观察窗重新采集"，必须由操作者显式执行
     refresh_cohort.py 触发；任何采集流程都不会因为"页面仍可访问"自动追踪。
  4. 追加式写入、按 uid_hash 去重；不提供批量导出明文命令，避免误传播。

用法（仓库根目录）：
    # 用已有种子池回填当前已采集用户的映射（一次性）
    python ingestion/collectors/taptap/local_ids.py backfill --env-file .env
    # 查看映射规模（不打印任何明文 ID）
    python ingestion/collectors/taptap/local_ids.py stats
"""
from __future__ import annotations

import argparse
import csv
import getpass
import hashlib
import json
import os
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[3]
DEFAULT_MAP = PROJECT_ROOT / "data" / "private" / "uid_map.jsonl"
DEFAULT_POOL = PROJECT_ROOT / "seeds" / "user_pool.csv"
DEFAULT_OUT = PROJECT_ROOT / "data" / "raw" / "user_profile"
TZ_CN = timezone(timedelta(hours=8))
_HARDENED: set[str] = set()  # 本次进程已收紧过的文件（避免每追加一条都跑 icacls）


def salt_fingerprint(salt: str) -> str:
    """盐指纹：只用于确认映射与当前采集同盐，不保存盐本身。"""
    return hashlib.sha256(salt.encode("utf-8")).hexdigest()[:8]


def _harden(path: Path) -> str:
    """把映射文件收紧到"仅当前用户可读写"；返回实际采取的方式。"""
    try:
        if os.name == "nt":
            user = getpass.getuser()
            subprocess.run(
                ["icacls", str(path), "/inheritance:r", "/grant:r", f"{user}:(F)"],
                check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                timeout=10,
            )
            return "icacls:current_user_only"
        os.chmod(path, 0o600)
        return "chmod:0600"
    except Exception:  # noqa: BLE001 - 权限收紧失败不阻断采集，但必须告警
        print(f"[warn] 映射文件权限收紧失败，请手工检查：{path}", file=sys.stderr)
        return "failed"


def _ensure_dir(path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(path.parent, 0o700)
    except OSError:
        pass


def load(path: Path | str | None = None) -> dict[str, dict]:
    """读映射（uid_hash → 行）；坏行跳过，不抛异常。"""
    path = Path(path or DEFAULT_MAP)
    if not path.exists():
        return {}
    out: dict[str, dict] = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if row.get("uid_hash") and row.get("user_id"):
            out[str(row["uid_hash"])] = row
    return out


def resolve(uid_hash: str, path: Path | str | None = None) -> str | None:
    """按 uid_hash 找平台 user_id；找不到返回 None（绝不猜测）。"""
    row = load(path).get(str(uid_hash))
    return str(row["user_id"]) if row else None


def _row(uid: str, uid_hash: str, salt: str, purpose: str) -> dict:
    return {
        "uid_hash": str(uid_hash),
        "user_id": str(uid),
        "salt_fp": salt_fingerprint(salt),
        "recorded_at": datetime.now(TZ_CN).isoformat(timespec="seconds"),
        "purpose": purpose,
    }


def record(
    uid: str,
    uid_hash: str,
    salt: str,
    *,
    path: Path | str | None = None,
    purpose: str = "collect",
) -> bool:
    """追加一条映射（已存在则跳过）；文件新建时收紧权限（追加不改 ACL）。"""
    path = Path(path or DEFAULT_MAP)
    known = load(path).get(str(uid_hash))
    if known:
        return False
    _ensure_dir(path)
    row = _row(uid, uid_hash, salt, purpose)
    with path.open("a", encoding="utf-8") as f:
        f.write(json.dumps(row, ensure_ascii=False) + "\n")
    _tighten_once(path)
    return True


def _tighten_once(path: Path) -> None:
    key = str(path.resolve())
    if key not in _HARDENED:
        _harden(path)
        _HARDENED.add(key)


def stats(path: Path | str | None = None) -> dict:
    path = Path(path or DEFAULT_MAP)
    rows = load(path)
    salts = sorted({str(r.get("salt_fp") or "") for r in rows.values()})
    return {
        "path": str(path),
        "exists": path.exists(),
        "n_users": len(rows),
        "salt_fingerprints": salts,
        "size_bytes": path.stat().st_size if path.exists() else 0,
    }


def backfill_from_raw(
    out_dir: Path | str,
    salt: str,
    *,
    path: Path | str | None = None,
) -> dict:
    """从已采原始文件的 detail.id 回填映射（先校验哈希一致，绝不猜测）。"""
    from crawl_user_profile import hash_uid

    out_dir = Path(out_dir)
    known = load(path)
    added = mismatch = missing = 0
    new_rows: list[dict] = []
    for file in sorted(out_dir.glob("h_*.json")):
        uid_h = file.stem
        if uid_h in known:
            continue
        try:
            record = json.loads(file.read_text(encoding="utf-8"))
            raw_id = str((record.get("surfaces") or {}).get("detail", {}).get("id") or "")
        except (ValueError, OSError):
            raw_id = ""
        if not raw_id:
            missing += 1
            continue
        if hash_uid(raw_id, salt) != uid_h:
            mismatch += 1  # 哈希对不上：宁可不写，避免张冠李戴
            continue
        new_rows.append(_row(raw_id, uid_h, salt, "backfill_raw"))
        known[uid_h] = {"uid_hash": uid_h}
        added += 1
    if new_rows:
        map_path = Path(path or DEFAULT_MAP)
        _ensure_dir(map_path)
        with map_path.open("a", encoding="utf-8") as f:
            for row in new_rows:
                f.write(json.dumps(row, ensure_ascii=False) + "\n")
        _harden(map_path)
    return {"added": added, "hash_mismatch": mismatch, "detail_without_id": missing}


def backfill_from_pool(
    pool_path: Path | str,
    out_dir: Path | str,
    salt: str,
    *,
    path: Path | str | None = None,
) -> dict:
    """用种子池回填历史用户的映射：只写"已有 uid_hash 文件"的人。"""
    from crawl_user_profile import hash_uid  # 同目录脚本，调用方已插入 sys.path

    out_dir = Path(out_dir)
    known = load(path)
    added = matched = missing = 0
    new_rows: list[dict] = []
    with Path(pool_path).open("r", encoding="utf-8-sig", newline="") as f:
        for row in csv.DictReader(f):
            uid = (row.get("user_id") or row.get("uid") or "").strip()
            if not uid:
                continue
            uid_h = hash_uid(uid, salt)
            if uid_h in known:
                matched += 1
                continue
            if not (out_dir / f"{uid_h}.json").exists():
                missing += 1
                continue
            new_rows.append(_row(uid, uid_h, salt, "backfill"))
            known[uid_h] = {"uid_hash": uid_h}
            matched += 1
    if new_rows:
        map_path = Path(path or DEFAULT_MAP)
        _ensure_dir(map_path)
        with map_path.open("a", encoding="utf-8") as f:
            for row in new_rows:
                f.write(json.dumps(row, ensure_ascii=False) + "\n")
        _harden(map_path)
        added = len(new_rows)
    return {"added": added, "matched": matched, "pool_without_raw": missing}


def parse_args() -> argparse.Namespace:
    ap = argparse.ArgumentParser(description="本地重查询映射（uid_hash ↔ user_id，仅本地）")
    sub = ap.add_subparsers(dest="cmd", required=True)
    bf = sub.add_parser("backfill", help="用种子池回填已采集用户的映射")
    bf.add_argument("--pool", default=str(DEFAULT_POOL))
    bf.add_argument("--out-dir", default=str(DEFAULT_OUT))
    bf.add_argument("--map", default=str(DEFAULT_MAP))
    bf.add_argument("--salt", default="", help="哈希盐（或环境变量 TAPTAP_HASH_SALT / --env-file）")
    bf.add_argument("--env-file", default="", help="从 .env 读取 TAPTAP_HASH_SALT")
    sub.add_parser("stats", help="只显示映射规模，不打印明文 ID")
    st = sub.choices["stats"]
    st.add_argument("--map", default=str(DEFAULT_MAP))
    return ap.parse_args()


def main() -> int:
    args = parse_args()
    if args.cmd == "stats":
        print(json.dumps(stats(args.map), ensure_ascii=False, indent=1))
        return 0

    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from crawl_user_profile import resolve_salt

    salt = resolve_salt(args.env_file, args.salt)
    if not salt:
        print("[stop] 缺少哈希盐：--salt / TAPTAP_HASH_SALT / --env-file", file=sys.stderr)
        return 2
    raw = backfill_from_raw(args.out_dir, salt, path=args.map)
    pool = backfill_from_pool(args.pool, args.out_dir, salt, path=args.map)
    print(f"[done] 原始文件回填 {raw['added']} 人（哈希不符 {raw['hash_mismatch']}，"
          f"无 detail.id {raw['detail_without_id']}）；种子池补充 {pool['added']} 人")
    print(f"[done] 映射总数 {stats(args.map)['n_users']}；"
          f"池内无原始文件 {pool['pool_without_raw']} 人")
    print(f"[ok] 映射文件：{args.map}（仅本地，已 gitignore，权限受限）")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
