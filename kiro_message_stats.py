#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""统计 Kiro 每日消息量，写入 kiro_messages.csv。

数据来源：~/.kiro/sessions/**/messages.jsonl（本机 Kiro 桌面端会话日志）
按本地时区（系统时区）划分日期，统计每天的：
  会话数、用户提问、助手回复、工具调用、工具结果、轮次
"""
import csv
import glob
import json
import os
import sys
from collections import Counter, defaultdict
from datetime import datetime, timedelta

SESS_ROOT = os.path.expanduser("~/.kiro/sessions")
OUT_DIR = os.path.expanduser("~/.kiro-usage")
CSV_FILE = os.path.join(OUT_DIR, "kiro_messages.csv")
DAYS = 60

CSV_COLUMNS = ["日期", "会话数", "用户提问", "助手回复", "工具调用", "工具结果", "轮次"]

TYPE_MAP = {
    "user": "用户提问",
    "assistant": "助手回复",
    "tool_call": "工具调用",
    "tool_result": "工具结果",
    "turn_start": "轮次",
}


def day_stats(days=DAYS):
    cutoff = (datetime.now() - timedelta(days=days)).timestamp()
    by_day = defaultdict(Counter)
    sessions = defaultdict(set)
    for path in glob.glob(os.path.join(SESS_ROOT, "**", "messages.jsonl"), recursive=True):
        try:
            if os.path.getmtime(path) < cutoff:
                continue
        except OSError:
            continue
        sid = os.path.basename(os.path.dirname(path))
        with open(path, encoding="utf-8", errors="replace") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    obj = json.loads(line)
                except Exception:
                    continue
                ts = obj.get("timestamp")
                if not ts:
                    continue
                try:
                    dt = datetime.fromisoformat(ts.replace("Z", "+00:00")).astimezone()
                except ValueError:
                    continue
                d = dt.strftime("%Y-%m-%d")
                t = (obj.get("payload") or {}).get("type")
                if t in TYPE_MAP:
                    by_day[d][TYPE_MAP[t]] += 1
                if t in ("user", "assistant"):
                    sessions[d].add(sid)
    rows = []
    for d in sorted(by_day):
        c = by_day[d]
        rows.append({
            "日期": d,
            "会话数": len(sessions[d]),
            "用户提问": c["用户提问"],
            "助手回复": c["助手回复"],
            "工具调用": c["工具调用"],
            "工具结果": c["工具结果"],
            "轮次": c["轮次"],
        })
    return rows


def main():
    os.makedirs(OUT_DIR, exist_ok=True)
    rows = day_stats()
    tmp = CSV_FILE + ".tmp"
    with open(tmp, "w", newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fieldnames=CSV_COLUMNS)
        w.writeheader()
        w.writerows(rows)
    os.replace(tmp, CSV_FILE)
    print(f"messages OK: {len(rows)} 天，最新 {rows[-1]['日期'] if rows else '-'}")


if __name__ == "__main__":
    main()
