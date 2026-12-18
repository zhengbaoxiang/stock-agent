# scripts/verify/ — 离线验证脚本

> 不依赖策略加载、可独立运行的开发期验证脚本。命名按业务用途，不带 `_` 前缀（不会被 `.gitignore` 的 `_*.py` 兜底拦截）。
> 9/15 已 `git add` 入库（commit 937602b + a5bffa5）。

## check_pool_sync.py

现行 4 文件（QMT内置版 / Ptrade版 / 聚宽版_V10.2 / backtest/backtest_engine.py）的 `ETF_POOLS` **严格逐位校验**（含常驻标的和池内注释的备用票）；聚宽历史版本 4 个（V7/V8/V9/V10.1）仅信息级列出、不判定（V9 为 POOL8，510180 常驻）。改池后必跑。

```bash
python scripts/verify/check_pool_sync.py
```

退出码 0 = ALL PASS；非 0 = 有差异（脚本会逐文件打印 OK/FAIL）。

## verify_anchor_r13_4pool.py

跑本地回测引擎并核对回归哨兵锚点（总收益 ≈ 2838.7574% / 夏普 ≈ 2.2407 / 回撤 ≈ 18.3254% / 198 笔，2020-01-01~2026-01-11）。⚠ 哨兵显式钉死**旧口径**（close_inclusive + rsrs_min_bars=250 + 双边滑点 0.001），**不是现行基准口径**（现行 = slip_buy + rsrs21 + bar_open，见 docs/回测基准档案）；它的作用是引擎核心逻辑改动报警。改 strategy_body.py / backtest_engine.py 后必跑。

```bash
python scripts/verify/verify_anchor_r13_4pool.py
```

## test_qmt_coverage.py

离线 mock 测试 QMT 数据覆盖检查逻辑（`ETF轮动策略_QMT内置版.py` 的 `_coverage_check_backtest` / `_full_download_check` / `_download_range` / `_local_data_range` / `_to_yyyymmdd` / `_normalize_main_code` 等）。不需要真实 QMT 环境，用假 ContextInfo / `get_market_data_ex` / `download_history_data` 验证 12 个场景共 63 项断言。

```bash
python scripts/verify/test_qmt_coverage.py          # 静默跑测试
python scripts/verify/test_qmt_coverage.py demo    # 同时打印"回测面板区间 vs 本地数据"样例日志
```

适用：改了 `_to_yyyymmdd` / `_coverage_check_backtest` / `_full_download_check` / `_local_data_range` / `_normalize_main_code` 后必跑，63 项断言全过才允许入库。

## 触发时机速查

| 改动点 | 必跑脚本 |
|---|---|
| `ETF_POOLS`（任意一处） | `check_pool_sync.py` |
| `backtest/strategy_body.py` / `backtest/backtest_engine.py` | `verify_anchor_r13_4pool.py` |
| `ETF轮动策略_QMT内置版.py` 的数据覆盖相关函数 | `test_qmt_coverage.py` |
| 跨文件大改（同时改主体 + 引擎 + QMT）| 全跑 3 个 |