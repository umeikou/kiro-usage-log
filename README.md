# Kiro 用量热力看板

自动记录 Kiro 订阅用量（Credits），生成紫色日历热力看板，并同步到本仓库。

**看板入口：[`dashboard.html`](dashboard.html)**（克隆后用浏览器打开，或开启 GitHub Pages 直接访问）

## 数据概览

| 项目 | 说明 |
|---|---|
| 订阅 | KIRO PRO MAX |
| 计费单位 | Credit（按调用折算，非 token） |
| 数据来源 | Kiro 网关 `AmazonCodeWhispererService.GetUsageLimits` API |
| 记录频率 | 工作日每天 10:00 基准（macOS launchd，错过自动补跑） |

## 工作原理

```
launchd（工作日 10:00 + 每小时心跳 + 开机/登录触发）
  └─ kiro_usage_snapshot.py
       ├─ 读取 ~/.aws/sso/cache/kiro-auth-token.json（Kiro 登录凭证，不入库）
       ├─ 调用 GetUsageLimits 获取当前周期用量
       ├─ 追加一行到 kiro_usage.csv（utf-8-sig，Excel 友好）
       ├─ kiro_message_stats.py 扫描 ~/.kiro/sessions/**/messages.jsonl，写入 kiro_messages.csv
       ├─ build_dashboard.py 重新生成 dashboard.html
       └─ git commit + push（推送失败时本地保留，下次自动补推）
```

## 补跑机制（10 点没开机 / 网络未就绪）

- 触发条件由脚本守卫判断：自动触发时仅在**工作日 10:00 之后**、且**当天还没有 ok 成功记录**时才抓取
- launchd 三路触发：`StartCalendarInterval`（工作日 10:00 基准）、`StartInterval` 每小时心跳（关机/休眠醒来后自动补跑）、`RunAtLoad`（开机/登录时若已过 10 点立即补跑）
- 网络瞬时失败（DNS 未就绪、超时、5xx/429）脚本内自动重试 4 次（间隔 5/10/20/30 秒）；仍失败则当天只写入一条失败行，等下一次触发（最多 1 小时）再试
- `token_expired` 需 Kiro 桌面端启动刷新凭证，心跳触发会在凭证刷新后自动补记
- 当天若已有失败行、后来成功补记：CSV 会追加一条 `ok` 行，看板按成功记录展示当天数据
- git 推送失败的本地提交会在下一次触发（包括跳过抓取的轮次）自动补推
- 若整天开机时间均早于 10:00 则按正常 10:00 计划执行；若整天未开机当天无法补记（API 只有累计值），消耗会并入下一次快照的差值

## 文件说明

| 文件 | 作用 |
|---|---|
| `kiro_usage.csv` | 每日快照记录：日期、已用、上限、使用率、较上次差值等 |
| `dashboard.html` | 热力看板（自动生成，勿手改） |
| `dashboard_template.html` | 看板 HTML 模板 |
| `kiro_usage_snapshot.py` | 快照 + 同步主脚本 |
| `kiro_message_stats.py` | 每日消息量统计：扫描本机会话日志，输出会话数 / 用户提问 / 助手回复 / 工具调用 / 轮次 |
| `kiro_messages.csv` | 每日消息量统计结果（按本地时区自然日，统计近 60 天） |
| `build_dashboard.py` | 看板生成器（从 CSV 渲染，紫色 sequential 色阶） |

## 活跃加量包与消耗计算

Kiro PRO MAX 每周期有 5000 Credits 主额度，另有赠送的「活跃加量包」（如 10000 Credits）。
API 的 `currentUsageWithPrecision` 只统计主额度：主额度用满后 `已用` 会停在 5000 不再增长，
之后的消耗体现在加量包剩余额度（`usageLimit - currentUsage`）的减少上。

因此 `较上次快照差值` 按下式计算（仅同一重置周期内）：

```
本次消耗 = max(本次已用 - 上次已用, 0) + max(上次加量包剩余 - 本次加量包剩余, 0)
```

- 主额度阶段：仅第一项生效，与原来一致
- 超出主额度阶段：第一项为 0，消耗由加量包剩余量的减少倒推
- 跨周期（重置日变化）不计算差值
- 加量包新增/补发导致剩余变多不计为负消耗
- `加量包较上次差值` 列单独记录倒推出来的加量包消耗部分；`last_snapshot.json` 里同步保存 `bonus_remaining` 与 `cycle_bonus_used`
- `使用率%` =（已用 + 本周期加量包累计消耗）/ 周期上限，超过 100% 表示已动用加量包；看板「使用率（含加量包）」卡片和「使用率走势」折线图均按此口径

## 热力图读法

- 每格 = 一天的 Credits 消耗（与上一条快照的差值，含加量包消耗），颜色越深消耗越多
- 周一至周五有记录；周末与节假日为空格
- 鼠标悬停显示当天明细；「完整数据表」折叠了全部历史记录

## 性价比分析

看板「性价比 · Credits 与消息量」区块：

- 指标：近 7 日 Credits / 提问、Credits / 会话、每 Credit 工具调用数、每 Credit 助手回复数
- 散点图（可切换横轴：用户提问 / 会话数 / 助手回复 / 工具调用）：每个点是一天，虚线为线性趋势线，标注 Pearson r
- 每日 Credits（柱）vs 工具调用（线）组合图
- 性价比走势：每用户提问 Credits
- 数据表新增会话、提问、助手回复、工具调用、Credits/提问列

> 口径说明：Credits 是两次快照之间的消耗（前一日 10:00 至当日 10:00），消息量按自然日统计，因此相关性为近似参考；
> 且 Credits 受任务复杂度影响很大，早期样本（8 天左右）相关性仅供参考，样本越多越稳定。

## 本地复现

```bash
# 手动抓一次并同步
python3 kiro_usage_snapshot.py            # 当天已记录则跳过
python3 kiro_usage_snapshot.py --force    # 强制补记一条

# 只重新统计消息量 / 重新生成看板
python3 kiro_message_stats.py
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
