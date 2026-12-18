# -*- coding: utf-8 -*-
"""
etfData 回测引擎 · 批量参数扫描 + 多进程（batch.py）

用法：
  >>> from data_source import ParquetDataSource
  >>> from batch import BatchRunner
  >>>
  >>> runner = BatchRunner(ParquetDataSource('data'), base_config,
  ...     param_grid={'momentum_day': [20, 25, 30]})
  >>> results = runner.run()              # 串行
  >>> results = runner.run(workers=4)     # 4 进程并行
  >>> runner.report('output/batch_report.html')

CLI:
  python -m backtest.batch --workers 4
"""
from __future__ import annotations
from dataclasses import dataclass, field
from datetime import datetime
from itertools import product
from pathlib import Path
from typing import Dict, List, Optional
import json
import sys
import traceback

from .backtest_engine import BacktestEngine, RunConfig, RunResult


# ══════════════════════════════════════════════════════════════
# 批量配置
# ══════════════════════════════════════════════════════════════

@dataclass
class BatchConfig:
    """批量回测配置"""
    # 基础配置（用于生成所有组合的模板）
    base: RunConfig = field(default_factory=RunConfig)

    # 参数网格：{param_name: [value1, value2, ...]}
    param_grid: dict = field(default_factory=dict)

    # 排序指标（默认 sharpe 降序）
    sort_by: str = 'sharpe'
    sort_desc: bool = True

    # 输出目录
    output_dir: str = 'backtest/output/batch'

    def generate_configs(self) -> List[dict]:
        """展开参数网格为 (label, RunConfig) 列表"""
        if not self.param_grid:
            return [('default', self.base)]

        keys = list(self.param_grid.keys())
        values = list(self.param_grid.values())
        combos = list(product(*values))

        out = []
        for combo in combos:
            params = dict(zip(keys, combo))
            label = '_'.join(f'{k}={v}' for k, v in params.items())
            config = RunConfig(
                start=self.base.start,
                end=self.base.end,
                cash=self.base.cash,
                etf_pools=list(self.base.etf_pools),
                schedule=list(self.base.schedule),
                output_dir=None,  # 批量模式不单独落盘
                strategy_params=params,
            )
            out.append((label, config))
        return out


# ══════════════════════════════════════════════════════════════
# 批量执行器
# ══════════════════════════════════════════════════════════════

def _run_single(args):
    """Worker 入口（模块级函数，可 pickle）"""
    label, config, data_root = args
    try:
        from backtest.data_source import ParquetDataSource
        from backtest.backtest_engine import BacktestEngine
        ds = ParquetDataSource(data_root)
        engine = BacktestEngine(ds, config)
        result = engine.run()
        ds.close()
        return label, result, None
    except Exception as e:
        return label, None, f'{e}\n{traceback.format_exc()}'


class BatchRunner:
    """批量参数扫描执行器"""

    def __init__(self, data_source, batch_config: BatchConfig):
        """
        Args:
            data_source: ParquetDataSource 实例（用于获取 data_root）
            batch_config: BatchConfig（含 base config + param_grid）
        """
        self.data_root = data_source.root  # 存路径，多进程时重新创建
        self.batch = batch_config
        self.results: List[tuple] = []  # [(label, RunResult), ...]
        self.errors: List[tuple] = []   # [(label, error_str), ...]

    def run(self, workers: int = 1) -> BatchRunner:
        """执行批量回测

        Args:
            workers: 并行进程数（1=串行，>=2=多进程）
        """
        combos = self.batch.generate_configs()
        total = len(combos)
        print(f'[批量回测] {total} 组参数, {workers} worker(s)')

        if workers <= 1:
            self._run_sequential(combos)
        else:
            self._run_parallel(combos, workers)

        # 排序
        self.results.sort(
            key=lambda x: x[1].metrics.get(self.batch.sort_by, 0),
            reverse=self.batch.sort_desc,
        )
        return self

    def _run_sequential(self, combos):
        from .data_source import ParquetDataSource
        from .backtest_engine import BacktestEngine
        total = len(combos)
        for i, (label, config) in enumerate(combos):
            print(f'  [{i+1}/{total}] {label} ...', end=' ', flush=True)
            try:
                ds = ParquetDataSource(str(self.data_root))
                engine = BacktestEngine(ds, config)
                result = engine.run()
                ds.close()
                self.results.append((label, result))
                print(f'✓ 收益={result.total_return:+.2%} 夏普={result.metrics.get("sharpe",0):.2f}')
            except Exception as e:
                self.errors.append((label, str(e)))
                print(f'✗ {e}')

    def _run_parallel(self, combos, workers):
        from concurrent.futures import ProcessPoolExecutor, as_completed
        tasks = [(label, config, str(self.data_root)) for label, config in combos]
        total = len(tasks)

        with ProcessPoolExecutor(max_workers=workers) as pool:
            futures = {pool.submit(_run_single, t): t[0] for t in tasks}
            done = 0
            for fut in as_completed(futures):
                label = futures[fut]
                done += 1
                try:
                    lbl, result, err = fut.result()
                    if err:
                        self.errors.append((lbl, err))
                        print(f'  [{done}/{total}] {lbl} ✗')
                    else:
                        self.results.append((lbl, result))
                        print(f'  [{done}/{total}] {lbl} ✓ 收益={result.total_return:+.2%} '
                              f'夏普={result.metrics.get("sharpe",0):.2f}')
                except Exception as e:
                    self.errors.append((label, str(e)))
                    print(f'  [{done}/{total}] {label} ✗ {e}')

    def top(self, n: int = 10) -> List[tuple]:
        """返回前 n 名结果"""
        return self.results[:n]

    def best(self) -> tuple:
        """返回最优结果 (label, RunResult)"""
        return self.results[0] if self.results else (None, None)

    @property
    def summary_df(self):
        """返回 pandas DataFrame 汇总"""
        try:
            import pandas as pd
        except ImportError:
            return None
        rows = []
        for label, r in self.results:
            m = r.metrics
            rows.append({
                'label': label,
                'total_return': m.get('total_return', 0),
                'annual_return': m.get('annual_return', 0),
                'max_drawdown': m.get('max_drawdown', 0),
                'sharpe': m.get('sharpe', 0),
                'win_rate': m.get('win_rate', 0),
                'total_trades': m.get('total_trades', 0),
            })
        return pd.DataFrame(rows) if rows else None

    def report(self, output_path: str = None, top_n: int = 20) -> str:
        """生成批量对比 HTML 报告

        Args:
            output_path: 输出路径（默认 batch.output_dir/timestamp_report.html）
            top_n: 报告中展示前 N 组

        Returns:
            输出路径
        """
        if output_path is None:
            ts = datetime.now().strftime('%Y%m%d_%H%M%S')
            output_path = str(Path(self.batch.output_dir) / f'batch_{ts}.html')

        top_items = self.results[:top_n]
        if not top_items:
            print('[批量回测] 无有效结果，跳过报告')
            return ''

        from .reporter import HTMLReporter
        # 收集前 N 组的 RunResult
        results_map = {label: r for label, r in top_items}
        HTMLReporter.render_comparison(results_map, output_path,
                                       title=f'ETF 轮动批量回测（前 {len(top_items)} 组）')
        print(f'[批量回测] 报告: {output_path}')
        return output_path

    def print_top(self, n: int = 10):
        """打印前 N 组结果到 stdout"""
        print(f'\n{"="*90}')
        print(f'  批量回测结果（按 {self.batch.sort_by} {"降序" if self.batch.sort_desc else "升序"}，前 {n} 组）')
        print(f'{"="*90}')
        print(f'  {"排名":<4} {"参数":<30} {"总收益":>8} {"年化":>8} {"最大回撤":>8} {"夏普":>6} {"胜率":>6} {"交易":>4}')
        print(f'  {"-"*86}')
        for i, (label, r) in enumerate(self.results[:n]):
            m = r.metrics
            print(f'  {i+1:<4} {label:<30} {m.get("total_return",0):>+7.2%} '
                  f'{m.get("annual_return",0):>+7.2%} {m.get("max_drawdown",0):>7.2%} '
                  f'{m.get("sharpe",0):>6.2f} {m.get("win_rate",0):>5.1%} '
                  f'{m.get("total_trades",0):>4}')
        if self.errors:
            print(f'\n  错误: {len(self.errors)} 组')
            for label, err in self.errors[:5]:
                print(f'    {label}: {err[:100]}')
        print(f'{"="*90}\n')

    def save_csv(self, output_path: str = None):
        """保存汇总 CSV"""
        df = self.summary_df
        if df is None or df.empty:
            return
        if output_path is None:
            ts = datetime.now().strftime('%Y%m%d_%H%M%S')
            output_path = str(Path(self.batch.output_dir) / f'batch_{ts}.csv')
        Path(output_path).parent.mkdir(parents=True, exist_ok=True)
        df.to_csv(output_path, index=False, encoding='utf-8-sig')
        print(f'[批量回测] CSV: {output_path}')


# ══════════════════════════════════════════════════════════════
# CLI
# ══════════════════════════════════════════════════════════════

if __name__ == '__main__':
    import argparse

    p = argparse.ArgumentParser(description='ETF 轮动批量回测')
    p.add_argument('--workers', type=int, default=1, help='并行进程数')
    p.add_argument('--start', default='20260701', help='回测起点')
    p.add_argument('--end', default='20260821', help='回测终点')
    p.add_argument('--cash', type=float, default=100000, help='初始资金')
    p.add_argument('--top', type=int, default=20, help='展示前 N 组')
    args = p.parse_args()

    # 默认参数网格（示范）
    param_grid = {
        'momentum_day': [20, 25, 30],
        'stoploss_limit_by_cur_day': [-0.02, -0.03],
        'single_thresold': [0.94, 0.95, 0.96],
    }

    base = RunConfig(start=args.start, end=args.end, cash=args.cash)
    batch = BatchConfig(base=base, param_grid=param_grid)

    from .data_source import ParquetDataSource
    ds = ParquetDataSource(Path(__file__).parent / 'data')

    runner = BatchRunner(ds, batch)
    runner.run(workers=args.workers)
    runner.print_top(args.top)
    runner.save_csv()
    runner.report(top_n=args.top)