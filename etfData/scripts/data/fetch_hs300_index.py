# -*- coding: utf-8 -*-
"""抓取沪深300 指数日线 → backtest/data/idx_hs300_daily.csv

用途：第21回起，行情类型（牛市/熊市/震荡市）划分统一以沪深300 年度收益为客观基准，
      避免"凭感觉贴标签"。口径与逐年回测窗口严格一致：
          牛 = 年收益 > +10% ；熊 = 年收益 < -10% ；其余 = 震荡

数据源：东方财富 push2his 历史K线（secid=1.000300 = 沪深300 上交所）
输出：backtest/data/idx_hs300_daily.csv（trade_date, open, close, high, low）
      该目录已被 .gitignore 忽略，属本地数据缓存，需要时重跑本脚本即可。

用法：
    python scripts/data/fetch_hs300_index.py
"""
import os
import csv
import json
import urllib.request
from pathlib import Path

# SpeedCat 等本地代理退出后会留"僵尸代理"环境变量，导致请求卡死 → 先清掉
for _k in ('HTTP_PROXY', 'HTTPS_PROXY', 'http_proxy', 'https_proxy'):
    os.environ.pop(_k, None)

ROOT = Path(__file__).resolve().parents[2]
OUT = ROOT / 'backtest' / 'data' / 'idx_hs300_daily.csv'

URL = ('https://push2his.eastmoney.com/api/qt/stock/kline/get'
       '?secid=1.000300&fields1=f1,f2,f3,f4,f5,f6'
       '&fields2=f51,f52,f53,f54,f55,f56,f57'
       '&klt=101&fqt=1&beg=20100101&end=20261231')


def fetch():
    req = urllib.request.Request(URL, headers={'User-Agent': 'Mozilla/5.0'})
    raw = urllib.request.urlopen(req, timeout=30).read().decode('utf-8')
    data = json.loads(raw)
    if not data.get('data') or not data['data'].get('klines'):
        raise RuntimeError('东财返回空数据：' + raw[:200])
    rows = []
    for line in data['data']['klines']:
        p = line.split(',')
        rows.append((p[0], float(p[1]), float(p[2]), float(p[3]), float(p[4])))
    return rows


def main():
    rows = fetch()
    OUT.parent.mkdir(parents=True, exist_ok=True)
    with open(OUT, 'w', newline='', encoding='utf-8') as f:
        w = csv.writer(f)
        w.writerow(['trade_date', 'open', 'close', 'high', 'low'])
        w.writerows(rows)
    print(f'已保存 {OUT}  {len(rows)} 行  {rows[0][0]} ~ {rows[-1][0]}')


if __name__ == '__main__':
    main()
