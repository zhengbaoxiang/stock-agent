#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""
宽基ETF净申购/规模变化 vs 上证指数 —— 择时有效性量化分析
回答：净申购能否领先/预测指数高低点？大额资金流入流出后指数怎么走？

数据：宽基ETF净申赎_cache.json（交易所份额×单位净值，482交易日）
方法：① 领先滞后相关 ② 大额申赎事件研究 ③ 指数高低位资金行为 ④ 规模变化拆解
"""
import json
import os
import numpy as np
import pandas as pd

HERE = os.path.dirname(os.path.abspath(__file__))
CACHE = os.path.join(HERE, '宽基ETF净申赎_cache.json')

c = json.load(open(CACHE, encoding='utf-8'))
raw = pd.read_csv(os.path.join(HERE, '宽基ETF净申赎_复刻同花顺.csv'))
daily = raw.groupby('date')['net_yi'].sum().reset_index()
daily['date'] = pd.to_datetime(daily['date'])
daily = daily.set_index('date')
idx = pd.Series({pd.to_datetime(k): v for k, v in c['index'].items()}, name='idx')
df = daily.join(idx, how='inner').sort_index()
df['ret'] = df['idx'].pct_change()
df = df.dropna(subset=['net_yi', 'ret'])

print('=' * 70)
print('样本 %d 交易日  %s ~ %s' % (len(df), df.index[0].date(), df.index[-1].date()))
print('指数 %s~%.1f  净申购日均 %.2f 亿, 标准差 %.2f 亿'
      % (df.index[0].date(), df['idx'].iloc[-1], df['net_yi'].mean(), df['net_yi'].std()))
print('=' * 70)

# ---------- 1 领先滞后相关 ----------
print('\n【1】净申购 vs 指数收益率 · 领先滞后相关系数')
print('（领先N日 = 今日净申购 vs N日后收益；正=净申购后涨，负=净申购后跌）')
for lag in [-10, -5, -3, -1, 0, 1, 3, 5, 10, 20]:
    corr = df['net_yi'].corr(df['ret'].shift(-lag))
    lab = '同步' if lag == 0 else ('净申购领先%d日' % lag if lag > 0 else '净申购滞后%d日' % -lag)
    print('  %-14s r = %+.3f' % (lab, corr))

# 净申购绝对额 vs 指数涨跌额（同步，规模拆解的另一面）
print('  净申购 vs 当日指数涨跌 %%  r = %+.3f' % df['net_yi'].corr(df['ret'] * 100))

# ---------- 2 大额申赎事件研究 ----------
print('\n【2】大额申赎事件研究（事件日后指数累计涨跌，等权）')


def fwd_stats(dates, h):
    vals = []
    for dt in dates:
        p = df.index.get_loc(dt)
        if p + h < len(df):
            vals.append(df['idx'].iloc[p + h] / df['idx'].iloc[p] - 1)
    if not vals:
        return 0, 0, 0
    a = np.array(vals) * 100
    return len(a), a.mean(), (a > 0).mean() * 100


thr = 100.0   # 老大定：大额流入必须 ≥100亿（绝对金额，非分位数）
thr_low = -100.0  # 流出对称：-100亿
big_in = df[df['net_yi'] >= thr].index.tolist()
big_out = df[df['net_yi'] <= thr_low].index.tolist()
print('  大额流入阈值 ≥%.1f亿 (%d次)  大额流出阈值 ≤%.1f亿 (%d次)'
      % (thr, len(big_in), thr_low, len(big_out)))
for label, ev in [('大额流入后', big_in), ('大额流出后', big_out)]:
    print('  ' + label)
    for h in [5, 10, 20, 60]:
        n, m, w = fwd_stats(ev, h)
        print('    +%2d日: 平均%+.2f%%  上涨胜率%.0f%%  (n=%d)' % (h, m, w, n))
# 基准
for h in [5, 10, 20, 60]:
    n, m, w = fwd_stats(df.index, h)
    print('  基准 +%2d日: 平均%+.2f%%  上涨胜率%.0f%%' % (h, m, w))

# Top10 单日
print('\n  Top10 净申购日 及后20日走势:')
for dt in df.nlargest(10, 'net_yi').index:
    p = df.index.get_loc(dt)
    f20 = (df['idx'].iloc[p + 20] / df['idx'].iloc[p] - 1) * 100 if p + 20 < len(df) else float('nan')
    print('    %s  %+7.1f亿  指数%7.1f  后20日%+6.2f%%' % (dt.date(), df.loc[dt, 'net_yi'], df.loc[dt, 'idx'], f20))

# ---------- 3 指数高低位资金行为 ----------
print('\n【3】指数处于两年全样本高低位时 · 净申购行为')
lo_all, hi_all = df['idx'].min(), df['idx'].max()
df['pos'] = (df['idx'] - lo_all) / (hi_all - lo_all)
print('  两年指数区间 %.1f ~ %.1f（分位0%%~100%%按此全样本计算）' % (lo_all, hi_all))
for lo, hi, lab in [(0, 0.15, '两年低位(<15%)'), (0.15, 0.5, '中低位(15-50%)'),
                    (0.5, 0.85, '中高位(50-85%)'), (0.85, 1.01, '两年高位(>85%)')]:
    sub = df[(df['pos'] >= lo) & (df['pos'] < hi)].dropna(subset=['pos'])
    if len(sub) == 0:
        continue
    print('  %-18s n=%3d  净申购均值%+7.2f亿  中位%+7.2f亿  净流入占比%.0f%%'
          % (lab, len(sub), sub['net_yi'].mean(), sub['net_yi'].median(), (sub['net_yi'] > 0).mean() * 100))

# ---------- 4 规模变化拆解 ----------
print('\n【4】总规模变化拆解（全样本累计）')
shares, nav = c['shares'], c['nav']
codes = ['510300', '510310', '510330', '159919', '588000', '588080', '159915', '159952', '510050', '512100', '510500']
dates = df.index.strftime('%Y-%m-%d').tolist()
scale = []
for d in dates:
    s = 0
    for code in codes:
        if d in shares.get(code, {}) and d in nav.get(code, {}):
            s += shares[code][d] * nav[code][d] / 1e8
    scale.append(s)
sc = pd.Series(scale, index=df.index, name='scale')
scale_chg = sc.diff()
shen = df['net_yi']
idx_contrib = scale_chg - shen
valid = scale_chg.notna() & shen.notna()
print('  期初规模 %.1f亿 → 期末 %.1f亿  累计变化 %+.1f亿'
      % (sc.iloc[0], sc.iloc[-1], sc.iloc[-1] - sc.iloc[0]))
print('  = 申赎贡献 %+.1f亿（真实资金进出）' % shen[valid].sum())
print('  + 指数贡献 %+.1f亿（净值重估，零资金）' % idx_contrib[valid].sum())
print('  申赎占规模变化比 %.0f%%' % (shen[valid].sum() / (sc.iloc[-1] - sc.iloc[0]) * 100))

# ---------- 5 指数实际高低点附近的资金 ----------
print('\n【5】两年内指数实际大顶/大底附近 · 净申购')
lo_i = df['idx'].idxmin()
hi_i = df['idx'].idxmax()
for lab, dt in [('区间最低点', lo_i), ('区间最高点', hi_i)]:
    p = df.index.get_loc(dt)
    win = df.iloc[max(0, p - 10):p + 1]
    aft = df.iloc[p:p + 21]
    print('  %s %s  指数%.1f' % (lab, dt.date(), df.loc[dt, 'idx']))
    aft_ret = (aft['idx'].iloc[-1] / df.loc[dt, 'idx'] - 1) * 100 if len(aft) > 1 else 0
    print('    前10日累计净申购 %+.1f亿  后20日指数%+.2f%%  后20日累计净申购%+.1f亿'
          % (win['net_yi'].sum(), aft_ret, aft['net_yi'].sum()))

# ---------- 6 连续大额申赎（老大定稿口径：滚动5日累计500亿）----------
print('\n【6】连续大额申赎择时信号（滚动5日累计 ±500亿 · 老大12/14定稿）')
lo_all2, hi_all2 = df['idx'].min(), df['idx'].max()
df['pos'] = (df['idx'] - lo_all2) / (hi_all2 - lo_all2) * 100
roll5 = df['net_yi'].rolling(5).sum()
for lab, cond in [('连续买入(5日≥+500亿)', roll5 >= 500),
                  ('连续流出(5日≤-500亿)', roll5 <= -500)]:
    dates = list(df.index[cond.fillna(False)])
    s = df.loc[dates]
    print('  %s  n=%d  指数分位 均值%.0f%% 中位%.0f%%  <30%%占%.0f%%  >70%%占%.0f%%'
          % (lab, len(s), s['pos'].mean(), s['pos'].median(),
             (s['pos'] < 30).mean()*100, (s['pos'] > 70).mean()*100))
    for h in (5, 10, 20, 60):
        v = [fwd_stats([dt], h) for dt in dates]
        vals = []
        for dt in dates:
            p = df.index.get_loc(dt)
            if p + h < len(df):
                vals.append((df['idx'].iloc[p+h] / df['idx'].iloc[p] - 1) * 100)
        if vals:
            a = np.array(vals)
            print('    +%2d日 平均%+.2f%% 中位%+.2f%% 上涨胜率%.0f%% (n=%d)'
                  % (h, a.mean(), np.median(a), (a > 0).mean()*100, len(a)))
