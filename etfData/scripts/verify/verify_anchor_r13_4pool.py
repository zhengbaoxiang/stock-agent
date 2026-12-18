# -*- coding: utf-8 -*-
"""验证默认锚点未变（回归哨兵）

⚠ 口径钉死说明（第41回修订）：
  本脚本原为「验证 5 文件池常量升级后默认锚点未变」，其「预期」写的是第5回 G3 + 第8回 去罚分
  时代的数值（37.6737 / 2.4313 / 17.00% / 198）。
  那组数字早已因「股池 5→7 只 / 复权 none→hfq / 数据更新至 2026-10-30 / 第41回取价口径改 bar_open」
  而漂移 —— 脚本自 2026-09-15 迁移后就没有再被真正执行过，属于失效的锚点。

  本次修订把它改成**可用的回归哨兵**：
    1) 显式钉死两个会被引擎默认带动的旋钮（取价口径 + RSRS 历史口径），使它不再随引擎默认漂移；
    2) 「预期」更新为当前数据/池/复权口径下的实测基线（钉死口径下），
       以后任何引擎改动一旦影响这条链路，数字对不上即报警。

  钉死口径（= 第8回时代口径）：
    intraday_price_mode = 'close_inclusive'（第35~40回原始口径；第41回引擎默认改为 bar_open）
    rsrs_min_bars       = 250（历史锚点口径；第41回引擎默认改为 21 = 聚宽实盘口径）
    slippage_sell       = 0.001（旧双边滑点成本口径；2026-11-13 引擎默认改 slip_buy=0.0，锚点须钉死）
"""
import os, sys
os.environ.pop('HTTP_PROXY', None); os.environ.pop('HTTPS_PROXY', None)
sys.path.insert(0, r'D:\my\stock-agent\etfData')
from backtest.backtest_engine import BacktestEngine, RunConfig
from backtest.data_source import ParquetDataSource
ds = ParquetDataSource(r'D:\my\stock-agent\etfData\backtest\data')
cfg = RunConfig(start='20200101', end='20260111', cash=100000.0, output_dir=None)
# 钉死三个会被引擎默认带动的旋钮（见文件头说明）
cfg.intraday_price_mode = 'close_inclusive'
cfg.rsrs_min_bars = 250
cfg.slippage_sell = 0.001  # 旧双边滑点成本（引擎默认已改 slip_buy=0.0，锚点须钉死）
res = BacktestEngine(ds, cfg).run()
m = res.metrics
got = (m["total_return"] * 100, m["sharpe"], m["max_drawdown"] * 100, m["total_trades"])
print(f'锚点回测: ret={got[0]:.4f}% sharpe={got[1]:.4f} dd={got[2]:.4f}% trades={got[3]}')
# 钉死口径下的当前实测基线（2026-11-13，POOL7 / hfq / 数据至 2026-10-30）
EXP = (2838.7574, 2.2407, 18.3254, 198)
ok = (abs(got[0] - EXP[0]) < 1e-4 and abs(got[1] - EXP[1]) < 1e-4
      and abs(got[2] - EXP[2]) < 1e-4 and got[3] == EXP[3])
print('基线 (钉死口径实测 2026-11-13): %.4f / %.4f / %.4f%% / %d' % EXP)
print('结果: %s' % ('PASS 锚点一致' if ok else 'FAIL 锚点漂移'))
sys.exit(0 if ok else 1)
