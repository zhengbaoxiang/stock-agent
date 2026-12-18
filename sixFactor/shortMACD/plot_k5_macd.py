# -*- coding: utf-8 -*-
"""5分钟 K 线（真蜡烛图）+ MACD 双子图（2026-12-17 新建）

用途：日内 T 择时 / 复盘。**画的是 5 分钟 OHLC 蜡烛图**，不是收盘价连线。

用法：
  python plot_k5_macd.py --code 601138 --days 10
  python plot_k5_macd.py --code 601138 --days 10 --trades    # 叠加 v2 日内T买卖点
  python plot_k5_macd.py --code 601138 --days 20 --period 15 --out xxx.png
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

NAMES = {'601138': '工业富联', '002050': '三花智控', '600196': '复星医药',
         '002129': 'TCL中环', '601088': '中国神华', '600900': '长江电力',
         '02600': '中铝H', '09992': '泡泡玛特', '159915': '创业板ETF'}

C_UP = '#e03131'      # 红 = 涨
C_DOWN = '#2f9e44'    # 绿 = 跌
C_DIF = '#1c7ed6'
C_DEA = '#f08c00'
C_MA = '#7048e8'


def draw(code='601138', days=10, period=5, out=None, trades=False, capital=200000,
         date_from=None, date_to=None, compare_m=False, compare_g3=False):
    rows, dif, dea, bar, vm = tb.load_bars(code, period)
    M = [a - b for a, b in zip(dif, dea)]
    dmap = tb.split_days(rows)
    dkeys = sorted(dmap.keys())
    if date_from:
        dkeys = [d for d in dkeys if d >= date_from]
    if date_to:
        dkeys = [d for d in dkeys if d <= date_to]
    show_days = dkeys[-days:] if days else dkeys
    # 日期间插入 GAP 个空位，给 X 轴标签留空间
    GAP = 3
    idx_all = []
    day_slot = {}          # 日期 → 该日在 x 轴上的起始位置
    seg_len = {}           # 日期 → 该日占用的 x 长度
    pos = 0
    for n, d in enumerate(show_days):
        seg = dmap[d]
        day_slot[d] = pos
        seg_len[d] = len(seg)
        idx_all.extend(seg)
        pos += len(seg) + (GAP if n < len(show_days) - 1 else 0)
    xs_all = list(range(len(idx_all)))   # 蜡烛在 idx_all 上的位置

    # 蜡烛图用的 x 坐标：每个交易日内部连续，日期间跳过 GAP
    cx = []
    pos = 0
    for n, d in enumerate(show_days):
        seg = dmap[d]
        for j in range(len(seg)):
            cx.append(pos + j)
        pos += len(seg) + (GAP if n < len(show_days) - 1 else 0)
    total_x = pos

    trades_map = {}
    if trades:
        v4 = _load('t_trade_v4')
        _opts = {'fixed_shares': 50000} if code == '159915' else {}
        for t in v4.sim(code, capital, _opts, period, date_from, date_to):
            trades_map.setdefault(t['day'], []).append(t)

    # 🆕 对比组标记：M衰减直卖 + p30(M)
    cmp_map = {}
    if trades and (compare_m or compare_g3):
        v4c = _load('t_trade_v4')
        _copts = ({'sell_on_m_decay': True, 'p30_source': 'M',
                   'need_m_p30': True} if compare_m else
                  {'sell_on_m_decay': True, 'need_dif_p30': True,
                   'p30_source': 'dif', 'buy_need_m_rising': True})
        for t in v4c.sim(code, capital, _copts, period, date_from, date_to):
            cmp_map.setdefault(t['day'], []).append(t)
    plt.rcParams['font.sans-serif'] = ['Microsoft YaHei', 'SimHei']
    plt.rcParams['axes.unicode_minus'] = False

    fig = plt.figure(figsize=(18, 10.5), dpi=130)
    gs = fig.add_gridspec(2, 1, height_ratios=[2.5, 1], hspace=0.08,
                          left=0.05, right=0.988, top=0.865, bottom=0.075)
    ax1 = fig.add_subplot(gs[0])
    ax2 = fig.add_subplot(gs[1], sharex=ax1)

    xs = cx

    # ================= 子图① 5分钟蜡烛图 =================
    width = 0.62
    for x, i in zip(cx, idx_all):
        r = rows[i]
        o, c, h, l = r['open'], r['close'], r['high'], r['low']
        col = C_UP if c >= o else C_DOWN
        ax1.plot([x, x], [l, h], color=col, linewidth=0.75, zorder=2,
                 solid_capstyle='butt')
        body = abs(c - o)
        height = body if body > 1e-9 else max(abs(o) * 0.0004, 0.01)
        ax1.add_patch(Rectangle((x - width / 2, min(o, c)), width, height,
                                facecolor=col, edgecolor=col, linewidth=0.5,
                                zorder=3, alpha=0.95))

    # 日内分隔线 + 日均价
    for d in show_days:
        s0 = day_slot[d]
        seg = dmap[d]
        ax1.axvline(s0, color='#a0aec0', linewidth=1.0, alpha=0.55, zorder=1)
        avg = sum(rows[i]['close'] for i in seg) / len(seg)
        ax1.plot([s0, s0 + len(seg) - 1], [avg, avg],
                 color='#3182ce', linewidth=0.9, linestyle='--', alpha=0.65,
                 zorder=2)

    # 交易点（可选）：卖出 = 蓝色 S，买入 = 红色 B，armed 阶段 = 空心小圈
    if trades:
        placed = []

        def place(x, y, text, color, offs, ax=None):
            tgt = ax if ax is not None else ax1
            for dx, dy, ha in offs:
                ann = tgt.annotate(text, (x, y), textcoords='offset points',
                                   xytext=(dx, dy), ha=ha, va='center',
                                   fontsize=8.5, color=color, fontweight='bold',
                                   zorder=9,
                                   bbox=dict(boxstyle='round,pad=0.22',
                                             fc='white', ec=color, alpha=0.95,
                                             lw=1.1))
                fig.canvas.draw()
                bb = ann.get_window_extent(renderer=fig.canvas.get_renderer())
                if all(bb.x1 < x0 or bb.x0 > x1 or bb.y1 < y0 or bb.y0 > y1
                       for (x0, y0, x1, y1) in placed):
                    placed.append((bb.x0, bb.y0, bb.x1, bb.y1))
                    return
                ann.remove()

        def idx_of(dt):
            return next((k for k, i in enumerate(idx_all) if rows[i]['dt'] == dt),
                        None)

        C_S = '#1864ab'   # 蓝 = 卖出
        C_B = '#c92a2a'   # 红 = 买入
        C_A = '#b7791f'   # 棕 = armed（阶段A 已触发）

        for d in show_days:
            for t in trades_map.get(d, []):
                si = idx_of(t['sell_dt'])
                bi = idx_of(t['buy_dt']) if len(t['buy_dt']) == 16 else None
                if si is None:
                    continue
                # —— armed（阶段A：M 已触发）——
                ai = idx_of(t.get('armed_dt', '')) if t.get('armed_dt') else None
                if ai is not None:
                    ap = rows[idx_all[ai]]['close']
                    ax1.scatter([cx[ai]], [ap], marker='o', s=42,
                                facecolor='none', edgecolors=C_A, linewidths=1.4,
                                zorder=8)
                    ax2.scatter([cx[ai]], [M[idx_all[ai]]], marker='o', s=32,
                                facecolor='none', edgecolors=C_A, linewidths=1.2,
                                zorder=7)
                    place(cx[ai], ap, 'A', C_A,
                          [(0, -18, 'center'), (0, 20, 'center'), (-14, -18, 'right')])
                # —— 卖出 S（蓝）——
                sp = rows[idx_all[si]]['open']
                ax1.scatter([cx[si]], [sp], marker='v', s=58, color=C_S,
                            edgecolors='white', linewidths=0.9, zorder=9)
                ax2.scatter([cx[si]], [M[idx_all[si]]], marker='v', s=48,
                            color=C_S, edgecolors='white', linewidths=0.8, zorder=8)
                place(cx[si], sp, 'S%.2f' % sp, C_S,
                      [(0, 22, 'center'), (0, 36, 'center'), (-14, 22, 'right'),
                       (0, -22, 'center'), (-14, -22, 'right')])
                # —— 买入 B（红）——
                if bi is not None:
                    bp = rows[idx_all[bi]]['close']
                    ax1.scatter([cx[bi]], [bp], marker='^', s=58, color=C_B,
                                edgecolors='white', linewidths=0.9, zorder=9)
                    ax2.scatter([cx[bi]], [M[idx_all[bi]]], marker='^', s=48,
                                color=C_B, edgecolors='white', linewidths=0.8, zorder=8)
                    place(cx[bi], bp, 'B%.2f' % bp, C_B,
                          [(0, -22, 'center'), (0, -36, 'center'), (14, -22, 'left'),
                           (0, 22, 'center'), (14, 22, 'left')])

        # —— 🆕 对比组：M衰减直卖 + p30(M)（绿菱形=卖出，橙菱形=买入）——
        C_CS = '#2f9e44'   # 绿 = 对比组卖出
        C_CB = '#e8590c'   # 橙 = 对比组买入
        for d in show_days:
            for t in cmp_map.get(d, []):
                si = idx_of(t['sell_dt'])
                bi = idx_of(t['buy_dt']) if len(t['buy_dt']) == 16 else None
                if si is None:
                    continue
                sp = rows[idx_all[si]]['open']
                ax1.scatter([cx[si]], [sp], marker='D', s=52, color=C_CS,
                            edgecolors='white', linewidths=0.9, zorder=9)
                ax2.scatter([cx[si]], [M[idx_all[si]]], marker='D', s=42,
                            color=C_CS, edgecolors='white', linewidths=0.8, zorder=8)
                place(cx[si], sp, 'M%.2f' % sp, C_CS,
                      [(0, 22, 'center'), (0, 36, 'center'), (-14, 22, 'right'),
                       (0, -22, 'center'), (-14, -22, 'right')])
                if bi is not None:
                    bp = rows[idx_all[bi]]['close']
                    ax1.scatter([cx[bi]], [bp], marker='D', s=52, color=C_CB,
                                edgecolors='white', linewidths=0.9, zorder=9)
                    ax2.scatter([cx[bi]], [M[idx_all[bi]]], marker='D', s=42,
                                color=C_CB, edgecolors='white', linewidths=0.8, zorder=8)
                    place(cx[bi], bp, 'm%.2f' % bp, C_CB,
                          [(0, -22, 'center'), (0, -36, 'center'), (14, -22, 'left'),
                           (0, 22, 'center'), (14, 22, 'left')])

    # 图例（含 S/B）
    handles = [Line2D([0], [0], color=C_UP, lw=6, label='阳线(收>开)'),
               Line2D([0], [0], color=C_DOWN, lw=6, label='阴线(收<开)'),
               Line2D([0], [0], color='#3182ce', lw=1.2, ls='--', label='当日均价')]
    if trades:
        handles += [
            Line2D([0], [0], marker='v', color='none', markerfacecolor='#1864ab',
                   markeredgecolor='white', markersize=8, label='S 卖出'),
            Line2D([0], [0], marker='^', color='none', markerfacecolor='#c92a2a',
                   markeredgecolor='white', markersize=8, label='B 买入'),
            Line2D([0], [0], marker='o', color='none', markerfacecolor='none',
                   markeredgecolor='#b7791f', markersize=6, label='A armed(M先动)')]
        if compare_m or compare_g3:
            _lab = ('对比组 M卖出(M衰减直卖+p30M)' if compare_m
                    else 'G3 卖出(M衰减直卖+p30DIF)')
            handles += [
                Line2D([0], [0], marker='D', color='none', markerfacecolor='#2f9e44',
                       markeredgecolor='white', markersize=7, label=_lab),
                Line2D([0], [0], marker='D', color='none', markerfacecolor='#e8590c',
                       markeredgecolor='white', markersize=7,
                       label='G3 买入' if compare_g3 else '对比组 M买入')]
    ax1.legend(handles=handles, loc='upper left', fontsize=9.5, framealpha=0.92,
               ncol=3 if not trades else 5)

    ax1.set_ylabel('价格 (元)', fontsize=11.5)
    ax1.grid(alpha=0.22, linewidth=0.55)
    ax1.tick_params(labelbottom=False)
    ax1.margins(x=0.008)

    # ================= 子图② MACD =================
    ax2.bar(xs, [M[i] for i in idx_all],
            color=[C_UP if M[i] >= 0 else C_DOWN for i in idx_all],
            width=0.7, zorder=2)
    ax2.plot(xs, [dif[i] for i in idx_all], color=C_DIF, linewidth=1.25,
             zorder=3, label='DIF')
    ax2.plot(xs, [dea[i] for i in idx_all], color=C_DEA, linewidth=1.25,
             zorder=3, label='DEA')
    ax2.axhline(0, color='#4a5568', linewidth=0.9)
    for d in show_days:
        ax2.axvline(day_slot[d], color='#a0aec0', linewidth=1.0, alpha=0.55,
                    zorder=1)

    # 🆕 p30 门槛线：前4日+今日至今 所有正DIF 的前30%门槛
    #    卖出信号要求 DIF > p30 → 用虚线画出，可直观看到过滤是否起作用
    try:
        v4m = _load('t_trade_v4')
        d30 = v4m.build(code, period, {'need_dif_p30': True})
        seg30 = d30['days']
        prev30 = {}
        dk30 = sorted(seg30.keys())
        _p30_labeled = False
        _pos_of = {v: n for n, v in enumerate(idx_all)}
        for di, dd in enumerate(dk30):
            lo = max(0, di - 4)
            prev30[dd] = [i for dd2 in dk30[lo:di] for i in seg30[dd2]]
        for d in show_days:
            if d not in seg30:
                continue
            seg = seg30[d]
            prev_pos = sorted([d30['dif'][i] for i in prev30.get(d, [])
                               if d30['dif'][i] > 0])
            pts_x, pts_y = [], []
            for k, i in enumerate(seg):
                pool = prev_pos + [d30['dif'][j] for j in seg[:k + 1]
                                    if d30['dif'][j] > 0]
                if not pool:
                    continue
                pool.sort()
                cut = max(0, min(len(pool) - 1, int(round(len(pool) * 0.7)) - 1))
                # x 坐标：当日内的第 k 根在 cx 上的位置
                ai = _pos_of.get(i)
                if ai is not None:
                    pts_x.append(cx[ai])
                    pts_y.append(pool[cut])
            if pts_x:
                ax2.plot(pts_x, pts_y, color='#9c36b5', linewidth=1.2,
                         ls='--', alpha=0.75, zorder=4,
                         label='p30 门槛（DIF 前30%）' if not _p30_labeled else None)
                _p30_labeled = True
    except Exception:
        pass

    # 🆕 p30(M) 门槛线（对比组用）：前4日+今日至今 所有正M 的前30%门槛
    if compare_m:
        try:
            v4m2 = _load('t_trade_v4')
            dm2 = v4m2.build(code, period, {'p30_source': 'M', 'need_m_p30': True})
            segm = dm2['days']
            dkm = sorted(segm.keys())
            prevm = {}
            for di, dd in enumerate(dkm):
                lo = max(0, di - 4)
                prevm[dd] = [i for dd2 in dkm[lo:di] for i in segm[dd2]]
            _lbl = False
            _posm = {v: n for n, v in enumerate(idx_all)}
            for d in show_days:
                if d not in segm:
                    continue
                seg = segm[d]
                prev_pos = sorted([dm2['M'][i] for i in prevm.get(d, [])
                                   if dm2['M'][i] > 0])
                pts_x, pts_y = [], []
                for k, i in enumerate(seg):
                    pool = prev_pos + [dm2['M'][j] for j in seg[:k + 1]
                                       if dm2['M'][j] > 0]
                    if not pool:
                        continue
                    pool.sort()
                    cut = max(0, min(len(pool) - 1,
                                     int(round(len(pool) * 0.7)) - 1))
                    ai = _posm.get(i)
                    if ai is not None:
                        pts_x.append(cx[ai])
                        pts_y.append(pool[cut])
                if pts_x:
                    ax2.plot(pts_x, pts_y, color='#e8590c', linewidth=1.2,
                             ls=':', alpha=0.8, zorder=4,
                             label='p30 门槛（M 前30%）' if not _lbl else None)
                    _lbl = True
        except Exception:
            pass

    ax2.set_title('MACD (12,26,9) · 柱 = (DIF − DEA) × 2', fontsize=11.5,
                  fontweight='bold', loc='left')
    ax2.set_ylabel('MACD', fontsize=10.5)
    ax2.grid(alpha=0.22, linewidth=0.55)
    ax2.legend(loc='upper left', fontsize=9, framealpha=0.92, ncol=2)

    # X 轴：只标日期（每天一个），日内时刻用浅色竖线网格表示
    ticks, labels = [], []
    for d in show_days:
        ticks.append(day_slot[d] + len(dmap[d]) / 2.0)
        labels.append(d[5:])
    ax2.set_xticks(ticks)
    ax2.set_xticklabels(labels, rotation=45, fontsize=9, ha='right')
    ax2.set_xlim(-3, total_x + 3)
    ax2.set_xlabel('交易日', fontsize=10.5, labelpad=6)
    # 日内时刻参考线（11:30 / 14:00 / 收盘）
    for d in show_days:
        s0 = day_slot[d]
        seg = dmap[d]
        for off, lab in ((24, '11:30'), (36, '14:00')):
            if off < len(seg):
                ax2.axvline(s0 + off, color='#b0bec5', lw=0.5, ls=':', alpha=0.75, zorder=1)
    # 标题
    name = NAMES.get(code, code)
    fig.text(0.05, 0.952, '%s %s · %d分钟 K线 + MACD' % (name, code, period),
             fontsize=17, fontweight='bold', color='#1a202c')
    sub = ('区间 %s ~ %s ｜ %d 个交易日 ｜ %d 根K线 ｜ 红涨绿跌 ｜ 蓝虚线=当日均价'
           % (show_days[0], show_days[-1], len(show_days), len(idx_all)))
    if trades:
        sub += ' ｜ S=卖出(蓝) B=买入(红)'
    fig.text(0.05, 0.918, sub, fontsize=10.5, color='#4a5568')

    # 回测统计条（--trades 时）
    if trades:
        tv = _load('t_trade_v4')
        _legacy = (code == '601138')     # 富联沿用固定 3000 股/笔旧口径
        SH = 3000 if _legacy else None
        all_t = tv.sim(code, capital, {}, period)
        win_t = [t for t in all_t if t['day'] in show_days]
        if win_t:
            nets = []
            for t in win_t:
                if not _legacy:
                    SH = t['shares']      # ETF：按 capital 折股（20万底仓），成本用 sim 的 net
                    nets.append(t['net'])
                    continue
                gross = (t['sell_px'] - t['buy_px']) * SH
                net = gross - tb.cost_sell(t['sell_px'] * SH, code) \
                    - tb.cost_buy(t['buy_px'] * SH, code)
                nets.append(net)
            SH = SH or 0
            wins_n = len([n for n in nets if n > 0])
            idx_all_full = [i for d in sorted(dmap.keys())
                            if show_days[0] <= d <= show_days[-1]
                            for i in dmap[d]]
            avg10 = sum(rows[i]['close'] for i in idx_all_full) / len(idx_all_full)
            base_val = avg10 * SH
            stat = ('%d日内 T 成功 %d/%d 次 (%.0f%%) ｜ 单次均收益 %+.0f 元 ｜ '
                    '合计 %+.0f 元 ｜ 相对区间均价 %.2f 元成本降幅 %.3f%% ｜ 每次 %d 股'
                    % (len(show_days), wins_n, len(nets),
                       wins_n / max(len(nets), 1) * 100,
                       sum(nets) / max(len(nets), 1), sum(nets), avg10,
                       sum(nets) / base_val * 100, SH))
            fig.text(0.05, 0.888, stat, fontsize=11, fontweight='bold',
                     color='#1a365d')
            _v4d = _load('t_trade_v4')
            _sb = _v4d.DEF.get('sell_before_map', {}).get(code, _v4d.DEF['sell_before'])
            sub2 = ('基准G0：M衰减直卖(≤%s) ｜ M见底→DIF止跌+M回升 或 14:00后跌0.5%% 接回 '
                    '｜ 14:45强制 ｜ 蓝S=卖出 红B=买入' % _sb)
            fig.text(0.05, 0.862, sub2, fontsize=9.8, color='#4a5568')
    fig.text(0.5, 0.014, '本分析基于公开信息，不构成投资建议', ha='center',
             fontsize=9.5, color='#a0aec0')

    if not out:
        out = os.path.join(_HERE, '_k%d_%s_%dm.png' % (days, code, period))
    fig.savefig(out, bbox_inches='tight', facecolor='white')
    plt.close(fig)
    print('已保存:', out)
    print('%s %s | %d分钟 | %s ~ %s | %d 交易日 | %d 根'
          % (name, code, period, show_days[0], show_days[-1],
             len(show_days), len(idx_all)))
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--code', default='601138')
    ap.add_argument('--days', type=int, default=10)
    ap.add_argument('--period', type=int, default=5)
    ap.add_argument('--out', default=None)
    ap.add_argument('--trades', action='store_true')
    ap.add_argument('--capital', type=float, default=200000)
    ap.add_argument('--from', dest='date_from', default=None)
    ap.add_argument('--to', dest='date_to', default=None)
    ap.add_argument('--compare-m', action='store_true',
                    help='叠加对比组（M衰减直卖 + p30M）标记')
    ap.add_argument('--compare-g3', action='store_true',
                    help='叠加第三组（M衰减直卖 + p30DIF + 买入双回暖）标记')
    a = ap.parse_args()
    draw(a.code, a.days, a.period, a.out, a.trades, a.capital, a.date_from, a.date_to,
         a.compare_m, a.compare_g3)


if __name__ == '__main__':
    main()
