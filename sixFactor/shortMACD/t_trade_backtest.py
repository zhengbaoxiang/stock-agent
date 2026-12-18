# -*- coding: utf-8 -*-
"""日内 T（先卖后买）回测 · 5 分钟 MACD 口径（2026-12-17 新建）

**目标**（老大原话口径）：
  持有底仓 → 当日冲高向上时**先卖出** → 当日跳水后**接回** → 必须完成一次完整 T
  · 当日没机会 → 可不做 T
  · 卖出后收盘前**必须接回**，总股数不能变
  · 目的：降低持仓成本

**规则框架**
  卖出触发：5 分钟 MACD 死叉（可叠加过滤条件）
  接回触发：卖出后出现的 5 分钟 MACD 金叉
  强制接回：14:45 未接回则按 14:45 收盘价买回（保证总股数不变）
  执行价：信号根**下一根开盘价**（保守，避免用当根收盘价自欺）

**成本口径**（可调）
  卖出：佣金 0.025%(最低5元) + 印花税 0.05% + 过户费 0.001%
  买入：佣金 0.025%(最低5元) + 过户费 0.001%
  合计约 0.10%（双边）

用法：
  python t_trade_backtest.py --code 601138 --capital 200000
  python t_trade_backtest.py --code 601138 --grid
"""
import argparse
import importlib.util
import os

_HERE = os.path.dirname(os.path.abspath(__file__))
_spec = importlib.util.spec_from_file_location('min_macd', os.path.join(_HERE, 'min_macd.py'))
min_macd = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(min_macd)

COMMISSION = 0.00025
COMMISSION_MIN = 5.0
STAMP = 0.0005
TRANSFER = 0.00001


def round_lot(shares):
    return int(shares // 100) * 100


# 🆕 ETF 交易成本口径（2026-12-18）：ETF 免印花税、免过户费，只有佣金
ETF_CODES = {'159915'}


def cost_sell(amount, code=None):
    if code in ETF_CODES:
        return max(amount * COMMISSION, COMMISSION_MIN)
    return max(amount * COMMISSION, COMMISSION_MIN) + amount * STAMP + amount * TRANSFER


def cost_buy(amount, code=None):
    if code in ETF_CODES:
        return max(amount * COMMISSION, COMMISSION_MIN)
    return max(amount * COMMISSION, COMMISSION_MIN) + amount * TRANSFER


def load_bars(code, period=5):
    rows = min_macd.fetch_minutes(code, period)
    dif, dea, bar = min_macd.calc_macd(rows)
    vm = min_macd.vol_ma(rows, 12)
    return rows, dif, dea, bar, vm


def split_days(rows):
    days = {}
    for i, r in enumerate(rows):
        days.setdefault(r['dt'][:10], []).append(i)
    return days


def sim_day(idx_list, rows, dif, dea, bar, vm, capital, opts):
    """回测单日。返回 dict 或 None（当日无机会）。"""
    # 底仓股数：按当日均价估
    avg_price = sum(rows[i]['close'] for i in idx_list) / len(idx_list)
    shares = round_lot(capital / avg_price)
    if shares <= 0:
        return None

    # 找卖出信号：死叉
    sell_i = None
    for k in range(1, len(idx_list)):
        i = idx_list[k]
        j = idx_list[k - 1]
        if not (dif[j] >= dea[j] and dif[i] < dea[i]):
            continue
        if opts.get('after_time') and rows[i]['dt'][11:] < opts['after_time']:
            continue
        if opts.get('need_above_open') and rows[i]['close'] <= rows[idx_list[0]]['open']:
            continue
        if opts.get('need_hold_above') and rows[i]['close'] <= avg_price:
            continue
        if opts.get('max_from_high') is not None:
            hi = max(rows[x]['high'] for x in idx_list[:k + 1])
            if (hi - rows[i]['close']) / hi * 100 > opts['max_from_high']:
                continue
        sell_i = i
        break
    if sell_i is None:
        return None

    # 执行价：信号根下一根开盘
    si = idx_list.index(sell_i)
    if si + 1 >= len(idx_list):
        return None
    exec_i = idx_list[si + 1]
    sell_price = rows[exec_i]['open']

    # 接回：卖出后出现的金叉
    buy_i = None
    forced = False
    for k in range(si + 1, len(idx_list)):
        i = idx_list[k]
        j = idx_list[k - 1]
        if dif[j] <= dea[j] and dif[i] > dea[i]:
            if rows[i]['dt'][11:] > '14:45':
                break
            buy_i = i
            break
    if buy_i is not None:
        bi = idx_list.index(buy_i)
        if bi + 1 < len(idx_list):
            buy_price = rows[idx_list[bi + 1]]['open']
        else:
            buy_price = rows[idx_list[bi]]['close']
    else:
        forced = True
        # 强制接回：14:45 那根收盘
        tgt = [i for i in idx_list if rows[i]['dt'][11:] <= '14:45']
        buy_price = rows[tgt[-1]]['close'] if tgt else rows[idx_list[-1]]['close']

    sell_amt = sell_price * shares
    buy_amt = buy_price * shares
    gross = (sell_price - buy_price) * shares
    net = gross - cost_sell(sell_amt) - cost_buy(buy_amt)

    day_hi = max(rows[i]['high'] for i in idx_list)
    day_lo = min(rows[i]['low'] for i in idx_list)
    return {
        'sell_dt': rows[exec_i]['dt'], 'sell_px': sell_price,
        'buy_dt': rows[buy_i]['dt'] if buy_i else '14:45(强制)',
        'buy_px': buy_price, 'shares': shares,
        'gross': gross, 'net': net, 'forced': forced,
        'day_hi': day_hi, 'day_lo': day_lo,
        'capture_hi': (day_hi - sell_price) / day_hi * 100,
        'capture_lo': (buy_price - day_lo) / day_lo * 100,
        'day_range_pct': (day_hi - day_lo) / day_lo * 100,
    }


def run(code, capital, opts, period=5):
    rows, dif, dea, bar, vm = load_bars(code, period)
    days = split_days(rows)
    results = []
    for d in sorted(days.keys()):
        r = sim_day(days[d], rows, dif, dea, bar, vm, capital, opts)
        if r:
            r['day'] = d
            results.append(r)
    return results


def report(name, res):
    if not res:
        print('%s：无交易' % name)
        return
    nets = [r['net'] for r in res]
    wins = [r for r in res if r['net'] > 0]
    forced = [r for r in res if r['forced']]
    avg = sum(nets) / len(nets)
    tot = sum(nets)
    print('%-34s 交易 %2d 次 | 胜 %2d 次(%4.1f%%) | 合计 %+8.0f 元 | 单次均值 %+7.1f 元'
          % (name, len(res), len(wins), len(wins) / len(res) * 100, tot, avg))
    print('    强制接回 %d 次（其中 %d 次亏损，合计 %+.0f 元）'
          % (len(forced), len([r for r in forced if r['net'] < 0]),
             sum(r['net'] for r in forced)))
    if wins:
        print('    盈利单均值 %+.1f 元｜最差 %.1f 元｜最好 %.1f 元'
              % (sum(r['net'] for r in wins) / len(wins),
                 min(nets), max(nets)))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--code', default='601138')
    ap.add_argument('--capital', type=float, default=200000)
    ap.add_argument('--period', type=int, default=5)
    ap.add_argument('--grid', action='store_true')
    ap.add_argument('--detail', action='store_true')
    a = ap.parse_args()

    print('=== %s · 日内T回测 · %d分钟MACD · 底仓 %s 元 ==='
          % (a.code, a.period, format(a.capital, ',')))

    if a.grid:
        variants = [
            ('V0 裸信号（死叉卖/金叉接）', {}),
            ('V1 卖价>当日开盘', {'need_above_open': True}),
            ('V2 卖价>当日均价', {'need_hold_above': True}),
            ('V3 卖价距当日高≤0.3%', {'max_from_high': 0.3}),
            ('V4 10:00后才卖', {'after_time': '10:00'}),
            ('V5 卖价>开盘 且 距高≤0.3%', {'need_above_open': True, 'max_from_high': 0.3}),
            ('V6 V5 + 卖价>均价', {'need_above_open': True, 'max_from_high': 0.3, 'need_hold_above': True}),
            ('V7 V6 + 10:00后', {'need_above_open': True, 'max_from_high': 0.3,
                                 'need_hold_above': True, 'after_time': '10:00'}),
        ]
        for nm, op in variants:
            res = run(a.code, a.capital, op, a.period)
            report(nm, res)
            print()
        return

    res = run(a.code, a.capital, {}, a.period)
    report('裸信号', res)
    print()
    if a.detail:
        print('=== 逐笔明细 ===')
        print('日期 | 卖出(时刻/价) | 接回(时刻/价) | 股数 | 毛收益 | 净收益 | 强制 | 当日高/低 | 卖价距高% | 买价距低%')
        for r in res:
            print('%s | %s %.2f | %s %.2f | %d | %+8.0f | %+8.0f | %s | %.2f/%.2f | %.2f%% | %.2f%%'
                  % (r['day'], r['sell_dt'], r['sell_px'], r['buy_dt'], r['buy_px'],
                     r['shares'], r['gross'], r['net'], '是' if r['forced'] else '否',
                     r['day_hi'], r['day_lo'], r['capture_hi'], r['capture_lo']))


if __name__ == '__main__':
    main()
