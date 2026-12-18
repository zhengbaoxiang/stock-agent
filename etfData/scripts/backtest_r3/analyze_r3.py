# -*- coding: utf-8 -*-
"""第3回分析：读取区间统计 JSON → 生成报告数据表（固定顺序）。

展示口径（老大铁律）：
  - 行序 = 固定顺序 v10.2 → v10.1 → v9_soft → v9_hard → v8_soft → v8_hard → v7，
    每方案 POOL7 在前，不做重排
  - 加粗 = 该列最优值（汇总表：最长区间月数最少 = 最优）
  - 百分比 1 位小数
  - 明细只列 >= DETAIL_MIN_DAYS 日历天的区间（短区间无意义，全集在 JSON）；
    尾段（未达成）只要 >= 30 天也列入并标注

用法：python scripts/backtest_r3/analyze_r3.py
输入：docs/data/第3回_连续回测低于5pct区间_20261116.json
输出：stdout（汇总表 + 明细 markdown，直接可贴报告）
"""
import json
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parent.parent
IN_PATH = REPO / 'docs' / 'data' / '第3回_连续回测低于5pct区间_20261116.json'

DETAIL_MIN_DAYS = 90        # 明细表阈值：>=90 日历天（约 3 个月）
TAIL_MIN_DAYS = 30          # 尾段（未达成）>=30 天也进明细


def pct(x):
    return '%.1f%%' % (x * 100)


def main():
    data = json.loads(IN_PATH.read_text(encoding='utf-8'))
    results = data['results']

    print('== 汇总表（markdown） ==')
    print('| 组 | 连续收益 | 区间总数 | 最长区间 | 最长月数 | ≥3月 | ≥6月 | ≥12月 | 尾段（当前状态） |')
    print('|---|---|---|---|---|---|---|---|---|')
    longest_months = []
    for rec in results:
        ps = rec['periods']
        lp = None
        for p in ps:
            if lp is None or p['n_calendar_days'] > lp['n_calendar_days']:
                lp = p
        longest_months.append(lp['months'] if lp else 0.0)
    best = min(longest_months)
    for rec, lm in zip(results, longest_months):
        ps = rec['periods']
        lp = None
        for p in ps:
            if lp is None or p['n_calendar_days'] > lp['n_calendar_days']:
                lp = p
        n3 = sum(1 for p in ps if p['n_calendar_days'] >= 90)
        n6 = sum(1 for p in ps if p['n_calendar_days'] >= 180)
        n12 = sum(1 for p in ps if p['n_calendar_days'] >= 365)
        tail = ps[-1] if ps and not ps[-1]['confirmed'] else None
        tail_txt = ('%s~%s（%.1f月，%s）' % (tail['start_date'], tail['end_date'],
                                            tail['months'], pct(tail['period_return']))) if tail else '—'
        lm_txt = ('**%.1f月**' % lm) if lm == best else '%.1f月' % lm
        print('| %s·%s | %s | %d | %s~%s | %s | %d | %d | %d | %s |' % (
            rec['strategy'], rec['pool'], pct(rec['metrics']['total_return']),
            rec['n_periods'], lp['start_date'], lp['end_date'], lm_txt,
            n3, n6, n12, tail_txt))

    print()
    print('== 明细（>=%d 日历天 + 尾段>=%d 天，markdown 分节） ==' % (DETAIL_MIN_DAYS, TAIL_MIN_DAYS))
    for rec in results:
        ps = rec['periods']
        rows = [p for p in ps if p['n_calendar_days'] >= DETAIL_MIN_DAYS]
        if ps and not ps[-1]['confirmed'] and ps[-1]['n_calendar_days'] >= TAIL_MIN_DAYS \
                and ps[-1] not in rows:
            rows.append(ps[-1])
        print()
        print('#### %s·%s（连续收益 %s，区间总数 %d，明细 %d 段）' % (
            rec['strategy'], rec['pool'], pct(rec['metrics']['total_return']),
            rec['n_periods'], len(rows)))
        print()
        print('| 起点 | 终点 | 确认日 | 月数 | 区间收益 |')
        print('|---|---|---|---|---|')
        for p in rows:
            print('| %s | %s | %s | %.1f | %s |' % (
                p['start_date'], p['end_date'],
                p['confirm_date'] or '未达成（右截尾）',
                p['months'], pct(p['period_return'])))

    print()
    for line in data.get('anchor_check', []):
        print('CHECK', line)


if __name__ == '__main__':
    main()
