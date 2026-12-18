# -*- coding: utf-8 -*-
"""富联 601138 · 5分钟 MACD 日内 T 回测可视化（2026-12-17）

两个子图：
  ① K 线 + 买卖交易点（卖出▼ 买入▲）
  ② MACD（DIF / DEA / 柱）

用法：
  python plot_t_trade.py --code 601138 --capital 200000
  python plot_t_trade.py --code 601138 --capital 200000 --last 12   # 只画最近 N 个交易日
  python plot_t_trade.py --code 601138 --capital 200000 --out xxx.png
"""
import argparse
import importlib.util
import os

import matplotlib
matplotlib.use('Agg')
import matplotlib.pyplot as plt
from matplotlib.patches import Rectangle

_HERE = os.path.dirname(os.path.abspath(__file__))


def _load(name):
    spec = importlib.util.spec_from_file_location(name, os.path.join(_HERE, name + '.py'))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


tb = _load('t_trade_backtest')
v2 = _load('t_trade_v2')

NAMES = v2.NAMES

# A 股惯例：红涨绿跌
C_UP = '#c53030'
C_DOWN = '#38a169'
C_MA = '#dd6b20'
C_DIF = '#2b6cb0'
C_DEA = '#d69e2e'


def draw(code='601138', capital=200000, last=None, out=None, period=5,
         zoom_trades=False, label_every=4):
    rows, dif, dea, bar, vm = tb.load_bars(code, period)
    M = [a - b for a, b in zip(dif, dea)]
    days = tb.split_days(rows)
    dkeys = sorted(days.keys())
    trades = v2.sim(code, capital, {}, period)

    # 选展示区间
    if zoom_trades:
        # 只画有交易的交易日（前后各留 1 天）
        td = sorted(set(t['day'] for t in trades))
        keep = []
        for d in td:
            if d in dkeys:
                i = dkeys.index(d)
                for j in range(max(0, i - 1), min(len(dkeys), i + 2)):
                    if dkeys[j] not in keep:
                        keep.append(dkeys[j])
        show_days = sorted(keep)
    elif last:
        show_days = dkeys[-last:]
    else:
        show_days = dkeys
    idx_all = []
    for d in show_days:
        idx_all.extend(days[d])

    # 交易按日归组
    tmap = {}
    for t in trades:
        tmap.setdefault(t['day'], []).append(t)

    # 中文设置
    plt.rcParams['font.sans-serif'] = ['Microsoft YaHei', 'SimHei']
    plt.rcParams['axes.unicode_minus'] = False

    fig = plt.figure(figsize=(17, 10.5), dpi=130)
    gs = fig.add_gridspec(2, 1, height_ratios=[2.5, 1], hspace=0.08,
                          left=0.055, right=0.985, top=0.855, bottom=0.085)
    ax1 = fig.add_subplot(gs[0])
    ax2 = fig.add_subplot(gs[1], sharex=ax1)

    xs = list(range(len(idx_all)))
    closes = [rows[i]['close'] for i in idx_all]

    # X 轴刻度
    tick_pos, tick_lab = [], []
    cursor = 0
    for d in show_days:
        tick_pos.append(cursor)
        tick_lab.append(d[5:])
        cursor += len(days[d])
    step = max(1, label_every)
    keep_t = [(p, l) for n, (p, l) in enumerate(zip(tick_pos, tick_lab)) if n % step == 0]

    # ---------- 子图① K线 ----------
    ax1.plot(xs, closes, color='#4a5568', linewidth=0.8, zorder=2, label='收盘价')

    seg_start = 0
    for d in show_days:
        ax1.axvline(seg_start, color='#e2e8f0', linewidth=0.9, zorder=1)
        seg_start += len(days[d])

    # 当日均价线
    avg_line = []
    base = 0
    for d in show_days:
        seg = days[d]
        a = sum(rows[i]['close'] for i in seg) / len(seg)
        avg_line += [(base + j, a) for j in range(len(seg))]
        base += len(seg)
    ax1.plot([p for p, _ in avg_line], [v for _, v in avg_line],
             color='#3182ce', linewidth=1.0, linestyle='--', alpha=0.7,
             zorder=2, label='当日均价')

    # 找每笔交易的坐标
    def idx_of(dt):
        return next((k for k, i in enumerate(idx_all) if rows[i]['dt'] == dt), None)

    pairs = []
    for d in show_days:
        if d not in tmap:
            continue
        for t in tmap[d]:
            si = idx_of(t['sell_dt'])
            bi = idx_of(t['buy_dt']) if len(t['buy_dt']) == 16 else None
            if si is None:
                continue
            pairs.append((si, bi, t))

    # 配对连线（先画，压在点下面）
    for si, bi, t in pairs:
        if bi is None:
            continue
        ax1.plot([xs[si], xs[bi]], [rows[idx_all[si]]['open'], rows[idx_all[bi]]['close']],
                 color='#805ad5', linewidth=1.8, alpha=0.5, zorder=3,
                 solid_capstyle='round')

    # 交易点 + 标签（带碰撞避让）
    placed = []   # 已放置标签的 (x0,y0,x1,y1) 像素框

    def try_place(ax, x, y, text, color, candidates):
        """在候选偏移中挑第一个不与已放置标签重叠的位置。"""
        ann = ax.annotate(text, (x, y), textcoords='offset points',
                          ha='center', va='center', fontsize=9.5, color=color,
                          fontweight='bold', zorder=9,
                          bbox=dict(boxstyle='round,pad=0.28', fc='white',
                                    ec=color, alpha=0.92, lw=1.1))
        fig.canvas.draw()
        renderer = fig.canvas.get_renderer()
        bbox = ann.get_window_extent(renderer=renderer)
        for (x0, y0, x1, y1) in placed:
            if not (bbox.x1 < x0 or bbox.x0 > x1 or
                    bbox.y1 < y0 or bbox.y0 > y1):
                ann.remove()
                return None
        placed.append((bbox.x0, bbox.y0, bbox.x1, bbox.y1))
        return ann

    for n, (si, bi, t) in enumerate(pairs):
        win = t['net'] > 0
        col = C_UP if win else C_DOWN
        sp = rows[idx_all[si]]['open']
        ax1.scatter([xs[si]], [sp], marker='v', s=230, color=col, zorder=8,
                    edgecolors='white', linewidths=1.8)
        # 卖出标签：优先向上，逐级避让
        sell_text = '▼卖 %.2f  %+.0f元' % (sp, t['net'])
        got = None
        for dy, ha in ((34, 'center'), (56, 'center'), (34, 'right'),
                       (56, 'right'), (78, 'center')):
            ann = ax1.annotate(sell_text, (xs[si], sp),
                               textcoords='offset points', xytext=(0, dy),
                               ha=ha, va='center', fontsize=9.5, color=col,
                               fontweight='bold', zorder=9,
                               bbox=dict(boxstyle='round,pad=0.28', fc='white',
                                         ec=col, alpha=0.92, lw=1.1))
            fig.canvas.draw()
            bb = ann.get_window_extent(renderer=fig.canvas.get_renderer())
            if all(bb.x1 < x0 or bb.x0 > x1 or bb.y1 < y0 or bb.y0 > y1
                   for (x0, y0, x1, y1) in placed):
                placed.append((bb.x0, bb.y0, bb.x1, bb.y1))
                got = True
                break
            ann.remove()
        if got is None:
            ax1.annotate(sell_text, (xs[si], sp), textcoords='offset points',
                         xytext=(0, 34), ha='center', va='center', fontsize=9.5,
                         color=col, fontweight='bold', zorder=9,
                         bbox=dict(boxstyle='round,pad=0.28', fc='white', ec=col,
                                   alpha=0.92, lw=1.1))

        if bi is not None:
            bp = rows[idx_all[bi]]['close']
            ax1.scatter([xs[bi]], [bp], marker='^', s=230, color=col, zorder=8,
                        edgecolors='white', linewidths=1.8)
            buy_text = '▲买 %.2f' % bp
            for dy, ha in ((-34, 'center'), (-56, 'center'), (-34, 'left'),
                           (-56, 'left'), (-78, 'center')):
                ann = ax1.annotate(buy_text, (xs[bi], bp),
                                   textcoords='offset points', xytext=(0, dy),
                                   ha=ha, va='center', fontsize=9.5, color=col,
                                   fontweight='bold', zorder=9,
                                   bbox=dict(boxstyle='round,pad=0.28', fc='white',
                                             ec=col, alpha=0.92, lw=1.1))
                fig.canvas.draw()
                bb = ann.get_window_extent(renderer=fig.canvas.get_renderer())
                if all(bb.x1 < x0 or bb.x0 > x1 or bb.y1 < y0 or bb.y0 > y1
                       for (x0, y0, x1, y1) in placed):
                    placed.append((bb.x0, bb.y0, bb.x1, bb.y1))
                    break
                ann.remove()

    ax1.set_ylabel('价格 (元)', fontsize=11.5)
    ax1.grid(alpha=0.25, linewidth=0.6)
    ax1.legend(loc='upper right', fontsize=9.5, framealpha=0.92)
    ax1.tick_params(labelbottom=False)
    ax1.margins(x=0.012)
    # Y 轴上下留白，给标注腾地方
    lo = min(rows[i]['low'] for i in idx_all)
    hi = max(rows[i]['high'] for i in idx_all)
    span = hi - lo
    ax1.set_ylim(lo - span * 0.10, hi + span * 0.16)

    # ---------- 子图② MACD ----------
    ax2.bar(xs, [M[i] for i in idx_all],
            color=[C_UP if M[i] >= 0 else C_DOWN for i in idx_all],
            width=0.8, zorder=2)
    ax2.plot(xs, [dif[i] for i in idx_all], color=C_DIF, linewidth=1.3,
             zorder=3, label='DIF')
    ax2.plot(xs, [dea[i] for i in idx_all], color=C_DEA, linewidth=1.3,
             zorder=3, label='DEA')
    ax2.axhline(0, color='#718096', linewidth=1.0)
    seg_start = 0
    for d in show_days:
        ax2.axvline(seg_start, color='#e2e8f0', linewidth=0.9, zorder=1)
        seg_start += len(days[d])
    # 买卖点垂直投影
    for si, bi, t in pairs:
        ax1.axvline(xs[si], color='#805ad5', linewidth=1.0, alpha=0.35, zorder=4)
        ax2.axvline(xs[si], color='#805ad5', linewidth=1.0, alpha=0.35, zorder=4)
        if bi is not None:
            ax2.axvline(xs[bi], color='#805ad5', linewidth=1.0, alpha=0.35, zorder=4)
    ax2.set_title('MACD (12,26,9) · M = DIF − DEA  (柱)   ｜   紫线 = 卖出→接回配对',
                  fontsize=11.5, fontweight='bold', loc='left')
    ax2.set_ylabel('M / DIF / DEA', fontsize=10.5)
    ax2.grid(alpha=0.25, linewidth=0.6)
    ax2.legend(loc='upper left', fontsize=9, framealpha=0.92, ncol=2)
    ax2.set_xticks([p for p, _ in keep_t])
    ax2.set_xticklabels([l for _, l in keep_t], rotation=0, fontsize=9.5)
    ax2.set_xlim(-4, len(idx_all) + 4)
    ax2.set_xlabel('交易日', fontsize=10.5)

    # 顶部统计条
    nets = [t['net'] for t in trades]
    wins = [t for t in trades if t['net'] > 0]
    forced = [t for t in trades if t['forced']]
    stats = ('回测 %d 次 ｜ 胜 %d (%.1f%%) ｜ 合计 %+.0f 元 ｜ 均值 %+.1f 元 ｜ 强制接回 %d 次(亏 %d) ｜ '
             '底仓 %s 元 ｜ 区间 %s ~ %s' %
             (len(trades), len(wins), len(wins) / max(len(trades), 1) * 100,
              sum(nets), sum(nets) / max(len(trades), 1), len(forced),
              len([t for t in forced if t['net'] < 0]), format(capital, ','),
              dkeys[0], dkeys[-1]))
    title = '%s %s · 5分钟 MACD 日内T（先卖后买）回测' % (NAMES.get(code, code), code)
    fig.text(0.055, 0.955, title, fontsize=16.5, fontweight='bold', color='#1a202c')
    fig.text(0.055, 0.918, stats, fontsize=10.5, color='#2d3748')
    fig.text(0.985, 0.955, '▼ 卖出   ▲ 买入   ｜   红 = 盈利单   绿 = 亏损单',
             fontsize=10.5, color='#718096', ha='right')
    fig.text(0.985, 0.918, '执行价 = 信号根下一根开盘 ｜ 14:45 未接回 → 14:45 收盘强制买回',
             fontsize=10, color='#a0aec0', ha='right')
    fig.text(0.5, 0.016, '本分析基于公开信息，不构成投资建议', ha='center',
             fontsize=9.5, color='#a0aec0')

    if not out:
        out = os.path.join(_HERE, '_t_trade_%s_5m.png' % code)
    fig.savefig(out, bbox_inches='tight', facecolor='white')
    plt.close(fig)
    print('已保存:', out)
    print('区间 %s ~ %s | 展示 %d 交易日 | 回测 %d 次' %
          (dkeys[0], dkeys[-1], len(show_days), len(trades)))
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--code', default='601138')
    ap.add_argument('--capital', type=float, default=200000)
    ap.add_argument('--last', type=int, default=None)
    ap.add_argument('--out', default=None)
    ap.add_argument('--period', type=int, default=5)
    ap.add_argument('--zoom', action='store_true', help='只画有交易的交易日')
    ap.add_argument('--label-every', type=int, default=4)
    a = ap.parse_args()
    draw(a.code, a.capital, a.last, a.out, a.period, a.zoom, a.label_every)


if __name__ == '__main__':
    main()
