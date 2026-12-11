# -*- coding: utf-8 -*-
"""抓取全市场集合竞价数据（腾讯分时首条 = 竞价撮合 bar）。

用法：
    python3 auction_capture.py --out /tmp/hk_auction_capture.pkl
"""
import argparse
import os
import pickle
import sys
import time
from concurrent.futures import ThreadPoolExecutor

import requests

BASE = os.path.dirname(os.path.abspath(__file__))
if BASE not in sys.path:
    sys.path.insert(0, BASE)

import monitor_realtime as mr  # noqa: E402

H_TX = {'User-Agent': 'Mozilla/5.0', 'Referer': 'https://gu.qq.com/'}
MINUTE_URL = 'https://web.ifzq.gtimg.cn/appstock/app/minute/query?code=%s'


def fetch_one(code, tries=3):
    """取单只的竞价撮合 bar：返回 (竞价价, 竞价量(手), 竞价额(元)) 或 None。"""
    sym = ('sh' if code.startswith(('60', '68')) else 'sz') + code
    for i in range(tries):
        try:
            r = requests.get(MINUTE_URL % sym, headers=H_TX, timeout=12)
            node = (r.json().get('data') or {}).get(sym) or {}
            d = ((node.get('data') or {}).get('data')) or []
            if not d:
                return None
            # 首条格式 "0930 价格 量 额"
            p = d[0].split()
            if len(p) < 4:
                return None
            return dict(code=code, price=float(p[1]),
                        vol=float(p[2]), amount=float(p[3]))
        except Exception:
            pass
        time.sleep(0.25 * (i + 1))
    return None


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--out', default='/tmp/hk_auction_capture.pkl')
    ap.add_argument('--workers', type=int, default=16)
    args = ap.parse_args()

    meta = mr.load_meta()
    codes = sorted(meta.keys())
    print('待抓取 %d 只（并发 %d）' % (len(codes), args.workers))

    t0 = time.time()
    out = []
    done = [0]

    def work(c):
        r = fetch_one(c)
        done[0] += 1
        if done[0] % 500 == 0:
            print('  %d/%d  耗时 %.0f 秒' % (done[0], len(codes), time.time() - t0))
        return r

    with ThreadPoolExecutor(max_workers=args.workers) as ex:
        for r in ex.map(work, codes):
            if r:
                out.append(r)

    print('抓取完成 %d 只，耗时 %.1f 秒' % (len(out), time.time() - t0))
    with open(args.out, 'wb') as f:
        pickle.dump(out, f)
    print('已保存 %s' % args.out)


if __name__ == '__main__':
    main()
