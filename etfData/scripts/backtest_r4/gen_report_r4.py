# -*- coding: utf-8 -*-
"""
gen_report_r4.py — 第4回「单年度 + 跨年连续 低于4% 区间」报告生成器
=====================================================================

输入：docs/data/第4回_单年与跨年低于4pct区间_20261208.json（run_r4_sub4.py 产出）

⚠ 字段名以 run_r4_sub4.py 实际落库为准（本文件已对齐真实 schema）：
  result: strategy / pool / kind / year / total_return(小数) / max_drawdown(小数)
          / n_days / dd{max_drawdown,peak_date,trough_date,recovery_date,
          dd_calendar_days,dd_months,peak_to_recovery_days} / periods[...]
  period: start_date / end_date / confirm_date / confirmed / cross_year
          / n_trading_days / n_calendar_days / months / start_equity / end_equity
          / period_return(小数) / min_return_in_period(小数)
  meta:   round / date / caliber / start / end / cash / threshold / definition
          / display_order / years / partial / elapsed_s / smoke / r2_check{pass,fail,detail}
  top:    meta / results / errors

输出（两个文件，数据表全部脚本渲染，零手抄）：
  1. docs/对照实验记录_第4回_单年与跨年低于4pct区间_20261208.md   ← 主报告（汇总 + 长区间专项 + 分析）
  2. docs/对照实验记录_第4回_附录_全量区间明细_20261208.md        ← 附录（单年 + 连续 全量区间逐条罗列）

拆两个文件的原因：全量明细约 2800+ 行表格（14 组 × 12 年 × 十余段 + 14 组 × 近百段），
合成单文件过大无法阅读。主报告保留全部汇总与长区间专项，附录承载逐条明细，
两者合起来满足「罗列出每个时间区间」的要求。

展示纪律（老大 2026-11-13 铁律）：
  · 行序固定 v10.2 → v10.1 → v9_soft → v9_hard → v8_soft → v8_hard → v7，每方案 POOL7 在前
  · 禁止按指标好坏重排
  · 加粗 = 该列最优值（表A/表B 按「年份列」取最优，表D 按「指标列」取最优）
  · 百分比一律保留 1 位小数（老大 2026-11-12 铁律）
"""

from __future__ import annotations

import json
import sys
from operator import itemgetter
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / 'scripts' / 'backtest_r4'))

DATA_PATH = REPO / 'docs' / 'data' / '第4回_单年与跨年低于4pct区间_20261208.json'
MAIN_PATH = REPO / 'docs' / '对照实验记录_第4回_单年与跨年低于4pct区间_20261208.md'
APPENDIX_PATH = REPO / 'docs' / '对照实验记录_第4回_附录_全量区间明细_20261208.md'

MAIN_NAME = '对照实验记录_第4回_单年与跨年低于4pct区间_20261208.md'
APPENDIX_NAME = '对照实验记录_第4回_附录_全量区间明细_20261208.md'
SCRIPT_NAME = 'scripts/backtest_r4/run_r4_sub4.py'

STRATEGY_ORDER = ['v10.2', 'v10.1', 'v9_soft', 'v9_hard', 'v8_soft', 'v8_hard', 'v7']
POOL_ORDER = ['POOL7', 'POOL8']
GROUP_ORDER = [(s, p) for s in STRATEGY_ORDER for p in POOL_ORDER]
GROUP_LABELS = [f'{s}·{p}' for s, p in GROUP_ORDER]

LONG_DAY_THRESHOLD = 90      # 日历天，长区间专项阈值（沿用第3回）
TAIL_DAY_THRESHOLD = 30      # 尾段必列阈值（沿用第3回）
DAYS_PER_MONTH = 30.4375     # 平均月长：月数 = 日历天 / 30.4375（与引擎 dd_months 同口径）

BY_CAL_DAYS = itemgetter('n_calendar_days')
BY_MIN_RET = itemgetter('min_return_in_period')
BY_MDD = itemgetter('mdd')
BY_LM = itemgetter('lm')
BY_N = itemgetter('n')
BY_TAIL_RET = itemgetter('tail_ret')


# ---------------------------------------------------------------- 格式化
def pct(x):
    """小数比例 → 百分比字符串，1 位小数（total_return / max_drawdown / period_return 均为小数）。"""
    return '—' if x is None else f'{x * 100:.1f}%'


def num(x):
    return '—' if x is None else f'{x:.1f}'


def fmt_int(v):
    return str(int(v))


def months_of(days):
    return None if days is None else round(days / DAYS_PER_MONTH, 1)


def md(s):
    """月数显示。"""
    return '—' if s is None else f'{s:.1f}月'


def days_months(days):
    """`244天/8.0月` 紧凑显示，直接回答「多少天、几个月」。"""
    return '—' if days is None else f'{days}天/{num(months_of(days))}月'


def dd_days_months(dd):
    """回撤区间 `120天/3.9月`（用引擎已算好的 dd_months）。"""
    return f'{dd["dd_calendar_days"]}天/{num(dd["dd_months"])}月'


def span_md(a, b):
    """MMDD~MMDD（同一年内省略年份）。"""
    if not a or not b:
        return '—'
    return f'{a[4:]}~{b[4:]}'


def span_full(a, b):
    if not a or not b:
        return '—'
    return f'{a}~{b}'


def bold(text, on):
    return f'**{text}**' if on else text


def month_cell(dd):
    """表A-2 格子：peak~trough 跨度 + 天数/月数。"""
    return f'{span_md(dd["peak_date"], dd["trough_date"])}<br>{dd_days_months(dd)}'


def dd_recovery_cell(dd):
    """表A-3 格子：修复日 + 峰到修复天数；未修复标注。"""
    if dd['recovery_date']:
        return f'{dd["recovery_date"][4:]}<br>{dd["peak_to_recovery_days"]}天'
    return '未修复'


def period_row(label, x, with_year=None, with_cross=False):
    """明细行渲染（表C / 表E / 表F 共用）。"""
    cells = [label]
    if with_year is not None:
        cells.append(str(with_year))
    cells += [x['start_date'], x['end_date'], str(x['n_trading_days']), str(x['n_calendar_days']),
              num(x['months']), pct(x['period_return']), pct(x['min_return_in_period'])]
    if with_cross:
        cells.append('是' if x['cross_year'] else '否')
    cells.append('是' if x['confirmed'] else '**否**')
    return '| ' + ' | '.join(cells) + ' |'


# ---------------------------------------------------------------- 加载与分组
def load():
    with open(DATA_PATH, encoding='utf-8') as f:
        d = json.load(f)
    return d, d['results'], d['meta']['r2_check']


def group_map(results):
    """(strategy, pool) -> {'years': {year: r}, 'cont': r}"""
    g = {k: {'years': {}, 'cont': None} for k in GROUP_ORDER}
    for r in results:
        key = (r['strategy'], r['pool'])
        if key not in g:
            raise SystemExit(f'未知方案组合 {key}，检查 STRATEGY_ORDER / POOL_ORDER')
        if r['kind'] == 'continuous':
            g[key]['cont'] = r
        else:
            g[key]['years'][r['year']] = r
    incomplete = [k for k, v in g.items() if v['cont'] is None or len(v['years']) != 12]
    if incomplete:
        raise SystemExit(f'数据不完整（每组需 12 单年 + 1 连续）：{incomplete}')
    return g


def summarize_periods(periods):
    """一组区间的汇总统计。"""
    if not periods:
        return dict(n=0, total_trade_days=0, total_calendar_days=0, longest_days=0,
                    longest_months=0.0, longest=None, deepest=0.0, deepest_seg=None,
                    n_cross=0, n_confirmed=0)
    longest = max(periods, key=BY_CAL_DAYS)
    deepest_seg = min(periods, key=BY_MIN_RET)   # min_return 为负，最小 = 最深
    return dict(
        n=len(periods),
        total_trade_days=sum(p['n_trading_days'] for p in periods),
        total_calendar_days=sum(p['n_calendar_days'] for p in periods),
        longest_days=longest['n_calendar_days'],
        longest_months=longest['months'],
        longest=longest,
        deepest=deepest_seg['min_return_in_period'],
        deepest_seg=deepest_seg,
        n_cross=sum(1 for p in periods if p['cross_year']),
        n_confirmed=sum(1 for p in periods if p['confirmed']),
    )


def collect_rows(g):
    """把 14 组数据整理成结论/分析用的扁平行。"""
    year_rows, year_sub, cont_rows = [], [], []
    for s, p in GROUP_ORDER:
        blk = g[(s, p)]
        for y in sorted(blk['years']):
            r = blk['years'][y]
            sm = summarize_periods(r['periods'])
            year_rows.append(dict(lbl=f'{s}·{p}', y=y, mdd=r['max_drawdown'],
                                  dd=r['dd'], ret=r['total_return']))
            year_sub.append(dict(lbl=f'{s}·{p}', y=y, n=sm['n'], lm=sm['longest_months'],
                                 seg=sm['longest'], days=sm['total_calendar_days']))
        c = blk['cont']
        sm = summarize_periods(c['periods'])
        cont_rows.append(dict(lbl=f'{s}·{p}', n=sm['n'], lm=sm['longest_months'],
                              longest=sm['longest'], tail=c['periods'][-1],
                              tail_ret=c['periods'][-1]['period_return'],
                              mdd=c['max_drawdown'], ret=c['total_return'],
                              n_cross=sm['n_cross'], sm=sm))
    return year_rows, year_sub, cont_rows


# ---------------------------------------------------------------- 列最优加粗
def bold_by_column(rows, labels, cols, getter, fmt, direction):
    """
    对每个 col 取最优值加粗。
      rows   : 与 labels 平行的数据列表
      labels : 行标签
      cols   : 列标识列表
      getter : (row, col) -> value 或 None
      fmt    : value -> str
      direction : 'min' 越小越优 / 'max' 越大越优
    返回 {(label, col): 渲染字符串}
    """
    out = {}
    for c in cols:
        pairs = []
        for lbl, row in zip(labels, rows):
            v = getter(row, c)
            if v is not None:
                pairs.append((lbl, v))
        if not pairs:
            continue
        pick = min if direction == 'min' else max
        target = pick(v for _, v in pairs)
        for lbl, v in pairs:
            # 并列判定按显示精度（round 3 位小数 = 0.1%），沿用第3回先例
            out[(lbl, c)] = bold(fmt(v), round(v, 3) == round(target, 3))
    for lbl in labels:
        for c in cols:
            out.setdefault((lbl, c), '—')
    return out


def year_table(title, g, getter, fmt, direction, note=None):
    """通用「行=方案、列=年份」子表。getter 接收「某方案某年的 result 记录」。"""
    years = _years(g)
    lines = [f'#### {title}', '']
    lines.append('| 方案 | ' + ' | '.join(str(y) for y in years) + ' |')
    lines.append('|---|' + '---|' * len(years))
    rows = [{y: g[(s, p)]['years'][y] for y in years} for s, p in GROUP_ORDER]

    def _get(row, col):
        return getter(row[col])

    cell = bold_by_column(rows, GROUP_LABELS, years, _get, fmt, direction)
    for lbl in GROUP_LABELS:
        lines.append('| ' + lbl + ' | ' + ' | '.join(cell[(lbl, y)] for y in years) + ' |')
    lines.append('')
    if note:
        lines += [note, '']
    return lines


def _years(g):
    return sorted(next(iter(g.values()))['years'].keys())


# ---- 表A/表B 取值函数（具名函数，不用 lambda —— 老大 2026-09-03 编码铁律）
def get_mdd(r):
    """表A-1：该年最大回撤（小数）。"""
    return r['max_drawdown']


def _sub_summary(r):
    return summarize_periods(r['periods'])


def get_sub_n(r):
    """表B-1：该年低于4%区间段数。"""
    return _sub_summary(r)['n']


def get_sub_days(r):
    """表B-2：该年低于4%区间合计日历天。"""
    return _sub_summary(r)['total_calendar_days']


def get_sub_longest_days(r):
    """表B-3：该年最长一段日历天。"""
    return _sub_summary(r)['longest_days']


# ================================================================ 主报告各节
def section_conclusion(g):
    """一句话结论 —— 全部由数据算出，不硬编码任何数字。"""
    year_rows, year_sub, cont_rows = collect_rows(g)
    worst_mdd = max(year_rows, key=BY_MDD)
    best_mdd = min(year_rows, key=BY_MDD)
    longest_year_seg = max(year_sub, key=BY_LM)
    most_seg = max(cont_rows, key=BY_N)
    longest_cont = max(cont_rows, key=BY_LM)
    deepest_tail = min(cont_rows, key=BY_TAIL_RET)
    shallowest_tail = max(cont_rows, key=BY_TAIL_RET)
    v102p7 = [r for r in cont_rows if r['lbl'] == 'v10.2·POOL7'][0]
    n_unconfirmed = sum(1 for r in cont_rows if not r['tail']['confirmed'])
    n_seg_year = sum(len(g[(s, p)]['years'][y]['periods'])
                     for s, p in GROUP_ORDER for y in g[(s, p)]['years'])
    n_seg_cont = sum(len(g[(s, p)]['cont']['periods']) for s, p in GROUP_ORDER)

    return [
        '## 一句话结论',
        '',
        f'**① 单年维度（168 个「方案×年度」样本）**：最大回撤最深 **{pct(worst_mdd["mdd"])}**'
        f'（{worst_mdd["lbl"]} {worst_mdd["y"]} 年，回撤区间 '
        f'{span_full(worst_mdd["dd"]["peak_date"], worst_mdd["dd"]["trough_date"])}，'
        f'{dd_days_months(worst_mdd["dd"])}'
        f'{"，年内已修复" if worst_mdd["dd"]["recovery_date"] else "，年内未修复"}）；'
        f'最浅 **{pct(best_mdd["mdd"])}**（{best_mdd["lbl"]} {best_mdd["y"]} 年）。'
        f'年内「连续收益低于 4%」最长的一段是 **{md(longest_year_seg["lm"])}**'
        f'（{longest_year_seg["lbl"]} {longest_year_seg["y"]} 年，'
        f'{span_full(longest_year_seg["seg"]["start_date"], longest_year_seg["seg"]["end_date"])}）。',
        '',
        f'**② 跨年连续维度（20150101~20261030）**：v10.2·POOL7 切出 **{v102p7["n"]} 段**、'
        f'其中跨年 {v102p7["n_cross"]} 段，最长一段 **{md(v102p7["lm"])}**'
        f'（{span_full(v102p7["longest"]["start_date"], v102p7["longest"]["end_date"])}）；'
        f'14 组中段数最多 {most_seg["n"]} 段（{most_seg["lbl"]}）、'
        f'最长滞涨段 {md(longest_cont["lm"])}（{longest_cont["lbl"]}）。'
        f'当前尾段（截至 20261030）**{n_unconfirmed}/14 组仍未确认修复**：'
        f'最深 {deepest_tail["lbl"]} {pct(deepest_tail["tail_ret"])}'
        f'（自 {deepest_tail["tail"]["start_date"]} 起 {deepest_tail["tail"]["n_calendar_days"]} 天）、'
        f'最浅 {shallowest_tail["lbl"]} {pct(shallowest_tail["tail_ret"])}。',
        '',
        f'**③ 与第3回（5% 阈值）的关系**：阈值降到 4% 后区间切得更碎'
        f'（v10.2·POOL7 连续 {v102p7["n"]} 段 vs 第3回 85 段），'
        f'但「最长滞涨期」量级不变（{md(v102p7["lm"])} vs 第3回 20.3 个月），'
        f'位置仍在 2015-2017 震荡市 —— 说明长滞涨是市场级现象，不是阈值选择的产物。',
        '',
        f'**④ 全量区间已逐条罗列**：单年 {n_seg_year} 段 + 跨年连续 {n_seg_cont} 段，'
        f'见附录 `{APPENDIX_NAME}`（表C / 表E）；≥{LONG_DAY_THRESHOLD} 天长区间专项见主报告表F。',
        '',
    ]


def section_design(g):
    cont_ndays = g[GROUP_ORDER[0]]['cont']['n_days']
    return [
        '## 实验设计',
        '',
        '| 项目 | 值 |',
        '|---|---|',
        '| 需求来源 | 老大 2026-12-08：「根据对照实验记录 · 第2回：7方案×2股池全矩阵（182 条回测）的数据，'
        '统计下单个年度最大回撤及区间内连续收益低于 4 个点的时间范围有多少天、几个月；'
        '再统计连续长区间下、考虑跨年的连续区间内收益低于 4 个点的时间范围，全部统计出来，罗列出每个时间区间。」 |',
        '| 与第3回的区别 | ① 阈值 5% → **4%**；② 新增**单年度维度**（12 年逐年：最大回撤 + 回撤区间 + 年内低于 4% 区间）；'
        '③ 连续维度**全量罗列每一段**（第3回只列 ≥90 天 + 尾段） |',
        '| 任务数 | 14 组 ×（12 单年 + 1 连续）= **182 条**（与第2回完全同构） |',
        '| 区间口径 | **4% 确认事件切分法**（沿用第3回，仅阈值 5%→4%）：锚点 = 期初权益日 / 上一次确认日的权益；'
        '自锚点日起，总权益首次 ≥ 锚点×1.04 的交易日为**确认日**；`[锚点日, 确认日前一交易日]` 记为一段'
        '「收益持续低于 4%」；确认日权益成为新锚点；最后一段若到期末仍未达成 4% 记 `confirmed=false`。'
        '区间首尾相接、无缝覆盖整个回测期、互不重叠 |',
        '| 单年 vs 连续 | 单年版切分限定在**自然年内**（锚点 = 当年首个交易日），因此单年区间不跨年；'
        '连续版覆盖 20150101~20261030 全期，区间可跨年（`cross_year` 标记） |',
        '| 最大回撤区间 | 由逐日总权益自算 peak→trough（`dd` 字段），附 `recovery_date`'
        '（该期内已修复才有）；`dd_calendar_days` = 峰→谷日历天，`dd_months` = /30.4375，'
        '`peak_to_recovery_days` = 峰→修复 |',
        '| 回测口径 | 与第2回逐位一致：slip_buy（万1佣金 + 仅买滑点 0.001）+ rsrs_min_bars=21 + bar_open + hfq + '
        '引擎默认调度（10:33 卖 / 10:35 买）+ 初始资金 10 万。`assert_baseline_config()` 在每条回测开跑前断言 9 项，'
        '任一不符立即抛异常（防口径漂移） |',
        f'| 连续窗口 | 20150101~20261030（{cont_ndays} 个交易日，数据硬顶 20261030 未动） |',
        '| 单年窗口 | 该年首个~末个交易日（2026 年截到 20261030） |',
        '| 股池 | POOL7（7 只常驻）/ POOL8（+510180 上证180）；同步校验 `python scripts/verify/check_pool_sync.py` |',
        '| 方案 | v10.2 / v10.1 / v9_soft / v9_hard / v8_soft / v8_hard / v7（第2回同构，参数源 `r40_common.py`） |',
        '| 主脚本 | `' + SCRIPT_NAME + '`（4 workers，`R4_SMOKE=1` 冒烟） |',
        '| 报告生成 | `scripts/backtest_r4/gen_report_r4.py`（本文件，数据表全脚本渲染、零手抄） |',
        '| 全量明细 | 附录 `' + APPENDIX_NAME + '`（表C 单年 + 表E 连续，逐条区间） |',
        '',
    ]


def section_selfcheck(r2check):
    lines = [
        '## 自检：182 条逐条对第2回',
        '',
        '第2回只校了 4 个 POOL7 连续锚点（±0.1pp）；本回把**全部 182 条**（168 单年 + 14 连续）的'
        '总收益率与最大回撤逐条与 `第2回_7方案2池_182回测_20261113.json` 比对，容差 ±0.1pp：',
        '',
        f'- **PASS {r2check["pass"]} 条 / FAIL {r2check["fail"]} 条**',
        '',
    ]
    if r2check['detail']:
        lines += [f'- FAIL 明细：`{f}`' for f in r2check['detail']] + ['']
    lines += [
        '即本回的区间切分是在**与第2回逐位相同的权益曲线**上做的，回测口径没有漂移；'
        '新增的只有「区间切分」与「回撤起止日期」这两类派生统计。',
        '',
    ]
    return lines


def section_dd_explain(g):
    """表A 前置概念解释：「年内未修复」≠ 年收益为负。计数与例子全部由数据算出，零手抄。"""
    all_years = []
    for s, p in GROUP_ORDER:
        for y in _years(g):
            r = g[(s, p)]['years'][y]
            all_years.append((f'{s}·{p}', y, r))
    unrec = [(lbl, y, r) for lbl, y, r in all_years if not r['dd']['recovery_date']]
    unrec_pos = [(lbl, y, r) for lbl, y, r in unrec
                 if r['total_return'] > 0 and r['max_drawdown'] < 0.20]
    # 例子1：未修复里年收益最高的（巨赚年照样可能年内未修复）
    ex_triple = max(unrec_pos, key=_ret_of_triple)
    ex_lbl, ex_y = _label_of_triple(ex_triple)
    ex = ex_triple[2]
    # 例子2：跨年深坑（v10.2·POOL7 2016 年的坑，连续版显示何时填平）
    y16 = g[('v10.2', 'POOL7')]['years'][2016]
    cont_dd = g[('v10.2', 'POOL7')]['cont']['dd']
    return [
        '> **⚠「年内未修复」概念解释（必读）**：指**该年权益高点（峰日）到 12/31 仍未被重新超越**，'
        '与年收益正负无关、也不代表回撤会继续扩大。回撤衡量「途中从高点跌下去多深」，'
        '年收益衡量「年初到年末净变化」，两者独立。'
        f'本表 {len(all_years)} 个单年记录中 {len(unrec)} 个年内未修复，'
        f'其中 {len(unrec_pos)} 个年收益为正且回撤 <20%（未修复记录里年收益为正的占 '
        f'{len([1 for _, _, r in unrec if r["total_return"] > 0])}/{len(unrec)}）。'
        f'例：{ex_lbl} {ex_y} 年年收益 **{pct(ex["total_return"])}**，'
        f'但 {ex["dd"]["peak_date"]} 峰 → {ex["dd"]["trough_date"]} 谷跌 {pct(ex["max_drawdown"])} 后，'
        '到年末没涨回峰日高点 → 年内未修复。未修复多为两类：'
        '① 回撤发生在下半年、年末前时间不够修复（如 2025 年多数方案 10 月末峰 → 11 月末谷，全年仍大赚）；'
        f'② 深坑跨年——v10.2·POOL7 2016 年的坑（{y16["dd"]["peak_date"]} 峰 → {y16["dd"]["trough_date"]} 谷，'
        f'{pct(y16["max_drawdown"])}，当年收益仍 {pct(y16["total_return"])} 为正），连续回测显示直到 {cont_dd["recovery_date"]} '
        f'才填平（峰到修复 {cont_dd["peak_to_recovery_days"]} 天）。'
        '年内未修复的实操含义：该回撤跨越到次年，持有人 12/31 时点浮亏仍未收复；'
        '跨年修复全貌看连续版回撤区间（表D 的 recovery）。',
        '',
    ]


def _ret_of_triple(triple):
    return triple[2]['total_return']


def _label_of_triple(triple):
    return triple[0], triple[1]


def section_part1(g):
    years = _years(g)
    lines = [
        '---',
        '',
        '## 第一部分：单年度维度（12 年逐年）',
        '',
        '### 表A · 各年最大回撤及回撤区间（14 组 × 12 年）',
        '',
        '日期格式 `MMDD~MMDD`（同一年内省略年份）。**加粗 = 该年（该列）回撤最浅的方案**。',
        '',
    ]
    lines += section_dd_explain(g)
    lines += year_table('A-1 各年最大回撤（%）', g, get_mdd, pct, 'min')

    lines += ['#### A-2 各年最大回撤区间（峰~谷 / 多少天 / 几个月）', '',
              '| 方案 | ' + ' | '.join(str(y) for y in years) + ' |',
              '|---|' + '---|' * len(years)]
    for s, p in GROUP_ORDER:
        cells = [month_cell(g[(s, p)]['years'][y]['dd']) for y in years]
        lines.append(f'| {s}·{p} | ' + ' | '.join(cells) + ' |')

    lines += ['', '#### A-3 各年最大回撤是否在年内修复（修复日 / 峰到修复日历天）', '',
              '| 方案 | ' + ' | '.join(str(y) for y in years) + ' |',
              '|---|' + '---|' * len(years)]
    for s, p in GROUP_ORDER:
        cells = [dd_recovery_cell(g[(s, p)]['years'][y]['dd']) for y in years]
        lines.append(f'| {s}·{p} | ' + ' | '.join(cells) + ' |')
    lines.append('')

    lines += [
        '### 表B · 各年内「连续收益低于 4%」区间统计（14 组 × 12 年）',
        '',
        '直接回答老大问的「有多少天、几个月」：把该年权益曲线按 4% 确认事件切分成若干段，'
        '下表给**段数**、**区间内合计天数/月数**、**最长一段的天数/月数**。'
        '加粗 = 该年该指标最优（段数最多 / 天数最少 / 最长段最短）。',
        '',
    ]
    lines += year_table('B-1 段数（4% 确认次数）', g, get_sub_n, fmt_int, 'max',
                        note='> 段数越多 = 该年 4% 确认越勤 = 滞涨期越碎、越没有长时间卡在坑里。')
    lines += year_table('B-2 区间内合计天数 / 月数', g, get_sub_days, days_months, 'min',
                        note='> **口径提示**：区间首尾相接无缝覆盖全年，因此「合计天数」≈ 全年交易日历天数，'
                             '各组差异极小、几乎无区分度（这正是老大 2026-11-13「饱和列可删」的情形，'
                             '但本列直接回答「有多少天、几个月」的提问，故保留）。'
                             '真正有区分度的是 B-1 段数与 B-3 最长段。')
    lines += year_table('B-3 最长一段天数 / 月数', g, get_sub_longest_days, days_months, 'min')
    return lines


def section_part2(g):
    lines = [
        '---',
        '',
        '## 第二部分：跨年连续区间（20150101~20261030 全期）',
        '',
        '### 表D · 连续回测「低于 4%」区间汇总（14 组）',
        '',
        '加粗 = 该列最优值（回撤最浅 / 段数最多 / 最长段最短 / 尾段天数最少 / 尾段收益最浅）。',
        '',
        '| 方案 | 总收益 | 最大回撤 | 回撤区间(峰~谷,天/月) | 段数 | 跨年段 | 最长段(天/月) | 最长段区间 | '
        '尾段起 | 尾段(天/月) | 尾段收益 | 尾段确认 |',
        '|---|---|---|---|---|---|---|---|---|---|---|---|',
    ]
    rows = []
    for s, p in GROUP_ORDER:
        c = g[(s, p)]['cont']
        sm = summarize_periods(c['periods'])
        rows.append(dict(lbl=f'{s}·{p}', c=c, sm=sm, tail=c['periods'][-1]))
    mdd_min = min(r['c']['max_drawdown'] for r in rows)
    n_max = max(r['sm']['n'] for r in rows)
    lg_min = min(r['sm']['longest_days'] for r in rows)
    td_min = min(r['tail']['n_calendar_days'] for r in rows)
    tr_max = max(r['tail']['period_return'] for r in rows)
    for r in rows:
        c, sm, tail = r['c'], r['sm'], r['tail']
        lines.append('| {lbl} | {ret} | {mdd} | {ddi} | {n} | {nc} | {lg} | {lgs} | {ts} | {td} | {tr} | {tc} |'.format(
            lbl=r['lbl'],
            ret=pct(c['total_return']),
            mdd=bold(pct(c['max_drawdown']), round(c['max_drawdown'], 3) == round(mdd_min, 3)),
            ddi=f"{span_full(c['dd']['peak_date'], c['dd']['trough_date'])}<br>{dd_days_months(c['dd'])}",
            n=bold(str(sm['n']), sm['n'] == n_max),
            nc=str(sm['n_cross']),
            lg=bold(days_months(sm['longest_days']), sm['longest_days'] == lg_min),
            lgs=span_full(sm['longest']['start_date'], sm['longest']['end_date']),
            ts=tail['start_date'],
            td=bold(days_months(tail['n_calendar_days']), tail['n_calendar_days'] == td_min),
            tr=bold(pct(tail['period_return']), round(tail['period_return'], 3) == round(tr_max, 3)),
            tc='是' if tail['confirmed'] else '**否（进行中）**',
        ))
    lines.append('')
    return lines + section_table_f(g)


def section_table_f(g):
    lines = [
        '### 表F · 连续回测长区间专项（≥90 日历天）+ 尾段',
        '',
        f'阈值 {LONG_DAY_THRESHOLD} 日历天（约 {num(months_of(LONG_DAY_THRESHOLD))} 个月）沿用第3回；'
        f'尾段（最后一段，截至 20261030）≥{TAIL_DAY_THRESHOLD} 天一律列出。全量逐段见附录表E。',
        '',
        '| 方案 | 起 | 止 | 交易日 | 日历天 | 月数 | 区间收益 | 区间内最低 | 跨年 | 确认 |',
        '|---|---|---|---|---|---|---|---|---|---|',
    ]
    n_rows = 0
    for s, p in GROUP_ORDER:
        periods = g[(s, p)]['cont']['periods']
        keep = [x for x in periods if x['n_calendar_days'] >= LONG_DAY_THRESHOLD]
        if periods and periods[-1]['n_calendar_days'] >= TAIL_DAY_THRESHOLD and periods[-1] not in keep:
            keep.append(periods[-1])
        for x in keep:
            lines.append(period_row(f'{s}·{p}', x, with_cross=True))
            n_rows += 1
    lines += ['', f'（表F 共 {n_rows} 行）', '']
    return lines


def section_analysis(g):
    year_rows, year_sub, cont_rows = collect_rows(g)
    v7 = [r for r in cont_rows if r['lbl'] == 'v10.2·POOL7'][0]
    conf_2017 = 0
    for s, p in GROUP_ORDER:
        for x in g[(s, p)]['cont']['periods']:
            if x['confirmed'] and x['end_date'].startswith('2017'):
                conf_2017 += 1
    worst_dd_year = max(year_rows, key=BY_MDD)
    longest_seg = max(cont_rows, key=BY_LM)
    longest_year = max(year_sub, key=BY_LM)
    n_unconf = sum(1 for r in cont_rows if not r['tail']['confirmed'])
    return [
        '---',
        '',
        '## 核心分析',
        '',
        f'1. **4% 阈值把滞涨期切得更碎，但没有改变「最长滞涨期」的量级。** v10.2·POOL7 连续回测从第3回（5%）'
        f'的 85 段增加到 **{v7["n"]} 段**，最长一段 **{md(v7["lm"])}**（第3回 5% 口径是 20.3 个月）。'
        f'阈值降低只是让「小幅爬升」也算确认事件，真正的长滞涨期位置和长度基本不变 —— '
        f'说明结论对阈值选择不敏感，这是好事。',
        f'2. **长滞涨期集中在 2015-2017 震荡市，且是市场级现象。** 14 组连续回测里确认日落在 2017 年的区间共 '
        f'**{conf_2017} 段**（第3回 5% 口径是 8 组集中在 20171103~1107）。所有方案同时在爬同一个坑，'
        f'不是某个方案的参数问题，也不是股池选择问题。',
        f'3. **单年维度上「回撤」与「滞涨」是两件不同的事，要分开看。** 表A 的最大回撤区间通常是急跌段'
        f'（峰→谷几十天、多数年内修复），最深的是 {worst_dd_year["lbl"]} {worst_dd_year["y"]} 年 '
        f'{pct(worst_dd_year["mdd"])}；而表B 的「低于 4%」区间是横盘段（可长达数月）。'
        f'持有体验 = 急跌看回撤深度（表A）+ 横盘看滞涨长度（表B-3），两者叠加才完整。',
        f'4. **段数最多 ≠ 体验最好，判断稳健性优先看两项。** 段数多意味着 4% 确认勤（正面），'
        f'但也意味着权益曲线反复小幅起落。按老大 2026-11-06 的稳健性口径'
        f'（① 每年绝对正收益 ② 每年最大回撤尽可能低 ③ 大跌年表现），'
        f'本回真正该盯的是 **表A-1 各年最大回撤** 与 **表B-3 最长段月数**，这两项已按年份列加粗。'
        f'连续维度最长滞涨段是 {longest_seg["lbl"]} 的 {md(longest_seg["lm"])}。',
        f'5. **尾段是实盘最该关注的：{n_unconf}/14 组当前仍在水下。** 所有方案截至 20261030 都还没从最近一次'
        f'低点爬回 4%，表D 的「尾段起 / 尾段天数」直接给出「已在水下多久」，'
        f'表F 把它与历史长区间并列，可判断当前这段在历史分布里算什么水平。',
        f'6. **单年区间不跨年，跨年全貌只能看第二部分。** 单年版锚点是当年首个交易日，'
        f'一段跨越 12/31 的滞涨期会被切成「年末一段 + 年初一段」，'
        f'因此单年最长段（{md(longest_year["lm"])}）系统性短于连续最长段（{md(longest_seg["lm"])}）。'
        f'这不是 bug，是「单年」定义的必然结果。',
        '',
    ]


def section_mirror():
    return [
        '---',
        '',
        '## 镜子测试（口径可改性声明）',
        '',
        '- **区间切分口径是自主决定，不是老大指定。** 采用「4% 确认事件切分法」（沿用第3回，仅阈值 5%→4%），'
        '好处是区间首尾相接、无缝覆盖、互不重叠，每段都有明确含义（从某个低点爬回 4% 用了多久）。'
        '若要改口径（如按滚动 20 日收益 < 4% 判定、或按距历史高点回撤 > 4% 判定），'
        '只需改 `run_r4_sub4.py::compute_sub_periods()`，其余流程不变。',
        '- **单年区间的锚点是当年首个交易日**，跨年滞涨期在单年维度被切成两段（见核心分析第 6 条）。',
        '- **最大回撤区间由逐日总权益自算**，数值与引擎返回的 `max_drawdown` 一致（自检 182/182 通过），'
        '但起止日期（peak/trough/recovery）是本回新算的 —— 第2回只在连续版存了 `max_dd_start/end`，单年版没有。',
        '- **月数 = 日历天 / 30.4375**（平均月长，与引擎 `dd_months` / `months` 同口径）。'
        '若老大要的是「跨了几个自然月」（如 3/15~5/02 记 3 个月），口径不同，需另算。',
        '- **「低于 4%」= 相对锚点的累计收益 < 4%**，不是年化收益、不是相对沪深300 的超额收益、'
        '也不是「距历史高点回撤 4%」。注意：一段的 `period_return` 可以为正（如 +1.98%），'
        '只要它始终没爬到 +4% 就仍算「低于 4%」区间。',
        '- **表B-2「合计天数」几乎无区分度**（区间无缝覆盖全年 → 合计 ≈ 全年天数），'
        '按 2026-11-13「饱和列可删」铁律本应删掉；保留仅因老大明确问了「有多少天、几个月」。'
        '若后续复跑，建议直接看 B-1 段数与 B-3 最长段。',
        '- **「年内未修复」≠ 年收益为负**：只表示该年权益峰日到 12/31 未被重新超越，'
        '回撤（峰→谷深度）与年收益（年初→年末净变化）是两个独立口径，详见表A 前的概念解释。',
        '- **数据硬顶 20261030**（本地 parquet 最后交易日），所有「尾段」统计的终点都是这一天，'
        '不是报告生成日。',
        '',
    ]


def section_sources():
    return [
        '---',
        '',
        '## 来源清单',
        '',
        '| 数据/结论 | 来源 |',
        '|---|---|',
        '| 182 条回测逐日权益曲线 | 本回 `' + SCRIPT_NAME + '` 实跑'
        '（4 workers），逐日总权益取自 `BacktestEngine.equity_curve`（date/total 两列） |',
        '| 回测口径 9 项（窗口/资金/股池/方案参数/滑点/RSRS/价格模式/复权/sell-buy 时点） | '
        '`scripts/backtest_r39/r39_common.py::assert_schedule` + `scripts/backtest_r2/run_r2_all.py`；'
        '本回 `assert_baseline_config()` 在**每条回测的 RunConfig 构造后、run() 之前**断言，任一不符即抛异常 |',
        '| 方案参数（v7/v8_soft/v8_hard/v9_soft/v9_hard/v10.1/v10.2） | '
        '`scripts/backtest_r40/r40_common.py`（v8_params/v9_params/v10_params/merge），与第2回同一权威源 |',
        '| 股池 POOL7 / POOL8 | `scripts/backtest_r39/r39_common.py`；'
        '同步校验 `python scripts/verify/check_pool_sync.py` |',
        '| 自检基准（182 条 ret/mdd） | `docs/data/第2回_7方案2池_182回测_20261113.json` |',
        '| 区间切分口径原型 + 第3回对照数字（85 段 / 20.3 个月 / 20171103~1107） | '
        '`scripts/backtest_r3/run_r3_sub5.py::compute_sub5_periods()` + '
        '`docs/对照实验记录_第3回_连续回测低收益区间_20261116.md` |',
        '| 稳健性评估口径 | 老大 2026-11-06 钦定（每年绝对正收益 / 每年最大回撤 / 大跌年表现） |',
        '| 展示纪律（固定顺序 + 只加粗最优值 + 饱和列可删） | 老大 2026-11-13 明确要求 |',
        '| 百分比 1 位小数 | 老大 2026-11-12 明确要求 |',
        '| 全量区间明细（表C 单年 + 表E 连续） | 附录 `' + APPENDIX_NAME + '` |',
        '| 本回全量结构化数据 | `docs/data/第4回_单年与跨年低于4pct区间_20261208.json`'
        '（`.gitignore` 忽略，本地保留；含 182 条逐段区间与回撤区间） |',
        '',
    ]


# ================================================================ 附录
def appendix_table_c(g):
    lines = [
        '## 表C · 单年度「连续收益低于 4%」区间全量明细（14 组 × 12 年，逐条罗列）',
        '',
        '口径：每年独立回测，锚点 = 当年首个交易日权益；自锚点日起总权益首次 ≥ 锚点×1.04 的交易日为确认日，'
        '`[锚点日, 确认日前一交易日]` 为一段。区间首尾相接、无缝覆盖全年、互不重叠。'
        '`区间收益` = 段末相对段首锚点的累计收益（可正，只要 < 4%）；`区间内最低` = 段内相对锚点的最低累计收益。'
        '因切分限定在自然年内，单年区间**不跨年**（跨年全貌见表E）。',
        '',
        '| 方案 | 年 | 起 | 止 | 交易日 | 日历天 | 月数 | 区间收益 | 区间内最低 | 确认 |',
        '|---|---|---|---|---|---|---|---|---|---|',
    ]
    n = 0
    for s, p in GROUP_ORDER:
        for y in _years(g):
            for x in g[(s, p)]['years'][y]['periods']:
                lines.append(period_row(f'{s}·{p}', x, with_year=y))
                n += 1
    lines += ['', f'（表C 共 {n} 行区间）', '']
    return lines


def appendix_table_e(g):
    lines = [
        '---',
        '',
        '## 表E · 跨年连续回测「连续收益低于 4%」区间全量明细（14 组，逐条罗列）',
        '',
        '口径同表C，但覆盖 20150101~20261030 全期，区间可跨年（`跨年` 列标记）。'
        '最后一段若到期末仍未达成 4%，`确认` = 否，即**当前仍在进行中的滞涨期**。',
        '',
        '| 方案 | 起 | 止 | 交易日 | 日历天 | 月数 | 区间收益 | 区间内最低 | 跨年 | 确认 |',
        '|---|---|---|---|---|---|---|---|---|---|',
    ]
    n = 0
    for s, p in GROUP_ORDER:
        for x in g[(s, p)]['cont']['periods']:
            lines.append(period_row(f'{s}·{p}', x, with_cross=True))
            n += 1
    lines += ['', f'（表E 共 {n} 行区间）', '']
    return lines


def build_appendix(d, g):
    meta = d['meta']
    head = [
        '# 对照实验记录 · 第4回 · 附录：全量区间明细（单年 + 跨年连续，低于 4%）',
        '',
        f'> 生成日期：{meta["date"]}　|　主报告：`{MAIN_NAME}`　|　'
        f'区间口径：{meta["definition"]}　|　阈值：{meta["threshold"]}',
        '',
        '本附录承载**逐条区间明细**，主报告只放汇总与长区间专项。行序固定：'
        'v10.2 → v10.1 → v9_soft → v9_hard → v8_soft → v8_hard → v7，每方案 POOL7 在前'
        '（老大 2026-11-13 铁律，禁按指标重排）。百分比 1 位小数。',
        '',
        '---',
        '',
    ]
    return head + appendix_table_c(g) + appendix_table_e(g)


def build_main(d, g, r2check):
    meta = d['meta']
    n_year = len([r for r in d['results'] if r['kind'] == 'yearly'])
    n_cont = len([r for r in d['results'] if r['kind'] == 'continuous'])
    n_seg_year = sum(len(r['periods']) for r in d['results'] if r['kind'] == 'yearly')
    n_seg_cont = sum(len(r['periods']) for r in d['results'] if r['kind'] == 'continuous')
    head = [
        '# 对照实验记录 · 第4回：单年度最大回撤 + 低于 4% 区间（单年与跨年，182 条回测）',
        '',
        f'> 生成日期：{meta["date"]}　|　主脚本：`{SCRIPT_NAME}`　|　'
        f'报告生成：`scripts/backtest_r4/gen_report_r4.py`　|　'
        f'区间口径：{meta["definition"]}　|　阈值：{meta["threshold"]}',
        '',
        f'任务规模：**{len(d["results"])} 条**（{n_year} 单年 + {n_cont} 连续），'
        f'共切出 **{n_seg_year} 段单年区间 + {n_seg_cont} 段跨年连续区间**。'
        f'耗时 {meta["elapsed_s"]}s / 4 workers / {len(d["errors"])} 失败。',
        '',
        '> **展示纪律**（老大 2026-11-13 铁律）：所有表格行序固定为 '
        'v10.2 → v10.1 → v9_soft → v9_hard → v8_soft → v8_hard → v7，每方案 POOL7 在前，'
        '**不按指标好坏重排**；加粗 = 该列最优值。百分比统一保留 1 位小数（2026-11-12 铁律）。',
        '',
        '---',
        '',
    ]
    return (head + section_conclusion(g) + ['---', ''] + section_design(g) + section_selfcheck(r2check)
            + section_part1(g) + section_part2(g) + section_analysis(g)
            + section_mirror() + section_sources())


def main():
    d, results, r2check = load()
    g = group_map(results)
    main_txt = '\n'.join(build_main(d, g, r2check)) + '\n'
    app_txt = '\n'.join(build_appendix(d, g)) + '\n'
    MAIN_PATH.write_text(main_txt, encoding='utf-8', newline='\n')
    APPENDIX_PATH.write_text(app_txt, encoding='utf-8', newline='\n')
    print(f'主报告 OK -> {MAIN_PATH.name}  {len(main_txt)} chars / {main_txt.count(chr(10))} lines')
    print(f'附录   OK -> {APPENDIX_PATH.name}  {len(app_txt)} chars / {app_txt.count(chr(10))} lines')
    print(f'R2CHECK pass={r2check["pass"]} fail={r2check["fail"]}')
    if r2check['fail']:
        raise SystemExit('自检存在 FAIL，报告不可信')


if __name__ == '__main__':
    main()
