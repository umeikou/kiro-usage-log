#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""从 kiro_usage.csv + kiro_messages.csv 生成紫色热力看板 dashboard.html（单文件自包含）。"""
import base64
import csv
import html
import json
import os
from datetime import datetime, timedelta

OUT_DIR = os.path.expanduser("~/.kiro-usage")
CSV_FILE = os.path.join(OUT_DIR, "kiro_usage.csv")
MSG_FILE = os.path.join(OUT_DIR, "kiro_messages.csv")
HTML_FILE = os.path.join(OUT_DIR, "dashboard.html")
TPL_FILE = os.path.join(OUT_DIR, "dashboard_template.html")
AVATAR_FILE = os.path.join(OUT_DIR, "avatar.jpg")

RAMP = ["#e4d5f6", "#cbb2ef", "#a985e1", "#8352cc", "#5e35a8"]  # 浅→深，明度单调
EMPTY = "#f2eef9"
STEPS = len(RAMP)
WEEKS = 26

MSG_FIELDS = {"sessions": "会话数", "prompts": "用户提问", "replies": "助手回复",
              "tools": "工具调用", "turns": "轮次"}
CORR_METRICS = [("会话数", "sessions"), ("用户提问", "prompts"),
                ("助手回复", "replies"), ("工具调用", "tools")]


def read_rows():
    if not os.path.exists(CSV_FILE):
        return []
    with open(CSV_FILE, encoding="utf-8-sig") as f:
        return list(csv.DictReader(f))


def read_msg_rows():
    if not os.path.exists(MSG_FILE):
        return {}
    with open(MSG_FILE, encoding="utf-8-sig") as f:
        out = {}
        for r in csv.DictReader(f):
            out[r.get("日期", "")] = {k: fnum(r.get(v)) for k, v in MSG_FIELDS.items()}
        return out


def fnum(s):
    try:
        return float(s)
    except (TypeError, ValueError):
        return None


def pearson(xs, ys):
    n = len(xs)
    if n < 3:
        return None
    mx, my = sum(xs) / n, sum(ys) / n
    num = sum((x - mx) * (y - my) for x, y in zip(xs, ys))
    dx = sum((x - mx) ** 2 for x in xs) ** 0.5
    dy = sum((y - my) ** 2 for y in ys) ** 0.5
    if dx == 0 or dy == 0:
        return None
    return num / (dx * dy)


def collect_entries(rows, msg_by_date=None):
    """整理记录并计算每日消耗（优先用差值列，缺失则按上一条快照求差）。"""
    msg_by_date = msg_by_date or {}
    entries = []
    prev_used = None
    prev_reset = None
    cycle_bonus = 0.0
    for r in rows:
        used = fnum(r.get("已用"))
        bonus_diff = fnum(r.get("加量包较上次差值"))
        diff = fnum(r.get("较上次快照差值"))
        if diff is None and used is not None and prev_used is not None:
            diff = used - prev_used
        prev_used = used if used is not None else prev_used
        reset_v = r.get("下次重置(UTC)", "")
        if used is not None and reset_v != prev_reset:
            cycle_bonus = 0.0
            prev_reset = reset_v
        if bonus_diff is not None:
            cycle_bonus = round(cycle_bonus + bonus_diff, 2)
        msg = msg_by_date.get(r.get("日期", ""), {})
        entries.append({
            "date": r.get("日期", ""),
            "weekday": r.get("星期", ""),
            "diff": diff,
            "diff_txt": "" if diff is None else f"{diff:+.2f}",
            "used": used,
            "used_txt": "" if used is None else f"{used:.2f}",
            "limit": fnum(r.get("上限")),
            "pct": fnum(r.get("使用率%")),
            "pct_txt": "" if r.get("使用率%") in (None, "") else f"{r['使用率%']}%",
            "bonus": fnum(r.get("活跃加量包额度")),
            "bonus_diff": bonus_diff,
            "cycle_bonus": cycle_bonus if used is not None else None,
            "sessions": msg.get("sessions"),
            "prompts": msg.get("prompts"),
            "replies": msg.get("replies"),
            "tools": msg.get("tools"),
            "turns": msg.get("turns"),
            "reset": reset_v,
            "sub": r.get("订阅", ""),
            "status": r.get("状态", ""),
        })
    return entries


def build_dashboard():
    rows = read_rows()
    if not rows:
        return False
    entries = collect_entries(rows, read_msg_rows())
    # 以最近一条成功记录作为「当前状态」；末尾若是失败行不能把卡片刷成空
    last = next((e for e in reversed(entries) if e["used"] is not None), entries[-1])
    max_diff = max((e["diff"] for e in entries if e["diff"] is not None), default=0)
    max_diff = max(max_diff, 1)

    def level(diff):
        if diff is None or diff <= 0:
            return None
        return min(STEPS - 1, int(diff / max_diff * STEPS))

    # 日历热力：最后一条记录所在周为结尾，向前铺 WEEKS 周（周一为行首）
    end = datetime.strptime(last["date"], "%Y-%m-%d").date()
    end_sunday = end + timedelta(days=6 - end.weekday())
    start = end_sunday - timedelta(days=WEEKS * 7 - 1)
    # 同一天有多条记录时优先取成功（ok）记录，避免失败行覆盖当天热力格
    by_date = {}
    for e in entries:
        if not e["date"]:
            continue
        cur = by_date.get(e["date"])
        if cur is None or e["status"] == "ok" or cur["status"] != "ok":
            by_date[e["date"]] = e

    week_cols, month_marks, cells, tips = [], [], [], {}
    w = start
    while w <= end_sunday:
        week_cols.append([w + timedelta(days=i) for i in range(7)])
        w += timedelta(days=7)
    for ci, week in enumerate(week_cols):
        for d in week:
            if d.day == 1:
                month_marks.append((ci, f"{d.month}月"))
                break
    for week in week_cols:
        for d in week:
            key = d.isoformat()
            e = by_date.get(key)
            if e is None:
                cells.append(f'<i class="c nodata"></i>')
                continue
            lv = level(e["diff"])
            bg = RAMP[lv] if lv is not None else EMPTY
            tips[key] = (f"{e['date']} {e['weekday']}"
                         + (f" · 消耗 {e['diff']:+.2f} Credits" if e["diff"] is not None else "")
                         + (f"（含加量包 {e['bonus_diff']:.2f}）"
                            if e["bonus_diff"] else "")
                         + (f" · 已用 {e['used']:.2f}" if e["used"] is not None else "")
                         + (f" · 加量包剩余 {e['bonus']:.0f}" if e["bonus"] is not None else "")
                         + (f" · 提问 {e['prompts']:.0f} · 助手回复 {e['replies']:.0f}"
                            f" · 工具调用 {e['tools']:.0f}"
                            if e["prompts"] is not None and e["diff"] else "")
                         + (f" · 状态 {e['status']}" if e["status"] != "ok" else ""))
            cells.append(f'<i class="c" data-k="{key}" style="background:{bg}"></i>')

    months_html = "".join(
        f'<span class="m" style="--col:{ci}">{mm}</span>' for ci, mm in month_marks)

    legend = "".join(f'<i class="c" style="background:{c}"></i>' for c in RAMP)

    tiles = [
        ("本周期已用", "—" if last["used"] is None else f"{last['used']:.2f}", "Credits"),
        ("周期上限", "—" if last["limit"] is None else f"{last['limit']:.0f}", "Credits"),
        ("使用率（含加量包）", "—" if last["pct"] is None else f"{last['pct']:.1f}%", ""),
        ("活跃加量包", "—" if last["bonus"] is None else f"{last['bonus']:.0f}", "Credits"),
        ("周期重置", last["reset"] or "—", ""),
    ]
    tiles_html = "".join(
        f'<div class="tile"><div class="tl">{t[0]}</div>'
        f'<div class="tv">{html.escape(str(t[1]))}<small> {t[2]}</small></div></div>'
        for t in tiles)

    # 性价比指标：近 7 个「有消耗且有消息统计」的工作日合计
    valid = [e for e in entries if e["diff"] is not None and e["prompts"] is not None]
    last7 = valid[-7:]
    sd = sum(e["diff"] for e in last7)
    sp = sum(e["prompts"] for e in last7)
    sr = sum(e["replies"] for e in last7)
    st = sum(e["tools"] for e in last7)
    ss = sum(e["sessions"] for e in last7)
    eff_tiles = [
        ("近7日 Credits / 提问", f"{sd / sp:.1f}" if sp else "—", ""),
        ("近7日 Credits / 会话", f"{sd / ss:.1f}" if ss else "", ""),
        ("每 Credit 工具调用", f"{st / sd:.2f}" if sd else "—", ""),
        ("每 Credit 助手回复", f"{sr / sd:.2f}" if sd else "—", ""),
    ]
    eff_tiles_html = "".join(
        f'<div class="tile"><div class="tl">{t[0]}</div>'
        f'<div class="tv">{html.escape(str(t[1]))}<small> {t[2]}</small></div></div>'
        for t in eff_tiles)

    # Pearson 相关性（全部有效配对日）
    corr_parts = []
    for label, key in CORR_METRICS:
        pairs = [(e[key], e["diff"]) for e in entries
                 if e[key] is not None and e["diff"] is not None]
        r = pearson([p[0] for p in pairs], [p[1] for p in pairs]) if pairs else None
        if r is None:
            corr_parts.append(f"{label} —")
        else:
            corr_parts.append(f"{label} <b>{r:+.2f}</b>")
    corr_html = (f"<span>Credits 消耗与消息量的相关性（Pearson r，"
                 f"{len(valid)} 个有效配对日）：" + " · ".join(corr_parts) + "</span>")

    entries_json = [
        {"date": e["date"], "weekday": e["weekday"], "diff": e["diff"],
         "used": e["used"], "pct": e["pct"], "sub": e["sub"],
         "bonus": e["bonus"], "bonus_diff": e["bonus_diff"],
         "cycle_bonus": e["cycle_bonus"],
         "sessions": e["sessions"], "prompts": e["prompts"],
         "replies": e["replies"], "tools": e["tools"], "turns": e["turns"],
         "reset": e["reset"], "status": e["status"]}
        for e in entries]

    avatar_uri = ""
    if os.path.exists(AVATAR_FILE):
        with open(AVATAR_FILE, "rb") as f:
            avatar_uri = "data:image/jpeg;base64," + base64.b64encode(f.read()).decode()

    with open(TPL_FILE, encoding="utf-8") as f:
        tpl = f.read()
    out = (tpl.replace("__TILES__", tiles_html)
              .replace("__EFF_TILES__", eff_tiles_html)
              .replace("__CORR__", corr_html)
              .replace("__MONTHS__", months_html)
              .replace("__GRID__", "".join(cells))
              .replace("__LEGEND__", legend)
              .replace("__ENTRIES__", json.dumps(entries_json, ensure_ascii=False))
              .replace("__AVATAR__", avatar_uri)
              .replace("__TIPS__", json.dumps(tips, ensure_ascii=False))
              .replace("__MAX_DIFF__", f"{max_diff:.2f}")
              .replace("__WEEKS__", str(WEEKS))
              .replace("__UPDATED__", datetime.now().strftime("%Y-%m-%d %H:%M")))
    with open(HTML_FILE, "w", encoding="utf-8") as f:
        f.write(out)
    return True


if __name__ == "__main__":
    print("OK" if build_dashboard() else "NO DATA")
