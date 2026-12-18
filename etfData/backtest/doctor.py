# -*- coding: utf-8 -*-
"""
etfData 回测引擎 · 环境/数据自检（doctor.py）

运行：python backtest/doctor.py
"""
import os
from pathlib import Path
import pandas as pd
import duckdb

# ── 1. 依赖检查 ──
print("=" * 60)
print("1. Python 依赖")
print("=" * 60)
deps = ['pyarrow', 'duckdb', 'jinja2', 'pandas', 'numpy']
for name in deps:
    try:
        mod = __import__(name)
        ver = getattr(mod, '__version__', '?')
        print(f"  [OK] {name} {ver}")
    except ImportError:
        print(f"  [MISSING] {name}")

DATA_ROOT = Path(__file__).parent / 'data'
con = duckdb.connect()

def _probe_columns(path):
    """读前 3 行探测列名，返回 (columns, dtypes_dict)"""
    df = con.execute(f"SELECT * FROM read_parquet('{path.as_posix()}') LIMIT 3").fetchdf()
    return list(df.columns), dict(df.dtypes)

def _find_col(cols, candidates):
    """从列名列表中找第一个匹配的"""
    for c in candidates:
        if c in cols:
            return c
    return candidates[0]

# ── 2. etf_daily.parquet ──
print()
print("=" * 60)
print("2. etf_daily.parquet")
print("=" * 60)
daily_path = DATA_ROOT / 'etf_daily.parquet'
if daily_path.exists():
    size_mb = daily_path.stat().st_size / 1024 / 1024
    print(f"  路径: {daily_path}")
    print(f"  大小: {size_mb:.1f} MB")
    cols, dtypes = _probe_columns(daily_path)
    print(f"  列名: {cols}")
    print(f"  类型: {', '.join(f'{c}:{str(d)}' for c,d in dtypes.items())}")
    
    code_col = _find_col(cols, ['ts_code', 'code', 'symbol'])
    date_col = _find_col(cols, ['trade_date', 'date', 'datetime'])
    print(f"  代码列: {code_col}  日期列: {date_col}")
    
    stats = con.execute(f"""
        SELECT COUNT(*) as total_rows, 
               COUNT(DISTINCT "{code_col}") as n_codes,
               MIN("{date_col}") as min_date, MAX("{date_col}") as max_date
        FROM read_parquet('{daily_path.as_posix()}')
    """).fetchdf()
    r = stats.iloc[0]
    print(f"  总行数: {int(r['total_rows']):,}")
    print(f"  标的总数: {int(r['n_codes'])}")
    print(f"  时间范围: {r['min_date']} ~ {r['max_date']}")
    
    detail = con.execute(f"""
        SELECT "{code_col}" as _code, COUNT(*) as n, 
               MIN("{date_col}") as start, MAX("{date_col}") as _end
        FROM read_parquet('{daily_path.as_posix()}')
        GROUP BY "{code_col}" ORDER BY "_code"
    """).fetchdf()
    print(f"  每标详情:")
    for _, row in detail.iterrows():
        print(f"    {row['_code']:15s}  {int(row['n']):5d} rows  {row['start']} ~ {row['_end']}")
else:
    print(f"  [MISSING] 文件不存在: {daily_path}")

# ── 3. etf_1min ──
def print_minute_section(title, data_dir):
    print()
    print("=" * 60)
    print(title)
    print("=" * 60)
    if not data_dir.exists():
        print(f"  [MISSING] 目录不存在")
        return
    files = sorted(data_dir.glob('*.parquet'))
    print(f"  文件数: {len(files)}")
    if not files:
        return
    
    # 探测第一个文件的 schema
    cols, _ = _probe_columns(files[0])
    time_col = _find_col(cols, ['trade_time', 'datetime', 'time', 'date'])
    code_col_internal = _find_col(cols, ['ts_code', 'code', 'symbol'])
    print(f"  Schema: 时间列={time_col}  代码列={code_col_internal}  全列={cols}")
    
    for fp in files:
        size_kb = fp.stat().st_size / 1024
        code = fp.stem
        try:
            stats = con.execute(f"""
                SELECT COUNT(*) as n, 
                       MIN("{time_col}") as start, MAX("{time_col}") as _end
                FROM read_parquet('{fp.as_posix()}')
            """).fetchdf()
            r = stats.iloc[0]
            n = int(r['n'])
            print(f"  {code:15s}  {size_kb:8.0f}KB  {n:8,} rows  {r['start']} ~ {r['_end']}")
        except Exception as e:
            print(f"  {code:15s}  {size_kb:8.0f}KB  [FAIL] {e}")

print_minute_section("3. etf_1min (分钟线)", DATA_ROOT / 'etf_1min')
print_minute_section("4. etf_5min (5分钟线)", DATA_ROOT / 'etf_5min')

# ── 5. 关键列检查（OHLCV 是否齐全） ──
print()
print("=" * 60)
print("5. OHLCV 列检查")
print("=" * 60)
cols, _ = _probe_columns(daily_path)
ohlcv_cols = ['open', 'high', 'low', 'close']
vol_cols = ['vol', 'volume']
vol_col = _find_col(cols, vol_cols)
missing = [c for c in ohlcv_cols if c not in cols]
missing.extend([] if vol_col in cols else ['volume/vol'])
if missing:
    print(f"  [WARN] 缺失: {missing}")
else:
    print(f"  [OK] OHLC + {vol_col} 齐全")

# ── 6. 000300.SH 检查 ──
print()
print("=" * 60)
print("6. 主图品种 000300.SH")
print("=" * 60)
code_col = _find_col(cols, ['ts_code', 'code'])
cnt_1d = con.execute(f"""
    SELECT COUNT(*) FROM read_parquet('{daily_path.as_posix()}')
    WHERE "{code_col}" = '000300.SH'
""").fetchone()[0]
fp_1m = DATA_ROOT / 'etf_1min' / '000300.SH.parquet'
cnt_1m = 0
if fp_1m.exists():
    cnt_1m = con.execute(f"SELECT COUNT(*) FROM read_parquet('{fp_1m.as_posix()}')").fetchone()[0]
print(f"  日线(etf_daily): {'[OK]' + str(cnt_1m) + ' rows' if cnt_1d > 0 else '[MISSING] 无数据'}")
print(f"  1m线: {'[OK] ' + str(cnt_1m) + ' rows' if cnt_1m > 0 else '[MISSING] 无数据（回测主图品种驱动源缺失=0根回放）'}")

con.close()
print()
print("=" * 60)
print("doctor.py 完成")
print("=" * 60)