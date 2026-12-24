#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Kiro 用量快照：调用 GetUsageLimits，追加写入 CSV。

由 launchd 驱动（工作日 10:00 基准 + 每小时补跑心跳 + 开机/登录触发），
也可手动运行（python3 kiro_usage_snapshot.py，--force 强制补记）。

补跑逻辑（针对「10 点没开机 / 刚唤醒网络未就绪」场景）：
- 周末或工作日 10:00 之前：自动触发直接跳过（--force 除外）
- 当天已有成功（ok）记录：跳过抓取，但仍会尝试补推积压的 git 提交
- 当天尚未成功：任何一次触发（开机 / 唤醒 / 每小时心跳）都会尝试抓取；
  网络瞬时失败按 RETRY_DELAYS 自动重试；当天只写入第一条失败行，后续失败只记日志
"""
import csv
import json
import os
import ssl
import subprocess
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone

FORCE = "--force" in sys.argv

TOKEN_FILE = os.path.expanduser("~/.aws/sso/cache/kiro-auth-token.json")
OUT_DIR = os.path.expanduser("~/.kiro-usage")
CSV_FILE = os.path.join(OUT_DIR, "kiro_usage.csv")
LAST_SNAPSHOT = os.path.join(OUT_DIR, "last_snapshot.json")
LOG_FILE = os.path.join(OUT_DIR, "snapshot.log")

ENDPOINT = "https://codewhisperer.us-east-1.amazonaws.com/"
TARGET = "AmazonCodeWhispererService.GetUsageLimits"

SNAPSHOT_HOUR = 10                    # 工作日最早自动抓取时间（本地时间）
RETRY_DELAYS = (5, 10, 20, 30)        # 网络失败后的重试间隔（秒），共 1 + 4 次尝试
RETRYABLE_HTTP = (429, 500, 502, 503, 504)
GIT_TIMEOUT = 60

CSV_COLUMNS = [
    "日期", "星期", "时间", "订阅", "资源类型", "已用", "上限",
    "使用率%", "较上次快照差值", "活跃加量包额度", "加量包较上次差值",
    "下次重置(UTC)", "超量单价$/Credit", "状态",
]

WEEKDAY_CN = ["周一", "周二", "周三", "周四", "周五", "周六", "周日"]


def _ssl_context():
    """优先用 certifi 的 CA 证书，避免 macOS Python 证书验证失败。"""
    try:
        import certifi
        return ssl.create_default_context(cafile=certifi.where())
    except Exception:
        return ssl.create_default_context()


def log(msg):
    with open(LOG_FILE, "a", encoding="utf-8") as f:
        f.write(f"{datetime.now():%Y-%m-%d %H:%M:%S} {msg}\n")


def load_token():
    with open(TOKEN_FILE, encoding="utf-8") as f:
        return json.load(f)


def token_expired(auth):
    exp = auth.get("expiresAt", "")
    try:
        exp_dt = datetime.strptime(exp, "%Y-%m-%dT%H:%M:%S.%fZ").replace(tzinfo=timezone.utc)
        return datetime.now(timezone.utc) >= exp_dt
    except ValueError:
        return False


def fetch_usage(auth):
    body = json.dumps({}).encode()
    req = urllib.request.Request(
        ENDPOINT,
        data=body,
        method="POST",
        headers={
            "Content-Type": "application/x-amz-json-1.0",
            "X-Amz-Target": TARGET,
            "Authorization": f"Bearer {auth['accessToken']}",
            "x-amzn-kiro-profile-arn": auth.get("profileArn", ""),
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=30, context=_ssl_context()) as resp:
            return resp.status, json.loads(resp.read().decode())
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode()[:500]


def fetch_usage_with_retry():
    """带重试的抓取。返回 (status, data)。仅对网络错误 / 5xx / 429 重试。"""
    status, data = "ok", {}
    attempts = 1 + len(RETRY_DELAYS)
    for i in range(attempts):
        try:
            auth = load_token()
        except FileNotFoundError:
            return "no_token", {}
        except Exception as e:
            log(f"token 读取异常: {e}")
            return "token_error", {}
        if token_expired(auth):
            return "token_expired", {}   # 凭证过期由 Kiro 桌面端刷新，等下次触发再试
        try:
            code, resp = fetch_usage(auth)
        except Exception as e:
            status, data = f"error_{type(e).__name__}", {}
            log(f"异常（第 {i + 1}/{attempts} 次）: {e}")
        else:
            if code == 200:
                return "ok", resp
            log(f"API 失败: {code} {str(resp)[:300]}")
            status, data = f"http_{code}", {}
            if code not in RETRYABLE_HTTP:
                return status, {}
        if i < len(RETRY_DELAYS):
            time.sleep(RETRY_DELAYS[i])
    return status, data


def compute_delta(prev, used, reset, bonus_remaining):
    """计算与上次快照的消耗差值。

    本周期额度（used）先扣，扣满后 API 的 used 会停在 cap 不再增长，
    超出部分消耗的是「活跃加量包」，表现为 bonus_remaining 减少。
    因此同一周期内的实际消耗 = 主额度增量 + 加量包减少量（加量包新增/过期不计为负消耗）。
    返回 (总差值, 加量包差值)；无法比较时返回 (None, None)。
    """
    if not prev or prev.get("next_reset") != reset:
        return None, None
    used_delta = used - prev.get("used", 0)
    if used_delta < 0:
        used_delta = 0.0
    bonus_delta = 0.0
    prev_bonus = prev.get("bonus_remaining")
    if prev_bonus is not None:
        bonus_delta = prev_bonus - bonus_remaining
        if bonus_delta < 0:      # 新增加量包 / 补发导致剩余变多，不算消耗
            bonus_delta = 0.0
    total = used_delta + bonus_delta
    return round(total, 2), round(bonus_delta, 2)


def fmt_epoch(v):
    try:
        return datetime.fromtimestamp(float(v), tz=timezone.utc).strftime("%Y-%m-%d")
    except (TypeError, ValueError):
        return ""


def read_rows():
    if not os.path.exists(CSV_FILE):
        return []
    with open(CSV_FILE, encoding="utf-8-sig") as f:
        return list(csv.DictReader(f))


def today_statuses(now):
    day = f"{now:%Y-%m-%d}"
    return [r.get("状态", "") for r in read_rows() if r.get("日期") == day]


def auto_skip_reason(now):
    """自动触发（非 --force）时的跳过原因；返回 None 表示应执行抓取。"""
    if now.weekday() >= 5:
        return "周末"
    if now.hour < SNAPSHOT_HOUR:
        return f"未到抓取时间（{SNAPSHOT_HOUR}:00 起）"
    return None


def _git(*args, timeout=GIT_TIMEOUT):
    try:
        return subprocess.run(["git", "-C", OUT_DIR, *args],
                              capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        return subprocess.CompletedProcess(args, 124, "",
                                           f"git {' '.join(args)} 超时（{timeout}s）")
    except FileNotFoundError:
        return subprocess.CompletedProcess(args, 127, "", "git 不可用")


def git_push_pending():
    """本地有未推送提交时补推（无积压时静默返回）。"""
    if _git("rev-parse", "--is-inside-work-tree").returncode != 0:
        return
    if _git("rev-parse", "--abbrev-ref", "--symbolic-full-name", "@{u}").returncode != 0:
        return
    ahead = _git("rev-list", "--count", "@{u}..HEAD")
    if ahead.returncode != 0 or ahead.stdout.strip() in ("", "0"):
        return
    n = ahead.stdout.strip()
    r = _git("push", "origin", "HEAD")
    if r.returncode == 0:
        log(f"git: 已补推 {n} 个本地提交")
    else:
        log(f"git: 补推失败（{n} 个提交保留本地）: {r.stderr.strip()[:200]}")


def git_sync(row_date):
    """提交并推送当天记录到远程仓库；失败时仅本地提交，后续触发会补推。"""
    if _git("rev-parse", "--is-inside-work-tree").returncode != 0:
        log("git: 未初始化仓库，跳过")
        return

    _git("add", "-A")
    if _git("diff", "--cached", "--quiet").returncode != 1:  # 没有变更
        log("git: 无变更")
        return
    if _git("commit", "-m", f"usage snapshot {row_date}").returncode == 0:
        r = _git("push", "origin", "HEAD")
        if r.returncode == 0:
            log("git: 已推送到远程")
        else:
            log(f"git: 推送失败（本地已提交，下次自动补推）: {r.stderr.strip()[:200]}")


def main():
    os.makedirs(OUT_DIR, exist_ok=True)
    now = datetime.now()

    if not FORCE:
        reason = auto_skip_reason(now)
        if reason:
            log(f"skip: {reason}")
            git_push_pending()
            return
        if "ok" in today_statuses(now):
            log("skip: 今天已有成功记录")
            git_push_pending()
            return

    status, data = fetch_usage_with_retry()
    if status == "ok" and not data.get("usageBreakdownList"):
        status = "empty_response"

    row = {
        "日期": f"{now:%Y-%m-%d}",
        "星期": WEEKDAY_CN[now.weekday()],
        "时间": f"{now:%H:%M}",
        "订阅": "",
        "资源类型": "",
        "已用": "",
        "上限": "",
        "使用率%": "",
        "较上次快照差值": "",
        "活跃加量包额度": "",
        "加量包较上次差值": "",
        "下次重置(UTC)": "",
        "超量单价$/Credit": "",
        "状态": status,
    }

    if status == "ok" and data.get("usageBreakdownList"):
        sub = data.get("subscriptionInfo", {})
        breakdowns = data["usageBreakdownList"]
        b = next((x for x in breakdowns if x.get("resourceType") == "CREDIT"), breakdowns[0])

        prev = None
        if os.path.exists(LAST_SNAPSHOT):
            try:
                with open(LAST_SNAPSHOT, encoding="utf-8") as f:
                    prev = json.load(f)
            except Exception:
                prev = None

        used = b.get("currentUsageWithPrecision", 0)
        reset = fmt_epoch(b.get("nextDateReset"))

        bonus_active = 0
        for bonus in b.get("bonuses", []):
            if bonus.get("status") == "ACTIVE":
                bonus_active += bonus.get("usageLimit", 0) - bonus.get("currentUsage", 0)

        # 仅当重置周期没变时才计算差值；超出主额度后的消耗从加量包剩余量倒推
        total_delta, bonus_delta = compute_delta(prev, used, reset, bonus_active)
        diff = "" if total_delta is None else f"{total_delta:+g}"
        bonus_diff = "" if bonus_delta is None else f"{bonus_delta:g}"

        # 本周期加量包累计消耗（同一重置周期内累加，用于使用率）
        if prev and prev.get("next_reset") == reset and bonus_delta is not None:
            cycle_bonus_used = round(prev.get("cycle_bonus_used", 0) + bonus_delta, 2)
        else:
            cycle_bonus_used = 0.0

        limit = b.get("usageLimitWithPrecision", b.get("usageLimit", 0))
        row.update({
            "订阅": sub.get("subscriptionTitle", ""),
            "资源类型": b.get("resourceType", ""),
            "已用": round(used, 2),
            "上限": limit,
            "使用率%": round((used + cycle_bonus_used) / limit * 100, 1) if limit else "",
            "较上次快照差值": diff,
            "活跃加量包额度": round(bonus_active, 0),
            "加量包较上次差值": bonus_diff,
            "下次重置(UTC)": reset,
            "超量单价$/Credit": b.get("overageRate", ""),
        })

        with open(LAST_SNAPSHOT, "w", encoding="utf-8") as f:
            json.dump({"used": used, "next_reset": reset,
                       "bonus_remaining": round(bonus_active, 2),
                       "cycle_bonus_used": cycle_bonus_used,
                       "snapshot_at": f"{now:%Y-%m-%d %H:%M:%S}"}, f, ensure_ascii=False)

    # 失败时：当天已有记录（成功或失败）则不再追加，等下一次触发重试（--force 除外）
    if not FORCE and status != "ok" and today_statuses(now):
        log(f"失败未入库（今天已有记录，等下次触发重试）: status={status}")
        return

    # 追加 CSV（utf-8-sig，Excel 直接打开不乱码）
    is_new = not os.path.exists(CSV_FILE)
    with open(CSV_FILE, "a", newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fieldnames=CSV_COLUMNS)
        if is_new:
            w.writeheader()
        w.writerow(row)

    log(f"done: status={status} used={row['已用']} limit={row['上限']}")

    # 统计每日消息量（用户提问 / 助手回复 / 工具调用）
    try:
        r = subprocess.run(["/usr/bin/python3", os.path.join(OUT_DIR, "kiro_message_stats.py")],
                           capture_output=True, text=True, timeout=120)
        if r.returncode == 0:
            log(f"messages: {r.stdout.strip()}")
        else:
            log(f"messages: 失败 {r.stderr.strip()[:200]}")
    except Exception as e:
        log(f"messages: 异常 {e}")

    # 重新生成看板（看板与 CSV 一起入库）
    try:
        r = subprocess.run(["/usr/bin/python3", os.path.join(OUT_DIR, "build_dashboard.py")],
                           capture_output=True, text=True, timeout=60)
        if r.returncode == 0:
            log(f"dashboard: {r.stdout.strip()}")
        else:
            log(f"dashboard: 生成失败 {r.stderr.strip()[:200]}")
    except Exception as e:
        log(f"dashboard: 异常 {e}")

    git_sync(row["日期"])


if __name__ == "__main__":
    main()
