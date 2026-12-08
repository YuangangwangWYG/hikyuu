# -*- coding: utf-8 -*-
"""把指定股票的最新资金流补进 _all_flow.json 缓存。

背景
    _all_flow.json 的覆盖期截止在某个日期，而个股研究常常要分析最新一天。
    本脚本只补指定的股票（逐只调用新浪逐日接口，成本低），不重抓全市场。

用法：
    # 补单只
    python3 refresh_flow_cache.py 002191

    # 补多只
    python3 refresh_flow_cache.py 002191,600410,300308

    # 补全部（慢，约 5224 只 × 0.2 秒）
    python3 refresh_flow_cache.py --all
"""
import argparse
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import moneyflow as mf  # noqa: E402

CACHE = os.path.join(os.path.dirname(os.path.abspath(__file__)), '_all_flow.json')


def to_cache_row(r):
    """把 moneyflow.get_sina_flow 的返回转成缓存内的字段结构。"""
    return {
        'date': r.get('date'),
        'net_all': r.get('main_net'),
        'net_ratio': (r.get('main_ratio') / 100.0) if r.get('main_ratio') is not None else None,
        'xlarge_net': r.get('xlarge_net'),
        'xlarge_ratio': (r.get('xlarge_ratio') / 100.0) if r.get('xlarge_ratio') is not None else None,
        'turnover': (r.get('turnover') * 100.0) if r.get('turnover') is not None else None,
    }


def main():
    ap = argparse.ArgumentParser(description='补齐资金流缓存')
    ap.add_argument('codes', nargs='*', help='股票代码（逗号分隔）')
    ap.add_argument('--all', action='store_true', help='补全部股票')
    ap.add_argument('--days', type=int, default=5, help='每只取最近多少个交易日')
    args = ap.parse_args()

    with open(CACHE, encoding='utf-8') as f:
        raw = json.load(f)
    print('缓存现有 %d 只' % len(raw))

    if args.all:
        codes = list(raw.keys())
    else:
        codes = []
        for c in args.codes:
            codes.extend(x.strip() for x in c.split(',') if x.strip())
    if not codes:
        ap.error('请指定代码或使用 --all')

    added = 0
    for i, code in enumerate(codes, 1):
        rows = mf.get_sina_flow(code, args.days)
        if not rows:
            print('  %s 取数失败' % code)
            continue
        existing = {r.get('date'): r for r in raw.get(code, [])}
        for r in rows:
            d = r.get('date')
            if not d:
                continue
            if d not in existing:
                raw.setdefault(code, []).append(to_cache_row(r))
                added += 1
        if i % 50 == 0:
            print('  已处理 %d/%d' % (i, len(codes)))

    # 按日期排序
    for code in raw:
        raw[code].sort(key=lambda x: x.get('date') or '')

    with open(CACHE, 'w', encoding='utf-8') as f:
        json.dump(raw, f, ensure_ascii=False)
    print('新增 %d 条记录，已写入 %s（%.0f MB）'
          % (added, CACHE, os.path.getsize(CACHE) / 1e6))


if __name__ == '__main__':
    main()
