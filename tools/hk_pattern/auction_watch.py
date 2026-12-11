# -*- coding: utf-8 -*-
"""单只（或多只）股票的集合竞价实时监控，逐轮推送。

数据源与口径（实测 2026-12-08 09:18~09:22 竞价期）
  东财 details 逐笔   竞价期最准的量来源。
                      <b>第 3 字段是累计匹配量，不是增量</b>（实测 6210→6190→6214 单调微增），
                      故取<b>最后一条</b>即为当前竞价累计量，不能求和。
                      第 4 字段成交额在竞价期恒为 0（未实际成交），
                      故竞价金额只能用「累计量 × 竞价价」估算。
  新浪 hq.sinajs.cn   竞价价、竞价量（股）、昨收。竞价期字段 8=累计量(股)、9=成交额。
  东财 ulist.np        批量取竞价价与涨幅，作为基准底表。

竞价量比
  竞价量比 = 竞价累计量(手) ÷ 昨日全天成交量(手) × 100%
  竞价只有几分钟，绝对量不可比；除以昨日成交量后才有横截面意义。
  另给出「竞价量比(5日均量)」与「竞价虚拟金额」。

竞价阶段区分（重要）
  09:15-09:20  可撤单阶段：挂单可随意撤销，虚假竞价多，参考价值低
  09:20-09:25  不可撤单阶段：真实意愿，参考价值最高
  09:25        集合竞价撮合，开盘价确定
  09:30        连续竞价开始

用法：
    # 单轮
    python3 auction_watch.py 600059

    # 持续监控（每 5 秒一轮，到 09:25 自动结束）
    python3 auction_watch.py 600059 --interval 5

    # 多只 + CSV + HTML
    python3 auction_watch.py 600059,600410 --interval 5 --csv /tmp/aw.csv --html /tmp/aw.html
"""
import argparse
import csv
import json
import os
import subprocess
import time
from datetime import datetime, time as dtime

import requests

DATA = '/Users/whyszsy/CodeBuddy/hikyuu-project/data'

H_EM = {'User-Agent': 'Mozilla/5.0', 'Referer': 'https://quote.eastmoney.com/center/gridlist.html'}
H_SINA = {'User-Agent': 'Mozilla/5.0', 'Referer': 'https://finance.sina.com.cn'}

EM_DETAILS = 'https://push2.eastmoney.com/api/qt/stock/details/get?secid=%s' \
             '&fields1=f1,f2,f3,f4&fields2=f51,f52,f53,f54,f55&pos=-%d'
EM_ULIST = 'https://push2.eastmoney.com/api/qt/ulist.np/get'
SINA_HQ = 'https://hq.sinajs.cn/list=%s'

FIELDS = ['时间', '代码', '名称', '现价', '昨收', '涨跌%', '成交量(手)', '成交额(万)',
          '实时换手率%', '昨日换手率%', '换手进度%', '量比(占昨量)%', '量比(占5日均量)%',
          '全单净额(万)', '净额占成交额%', '阶段',
          '是否已撮合', '买一价', '买一量(股)', '卖一价', '卖一量(股)', '快照为昨日数据']


def em_secid(code):
    return ('1.' if code.startswith(('60', '68')) else '0.') + code


def sina_sym(code):
    return ('sh' if code.startswith(('60', '68')) else 'sz') + code


def auction_phase(now=None):
    """当前竞价阶段。"""
    now = now or datetime.now()
    t = now.time()
    if now.weekday() >= 5:
        return '非交易日', 'closed'
    if t < dtime(9, 15):
        return '盘前', 'pre'
    if t < dtime(9, 20):
        return '可撤单阶段(09:15-09:20，虚假竞价多)', 'cancel'
    if t < dtime(9, 25):
        return '不可撤单阶段(09:20-09:25，真实意愿)', 'locked'
    if t < dtime(9, 30):
        return '竞价已撮合(09:25-09:30，等待开盘)', 'matched'
    if t <= dtime(15, 0):
        return '连续竞价', 'open'
    return '已收盘', 'closed'


def load_prev_baseline(code, data_dir=DATA):
    """从本地 H5 取昨日成交量（手）与收盘价，以及近 5 日均量。

    H5 是前复权价，东财是原始价，故竞价涨幅一律用东财口径，
    H5 只提供成交量（transCount，单位手，与东财口径一致）。
    """
    for market in ('sz', 'sh'):
        path = '%s/%s_day.h5' % (data_dir, market)
        if not os.path.exists(path):
            continue
        try:
            import h5py
        except ImportError:
            return None
        with h5py.File(path, 'r') as f:
            g = f['data']
            sym = ('SH' if market == 'sh' else 'SZ') + code
            if sym not in g:
                continue
            d = g[sym][:]
            n = len(d)
            if n < 2:
                return None
            vo = d['transCount'].astype(float)
            prev_vol = float(vo[-1])
            avg5 = float(vo[-5:].mean()) if n >= 5 else prev_vol
            cl = d['closePrice'].astype(float) / 1000.0
            return dict(prev_vol=prev_vol, avg5_vol=avg5,
                        h5_date=str(int(d['datetime'][-1]))[:8],
                        h5_close=float(cl[-1]),
                        h5_prev_close=float(cl[-2]) if n >= 2 else None,
                        # H5 末日涨跌幅（%），用于判定快照是否为昨日数据
                        h5_chg=(float(cl[-1] / cl[-2] - 1) * 100)
                        if n >= 2 and cl[-2] else None,
                        free_shares=None)
    return None


def snapshot_is_stale(snap_row, base):
    """判断资金流快照是否为<b>上一交易日</b>的冻结数据。

    竞价阶段（9:15~9:25）与开盘前，快照返回的仍是上一交易日的成交额/
    换手率/资金流（当日尚无成交）。若拿它去反推流通股本，会把
    「昨日的量」与「今天的竞价量」混在一起，得出错误的股本。

    判定依据：快照的涨跌幅与 H5 末日的涨跌幅一致 → 快照仍是昨日的。
    """
    if not snap_row or not base:
        return False
    h5_chg = base.get('h5_chg')
    snap_chg = snap_row.get('chg')
    if h5_chg is None or snap_chg is None:
        return False
    # 幅度接近即视为同一交易日（容忍数据源精度差异）
    return abs(snap_chg - h5_chg) < 0.05


def estimate_free_shares(snap_row, vol_hand, stale=False, prev_vol=None):
    """由快照反推流通股本（手）。

    新浪 turnover 原始值为<b>万分比</b>（实测 886.703 → 8.867%），
    fetch_sina_snapshot 已换算为<b>百分数</b>，故：
    换手率(小数) = turnover/100 = 成交量 ÷ 流通股本
    → 流通股本(手) = 成交量(手) ÷ (turnover/100)

    <b>关键</b>：成交量的口径必须与 turnover 的口径<b>同属一日</b>。
    竞价阶段快照仍是昨日数据，若拿「今日竞价量」除以「昨日换手率」，
    得到的股本会偏小数十倍（实测 600712 偏差 41 倍），
    进而使换手率与换手进度全部失真。
    """
    if not snap_row or not snap_row.get('turnover'):
        return None
    turn = snap_row['turnover']
    if turn <= 0:
        return None
    if stale:
        # 快照是昨日的 → 必须配昨日全天成交量
        if not prev_vol:
            return None
        return prev_vol / (turn / 100.0)
    if not vol_hand:
        return None
    return vol_hand / (turn / 100.0)


def fetch_details(code, pos=60, tries=3):
    """东财逐笔：返回 (竞价累计量(手), 最后一条时间, 竞价价列表)。

    竞价期第 3 字段是<b>累计</b>匹配量，取最后一条即为当前累计量。
    """
    secid = em_secid(code)
    for i in range(tries):
        try:
            r = requests.get(EM_DETAILS % (secid, pos), headers=H_EM, timeout=12)
            if r.status_code == 200:
                node = (r.json().get('data') or {})
                det = node.get('details') or []
                if not det:
                    return None
                last_vol = 0.0
                last_tm = ''
                prices = []
                for x in det:
                    p = x.split(',')
                    if len(p) < 3:
                        continue
                    try:
                        last_vol = float(p[2])
                        last_tm = p[0]
                        prices.append(float(p[1]))
                    except ValueError:
                        continue
                return dict(vol=last_vol, time=last_tm, prices=prices,
                            pre_price=node.get('prePrice'))
        except Exception:
            pass
        time.sleep(0.3 * (i + 1))
    return None


def fetch_hq(codes, tries=3):
    """新浪实时行情：竞价期取现价、累计量(股)、昨收。

    实测竞价期新浪是三个源里最稳的（东财 ulist/details 偶发限流），
    故加重试并作为竞价价的优先来源。
    """
    if not codes:
        return {}
    syms = ','.join(sina_sym(c) for c in codes)
    for i in range(tries):
        try:
            r = requests.get(SINA_HQ % syms, headers=H_SINA, timeout=15)
            r.encoding = 'gbk'
            out = {}
            for line in r.text.strip().split('\n'):
                if '=' not in line:
                    continue
                sym = line.split('=')[0].split('_')[-1]
                p = line.split('=', 1)[1].strip().strip('";').split(',')
                if len(p) < 32:
                    continue
                try:
                    prev = float(p[2])
                    now = float(p[3])
                except ValueError:
                    continue
                out[sym[-6:]] = dict(name=p[0], prev_close=prev, price=now,
                                     vol_shares=int(float(p[8])) if p[8] else 0,
                                     amount=float(p[9]) if p[9] else 0.0,
                                     # 买一/卖一：竞价撮合前当前价为 0，
                                     # 此时买一价/卖一价即虚拟竞价价
                                     bid_price=float(p[11]) if p[11] else None,
                                     bid_vol=int(float(p[10])) if p[10] else 0,
                                     ask_price=float(p[21]) if p[21] else None,
                                     ask_vol=int(float(p[20])) if p[20] else 0,
                                     date=p[30], time=p[31])
            if out:
                return out
        except Exception:
            pass
        time.sleep(0.3 * (i + 1))
    return {}


def fetch_ulist(codes, tries=2):
    """东财批量：竞价价与昨收（f2=竞价价, f18=昨收）。"""
    if not codes:
        return {}
    url = ('%s?secids=%s&fields=f2,f3,f12,f14,f18&fltt=2&invt=2'
           % (EM_ULIST, ','.join(em_secid(c) for c in codes)))
    for i in range(tries):
        try:
            r = requests.get(url, headers=H_EM, timeout=12)
            if r.status_code == 200:
                diff = (r.json().get('data') or {}).get('diff') or []
                if isinstance(diff, dict):
                    diff = list(diff.values())
                out = {}
                for x in diff:
                    code = x.get('f12')
                    if not code:
                        continue
                    out[code] = dict(name=x.get('f14'), price=x.get('f2'),
                                     chg=x.get('f3'), prev_close=x.get('f18'))
                if out:
                    return out
        except Exception:
            pass
        time.sleep(0.3 * (i + 1))
    return {}


def fetch_sina_snapshot(codes, tries=3):
    """新浪全市场资金流快照：取<b>实时换手率</b>与资金流。

    一次请求覆盖全市场 6457 只（实测 1.0~1.3 秒），单只取数时用它取换手率。
    字段：turnover 为<b>万分比</b>（实测 867.74 → 8.677%），
          netamount 为全单净额（元），ratioamount 为净额占成交额比（小数）。
    """
    if not codes:
        return {}
    url = ('https://vip.stock.finance.sina.com.cn/quotes_service/api/json_v2.php/'
           'MoneyFlow.ssl_bkzj_ssggzj?page=1&num=7000&sort=opendate&asc=0&daima=')
    for i in range(tries):
        try:
            r = requests.get(url, headers=H_SINA, timeout=30)
            if r.status_code == 200:
                txt = r.text.strip()
                if txt and txt != '[]':
                    out = {}
                    for x in json.loads(txt):
                        sym = x.get('symbol') or ''
                        code = sym[-6:] if len(sym) >= 6 else ''
                        if not code:
                            continue

                        def f(k, scale=1.0):
                            try:
                                return float(x.get(k, 0)) * scale
                            except (TypeError, ValueError):
                                return None
                        out[code] = dict(
                            name=x.get('name'),
                            # 涨跌幅（小数，0.03 = 3%）：用于判定快照是否为昨日数据
                            chg=f('changeratio', 100),
                            # turnover 原始值为<b>万分比</b>（实测 886.703 → 8.867%），
                            # ×0.01 换算为百分数
                            turnover=f('turnover', 0.01),
                            amount=f('amount'),
                            net=f('netamount'), net_ratio=f('ratioamount', 100),
                            xlarge_net=f('r0_net'), xlarge_ratio=f('r0_ratio', 100))
                    return out
        except Exception:
            pass
        time.sleep(0.5 * (i + 1))
    return {}


def collect(code, names, snap=None):
    """采集单只的当前竞价/盘中状态。

    数据源优先级：新浪 hq（最稳）→ 新浪快照（换手率/资金流）→ 东财 details → 东财 ulist。
    任一源失败不丢弃其余可用数据。
    """
    hq = fetch_hq([code]).get(code) or {}
    det = fetch_details(code)
    ul = fetch_ulist([code]).get(code) or {}
    if snap is None:
        snap = fetch_sina_snapshot([code])
    s = snap.get(code) or {}
    base = load_prev_baseline(code)

    # 竞价未撮合时新浪的当前价为 0（9:15~9:25 撮合前），
    # 此时用「买一价/卖一价」代表虚拟竞价价，不能因 price=0 就丢弃整轮数据。
    price = hq.get('price') or ul.get('price')
    prev = ul.get('prev_close') or hq.get('prev_close')
    bid_price = hq.get('bid_price')
    ask_price = hq.get('ask_price')
    auction_price = price or bid_price or ask_price
    # 竞价量：优先新浪（股→手），回退东财逐笔（已是手）
    vol_hand = None
    if hq.get('vol_shares'):
        vol_hand = hq['vol_shares'] / 100.0
    if not vol_hand and det:
        vol_hand = det['vol']
    if not auction_price:
        return None
    # 用竞价价计算涨跌幅（撮合前用虚拟竞价价）
    chg = ((auction_price / prev - 1) * 100) if (auction_price and prev) else None
    vr_prev = (vol_hand / base['prev_vol'] * 100) if (vol_hand and base and base['prev_vol']) else None
    vr_avg5 = (vol_hand / base['avg5_vol'] * 100) if (vol_hand and base and base['avg5_vol']) else None
    amt_wan = (vol_hand * 100 * auction_price / 1e4) if (vol_hand and auction_price) else None
    # 快照可能是上一交易日的冻结数据（竞价阶段/开盘前），
    # 此时 turnover 与资金流都不是当日的，须单独标注并按昨日量反推股本。
    stale = snapshot_is_stale(s, base)
    # 实时换手率（新浪口径，万分比→%）：换手率 = 成交量 ÷ 流通股本
    turn = s.get('turnover')
    free_shares = estimate_free_shares(s, vol_hand, stale, (base or {}).get('prev_vol'))
    # 昨日全天换手率：用同一流通股本反算
    turn_prev = None
    if free_shares and base and base['prev_vol']:
        turn_prev = base['prev_vol'] / free_shares * 100.0
    # 换手进度：今日换手率 ÷ 昨日全天换手率
    turn_prog = (turn / turn_prev * 100) if (turn and turn_prev) else None
    return dict(code=code, name=(names or {}).get(code) or hq.get('name') or ul.get('name') or '',
                price=auction_price, matched=bool(price), prev_close=prev, chg=chg,
                bid_price=bid_price, ask_price=ask_price,
                bid_vol=hq.get('bid_vol'), ask_vol=hq.get('ask_vol'),
                vol_hand=vol_hand, stale=stale,
                vr_prev=vr_prev, vr_avg5=vr_avg5, amt_wan=amt_wan,
                turnover=turn, turn_prev=turn_prev, turn_prog=turn_prog,
                net=s.get('net'), net_ratio=s.get('net_ratio'),
                xlarge_net=s.get('xlarge_net'),
                detail_time=(det or {}).get('time'),
                base=base)


def _detect_events(r, prev, args):
    """检测需要推送的异动，返回 [(去重键, 提示文案), ...]。

    推送事件：
      量比突破   竞价量比（占昨量）越过阈值，且相对上一轮有实质增加
      高开/低开  涨跌幅越过阈值（竞价期为跳空幅度）
      跳水       现价跌破昨收（盘中）
      缩量       竞价量比回落且价格下行（挂单撤单）
    """
    out = []
    chg = r.get('chg')
    vr = r.get('vr_prev')
    vol = r.get('vol_hand')
    price = r.get('price')
    prev_close = r.get('prev_close')

    if vr is not None and vr >= args.th_vr:
        # 只在「首次越过阈值」时推送，之后每涨 1 倍再推一次
        prev_vr = (prev or {}).get('vr')
        tier = int(vr) if vr < 10 else int(vr / 10) + 10
        prev_tier = (int(prev_vr) if (prev_vr is not None and prev_vr < 10)
                     else (int(prev_vr / 10) + 10 if prev_vr is not None else -1))
        if prev_tier != tier:
            out.append(('vr:%s:%d' % (r['code'], tier),
                        '量比 %.2f%%（占昨日成交量），%s %.2f%%'
                        % (vr, '涨' if (chg or 0) >= 0 else '跌', chg or 0)))
    if chg is not None and abs(chg) >= args.th_chg:
        prev_chg = (prev or {}).get('chg')
        # 只在跨越阈值的那一刻推
        if prev_chg is None or abs(prev_chg) < args.th_chg:
            out.append(('chg:%s' % r['code'],
                        '跳空 %+.2f%%（昨收 %.2f → %.2f），量 %s 手'
                        % (chg, prev_close or 0, price or 0,
                           '%.0f' % vol if vol else '-')))
    # 盘中跌破昨收
    if prev_close and price and price < prev_close and chg is not None and chg < 0:
        if prev is None or (prev.get('chg') is not None and prev['chg'] >= 0):
            out.append(('break:%s' % r['code'],
                        '跌破昨收 %.2f，现价 %.2f（%+.2f%%）'
                        % (prev_close, price, chg)))
    # 竞价期价格下移（挂单撤单）：只在跌破昨收或跌破整数关时推
    if prev and price and prev.get('price') and price < prev['price']:
        crossed = (prev_close and price < prev_close
                   and prev['price'] >= prev_close)
        if crossed:
            out.append(('drop:%s' % r['code'],
                        '竞价价下破昨收 %.2f → %.2f（挂单撤单或真实抛压）'
                        % (prev_close, price)))
    # 换手率跨越阈值（换手进度 = 今日换手率 ÷ 昨日全天换手率）
    turn = r.get('turnover')
    prog = r.get('turn_prog')
    if turn is not None and prog is not None and prog >= args.th_turn:
        prev_prog = (prev or {}).get('turn_prog')
        if prev_prog is None or prev_prog < args.th_turn:
            out.append(('turn:%s:%.0f' % (r['code'], prog),
                        '换手率 %.2f%%（昨日 %.2f%%），进度 %.0f%%'
                        % (turn, r.get('turn_prev') or 0, prog)))
    return out


def notify(title, subtitle, message):
    """发 macOS 本地通知（失败不影响主流程）。"""
    try:
        script = ('display notification "%s" with title "%s" subtitle "%s"'
                  % (message.replace('"', "'"), title.replace('"', "'"),
                     subtitle.replace('"', "'")))
        subprocess.run(['osascript', '-e', script], check=False,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=10)
    except Exception:
        pass


def write_csv(path, rows, append=True):
    exists = os.path.exists(path) and append
    with open(path, 'a' if append else 'w', newline='', encoding='utf-8-sig') as f:
        w = csv.DictWriter(f, fieldnames=FIELDS, restval='')
        if not exists:
            w.writeheader()
        for r in rows:
            w.writerow({
                '时间': datetime.now().strftime('%H:%M:%S'),
                '代码': r['code'], '名称': r['name'],
                '现价': '%.2f' % r['price'] if r['price'] else '',
                '昨收': '%.2f' % r['prev_close'] if r['prev_close'] else '',
                '涨跌%': '%.2f' % r['chg'] if r['chg'] is not None else '',
                '成交量(手)': '%.0f' % r['vol_hand'] if r['vol_hand'] else '',
                '成交额(万)': '%.1f' % r['amt_wan'] if r['amt_wan'] is not None else '',
                '实时换手率%': '%.3f' % r['turnover'] if r.get('turnover') is not None else '',
                '昨日换手率%': '%.3f' % r['turn_prev'] if r.get('turn_prev') is not None else '',
                '换手进度%': '%.1f' % r['turn_prog'] if r.get('turn_prog') is not None else '',
                '量比(占昨量)%': '%.3f' % r['vr_prev'] if r['vr_prev'] is not None else '',
                '量比(占5日均量)%': '%.3f' % r['vr_avg5'] if r['vr_avg5'] is not None else '',
                '全单净额(万)': '%.1f' % (r['net'] / 1e4) if r.get('net') is not None else '',
                '净额占成交额%': '%.2f' % r['net_ratio'] if r.get('net_ratio') is not None else '',
                '阶段': r['phase'],
                '是否已撮合': '是' if r.get('matched') else '否',
                '买一价': '%.3f' % r['bid_price'] if r.get('bid_price') else '',
                '买一量(股)': r.get('bid_vol') if r.get('bid_vol') is not None else '',
                '卖一价': '%.3f' % r['ask_price'] if r.get('ask_price') else '',
                '卖一量(股)': r.get('ask_vol') if r.get('ask_vol') is not None else '',
                '快照为昨日数据': '是' if r.get('stale') else '否'})


def main():
    ap = argparse.ArgumentParser(description='集合竞价实时监控')
    ap.add_argument('codes', nargs='+', help='股票代码（可多个，逗号分隔）')
    ap.add_argument('--interval', type=int, default=5, help='轮询间隔（秒）')
    ap.add_argument('--once', action='store_true', help='只跑一轮')
    ap.add_argument('--csv', default='', help='CSV 输出（追加）')
    ap.add_argument('--until', default='09:25', help='到该时刻自动结束（HH:MM）')
    ap.add_argument('--notify', action='store_true', help='异动时发 macOS 本地通知')
    ap.add_argument('--th-vr', type=float, default=2.0, help='推送阈值：量比（占昨量%%）')
    ap.add_argument('--th-chg', type=float, default=3.0, help='推送阈值：涨跌幅（%%）')
    ap.add_argument('--th-turn', type=float, default=100.0,
                    help='推送阈值：换手进度%%（今日换手率÷昨日全天换手率）')
    args = ap.parse_args()

    codes = []
    for c in args.codes:
        codes.extend(x.strip() for x in c.split(',') if x.strip())
    codes = list(dict.fromkeys(codes))

    names = {}
    try:
        import sqlite3
        conn = sqlite3.connect(os.path.join(DATA, 'stock.db'))
        for c in codes:
            row = conn.execute('select name from Stock where code=?', (c,)).fetchone()
            if row:
                names[c] = row[0]
        conn.close()
    except Exception:
        pass

    end_hh, end_mm = (int(x) for x in args.until.split(':'))
    print('集合竞价监控启动 | 标的: %s | 间隔 %d 秒 | 结束于 %s'
          % (', '.join('%s(%s)' % (c, names.get(c, '')) for c in codes),
             args.interval, args.until))
    if args.notify:
        print('通知已开启（量比≥%s%% 或 涨跌幅≥%s%% 或 换手进度≥%s%% 时推送）'
              % (args.th_vr, args.th_chg, args.th_turn))

    state = {}      # code -> 上轮快照，用于异动判定
    fired = set()   # 已推送过的事件去重

    try:
        while True:
            phase, tag = auction_phase()
            # 实时换手率与资金流来自新浪全市场快照，一次请求覆盖全部标的
            snap = fetch_sina_snapshot(codes)
            rows = []
            for c in codes:
                r = collect(c, names, snap)
                if r is None or not r['price']:
                    print('%s %s 取数失败' % (datetime.now().strftime('%H:%M:%S'), c))
                    continue
                r['phase'] = phase
                rows.append(r)

            print('\n[%s] %s' % (datetime.now().strftime('%H:%M:%S'), phase))
            for r in rows:
                base = r['base'] or {}
                tag = ' [已撮合]' if r.get('matched') else ' [虚拟竞价]'
                print('  %s %s%s  现价 %.2f (昨收 %.2f, %+.2f%%)  量 %.0f 手  额 %s 万'
                      % (r['code'], r['name'], tag, r['price'], r['prev_close'] or 0,
                         r['chg'] or 0, r['vol_hand'] or 0,
                         '%.0f' % r['amt_wan'] if r['amt_wan'] is not None else '-'))
                if not r.get('matched'):
                    print('     买一 %.2f / %s 股    卖一 %.2f / %s 股'
                          % (r['bid_price'] or 0, r['bid_vol'] or 0,
                             r['ask_price'] or 0, r['ask_vol'] or 0))
                if r.get('stale'):
                    print('     ⚠ 资金流快照为<b>上一交易日</b>冻结值（当日尚无成交），'
                          '换手率/资金流非今日数据')
                print('     换手率 %.2f%%  (昨日全天 %.2f%%, 进度 %.0f%%)'
                      % (r['turnover'] or 0, r['turn_prev'] or 0,
                         r['turn_prog'] or 0))
                print('     量比: 占昨量 %s%%  占5日均量 %s%%'
                      % ('%.3f' % r['vr_prev'] if r['vr_prev'] is not None else '-',
                         '%.3f' % r['vr_avg5'] if r['vr_avg5'] is not None else '-'))
                if r.get('net') is not None:
                    print('     资金流: 全单净额 %+.0f 万 (占成交额 %.1f%%)%s'
                          % (r['net'] / 1e4, r['net_ratio'] or 0,
                             '  [昨日数据]' if r.get('stale') else ''))
                if base:
                    print('     基准: 昨(%s)量 %.0f 手, 5日均量 %.0f 手'
                          % (base['h5_date'], base['prev_vol'], base['avg5_vol']))
                if r['detail_time']:
                    print('     逐笔最新时点: %s' % r['detail_time'])

                if args.notify:
                    for key, msg in _detect_events(r, state.get(r['code']), args):
                        if key not in fired:
                            fired.add(key)
                            print('     ★ 推送: %s' % msg)
                            notify('%s %s' % (r['code'], r['name']),
                                   '实时监控', msg)

            for r in rows:
                state[r['code']] = dict(price=r['price'], vol=r['vol_hand'],
                                        chg=r['chg'], vr=r['vr_prev'],
                                        turn_prog=r.get('turn_prog'))

            if args.csv and rows:
                write_csv(args.csv, rows)

            if args.once:
                break
            now = datetime.now()
            if (now.hour, now.minute) >= (end_hh, end_mm):
                print('\n已到 %s，结束监控' % args.until)
                break
            time.sleep(args.interval)
    except KeyboardInterrupt:
        print('\n已停止')


if __name__ == '__main__':
    main()
