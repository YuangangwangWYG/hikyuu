# -*- coding: utf-8 -*-
"""从本地 hikyuu HDF5 提取 2026 年全市场日线，输出 /tmp/hk_2026.json。

同时用东财元信息缓存（流通市值 / 现价）推算流通股本，进而用
成交额/流通市值 计算真实换手率，用于与成交量倍数口径交叉验证。
"""
import datetime
import json

import h5py
import numpy as np

DATA = '/Users/whyszsy/CodeBuddy/hikyuu-project/data'
META = '/tmp/em_stock_meta.json'
OUT = '/tmp/hk_2026.json'
FILES = [('sz_day.h5', 'SZ'), ('sh_day.h5', 'SH'), ('bj_day.h5', 'BJ')]


def conv(x):
    s = str(int(x))
    return datetime.datetime(int(s[:4]), int(s[4:6]), int(s[6:8]))


def main():
    meta = json.load(open(META))
    out = {}
    for fn, mk in FILES:
        with h5py.File('%s/%s' % (DATA, fn), 'r') as f:
            for key in f['data'].keys():
                code = key[2:]
                d = f['data'][key][:]
                dt = d['datetime']
                # 找 2025-12-15 之后的起点
                start_ms = 202512150000
                idx = int(np.searchsorted(dt, start_ms))
                if idx >= len(dt):
                    continue
                seg = d[idx:]
                recs = []
                for b in seg:
                    day = conv(b['datetime'])
                    if day.year != 2026:
                        continue
                    recs.append(dict(
                        date='%04d-%02d-%02d' % (day.year, day.month, day.day),
                        open=round(b['openPrice'] / 1000.0, 3),
                        close=round(b['closePrice'] / 1000.0, 3),
                        high=round(b['highPrice'] / 1000.0, 3),
                        low=round(b['lowPrice'] / 1000.0, 3),
                        volume=float(b['transCount']),
                        amount=float(b['transAmount']) * 1000.0))
                if len(recs) < 15:
                    continue
                out[code] = dict(code=code, market=mk, bars=recs)
    print('提取', len(out), '只')
    # 附加流通股本（用东财流通市值 / 现价）
    for code, rec in out.items():
        m = meta.get(code, {})
        fmv = m.get('float_mv')
        px = m.get('price')
        try:
            fmv = float(fmv)
            px = float(px)
        except (TypeError, ValueError):
            fmv = px = None
        if fmv and px and px > 0:
            rec['float_shares'] = fmv / px
            rec['name'] = m.get('name', '')
            rec['industry'] = m.get('industry', '')
            rec['region'] = m.get('region', '')
            rec['concepts'] = m.get('concepts', '')
        else:
            rec['float_shares'] = None
    json.dump(out, open(OUT, 'w'), ensure_ascii=False)
    lens = [len(v['bars']) for v in out.values()]
    print('bar 数 min/median/max:', min(lens), int(np.median(lens)), max(lens))
    dates = set(b['date'] for v in out.values() for b in v['bars'])
    print('日期范围', min(dates), max(dates), '共', len(dates), '个交易日')
    # 抽样校验 002160
    if '002160' in out:
        for b in out['002160']['bars'][-3:]:
            print(b)


if __name__ == '__main__':
    main()
