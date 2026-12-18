# -*- coding: utf-8 -*-
"""第3回报告生成：读取区间统计 JSON → 生成完整 md 报告。

数据表全部脚本渲染（零手抄），分析文字为手写常量。
展示口径（老大铁律）：固定顺序（JSON results 已按 v10.2→v7 排好）、
加粗 = 该列最优值、百分比/月数 1 位小数。

用法：python scripts/backtest_r3/gen_report_r3.py
输入：docs/data/第3回_连续回测低于5pct区间_20261116.json
输出：docs/对照实验记录_第3回_连续回测低收益区间_20261116.md
"""
import json
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parent.parent
IN_PATH = REPO / 'docs' / 'data' / '第3回_连续回测低于5pct区间_20261116.json'
OUT_PATH = REPO / 'docs' / '对照实验记录_第3回_连续回测低收益区间_20261116.md'

DETAIL_MIN_DAYS = 90        # 明细表阈值：>=90 日历天（约 3 个月）
TAIL_MIN_DAYS = 30          # 尾段（未达成）>=30 天也进明细

CONCLUSION = (
    '**14 组最长的"收益<5%"滞涨期全部落在 2015-2017 震荡市（12.3~24.5 个月，无一策略幸免，属市场级现象）；'
    '现行实盘 v10.2·POOL7 十二年间完成 85 次 5% 确认为全场最多（平均 44 个交易日一次），'
    '2022-2023 滞涨仅 9.4 个月且区间收益保持 +1.5%；'
    '当前尾段（20260820 起，2.4 个月）-3.9%——入水全场最晚、深度次浅（最浅 v10.1 两池 -1.6%），'
    '而其余方案自 6 月下旬入水已 4 个多月、深至 -18.7%~-22.2%。**'
)

DESIGN = """- **需求**（老大 2026-11-16）：每个方案近 12 年连续回测（20150101~20261030），统计"收益低于 5 个点"的时间区间（如连续 10 个月收益都低于 5%），给出各区间起止点
- **区间口径**：锚点 = 初始权益日 / 上一次确认日权益；首个满足 `equity(t) >= anchor*1.05` 的交易日 t = 确认日；`[锚点日, t 前一交易日]` = 一段**收益持续低于 5% 区间**（区间内每一天相对区间起点的累计收益都 <+5%）；确认日权益成为新锚点继续切分。全部区间首尾相接、无缝覆盖 12 年、互不重叠；末尾未再确认的尾段标"未达成（右截尾）"
- **回测口径** = 第1回基准（与第2回连续回测完全一致，显式钉死）：slip_buy（万1佣金+仅买滑点0.001+卖无滑点）+ rsrs_min_bars=21 + bar_open + hfq + 引擎默认调度；14/14 成功，耗时 509s（4 workers）
- **自检**：14 组 total_return/max_drawdown 与第2回连续记录逐位比对，全部 PASS（Δ±0.0pp），确保权益曲线口径一致
- 数据表行序为**固定顺序**：v10.2 → v10.1 → v9_soft → v9_hard → v8_soft → v8_hard → v7，每方案 POOL7 在前；**加粗 = 该列最优值**
- 明细表只列 >=90 日历天（约 3 个月）的区间 + 尾段（>=30 天）；每组全量区间（73~85 段，含短区间）在 JSON 里"""

ANALYSIS = """1. **区间总数本身就是赚钱节奏**。v10.2·POOL7 十二年间 85 次切分全场最多（平均约 44 个交易日完成一次"+5%"），v9_soft·POOL7 73 次最少（约 51 个交易日一次）。同一个 5% 目标，确认越频繁 = 复利节奏越强，与第2回连续收益排序基本一致。
2. **最长滞涨期是市场级的，谁都躲不掉**。14 组最长区间全部落在 2015-2017 震荡市（12.3~24.5 个月），其中 8 组的最长区间确认日集中在 20171103~20171107——突破靠的是 2017 年 11 月的行情，不是策略差异。策略差异体现在滞涨深度：v10.2·POOL7 的 20.3 个月里区间收益 +4.9%（多次摸到 5% 附近的"低空滞涨"），而非亏损型滞涨。
3. **第二长滞涨 = 2022-2023 深回撤期，正是第2回跨年 mdd 的另一面**。v9_hard 两池 14.8 个月（20220321~20230615）最长；v10.2·POOL7 仅 9.4 个月（20220815~20230526）且区间收益 +1.5% 保持正收益。第2回发现的"跨年最大回撤区间 20220816~20230426"与本回低收益区间是同一事件的两种度量：回撤看深度，本统计看时长。
4. **当前尾段（数据右端 20261030）：14 组全部为负，但深浅与入水时点差异巨大**。v8_soft（-22.2%）、v7（-21.0%）、v9_soft（-18.7%）自 20260622~0630 入水已 4 个多月；v10.2·POOL7 在 7-8 月还完成过一次 5% 确认（20260820），入水仅 2.4 个月、-3.9%；v10.1 两池深度最浅（-1.6%）但入水早（20260630 起 4.0 个月）。短动量硬排除让 v10.2 在 2026 年中系统性下跌里"晚入水、浅沾水"。
5. **滞涨容忍度参考（实盘心理预期）**：持有 v10.2·POOL7，历史极端要忍受 20.3 个月收益 <5%（2016-2017）；9 个月以上的长滞涨 12 年出现 2 次（2016-2017、2022-2023），约 5-6 年一遇；2018 熊市与 2023.8~2024.1 是另两段全组通用滞涨期（4~10 个月级）。实盘遇到 6 个月级滞涨属策略常态，不是策略失效；超过历史极值 24.5 个月才触发风格不利警报。
6. **滞涨时段全组高度重叠，策略差异在深浅与进出时点**。各组的长区间起止日期高度趋同（2015-2017 / 2018 / 2022-2023 / 2023.8-2024.1 / 2026.6-），说明"是否滞涨"由市场环境决定，策略只能改变"滞涨多深、多晚入水、多早确认"。"""

MIRROR = """- **尾段未闭合**（右截尾于 20261030）：若 v10.2 当前尾段演化成 10 个月级长滞涨、而其他方案先确认转正，则第 4 条"晚入水浅沾水"失效，需重估 v10.2 对当前风格的适应性。
- **阈值敏感性**：5% 为老大指定口径；改 0%（纯水下期）或 10% 区间分布会显著变化，改 `run_r3_sub5.py` 的 `THRESHOLD` 重跑即可。
- **口径残差**：本地引擎与聚宽实盘存在已知收益端残差（第41回-I，未归因）；区间边界对权益路径敏感，实盘真实区间可能整体偏移。
- **数据右端 20261030**：尾段状态不含最近半个月（今日 20261116）的行情变化。"""

SOURCES = """| 数据 | 位置 |
|---|---|
| 全量区间明细（每组 73~85 段，含 <90 天短区间） | `docs/data/第3回_连续回测低于5pct区间_20261116.json`（本地，docs/data 已 gitignore） |
| 实验代码 | `scripts/backtest_r3/run_r3_sub5.py`（跑）/ `analyze_r3.py`（速览）/ `gen_report_r3.py`（本报告生成） |
| 口径对照 | 第2回连续回测 14 组 ret/mdd 逐位一致（自检表全 PASS） |
| 复现命令 | `python scripts/backtest_r3/run_r3_sub5.py`（509s/4workers）→ `python scripts/backtest_r3/gen_report_r3.py` |"""


def pct(x):
    return '%.1f%%' % (x * 100)


def main():
    data = json.loads(IN_PATH.read_text(encoding='utf-8'))
    results = data['results']
    lines = []
    lines.append('# 对照实验记录 · 第3回：连续回测"收益低于5%"区间统计')
    lines.append('')
    lines.append('日期：2026-11-16 ｜ 编号：第3回（数据右端 20261030）')
    lines.append('')
    lines.append('## 一句话结论')
    lines.append('')
    lines.append(CONCLUSION)
    lines.append('')
    lines.append('## 实验设计与区间口径')
    lines.append('')
    lines.append(DESIGN)
    lines.append('')

    # ── 自检表 ──
    lines.append('## 自检（vs 第2回连续回测，±0.1pp）')
    lines.append('')
    lines.append('| 组 | 本回 ret / mdd | 判定 |')
    lines.append('|---|---|---|')
    for rec, chk in zip(results, data.get('anchor_check', [])):
        ok = 'PASS' if chk.endswith('PASS') else 'FAIL'
        lines.append('| %s·%s | %s / %s | %s |' % (
            rec['strategy'], rec['pool'],
            pct(rec['metrics']['total_return']), pct(rec['metrics']['max_drawdown']), ok))
    lines.append('')
    lines.append('> 本回与第2回为同口径重跑，14/14 的 ret/mdd 均 Δ±0.0pp 逐位一致；逐组 Δ 明细见 JSON `anchor_check`。')
    lines.append('')

    # ── 汇总表 ──
    longest_months = []
    tail_rets = []
    for rec in results:
        ps = rec['periods']
        lm = 0.0
        for p in ps:
            if p['n_calendar_days'] > lm * 30.44:
                lm = p['months']
        longest_months.append(lm)
        tail = ps[-1] if ps and not ps[-1]['confirmed'] else None
        tail_rets.append(tail['period_return'] if tail else None)
    best_lm = min(longest_months)
    best_ret = round(max(rec['metrics']['total_return'] for rec in results) * 100, 1)
    best_np = max(rec['n_periods'] for rec in results)
    best_tail = round(max(x for x in tail_rets if x is not None) * 100, 1)

    lines.append('## 数据表')
    lines.append('')
    lines.append('### 表A · 14 组汇总（最长滞涨 + 尾段现状）')
    lines.append('')
    lines.append('| 组 | 连续收益 | 区间总数 | 最长区间 | 最长月数 | ≥3月 | ≥6月 | ≥12月 | 尾段（未达成，右截尾） |')
    lines.append('|---|---|---|---|---|---|---|---|---|')
    for rec, lm, tr in zip(results, longest_months, tail_rets):
        ps = rec['periods']
        lp = None
        for p in ps:
            if lp is None or p['n_calendar_days'] > lp['n_calendar_days']:
                lp = p
        n3 = sum(1 for p in ps if p['n_calendar_days'] >= 90)
        n6 = sum(1 for p in ps if p['n_calendar_days'] >= 180)
        n12 = sum(1 for p in ps if p['n_calendar_days'] >= 365)
        tail = ps[-1] if ps and not ps[-1]['confirmed'] else None
        if tail is None:
            tail_txt = '—'
        else:
            ret_txt = pct(tail['period_return'])
            if round(tail['period_return'] * 100, 1) == best_tail:
                ret_txt = '**%s**' % ret_txt
            tail_txt = '%s~%s（%.1f月，%s）' % (tail['start_date'], tail['end_date'],
                                                tail['months'], ret_txt)
        ret_txt = pct(rec['metrics']['total_return'])
        if round(rec['metrics']['total_return'] * 100, 1) == best_ret:
            ret_txt = '**%s**' % ret_txt
        np_txt = str(rec['n_periods'])
        if rec['n_periods'] == best_np:
            np_txt = '**%s**' % np_txt
        lm_txt = '%.1f月' % lm
        if lm == best_lm:
            lm_txt = '**%.1f月**' % lm
        lines.append('| %s·%s | %s | %s | %s~%s | %s | %d | %d | %d | %s |' % (
            rec['strategy'], rec['pool'], ret_txt, np_txt,
            lp['start_date'], lp['end_date'], lm_txt, n3, n6, n12, tail_txt))
    lines.append('')
    lines.append('> 加粗：连续收益/区间总数 = 最大，最长月数 = 最小（滞涨最短），尾段收益 = 最浅。')
    lines.append('')

    # ── 明细 ──
    lines.append('### 表B · 各组明细（>=90 日历天的区间 + 尾段 >=30 天；全量区间在 JSON）')
    for rec in results:
        ps = rec['periods']
        rows = [p for p in ps if p['n_calendar_days'] >= DETAIL_MIN_DAYS]
        if ps and not ps[-1]['confirmed'] and ps[-1]['n_calendar_days'] >= TAIL_MIN_DAYS \
                and ps[-1] not in rows:
            rows.append(ps[-1])
        max_months = 0.0
        for p in rows:
            if p['months'] > max_months:
                max_months = p['months']
        lines.append('')
        lines.append('#### %s·%s（连续收益 %s，区间总数 %d，本表明细 %d 段）' % (
            rec['strategy'], rec['pool'], pct(rec['metrics']['total_return']),
            rec['n_periods'], len(rows)))
        lines.append('')
        lines.append('| 起点 | 终点 | 确认日 | 月数 | 区间收益 |')
        lines.append('|---|---|---|---|---|')
        for p in rows:
            m_txt = '%.1f' % p['months']
            if p['months'] == max_months:
                m_txt = '**%.1f**' % p['months']
            lines.append('| %s | %s | %s | %s | %s |' % (
                p['start_date'], p['end_date'],
                p['confirm_date'] or '未达成（右截尾）',
                m_txt, pct(p['period_return'])))
    lines.append('')

    lines.append('## 核心分析（稳健性优先口径）')
    lines.append('')
    lines.append(ANALYSIS)
    lines.append('')
    lines.append('## 镜子测试（什么证据会推翻上述结论）')
    lines.append('')
    lines.append(MIRROR)
    lines.append('')
    lines.append('## 来源清单')
    lines.append('')
    lines.append(SOURCES)
    lines.append('')

    OUT_PATH.write_text('\n'.join(lines), encoding='utf-8')
    print('SAVED -> %s（%d 行）' % (OUT_PATH, len(lines)))


if __name__ == '__main__':
    main()
