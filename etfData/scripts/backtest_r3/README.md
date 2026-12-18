# scripts/backtest_r3 · 第3回：连续回测"收益低于5%"区间统计

> 编号沿用第1回基准定型后的新体系（第1回=基准，第2回=7方案×2池全矩阵，第3回=本统计）。

## 需求（老大 2026-11-16）

每个方案近 12 年连续回测（20150101~20261030），统计"收益低于 5 个点"的时间区间
（如连续 10 个月收益都低于 5%），给出各区间起止点。

## 区间口径

- 锚点 = 初始权益日 / 上一次确认日的权益；首个满足 `equity(t) >= anchor * 1.05` 的交易日 t = 确认日
- `[锚点日, t 前一交易日]` = 一段**收益持续低于 5%** 区间（区间内每一天相对区间起点收益都 <+5%）
- 确认日权益成为新锚点继续切分；全部区间首尾相接、无缝覆盖 12 年、互不重叠
- 末尾未再确认的尾段记 `confirmed=false`（右截尾）

## 回测口径

= 第1回基准（与第2回连续回测一致，显式钉死）：slip_buy（万1佣金+仅买滑点0.001+卖无滑点）
+ rsrs_min_bars=21 + bar_open + hfq + 引擎默认调度。
自检：每组 total_return/max_drawdown 与第2回连续记录比对（±0.1pp）。

## 文件与产物

- `run_r3_sub5.py` — 14 组连续回测 + 区间切分（`R3_SMOKE=1` 冒烟 / `R3_WORKERS` 并行数）
- `analyze_r3.py` — stdout 速览（汇总表 + 明细 markdown）
- `gen_report_r3.py` — 生成完整报告 md（数据表脚本渲染，零手抄）
- `docs/data/第3回_连续回测低于5pct区间_20261116.json` — 全量区间明细（本地，docs/data 已 gitignore）
- `docs/对照实验记录_第3回_连续回测低收益区间_20261116.md` — 分析报告

## 复现

```powershell
python scripts/backtest_r3/run_r3_sub5.py     # 约 8.5 分钟（4 workers，14 组连续回测）
python scripts/backtest_r3/gen_report_r3.py   # 生成报告 md
```
