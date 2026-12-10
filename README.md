# Kiro 用量热力看板

自动记录 Kiro 订阅用量（Credits），生成紫色日历热力看板，并同步到本仓库。

**看板入口：[`dashboard.html`](dashboard.html)**（克隆后用浏览器打开，或开启 GitHub Pages 直接访问）

## 数据概览

| 项目 | 说明 |
|---|---|
| 订阅 | KIRO PRO MAX |
| 计费单位 | Credit（按调用折算，非 token） |
| 数据来源 | Kiro 网关 `AmazonCodeWhispererService.GetUsageLimits` API |
| 记录频率 | 工作日每天 10:00（macOS launchd 定时） |

## 工作原理

```
launchd (工作日 10:00)
  └─ kiro_usage_snapshot.py
       ├─ 读取 ~/.aws/sso/cache/kiro-auth-token.json（Kiro 登录凭证，不入库）
       ├─ 调用 GetUsageLimits 获取当前周期用量
       ├─ 追加一行到 kiro_usage.csv（utf-8-sig，Excel 友好）
       ├─ build_dashboard.py 重新生成 dashboard.html
       └─ git commit + push（推送失败时本地保留，下次自动补推）
```

## 文件说明

| 文件 | 作用 |
|---|---|
| `kiro_usage.csv` | 每日快照记录：日期、已用、上限、使用率、较上次差值等 |
| `dashboard.html` | 热力看板（自动生成，勿手改） |
| `dashboard_template.html` | 看板 HTML 模板 |
| `kiro_usage_snapshot.py` | 快照 + 同步主脚本 |
| `build_dashboard.py` | 看板生成器（从 CSV 渲染，紫色 sequential 色阶） |

## 热力图读法

- 每格 = 一天的 Credits 消耗（与上一条快照的差值），颜色越深消耗越多
- 周一至周五有记录；周末与节假日为空格
- 鼠标悬停显示当天明细；「完整数据表」折叠了全部历史记录

## 本地复现

```bash
# 手动抓一次并同步
python3 kiro_usage_snapshot.py            # 当天已记录则跳过
python3 kiro_usage_snapshot.py --force    # 强制补记一条

# 只重新生成看板
python3 build_dashboard.py
```

## 部署到自己的机器

1. 克隆本仓库到 `~/.kiro-usage`（或改脚本里的 `OUT_DIR`）
2. 确认 Kiro 桌面端已登录（凭证在 `~/.aws/sso/cache/kiro-auth-token.json`）
3. 安装 launchd 定时：

```bash
cp com.umeikou.kiro-usage-snapshot.plist ~/Library/LaunchAgents/  # 按需改 Label 和路径
launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/com.umeikou.kiro-usage-snapshot.plist
```

## 隐私

- 仓库只含用量数字与脚本；**Kiro 登录 token、日志文件均在 .gitignore 中，不会入库**
- 状态列出现 `token_expired` 表示当天 10 点 Kiro 未运行、凭证过期，数值留空
