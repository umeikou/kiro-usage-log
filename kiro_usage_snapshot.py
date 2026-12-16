#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Kiro 用量快照：调用 GetUsageLimits，追加写入 CSV。
由 launchd 工作日 10:00 触发，也可手动运行（python3 kiro_usage_snapshot.py）。
"""
import csv
import json
import os
import subprocess
import sys
import ssl
import urllib.request
import urllib.error

def _ssl_context():
    """优先用 certifi 的 CA 证书，避免 macOS Python 证书验证失败。"""
    try:
        import certifi
        return ssl.create_default_context(cafile=certifi.where())
    except Exception:
        return ssl.create_default_context()
from datetime import datetime, timezone

FORCE = "--force" in sys.argv

TOKEN_FILE = os.path.expanduser("~/.aws/sso/cache/kiro-auth-token.json")
OUT_DIR = os.path.expanduser("~/.kiro-usage")
CSV_FILE = os.path.join(OUT_DIR, "kiro_usage.csv")
LAST_SNAPSHOT = os.path.join(OUT_DIR, "last_snapshot.json")
LOG_FILE = os.path.join(OUT_DIR, "snapshot.log")

ENDPOINT = "https://codewhisperer.us-east-1.amazonaws.com/"
TARGET = "AmazonCodeWhispererService.GetUsageLimits"

CSV_COLUMNS = [
    "日期", "星期", "时间", "订阅", "资源类型", "已用", "上限",
    "使用率%", "较上次快照差值", "活跃加量包额度", "下次重置(UTC)",
    "超量单价$/Credit", "状态",
]

WEEKDAY_CN = ["周一", "周二", "周三", "周四", "周五", "周六", "周日"]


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


def fmt_epoch(v):
    try:
        return datetime.fromtimestamp(float(v), tz=timezone.utc).strftime("%Y-%m-%d")
    except (TypeError, ValueError):
        return ""


def git_sync(row_date):
    """提交并推送当天记录到远程仓库；无 remote 或网络失败时仅本地提交。"""
    def g(*args):
        return subprocess.run(["git", "-C", OUT_DIR, *args],
                              capture_output=True, text=True, timeout=60)

    if g("rev-parse", "--is-inside-work-tree").returncode != 0:
        log("git: 未初始化仓库，跳过")
        return

    g("add", "-A")
    if not g("diff", "--cached", "--quiet").returncode == 1:  # 没有变更
        log("git: 无变更")
        return
    msg = f"usage snapshot {row_date}"
    if g("commit", "-m", msg).returncode == 0:
        r = g("push", "origin", "HEAD")
        if r.returncode == 0:
            log("git: 已推送到远程")
        else:
            log(f"git: 推送失败（本地已提交，下次自动补推）: {r.stderr.strip()[:200]}")


def main():
    os.makedirs(OUT_DIR, exist_ok=True)
    now = datetime.now()

    # 已有今天的记录就跳过（--force 可强制补记）
    if not FORCE and os.path.exists(CSV_FILE):
        with open(CSV_FILE, encoding="utf-8-sig") as f:
            if any(row.get("日期") == f"{now:%Y-%m-%d}" for row in csv.DictReader(f)):
                log("skip: 今天已有记录")
                return

    status, data = "ok", {}
    try:
        auth = load_token()
        if token_expired(auth):
            status = "token_expired"
        code, resp = fetch_usage(auth)
        if code != 200:
            status = f"http_{code}"
            log(f"API 失败: {code} {str(resp)[:300]}")
        else:
            data = resp
    except FileNotFoundError:
        status = "no_token"
    except Exception as e:
        status = f"error_{type(e).__name__}"
        log(f"异常: {e}")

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
        "下次重置(UTC)": "",
        "超量单价$/Credit": "",
        "状态": status,
    }

    if data.get("usageBreakdownList"):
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

        diff = ""
        used = b.get("currentUsageWithPrecision", 0)
        # 仅当重置周期没变时才计算差值
        if prev and prev.get("next_reset") == fmt_epoch(b.get("nextDateReset")):
            d = round(used - prev.get("used", 0), 2)
            diff = f"{d:+g}"

        bonus_active = 0
        for bonus in b.get("bonuses", []):
            if bonus.get("status") == "ACTIVE":
                bonus_active += bonus.get("usageLimit", 0) - bonus.get("currentUsage", 0)

        limit = b.get("usageLimitWithPrecision", b.get("usageLimit", 0))
        row.update({
            "订阅": sub.get("subscriptionTitle", ""),
            "资源类型": b.get("resourceType", ""),
            "已用": round(used, 2),
            "上限": limit,
            "使用率%": round(used / limit * 100, 1) if limit else "",
            "较上次快照差值": diff,
            "活跃加量包额度": round(bonus_active, 0),
            "下次重置(UTC)": fmt_epoch(b.get("nextDateReset")),
            "超量单价$/Credit": b.get("overageRate", ""),
        })

        with open(LAST_SNAPSHOT, "w", encoding="utf-8") as f:
            json.dump({"used": used, "next_reset": row["下次重置(UTC)"],
                       "snapshot_at": f"{now:%Y-%m-%d %H:%M:%S}"}, f, ensure_ascii=False)

    # 追加 CSV（utf-8-sig，Excel 直接打开不乱码）
    is_new = not os.path.exists(CSV_FILE)
    with open(CSV_FILE, "a", newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fieldnames=CSV_COLUMNS)
        if is_new:
            w.writeheader()
        w.writerow(row)

    log(f"done: status={status} used={row['已用']} limit={row['上限']}")

    # 重新生成看板（看板与 CSV 一起入库）
    try:
        import subprocess as _sp
        r = _sp.run(["/usr/bin/python3", os.path.join(OUT_DIR, "build_dashboard.py")],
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
