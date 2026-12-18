# -*- coding: utf-8 -*-
"""富联 601138 · v4 兜底接回 vs MACD接回 对比图（2026-12-17）

三子图：
  ① 5分钟K线 + 两套接回点（红B=MACD接回 / 紫B=兜底TP接回）+ 蓝S卖出 + 棕A armed
  ② MACD
  ③ 兜底门槛扫描曲线

用法：
  python plot_tp_compare.py --code 601138 --capital 200000
"""
import argparse
import importlib.util
import os

import matplotlib
matplotlib.use('Agg')
import matplotlib.pyplot as plt
from matplotlib.patches import Rectangle
from matplotlib.lines import Line2D

_HERE = os.path.dirname(os.path.abspath(__file__))


def _load(name):
    spec = importlib.util.spec_from_file_location(name, os.path.join(_HERE, name + '.py'))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


tb = _load('t_trade_backtest')
v4 = _load('t_trade_v4')

NAMES = {'601138': '工业富联', '002050': '三花智控', '600196': '复星医药',
         '002129': 'TCL中环', '601088': '中国神华', '600900': '长江电力',
         '02600': '中铝H', '09992': '泡泡玛特'}
C_UP = '#e03131'
C_DOWN = '#2f9e44'
C_DIF = '#1c7ed6'
C_DEA = '#f08c00'
C_S = '#1864ab'
C_B = '#c92a2a'
C_TP = '#7048e8'
C_A = '#b7791f'


def draw(code='601138', capital=200000, tp=0.4, days=23, period=5, out=None):
    rows, dif, dea, bar, vm = tb.load_bars(code, period)
    M = [a - b for a, b in zip(dif, dea)]
    dmap = tb.split_days(rows)
    dkeys = sorted(dmap.keys())
    show_days = dkeys[-days:]
    GAP = 3
    idx_all = []
    day_slot = {}
    pos = 0
    for n, d in enumerate(show_days):
        day_slot[d] = pos
        idx_all.extend(dmap[d])
        pos += len(dmap[d]) + (GAP if n < len(show_days) - 1 else 0)
    cx = []
    pos = 0
    for n, d in enumerate(show_days):
        seg = dmap[d]
        for j in range(len(seg)):
            cx.append(pos + j)
        pos += len(seg) + (GAP if n < len(show_days) - 1 else 0)
    total_x = pos

    res_macd = v4.sim(code, capital, {'take_profit_px': 0, 'take_profit_abs': 0},
                       period)
    res_tp = v4.sim(code, capital, {'take_profit_px': tp,
                                    'take_profit_after': '14:00'}, period)
    SH = 3000

    def nets_of(res):
        out_ = {}
        for r in res:
            g = (r['sell_px'] - r['buy_px']) * SH
            out_[r['day']] = (r, g - tb.cost_sell(r['sell_px'] * SH)
                             - tb.cost_buy(r['buy_px'] * SH), g)
        return out_

    A = nets_of(res_macd)
    B = nets_of(res_tp)

    plt.rcParams['font.sans-serif'] = ['Microsoft YaHei', 'SimHei']
    plt.rcParams['axes.unicode_minus'] = False

    fig = plt.figure(figsize=(18, 12), dpi=125)
    gs = fig.add_gridspec(3, 1, height_ratios=[2.4, 1, 0.85], hspace=0.10,
                          left=0.05, right=0.988, top=0.885, bottom=0.065)
    ax1 = fig.add_subplot(gs[0])
    ax2 = fig.add_subplot(gs[1], sharex=ax1)
    ax3 = fig.add_subplot(gs[2])

    # ---------- ① K线 ----------
    width = 0.62
    for x, i in zip(cx, idx_all):
        r = rows[i]
        o, c, h, l = r['open'], r['close'], r['high'], r['low']
        col = C_UP if c >= o else C_DOWN
        ax1.plot([x, x], [l, h], color=col, linewidth=0.7, zorder=2)
        body = abs(c - o)
        height = body if body > 1e-9 else max(abs(o) * 0.0004, 0.01)
        ax1.add_patch(Rectangle((x - width / 2, min(o, c)), width, height,
                                facecolor=col, edgecolor=col, linewidth=0.4,
                                zorder=3, alpha=0.95))
    for d in show_days:
        s0 = day_slot[d]
        seg = dmap[d]
        ax1.axvline(s0, color='#a0aec0', linewidth=0.9, alpha=0.5, zorder=1)
        avg = sum(rows[i]['close'] for i in seg) / len(seg)
        ax1.plot([s0, s0 + len(seg) - 1], [avg, avg], color='#3182ce',
                 linewidth=0.8, linestyle='--', alpha=0.6, zorder=2)

    def idx_of(dt):
        return next((k for k, i in enumerate(idx_all) if rows[i]['dt'] == dt), None)

    for d in show_days:
        # armed
        r = A.get(d, B.get(d, (None,))[0])
        if r and r[0].get('armed_dt'):
            ai = idx_of(r[0]['armed_dt'])
            if ai is not None:
                ap = rows[idx_all[ai]]['close']
                ax1.scatter([cx[ai]], [ap], marker='o', s=34, facecolor='none',
                            edgecolors=C_A, linewidths=1.2, zorder=8)
        # 卖出 S
        if d in A:
            rr = A[d][0]
            si = idx_of(rr['sell_dt'])
            if si is not None:
                sp = rows[idx_all[si]]['open']
                ax1.scatter([cx[si]], [sp], marker='v', s=52, color=C_S,
                            edgecolors='white', linewidths=0.8, zorder=9)
                ax1.annotate('S%.2f' % sp, (cx[si], sp), textcoords='offset points',
                             xytext=(0, 18), ha='center', va='bottom', fontsize=8,
                             color=C_S, fontweight='bold', zorder=10)
        # MACD 接回（红）
        if d in A:
            rr = A[d][0]
            bi = idx_of(rr['buy_dt']) if len(rr['buy_dt']) == 16 else None
            if bi is not None:
                bp = rows[idx_all[bi]]['close']
                ax1.scatter([cx[bi]], [bp], marker='^', s=52, color=C_B,
                            edgecolors='white', linewidths=0.8, zorder=9)
                ax1.annotate('B%.2f' % bp, (cx[bi], bp), textcoords='offset points',
                             xytext=(0, -18), ha='center', va='top', fontsize=8,
                             color=C_B, fontweight='bold', zorder=10)
        # 兜底 TP 接回（紫）
        if d in B:
            rr = B[d][0]
            bi = idx_of(rr['buy_dt']) if len(rr['buy_dt']) == 16 else None
            if bi is not None:
                bp = rows[idx_all[bi]]['close']
                ax1.scatter([cx[bi]], [bp], marker='^', s=52, facecolor='none',
                            edgecolors=C_TP, linewidths=1.8, zorder=9)
                ax1.annotate('P%.2f' % bp, (cx[bi], bp), textcoords='offset points',
                             xytext=(0, 20), ha='center', va='bottom', fontsize=8,
                             color=C_TP, fontweight='bold', zorder=10)
                # 兜底接回到 MACD 接回之间，标注还能跌多少
                if d in A:
                    ai2 = idx_of(A[d][0]['buy_dt'])
                    if ai2 is not None and ai2 != bi:
                        lo_after = min(rows[idx_all[i]]['low']
                                       for i in range(bi, ai2 + 1))
                        ax1.annotate('可再跌%.2f' % (bp - lo_after),
                                     (cx[bi], bp), textcoords='offset points',
                                     xytext=(0, 36), ha='center', va='bottom',
                                     fontsize=7.5, color=C_TP, zorder=10)

    ax1.set_ylabel('价格 (元)', fontsize=11)
    ax1.grid(alpha=0.22, linewidth=0.5)
    ax1.tick_params(labelbottom=False)
    handles = [Line2D([0], [0], marker='v', color='none', markerfacecolor=C_S,
                      markeredgecolor='white', markersize=8, label='S 卖出'),
               Line2D([0], [0], marker='^', color='none', markerfacecolor=C_B,
                      markeredgecolor='white', markersize=8, label='B MACD接回'),
               Line2D([0], [0], marker='^', color='none', markerfacecolor='none',
                      markeredgecolor=C_TP, markersize=8, label='P 兜底TP接回'),
               Line2D([0], [0], marker='o', color='none', markerfacecolor='none',
                      markeredgecolor=C_A, markersize=6, label='A armed(M先动)')]
    ax1.legend(handles=handles, loc='upper left', fontsize=9, framealpha=0.92,
               ncol=4)

    # ---------- ② MACD ----------
    ax2.bar(cx, [M[i] for i in idx_all],
            color=[C_UP if M[i] >= 0 else C_DOWN for i in idx_all],
            width=0.7, zorder=2)
    ax2.plot(cx, [dif[i] for i in idx_all], color=C_DIF, linewidth=1.2,
             zorder=3, label='DIF')
    ax2.plot(cx, [dea[i] for i in idx_all], color=C_DEA, linewidth=1.2,
             zorder=3, label='DEA')
    ax2.axhline(0, color='#4a5568', linewidth=0.9)
    for d in show_days:
        ax2.axvline(day_slot[d], color='#a0aec0', linewidth=0.9, alpha=0.5,
                    zorder=1)
    for d in show_days:
        for src, col, mk in ((A, C_B, '^'), (B, C_TP, '^')):
            if d in src:
                rr = src[d][0]
                bi = idx_of(rr['buy_dt']) if len(rr['buy_dt']) == 16 else None
                if bi is not None:
                    ax2.scatter([cx[bi]], [M[idx_all[bi]]], marker=mk, s=40,
                                facecolor=col if col == C_B else 'none',
                                edgecolors=col, linewidths=1.4, zorder=8)
        if d in A:
            si = idx_of(A[d][0]['sell_dt'])
            if si is not None:
                ax2.scatter([cx[si]], [M[idx_all[si]]], marker='v', s=40,
                            color=C_S, edgecolors='white', linewidths=0.8,
                            zorder=8)
    ax2.set_title('MACD (12,26,9) · 柱 = (DIF − DEA) × 2', fontsize=11,
                  fontweight='bold', loc='left')
    ax2.set_ylabel('MACD', fontsize=10)
    ax2.grid(alpha=0.22, linewidth=0.5)
    ax2.legend(loc='upper left', fontsize=8.5, framealpha=0.92, ncol=2)

    ticks, labels = [], []
    for d in show_days:
        s0 = day_slot[d]
        seg = dmap[d]
        ticks.append(s0)
        labels.append(d[5:])
        for off, lab in ((24, '11:30'), (36, '14:00'), (47, '15:00')):
            if off < len(seg):
                ticks.append(s0 + off)
                labels.append('\n' + lab)
    ax2.set_xticks(ticks)
    ax2.set_xticklabels(labels, rotation=0, fontsize=8.5, linespacing=1.5)
    ax2.set_xlim(-3, total_x + 3)

    # ---------- ③ 兜底门槛扫描 ----------
    tps = [0.0, 0.3, 0.5, 0.8, 1.0, 1.2, 1.5, 2.0]
    tots = []
    for t in tps:
        rr = v4.sim(code, capital, {'take_profit_px': t,
                                    'take_profit_after': '14:00'}, period)
        ns = []
        for x in rr:
            g = (x['sell_px'] - x['buy_px']) * SH
            ns.append(g - tb.cost_sell(x['sell_px'] * SH)
                      - tb.cost_buy(x['buy_px'] * SH))
        tots.append(sum(ns))
    lbl = ['关闭'] + ['%.1f%%' % t for t in tps[1:]]
    cols = [C_B if t == 0 else (C_TP if abs(t - tp) < 1e-9 else '#a0aec0')
            for t in tps]
    ax3.bar(range(len(tps)), tots, color=cols, width=0.6)
    best = max(range(len(tps)), key=lambda i: tots[i])
    ax3.axhline(tots[0], color=C_B, linewidth=1.2, linestyle='--', alpha=0.7)
    ax3.annotate('MACD接回(基准) %+.0f' % tots[0], (0, tots[0]),
                 textcoords='offset points', xytext=(6, 6), fontsize=9,
                 color=C_B, fontweight='bold')
    ax3.annotate('最优 %.1f%% %+.0f' % (tps[best], tots[best]), (best, tots[best]),
                 textcoords='offset points', xytext=(6, -12), fontsize=9,
                 color=C_TP, fontweight='bold')
    ax3.set_xticks(range(len(tps)))
    ax3.set_xticklabels(lbl, fontsize=9)
    ax3.set_xlabel('兜底接回门槛（较卖出价跌幅 % / 关闭）', fontsize=10)
    ax3.set_ylabel('净收益合计（元）', fontsize=10)
    ax3.set_title('兜底接回门槛扫描 · %s（近%d交易日，%d股/笔）'
                  % (NAMES.get(code, code), len(show_days), SH),
                  fontsize=11, fontweight='bold', loc='left')
    ax3.grid(alpha=0.22, linewidth=0.5, axis='y')
    ax3.axhline(0, color='#4a5568', linewidth=0.8)

    # ---------- 标题 ----------
    net_a = sum(v[1] for v in A.values())
    net_b = sum(v[1] for v in B.values())
    fig.text(0.05, 0.955, '%s %s · v4 兜底接回(跌幅≥%.1f%% / 14:00后) vs MACD接回'
             % (NAMES.get(code, code), code, tp),
             fontsize=17, fontweight='bold', color='#1a202c')
    fig.text(0.05, 0.925,
             'MACD接回 %d 次 / %+.0f 元　｜　兜底TP %.1f元接回 %d 次 / %+.0f 元　｜　差异 %+.0f 元'
             % (len(A), net_a, tp, len(B), net_b, net_b - net_a),
             fontsize=11.5, fontweight='bold', color='#1a365d')
    fig.text(0.05, 0.900,
             '区间 %s ~ %s ｜ %d 交易日 ｜ %d 根K线 ｜ 蓝S=卖出 红B=MACD接回 紫P=兜底接回 棕A=armed'
             % (show_days[0], show_days[-1], len(show_days), len(idx_all)),
             fontsize=10, color='#4a5568')
    fig.text(0.5, 0.012, '本分析基于公开信息，不构成投资建议', ha='center',
             fontsize=9.5, color='#a0aec0')

    if not out:
        out = os.path.join(_HERE, '_tp_compare_%s.png' % code)
    fig.savefig(out, bbox_inches='tight', facecolor='white')
    plt.close(fig)
    print('已保存:', out)
    print('MACD接回 %d 次 %+.0f 元｜兜底%.1f元 %d 次 %+.0f 元｜差异 %+.0f'
          % (len(A), net_a, tp, len(B), net_b, net_b - net_a))
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--code', default='601138')
    ap.add_argument('--capital', type=float, default=200000)
    ap.add_argument('--tp', type=float, default=0.4)
    ap.add_argument('--days', type=int, default=23)
    ap.add_argument('--period', type=int, default=5)
    ap.add_argument('--out', default=None)
    a = ap.parse_args()
    draw(a.code, a.capital, a.tp, a.days, a.period, a.out)


if __name__ == '__main__':
    main()
