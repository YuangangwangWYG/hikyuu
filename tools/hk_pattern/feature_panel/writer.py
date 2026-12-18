# -*- coding: utf-8 -*-
"""特征面板的落盘：CSV + 元数据 JSON。

<b>为什么用 CSV 而不是 parquet</b>：
本机没装 pyarrow/duckdb，且 CSV 通用、可直接用 Excel/文本工具看。
样本量在 50 万行以内时 CSV 完全够用（预计 5224 只 × 50 日 ≈ 26 万行）。

<b>元数据的作用</b>：
<code>_meta.json</code> 记录口径版本、参数、生成时间、每列的缺失率、行数统计。
没有它，面板就无法复现 —— 半年后没人记得 <code>tail_amount_x</code> 是怎么算的。
"""
import csv
import json
import os
from datetime import datetime

from . import schema


def write_csv(path, rows, cols=None):
    """写面板 CSV（UTF-8 BOM，Excel 直接打开不乱码）。"""
    cols = cols or schema.COL_NAMES
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, 'w', encoding='utf-8-sig', newline='') as f:
        w = csv.writer(f)
        w.writerow(cols)
        for r in rows:
            w.writerow([_fmt(r.get(c)) for c in cols])
    return path


def _fmt(v):
    if v is None:
        return ''
    if isinstance(v, float):
        if v != v or v in (float('inf'), float('-inf')):
            return ''
        return '%.4f' % v
    return v


def write_meta(path, rows, stats, extra=None):
    """写 _meta.json（口径版本 + 参数 + 缺失率 + 行数统计）。"""
    meta = dict(
        schema_version=schema.SCHEMA_VERSION,
        generated_at=datetime.now().strftime('%Y-%m-%d %H:%M:%S'),
        row_count=len(rows),
        date_range=(dict(start=min(r['date'] for r in rows),
                         end=max(r['date'] for r in rows))
                    if rows else None),
        columns=schema.describe(),
        stats=stats or {},
        extra=extra or {})
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, 'w', encoding='utf-8') as f:
        json.dump(meta, f, ensure_ascii=False, indent=2)
    return path


def column_stats(rows):
    """逐列统计：非空数、缺失率、均值、中位数、极值（仅数值列）。"""
    out = {}
    for c in schema.ALL_COLS:
        vals = [r.get(c.name) for r in rows]
        vals = [v for v in vals if v is not None]
        s = dict(non_null=len(vals), total=len(rows),
                 missing_pct=(1 - len(vals) / len(rows)) * 100 if rows else 0.0)
        if vals and isinstance(vals[0], (int, float)) and not isinstance(vals[0], bool):
            sv = sorted(vals)
            n = len(sv)
            s.update(mean=sum(sv) / n,
                     p25=sv[n // 4], median=sv[n // 2], p75=sv[n * 3 // 4],
                     min=sv[0], max=sv[-1])
        out[c.name] = s
    return out
