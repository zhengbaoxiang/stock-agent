# -*- coding: utf-8 -*-
"""全票池 v4 汇总图（2026-12-17）

两个子图：
  ① 每日交易票数柱状图 + 每笔交易的盈亏散点（正=红 负=绿）
  ② 全票池逐票统计条

用法：
  python plot_pool_v4.py --days 23
  python plot_pool_v4.py --days 23 --need-dif-max4   # 对照：保留 DIF>前4日高
"""
import argparse
import importlib.util
import os
from collections import defaultdict

import matplotlib
matplotlib.use('Agg')
import matplotlib.pyplot as plt
from matplotlib.lines import Line2D

_HERE = os.path.dirname(os.path.abspath(__file__))


def _load(name):
    spec = importlib.util.spec_from_file_location(name, os.path.join(_HERE, name + '.py'))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


tb = _load('t_trade_backtest')
v4 = _load('t_trade_v4')

POOL = ['601138']   # 2026-12-18 老大：复星不适合本方法已剔除    # 🔴 5分钟策略专用股池（策略级，非全局自选股池）
NAMES = {'601138': '工业富联', '002050': '三花智控', '600196': '复星医药',
         '002129': 'TCL中环', '601088': '中国神华', '600900': '长江电力',
         '02600': '中铝H', '09992': '泡泡玛特'}
COLORS = {'601138': '#e03131', '002050': '#1971c2', '600196': '#2f9e44',
          '002129': '#f08c00', '601088': '#9c36b5', '600900': '#0ca678',
          '02600': '#c92a2a', '09992': '#d6336c'}
C_UP = '#e03131'
C_DN = '#2f9e44'


def collect(days=23, need_dif_max4=False, from_date=None, to_date=None):
    """跑全池回测，返回 (day_keys, trades_by_day, per_stock, all_trades)"""
    all_t = []
    for c in POOL:
        try:
            res = v4.sim(c, 200000, {'need_dif_max4': need_dif_max4}, 5,
                         from_date, to_date)
        except Exception:
            continue
        for r in res:
            # 🔴 固定 3000 股/笔（老大口径），毛收益减双边交易费用
            g = (r['sell_px'] - r['buy_px']) * 3000
            r['_net'] = g - tb.cost_sell(r['sell_px'] * 3000) \
                - tb.cost_buy(r['buy_px'] * 3000)
            r['_code'] = c
            all_t.append(r)
    day_keys = sorted(set(r['day'] for r in all_t))
    by_day = defaultdict(list)
    for r in all_t:
        by_day[r['day']].append(r)
    per_stock = {}
    for c in POOL:
        ts = [r for r in all_t if r['_code'] == c]
        if not ts:
            continue
        nets = [r['_net'] for r in ts]
        per_stock[c] = {'n': len(ts), 'w': len([x for x in nets if x > 0]),
                        'tot': sum(nets), 'avg': sum(nets) / len(nets),
                        'forced': len([r for r in ts if r['forced']])}
    return day_keys, by_day, per_stock, all_t


def draw(days=23, need_dif_max4=False, from_date=None, to_date=None, out=None):
    day_keys, by_day, per_stock, all_t = collect(days, need_dif_max4,
                                                  from_date, to_date)
    plt.rcParams['font.sans-serif'] = ['Microsoft YaHei', 'SimHei']
    plt.rcParams['axes.unicode_minus'] = False

    fig = plt.figure(figsize=(17, 11), dpi=125)
    gs = fig.add_gridspec(2, 1, height_ratios=[1.7, 0.75], hspace=0.38,
                          left=0.055, right=0.985, top=0.855, bottom=0.075)
    ax1 = fig.add_subplot(gs[0])

    # ---------- ① 每日交易票数 + 每笔盈亏 ----------
    xs = list(range(len(day_keys)))
    counts = [len(by_day.get(d, [])) for d in day_keys]
    ax1.bar(xs, counts, color='#a0aec0', width=0.62, zorder=2, label='当日触发票数')
    # 每笔交易按票着色、按盈亏定边色
    for xi, d in enumerate(day_keys):
        for k, r in enumerate(by_day.get(d, [])):
            jitter = (k - (len(by_day[d]) - 1) / 2) * 0.09
            col = COLORS[r['_code']]
            up = r['_net'] > 0
            ax1.scatter([xi + jitter], [r['_net'] / 1000.0], s=95,
                        marker='^' if up else 'v',
                        color=col if up else 'white',
                        edgecolors=col if not up else 'white',
                        linewidths=1.6, zorder=5)
    ax1.axhline(0, color='#4a5568', linewidth=1.0, zorder=3)
    ax1.set_ylabel('单笔净收益（千元） / 柱=触发票数', fontsize=10.5)
    ax1.grid(alpha=0.22, linewidth=0.5, axis='y')
    ax1.set_xticks(xs)
    ax1.set_xticklabels([d[5:] for d in day_keys], rotation=45, fontsize=9,
                        ha='right')
    ax1.set_title('全票池 v4 · 每日触发票数 与 每笔做T净收益（实心三角=盈利 / 空心三角=亏损）',
                  fontsize=12, fontweight='bold', loc='left')
    leg = [Line2D([0], [0], color='#a0aec0', lw=8, label='当日触发票数'),
           Line2D([0], [0], marker='^', color='none', markerfacecolor='#718096',
                  markeredgecolor='white', markersize=9, label='盈利单'),
           Line2D([0], [0], marker='v', color='none', markerfacecolor='white',
                  markeredgecolor='#718096', markersize=9, label='亏损单')]
    for c in POOL:
        if c in per_stock:
            leg.append(Line2D([0], [0], marker='^', color='none',
                              markerfacecolor=COLORS[c], markeredgecolor='white',
                              markersize=8, label=NAMES[c]))
    ax1.legend(handles=leg, loc='upper left', fontsize=8.2, framealpha=0.92,
               ncol=6)

    # ---------- ② 逐票统计 ----------
    ax2 = fig.add_subplot(gs[1])
    codes = [c for c in POOL if c in per_stock]
    xs2 = list(range(len(codes)))
    for xi, c in zip(xs2, codes):
        s = per_stock[c]
        v = s['tot'] / 1000
        ax2.bar(xi, v, width=0.5, color=COLORS[c], zorder=3)
        ax2.text(xi, v + (0.35 if v >= 0 else -0.35),
                 '%+.1f千' % v, ha='center',
                 va='bottom' if v >= 0 else 'top',
                 fontsize=11, color='#2d3748', fontweight='bold', zorder=4)
        ax2.text(xi, 0, '%s\n%d次·胜%d\n%.0f%%' % (NAMES[c], s['n'], s['w'],
                                                 s['w'] / max(s['n'], 1) * 100),
                 ha='center', va='top', fontsize=9, color='#4a5568', zorder=4)
        if s['forced']:
            ax2.text(xi, min(0, v) - 2.6, '强制接回%d笔' % s['forced'],
                     ha='center', va='top', fontsize=8.8, color='#c53030', zorder=4)
    ax2.axhline(0, color='#4a5568', linewidth=1.0)
    ax2.set_xticks(xs2)
    ax2.set_xticklabels([])
    ax2.set_ylabel('合计净收益（千元）', fontsize=10.5)
    ax2.grid(alpha=0.22, linewidth=0.5, axis='y')
    ax2.set_title('逐票统计', fontsize=12, fontweight='bold', loc='left')
    tot = sum(s['tot'] for s in per_stock.values())
    n = sum(s['n'] for s in per_stock.values())
    w = sum(s['w'] for s in per_stock.values())
    lo = min([s['tot'] for s in per_stock.values()] + [0]) / 1000
    hi = max([s['tot'] for s in per_stock.values()] + [0]) / 1000
    ax2.set_ylim(lo - 1.6, hi + 1.8)

    # ---------- 标题 ----------
    tag = '保留「DIF>前4日最高」' if need_dif_max4 else '去掉「DIF>前4日最高」'
    fig.text(0.055, 0.955, '富联 + 复星 · 日内做T回测汇总',
             fontsize=17, fontweight='bold', color='#1a202c')
    fig.text(0.055, 0.922,
             '区间 %s ~ %s ｜ %d 笔交易 ｜ 成功率 %.1f%% ｜ 合计 %+.0f 元 ｜ 单笔均值 %+.0f 元'
             % (day_keys[0] if day_keys else '-',
                day_keys[-1] if day_keys else '-', n,
                w / max(n, 1) * 100, tot, tot / max(n, 1)),
             fontsize=11.5, fontweight='bold', color='#1a365d')
    fig.text(0.055, 0.895,
             '口径：M衰减(armed)→DIF见顶(卖出≤13:30) ｜ DIF p30过滤（近5日前30%高位）｜ '
             'DIF p30分位过滤 ｜ 14:00后跌幅≥0.5%兜底接回 ｜ 14:45强制接回 ｜ 固定3000股/笔',
             fontsize=10, color='#4a5568')
    fig.text(0.5, 0.012, '本分析基于公开信息，不构成投资建议', ha='center',
             fontsize=9.5, color='#a0aec0')

    if not out:
        out = os.path.abspath(os.path.join(
            _HERE, '..', '..', 'stock-agent',
            '富联复星_日内做T回测汇总.png'))
    os.makedirs(os.path.dirname(out), exist_ok=True)
    fig.savefig(out, bbox_inches='tight', facecolor='white')
    plt.close(fig)
    print('已保存:', out)
    print('%d笔 / %d个票-日 / 胜%.1f%% / 合计 %+.0f 元' %
          (n, len(all_t), w / max(n, 1) * 100, tot))
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--days', type=int, default=23)
    ap.add_argument('--need-dif-max4', action='store_true')
    ap.add_argument('--from', dest='from_date', default=None)
    ap.add_argument('--to', dest='to_date', default=None)
    ap.add_argument('--out', default=None)
    a = ap.parse_args()
    draw(a.days, a.need_dif_max4, a.from_date, a.to_date, a.out)


if __name__ == '__main__':
    main()
