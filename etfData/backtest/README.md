# backtest/ — 本地回测引擎（v2 主战场）

> 老大 9/2 拍板：把策略主体跑在 backtest 引擎里，各平台共用同一份"区域 3"代码；
> 实盘回测对齐后，再把策略代码一字不改贴回平台版。
> 2026-11-13 清理：探索产物（output/）与一次性脚本已删除，结论收敛到 `docs/回测基准_关键结论与条件参数_20261113.md`。

## 文件清单

### 核心 8 模块

| 文件 | 角色 | 说明 |
|---|---|---|
| `backtest_engine.py` | 引擎主循环 | 按 bar 推进 + 调度 4 个任务（10:00 止损 / 10:31 打分 / 10:33 卖 / 10:35 买）；顶部 `ETF_POOLS` 为股池唯一定义处 |
| `strategy_body.py` | 策略主体（参数化） | 区域3 的引擎版：过滤器/罚分等由 `RunConfig.strategy_params` 注入，可复现 V7~V10.2 各版本；与平台实盘文件**不是逐字关系** |
| `strategy_api.py` | 策略 API 解耦 | 定义 StrategyAPI Protocol + MockAPI（让策略体在回测引擎里能跑起来）|
| `data_source.py` | 数据层 A | Parquet 直读（duckdb + Tushare schema），主用 |
| `data_source_qmt.py` | 数据层 B | QMT 内置数据（xtquant 包读本地缓存），备选 |
| `batch.py` | 批量参数扫描 | `BatchConfig`（base + param_grid）+ `BatchRunner`（串行/多进程）|
| `reporter.py` | HTML 报告 | 指标卡片 + 收益曲线 + 年度方块 + 标的统计 + 交易明细 |
| `doctor.py` | 环境自检 | 跑 `python backtest/doctor.py` 看数据/依赖是否齐全 |

### 运行时目录（gitignore 内）

| 目录 | 内容 | 用途 |
|---|---|---|
| `data/` | Parquet 数据（247.7 MB） | `etf_daily.parquet`（1d 行情 107.6 MB）+ `etf_1min/`（12 只 ETF × 1m K 线 139.8 MB）+ `etf_basic_data.parquet` + `idx_hs300_daily.csv`（沪深300）；详见 [data/README.md](./data/README.md) |
| `output/` | 回测产物 | **已清空（2026-11-13）**：第1~41回探索产物删除、产物不入库；复现方法见 `docs/回测基准_关键结论与条件参数_20261113.md` |

## 快速上手

```bash
# 1. 自检环境（看数据/依赖是否齐全）
python backtest/doctor.py

# 2. 单次回测（默认配置 = 现行基准口径 slip_buy + rsrs21 + bar_open）
python -c "
from backtest.data_source import ParquetDataSource
from backtest.backtest_engine import BacktestEngine, RunConfig
ds = ParquetDataSource('backtest/data')
cfg = RunConfig(start='20200101', end='20260111')
res = BacktestEngine(ds, cfg).run()
print(res.metrics)
"

# 3. 批量对比（参数网格扫描，可多进程）
python -c "
from backtest.data_source import ParquetDataSource
from backtest.backtest_engine import RunConfig
from backtest.batch import BatchRunner, BatchConfig
ds = ParquetDataSource('backtest/data')
bc = BatchConfig(base=RunConfig(start='20200101', end='20260111'),
                 param_grid={'momentum_day': [20, 25, 30]})
runner = BatchRunner(ds, bc)
runner.run(workers=4)
runner.report('backtest/output/batch_report.html')
"

# 4. 四基准连续回测（V7/V8.2/V10.1/V10.2，2015-2026，默认即现行基准口径）
python scripts/backtest_r40/run_r40_continuous.py

# 5. 离线验证（CI 友好，跑得快）
python scripts/verify/check_pool_sync.py           # 股池同步校验（现行 4 文件严格 + 历史版本信息级）
python scripts/verify/verify_anchor_r13_4pool.py   # 回归哨兵锚点（钉死旧口径，见下）
```

## 与平台版的关系

| 维度 | 平台版（QMT内置/Ptrade/聚宽_V10.2）| backtest 引擎 |
|---|---|---|
| 运行环境 | 真实平台（云端/客户端）| 纯本地 Python（duckdb + numpy/pandas）|
| 数据源 | 平台 API（get_market_data_ex / history / attribute_history）| Parquet 直读（data_source.py）|
| 调度 | 平台托管（run_daily / ContextInfo.schedule_run）| engine 内部按 bar 推进 |
| API 适配 | CurAPI（按平台实现）| MockAPI（strategy_api.py）|
| 策略主体 | 区域 3（三平台现行实盘文件逐字一致）| 参数化等价实现（strategy_body.py）|
| 回测速度 | 平台回测速度受 UI 限制 | 本地秒级（1d 12 只 ≈ 1s / 1m 12 只 ≈ 5s）|
| 报告 | 平台内置报告 | 自写 HTML（reporter.py 9/2 定版）|

**铁律**：
- 改区域3 = 同步 **3 份现行实盘文件**（聚宽_V10.2 / QMT内置版 / Ptrade版；唯一允许差异 = 聚宽特有 5 行 `refresh_curAPI(context)`）。
- 改 `ETF_POOLS` = **4 文件同步改**（backtest_engine.py + 上述 3 份实盘文件）；聚宽历史版本（V7/V8/V9/V10.1）不参与同步。
- 两条纪律都靠 `scripts/verify/check_pool_sync.py` 兜底。

## 关键设计决策

| 项 | 选择 | 拍板日 |
|---|---|---|
| 数据层 | Parquet 直读（duckdb）| 9/1 |
| API 解耦 | Protocol + MockAPI 注入 | 9/1 |
| 报告样式 | 指标卡片+曲线+年度方块+标的统计+交易明细 | 9/2 15:26 |
| 回归哨兵锚点 | ret=2838.7574% sharpe=2.2407 dd=18.3254% trades=198（2020-01-01~2026-01-11）；⚠ 钉死**旧口径** close_inclusive + rsrs250 + 双边滑点 0.001，非现行基准，作用是引擎改动报警 | 11/13 修订 |
| 现行基准口径 | slip_buy + rsrs21 + bar_open + hfq + POOL7（引擎 RunConfig 默认即基准）| 11/13 定型 |
| 池结构 | 单一列表 `ETF_POOLS`，备用票池内注释 | 9/14 |
| momentum 权重 | 默认 `np.linspace(1,2)`，可由 `g_get('momentum_weights')` 覆盖 | 9/14 |
