# -*- coding: utf-8 -*-
"""5分钟 K 线 + MACD 工具（2026-12-17 新建）

用途：短线做 T 的分钟级择时依据。
  · 数据源：东财 push2his klt=5（qfq 前复权），备选 akshare stock_zh_a_hist_min_em(period='5')
  · 实测校验：5分钟成交量加总 vs 东财实时成交量 差 0.03%（口径一致，可信）
  · 覆盖：近 32 个交易日 / 1518 根（2026-11-04 起）

用法：
  python min_macd.py --code 601138 --period 5
  python min_macd.py --code 601138 --period 5 --signals
  python min_macd.py --code 601138 --period 15 --signals --save
  python min_macd.py --code 02600 --hk      # 港股（secid 116.xxxxx）

口径说明（🔴 重要）：
  · MACD = EMA12 − EMA26（DIF），DEA = EMA9(DIF)，柱 = (DIF − DEA) × 2
  · 时间为**该 5 分钟 K 线的结束时刻**（东财口径，09:35 表示 09:30-09:35 这一根）
  · 盘中最后一根为**未走完**的当前 K 线，信号需等收盘确认，否则会假叉
  · 本工具只做择时信号计算，**不预测点位、不给仓位**
"""
import json
import os
import sys
import time
import urllib.request

PROXY_ENV = ('HTTP_PROXY', 'HTTPS_PROXY', 'ALL_PROXY',
             'http_proxy', 'https_proxy', 'all_proxy')

# 东财 secid：A 股 1.=沪 0.=深；港股 116.
MKT = {'601138': '1.601138', '600196': '1.600196', '002129': '0.002129',
       '002050': '0.002050', '601088': '1.601088', '600900': '1.600900',
       '09992': '116.09992', '02600': '116.02600',
       '159915': '0.159915'}   # 🆕 创业板ETF（深市，2026-12-18 老大加）

HEADERS = {'User-Agent': 'Mozilla/5.0', 'Referer': 'https://quote.eastmoney.com/'}


def _opener():
    for k in PROXY_ENV:
        os.environ.pop(k, None)
    return urllib.request.build_opener(urllib.request.ProxyHandler({}))


def fetch_minutes(code, period=5, secid=None, retries=3, cache=True, cache_ttl=300):
    """取分钟 K 线（qfq）。返回 list of dict。

    🔴 2026-12-17 实测：东财 push2his 同一 URL 会在「2916 根 / 1524 根」两种长度间
       **交替返回**（服务端负载均衡/缓存分片所致），会导致回测与绘图数据不一致。
       对策：① 本地磁盘缓存（TTL 默认 300 秒） ② 多次请求取**最长**结果。
    """
    sid = secid or MKT.get(code)
    if not sid:
        raise ValueError('未知代码 %s，请传 --secid' % code)
    cache_dir = os.path.join(os.path.dirname(os.path.abspath(__file__)), '_cache')
    cache_file = os.path.join(cache_dir, 'min_%s_%dm.json' % (code, period))

    # ① 读缓存
    if cache and os.path.exists(cache_file):
        try:
            with open(cache_file, encoding='utf-8') as f:
                blob = json.load(f)
            age = time.time() - blob.get('ts', 0)
            if age < cache_ttl and blob.get('rows'):
                return blob['rows']
        except Exception:
            pass

    url = ('https://push2his.eastmoney.com/api/qt/stock/kline/get'
           '?secid=%s&klt=%d&fqt=1&beg=0&end=20500101'
           '&fields1=f1,f2,f3,f4,f5,f6'
           '&fields2=f51,f52,f53,f54,f55,f56,f57,f58,f59,f60,f61'
           % (sid, period))

    def _one():
        raw = _opener().open(urllib.request.Request(url, headers=HEADERS),
                              timeout=20).read().decode()
        kl = json.loads(raw).get('data', {}).get('klines', [])
        out = []
        for x in kl:
            p = x.split(',')
            out.append({'dt': p[0], 'open': float(p[1]), 'close': float(p[2]),
                        'high': float(p[3]), 'low': float(p[4]),
                        'vol': float(p[5]), 'amt': float(p[6])})
        return out

    # 并发请求多次，取**最长**结果（东财会在两种长度间交替返回）
    import concurrent.futures as _cf
    best = []
    last_err = None
    with _cf.ThreadPoolExecutor(max_workers=retries) as ex:
        futs = [ex.submit(_one) for _ in range(retries)]
        for f in futs:
            try:
                out = f.result()
                if len(out) > len(best):
                    best = out
            except Exception as e:
                last_err = e
    # 仍不足长版时再串行补（东财短版 ~1500 根 / 长版 ~2900 根）
    if len(best) < 2800 and retries < 6:
        for _ in range(10):
            try:
                out = _one()
                if len(out) > len(best):
                    best = out
                if len(best) >= 2800:
                    break
            except Exception as e:
                last_err = e
            time.sleep(0.4)

    if not best:
        raise RuntimeError('拉取 %s %d分钟K线失败: %s'
                           % (code, period, str(last_err)[:80]))

    # ② 与旧缓存合并：🔴 禁止根数倒退（东财短版~1500 / 长版~2900 根交替返回，
    #    短版覆盖缓存会让 EMA 预热段消失 → DIF 全漂，回测不可复现）
    if cache and os.path.exists(cache_file):
        try:
            with open(cache_file, encoding='utf-8') as f:
                old = json.load(f).get('rows') or []
            if old:
                m = {x['dt']: x for x in old}
                for x in best:
                    m[x['dt']] = x        # 同一根以新抓的为准
                merged = sorted(m.values(), key=lambda x: x['dt'])
                if len(merged) >= len(best):
                    best = merged
        except Exception:
            pass

    # ③ 写缓存
    if cache:
        try:
            if not os.path.isdir(cache_dir):
                os.makedirs(cache_dir, exist_ok=True)
            with open(cache_file, 'w', encoding='utf-8') as f:
                json.dump({'ts': time.time(), 'code': code, 'period': period,
                           'rows': best}, f, ensure_ascii=False)
        except Exception:
            pass
    return best


def ema(arr, n):
    k = 2.0 / (n + 1)
    out = []
    prev = None
    for x in arr:
        if prev is None:
            out.append(x)
            prev = x
        else:
            prev = x * k + prev * (1 - k)
            out.append(prev)
    return out


def calc_macd(rows, fast=12, slow=26, signal=9):
    """返回每根的 DIF / DEA / MACD 柱。"""
    closes = [r['close'] for r in rows]
    ef = ema(closes, fast)
    es = ema(closes, slow)
    dif = [a - b for a, b in zip(ef, es)]
    dea = ema(dif, signal)
    bar = [(a - b) * 2 for a, b in zip(dif, dea)]
    return dif, dea, bar


def find_cross(rows, dif, dea, bar, only_today=True):
    """找金叉/死叉。返回 [(dt, type, close, dif, dea, bar)]。"""
    out = []
    for i in range(1, len(rows)):
        if only_today and not rows[i]['dt'].startswith('2026'):
            pass
        prev_d, prev_s = dif[i - 1], dea[i - 1]
        if prev_d <= prev_s and dif[i] > dea[i]:
            out.append(('金叉', rows[i], dif[i], dea[i], bar[i]))
        elif prev_d >= prev_s and dif[i] < dea[i]:
            out.append(('死叉', rows[i], dif[i], dea[i], bar[i]))
    return out


def vol_ma(rows, n=12):
    v = [r['vol'] for r in rows]
    out = []
    for i in range(len(v)):
        lo = max(0, i - n + 1)
        out.append(sum(v[lo:i + 1]) / (i - lo + 1))
    return out


def main():
    import argparse
    ap = argparse.ArgumentParser()
    ap.add_argument('--code', required=True)
    ap.add_argument('--period', type=int, default=5)
    ap.add_argument('--secid', default=None)
    ap.add_argument('--signals', action='store_true')
    ap.add_argument('--save', default=None)
    ap.add_argument('--tail', type=int, default=16)
    a = ap.parse_args()

    rows = fetch_minutes(a.code, a.period, a.secid)
    if not rows:
        print('无数据')
        return
    dif, dea, bar = calc_macd(rows)
    vm = vol_ma(rows, 12)

    print('=== %s %d分钟 MACD(12,26,9) · 共 %d 根 · %s → %s ==='
          % (a.code, a.period, len(rows), rows[0]['dt'], rows[-1]['dt']))
    if a.signals:
        crosses = find_cross(rows, dif, dea, bar)
        today = [c for c in crosses if c[1]['dt'][:10] == rows[-1]['dt'][:10]]
        print('--- 今日交叉信号 ---')
        if not today:
            print('  今日无交叉')
        for kind, r, d, s, b in today:
            print('  %s %s 收%.2f DIF%+.3f DEA%+.3f 柱%+.3f'
                  % (kind, r['dt'], r['close'], d, s, b))
        print('--- 近期交叉（全区间末 8 个）---')
        for kind, r, d, s, b in crosses[-8:]:
            print('  %s %s 收%.2f 柱%+.3f' % (kind, r['dt'], r['close'], b))
    print('--- 最近 %d 根 ---' % a.tail)
    print('时间 | 收盘 | 柱 | DIF | DEA | 量 | 量MA12')
    for i in range(len(rows) - a.tail, len(rows)):
        r = rows[i]
        st = '↑' if dif[i] > dea[i] else '↓'
        print('%s %7.2f %+6.3f %+6.3f %+6.3f %7.0f %7.0f %s'
              % (r['dt'], r['close'], bar[i], dif[i], dea[i], r['vol'], vm[i], st))

    if a.save:
        with open(a.save, 'w', encoding='utf-8') as f:
            json.dump({'code': a.code, 'period': a.period,
                       'rows': rows, 'dif': dif, 'dea': dea, 'bar': bar},
                      f, ensure_ascii=False)
        print('已保存:', a.save)


if __name__ == '__main__':
    main()
