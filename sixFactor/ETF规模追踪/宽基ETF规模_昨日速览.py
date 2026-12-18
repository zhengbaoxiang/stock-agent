#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""
宽基ETF规模 · 昨日速览（每日 9:00 自动化主脚本）

复用「宽基ETF净申赎_复刻同花顺.py」的增量缓存（交易所官方份额 + 单位净值），
先增量拉最新数据，再算最新已披露交易日相对前一日的规模三分解，输出一段总结。

口径（核心）：
  总规模变化 = 申赎贡献 + 指数贡献
    申赎贡献 = (今份额 − 昨份额) × 今净值      → 真实资金进出
    指数贡献 = (今净值 − 昨净值) × 昨份额      → 净值重估，零资金进出
  规模 = 份额 × 单位净值

边界：
  - ETF 申赎份额 T+1 披露，"昨日" = 最新已披露交易日，非当日盘中
  - 9:00 跑拿到的是上一交易日完整份额；当日盘中份额不会跳动
  - 指数贡献是净值重估，规模涨 ≠ 有人买
  - 「主力」= ETF 申赎资金 ≠ 二级市场主力席位

用法：
  python 宽基ETF规模_昨日速览.py            # 增量拉数 + 昨日速览
  python 宽基ETF规模_昨日速览.py --no-pull   # 只读缓存，不拉数（调试用）
"""
import argparse
import json
import os
import sys
from datetime import datetime

import 宽基ETF净申赎_复刻同花顺 as base

HERE = os.path.dirname(os.path.abspath(__file__))
CACHE_FILE = os.path.join(HERE, '宽基ETF净申赎_cache.json')

CATS = [
    ('沪深300', ['510300', '510310', '510330', '159919']),
    ('创业板', ['159915', '159952']),   # 12/14 加入 159952 广发，覆盖率75%→87%
    ('科创板', ['588000', '588080']),   # 12/14 加入 588080 易方达，覆盖率54%→87%
    ('上证50', ['510050']),
    ('中证1000', ['512100']),
    ('中证500', ['510500']),
]


def common_dates(shares, nav, codes):
    """份额与净值都齐全的共同交易日"""
    s = set(shares.get(codes[0], {}))
    for c in codes[1:]:
        s &= set(shares.get(c, {}))
    for c in codes:
        s &= set(nav.get(c, {}))
    return sorted(s)


def signal(delta_share_pct, price_pct):
    """份额变动为准的信号"""
    if delta_share_pct is None:
        return '—'
    if abs(delta_share_pct) <= 0.3:
        return '净值重估'
    if delta_share_pct > 0 and price_pct < 0:
        return '抄底流入'
    if delta_share_pct > 0 and price_pct >= 0:
        return '追高流入'
    return '流出'


def analyze(shares, nav):
    codes = [c for _, cs in CATS for c in cs]
    dates = common_dates(shares, nav, codes)
    if len(dates) < 2:
        return None
    T, P = dates[-1], dates[-2]

    rows = []
    tot = {'scale': 0.0, 'shen': 0.0, 'idx': 0.0, 'scale_t': 0.0, 'scale_p': 0.0}
    for cat, cs in CATS:
        scale_t = scale_p = shen = idx = 0.0
        for c in cs:
            s1, s0 = shares[c][T], shares[c][P]
            n1, n0 = nav[c][T], nav[c][P]
            scale_t += s1 * n1 / 1e8
            scale_p += s0 * n0 / 1e8
            shen += (s1 - s0) * n1 / 1e8
            idx += (n1 - n0) * s0 / 1e8
        dsh = sum(shares[c][T] - shares[c][P] for c in cs)
        sh_pct = sum((shares[c][T] - shares[c][P]) / shares[c][P] for c in cs) / len(cs) * 100
        pr_pct = sum((nav[c][T] - nav[c][P]) / nav[c][P] for c in cs) / len(cs) * 100
        rows.append({
            'cat': cat, 'codes': cs,
            'scale_t': scale_t, 'scale_p': scale_p, 'chg': scale_t - scale_p,
            'shen': shen, 'idx': idx, 'sh_pct': sh_pct, 'pr_pct': pr_pct,
            'sig': signal(sh_pct, pr_pct),
        })
        tot['scale'] += scale_t - scale_p
        tot['shen'] += shen
        tot['idx'] += idx
        tot['scale_t'] += scale_t
        tot['scale_p'] += scale_p
    return {'T': T, 'P': P, 'rows': rows, 'tot': tot}


def timing_signal(c, T):
    """老大定稿择时纪律：滚动5日累计净申购 ±500亿 → 逃顶/分批买入/中性。
    从缓存现算每日净申购（份额差×当日净值），保证与缓存同步、不依赖 CSV。"""
    codes = [c0 for _, cs in CATS for c0 in cs]
    shares, nav = c['shares'], c['nav']
    dates = common_dates(shares, nav, codes)
    if len(dates) < 6:
        return '择时信号：数据不足（<6个交易日），暂不判断。'
    net = {}
    for i in range(1, len(dates)):
        d0, d1 = dates[i - 1], dates[i]
        v = 0.0
        for code in codes:
            if d0 in shares.get(code, {}) and d1 in shares.get(code, {}) and d1 in nav.get(code, {}):
                v += (shares[code][d1] - shares[code][d0]) * nav[code][d1] / 1e8
        net[d1] = v
    if T not in net:
        return '择时信号：数据日对齐失败，暂不判断。'
    recent = [dates[i] for i in range(len(dates) - 5, len(dates))]
    roll5 = sum(net[d] for d in recent)
    idx_s = c.get('index', {})
    ixs = sorted(idx_s)
    if not ixs:
        return '择时信号：无指数数据，暂不判断。'
    lo, hi = min(idx_s[d] for d in ixs), max(idx_s[d] for d in ixs)
    cur = idx_s.get(T, idx_s[ixs[-1]])
    pos = (cur - lo) / (hi - lo) * 100 if hi > lo else 50

    head = '**择时信号**（老大定稿 · 滚动5日累计 ±500亿）：近5日累计净申购 %s亿，指数 %s 处两年分位 %.0f%%。' % (
        fmt(roll5), fmt(cur, False), pos)
    if roll5 <= -500:
        return head + ('🔴 **连续大额流出 → 逃顶信号**：历史38次样本100%发生在分位>70%高位，后60日平均−3.35%、上涨胜率仅16%。建议减仓，不赌反弹。')
    if roll5 >= 500:
        return head + ('🟢 **连续大额买入 → 相对低位可分批**：历史41次样本分位均值44%、0%在高位，后60日+2.69%；但买后5日中位−0.09%，短期还要磨——分批买，禁一把梭。')
    return head + '未达±500亿门槛，无强信号（中性噪音区）。'


def fmt(v, sign=True):
    return ('%+.1f' % v) if sign else ('%.1f' % v)


def build_summary(a, cache):
    T, tot = a['T'], a['tot']
    # 主导因子
    if abs(tot['shen']) < 1:
        driver = '申赎基本持平，规模变化几乎全部来自净值重估'
    elif abs(tot['idx']) < abs(tot['shen']) * 0.4:
        driver = '规模变化由申赎资金主导'
    elif abs(tot['shen']) < abs(tot['idx']) * 0.4:
        driver = '规模变化由净值重估主导（价格涨跌，零资金进出）'
    else:
        driver = '申赎与净值重估共同作用'

    lines = []
    lines.append('【宽基ETF规模 · 昨日速览】数据日 %s（份额 T+1 披露，非当日盘中）' % T)
    lines.append('')
    lines.append('**结论**：11 只宽基总规模 %s 亿，较前日 %s 亿 = 申赎 %s 亿（真实资金）+ 指数重估 %s 亿（零资金进出）。%s。'
                 % (fmt(tot['scale_t'], False), fmt(tot['scale']), fmt(tot['shen']),
                    fmt(tot['idx']), driver))

    # 申赎流入/流出分类点名
    ins = [(r['cat'], r['shen']) for r in a['rows'] if r['shen'] >= 10]
    outs = [(r['cat'], r['shen']) for r in a['rows'] if r['shen'] <= -10]
    if ins:
        lines.append('申赎流入：%s；' % '、'.join('%s %s亿' % (c, fmt(v)) for c, v in sorted(ins, key=lambda x: -x[1])))
    if outs:
        lines.append('申赎流出：%s；' % '、'.join('%s %s亿' % (c, fmt(v)) for c, v in sorted(outs, key=lambda x: x[1])))

    lines.append('')
    lines.append('| 类别 | 规模(亿) | 规模变化 | 申赎贡献 | 指数贡献 | 份额% | 信号 |')
    lines.append('|---|---:|---:|---:|---:|---:|:---:|')
    for r in a['rows']:
        lines.append('| %s | %s | %s | %s | %s | %s | %s |'
                     % (r['cat'], fmt(r['scale_t'], False), fmt(r['chg']), fmt(r['shen']),
                        fmt(r['idx']), fmt(r['sh_pct']), r['sig']))
    lines.append('| **合计** | **%s** | **%s** | **%s** | **%s** | | |'
                 % (fmt(tot['scale_t'], False), fmt(tot['scale']), fmt(tot['shen']), fmt(tot['idx'])))

    lines.append('')
    lines.append(timing_signal(cache, T))
    lines.append('')
    lines.append('**边界**：申赎贡献=(今份额−昨份额)×今净值=真金白银；指数贡献=(今净值−昨净值)×昨份额=净值重估，规模涨≠有人买。'
                 '份额 T+1 披露，"昨日"=最新已披露交易日；当日 9:00 拿到的是上一交易日完整数据，盘中份额不跳。'
                 '「主力」指 ETF 申赎资金，非二级市场主力席位。信号以份额变动为准（|份额变动|≤0.3% 记净值重估）。')
    return '\n'.join(lines)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--no-pull', action='store_true', help='只读缓存不拉数（调试用）')
    args = ap.parse_args()

    if not args.no_pull:
        base.refresh_data(days=730, full=False)

    with open(CACHE_FILE, encoding='utf-8') as f:
        c = json.load(f)
    a = analyze(c['shares'], c['nav'])
    if not a:
        base.log('共同交易日不足，无法分析')
        sys.exit(1)

    summary = build_summary(a, c)
    print('\n' + summary + '\n')

    date_tag = datetime.now().strftime('%Y-%m-%d')
    md_path = os.path.join(HERE, '宽基ETF规模_昨日速览_%s.md' % date_tag)
    with open(md_path, 'w', encoding='utf-8') as f:
        f.write(summary + '\n')
    base.log('摘要已保存', os.path.basename(md_path), len(summary), '字符')


if __name__ == '__main__':
    main()
