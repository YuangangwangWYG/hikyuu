# -*- coding: utf-8 -*-
"""缠论核心算法（简化缠论：包含合并 → 分型 → 笔 → 背驰）。

<b>与 Claw 版的关系</b>：本模块沿用
<code>/Users/whyszsy/CodeBuddy/Claw/trading-system/chanlun_monitor.py</code>
的算法口径（同一套 merge/fenxing/bi/area 逻辑），但把数据源换成本地 H5，
并把「4 个指数」扩展到<b>全市场个股</b>。

<b>算法四层</b>
  1. <b>包含关系合并</b> <code>merge_klines</code>
     处理「一K包一K」，方向由前一根的高低点决定；
     合并K 保留起始 bar 的 date，high/low 按方向取极值，close 取最新。
  2. <b>分型</b> <code>find_fenxing</code>
     顶分型（中间K高点最高）/ 底分型（中间K低点最低）。
  3. <b>笔</b> <code>build_bi</code>
     顶底交替 + 间隔 ≥ min_gap 根合并K + 幅度 ≥ min_pct%；
     同型分型连续出现时保留更极端者，并<b>回溯修正前一笔的终点</b>
     （否则前笔终点与后笔起点会错位）。
  4. <b>背驰</b> <code>bi_area</code> + <code>detect_divergence</code>
     最近两段同向笔，后笔创价格新高/新低，但笔内 MACD 柱面积
     （与笔同色的柱绝对和）小于前笔 → 力度衰竭。

<b>与 Claw 版的差异（重要）</b>
  · 数据源：新浪 500 根 → <b>本地 H5 5分钟/日线</b>（5分钟本地只有
    2026-07-16 起的数据，日线是全历史）
  · 标的：4 个指数 → <b>全市场个股 + 指数</b>
  · 周期：5/15/30/60分钟 + 日线 → <b>5/15/30/60分钟 + 日线</b>
    （15/30/60分钟由本地 5 分钟 bar <b>合成</b>，见 <code>resample</code>）
  · <b>新增中枢识别</b>（<code>find_zs</code>）：Claw 版没有，
    中枢是完整缠论的核心结构

用法：
    from chanlun_core import analyze
    r = analyze(bars)
    print(r['completed_divergence'], r['n_bi'])
"""
PRICE_SCALE = 1000.0
AMOUNT_SCALE = 1e3
DAY_DIV = 10000
MIN_DIV = 1000000
MIN_HM_DIV = 100


# ──────────────────────────────────────────────
#  MACD
# ──────────────────────────────────────────────

def calc_ema(data, period):
    """指数移动平均（前 period-1 根用 SMA 起步，与 Claw 版一致）。"""
    result = []
    multiplier = 2 / (period + 1)
    for i, price in enumerate(data):
        if i == 0:
            result.append(price)
        elif i < period - 1:
            result.append(sum(data[:i + 1]) / (i + 1))
        else:
            result.append((price - result[-1]) * multiplier + result[-1])
    return result


def calc_macd(closes, fast=12, slow=26, signal=9):
    """MACD：返回 (dif, dea, macd_bar)。

    <b>口径</b>：<code>macd_bar = (dif - dea) × 2</code>（国内券商习惯）。
    """
    ema_fast = calc_ema(closes, fast)
    ema_slow = calc_ema(closes, slow)
    dif = [f - s for f, s in zip(ema_fast, ema_slow)]
    dea = calc_ema(dif, signal)
    bar = [(d - e) * 2 for d, e in zip(dif, dea)]
    return dif, dea, bar


# ──────────────────────────────────────────────
#  缠论结构
# ──────────────────────────────────────────────

def merge_klines(bars):
    """K线包含关系合并。

    合并K 保留起始 bar 的 key/date，high/low 按合并方向取极值，close 取最新。

    <b>坑</b>：5 分钟 bar 一天有 48 根，<b>date 只到日</b>，
    若用 date 做唯一键，同一天的分型/笔会撞在一起（实测「当前笔」两端
    显示成同一天的两个价格，看不出先后）。故统一用 <code>key</code>
    （分钟级，含时分）做唯一标识，date 仅用于展示。
    """
    merged = []
    direction = 1
    for b in bars:
        if not merged:
            merged.append({'key': _key(b), 'date': b['date'],
                           'high': b['high'], 'low': b['low'],
                           'close': b['close'], 'vol': b.get('vol', 0)})
            continue
        last = merged[-1]
        contains = ((b['high'] >= last['high'] and b['low'] <= last['low']) or
                    (b['high'] <= last['high'] and b['low'] >= last['low']))
        if contains:
            if direction == 1:
                last['high'] = max(last['high'], b['high'])
                last['low'] = max(last['low'], b['low'])
            else:
                last['high'] = min(last['high'], b['high'])
                last['low'] = min(last['low'], b['low'])
            last['close'] = b['close']
            last['vol'] = b.get('vol', 0)
        else:
            direction = 1 if b['high'] > last['high'] else -1
            merged.append({'key': _key(b), 'date': b['date'],
                           'high': b['high'], 'low': b['low'],
                           'close': b['close'], 'vol': b.get('vol', 0)})
    return merged


def _key(b):
    """bar 的唯一键：优先用 key 字段，否则用 date。"""
    return b.get('key') or b['date']


def find_fenxing(merged):
    """分型识别：顶分型（中间K高点最高）/ 底分型（中间K低点最低）。"""
    fx = []
    for i in range(1, len(merged) - 1):
        a, b, c = merged[i - 1], merged[i], merged[i + 1]
        if b['high'] > a['high'] and b['high'] > c['high']:
            fx.append({'i': i, 'type': 'top', 'price': b['high'],
                       'date': b['date'], 'key': b['key']})
        elif b['low'] < a['low'] and b['low'] < c['low']:
            fx.append({'i': i, 'type': 'bot', 'price': b['low'],
                       'date': b['date'], 'key': b['key']})
    return fx


def build_bi(fx, min_gap=4, min_pct=0.5):
    """构笔。

    顶底交替 + 间隔 ≥ min_gap 根合并K + 幅度 ≥ min_pct% + 顶高于底/底低于顶。
    同类型分型连续出现时保留更极端的一个。
    """
    bis = []
    last = None
    for f in fx:
        if last is None:
            last = f
            continue
        if f['type'] == last['type']:
            if ((f['type'] == 'top' and f['price'] > last['price']) or
                    (f['type'] == 'bot' and f['price'] < last['price'])):
                if bis and bis[-1]['end'] is last:
                    prev_start = bis[-1]['start']
                    d = 'up' if f['type'] == 'top' else 'down'
                    p = abs(f['price'] / prev_start['price'] - 1) * 100
                    bis[-1]['end'] = f
                    bis[-1]['dir'] = d
                    bis[-1]['pct'] = round(p * (1 if d == 'up' else -1), 2)
                last = f
            continue
        if f['i'] - last['i'] < min_gap + 1:
            continue
        pct = (f['price'] / last['price'] - 1) * 100
        valid = ((f['type'] == 'top' and f['price'] > last['price']
                  and abs(pct) >= min_pct) or
                 (f['type'] == 'bot' and f['price'] < last['price']
                  and abs(pct) >= min_pct))
        if not valid:
            continue
        d = 'up' if f['type'] == 'top' else 'down'
        bis.append({'start': last, 'end': f, 'dir': d,
                    'pct': round(abs(pct) * (1 if d == 'up' else -1), 2)})
        last = f
    return bis


def bi_area(bi, date_index, macd_bar, end_key=None):
    """笔内 MACD 柱面积（与笔方向同色的柱绝对和）。

    下跌笔取绿柱（|负值|），上涨笔取红柱（正值）。
    <b>end_key</b> 可指定动态终点（未完成笔的最新K）。
    """
    s = date_index.get(_key(bi['start']))
    e = date_index.get(end_key or _key(bi['end']))
    if s is None or e is None or e <= s:
        return 0.0
    seg = macd_bar[s:e + 1]
    if bi['dir'] == 'down':
        return sum(abs(x) for x in seg if x < 0)
    return sum(x for x in seg if x > 0)


def find_zs(bis, min_bi=3):
    """中枢识别（Claw 版没有的部分）。

    <b>定义</b>：连续 <b>min_bi</b> 段笔中，后 min_bi-1 段的<b>重叠区间</b>
    [max(各段低点), min(各段高点)]，若该区间非空即为一个中枢。

    返回 list of dict: {start, end, zg（中枢上沿）, zd（中枢下沿）, n_bi}
    """
    if len(bis) < min_bi:
        return []
    out = []
    i = 0
    while i + min_bi - 1 < len(bis):
        seg = bis[i:i + min_bi]
        highs = [max(b['start']['price'], b['end']['price']) for b in seg]
        lows = [min(b['start']['price'], b['end']['price']) for b in seg]
        zg = min(highs[1:]) if len(highs) > 1 else highs[0]
        zd = max(lows[1:]) if len(lows) > 1 else lows[0]
        if zg > zd:
            out.append(dict(start=seg[0]['start']['date'],
                            end=seg[-1]['end']['date'],
                            zg=zg, zd=zd, n_bi=min_bi))
            i += min_bi
        else:
            i += 1
    return out


def detect_divergence(bis, date_index, macd_bar, last_key, last_close):
    """背驰判定。

    返回 dict:
      completed  已完成笔的背驰（'bottom_divergence@0.85' 形式或 '-'）
      dynamic    未完成笔的动态背驰（'pending_bottom_divergence' 或 '-'）
      dyn_ratio  动态背驰的力度比（当前笔面积 / 前一同向笔面积）
    """
    out = dict(completed='-', dynamic='-', dyn_ratio=None)
    if len(bis) < 2:
        return out

    last_bi = bis[-1]

    # ── 1. 已完成笔的背驰（最近两笔同向） ──
    same_dir = [b for b in bis if b['dir'] == last_bi['dir']]
    if len(same_dir) >= 2:
        prev, curr = same_dir[-2], same_dir[-1]
        a_prev = bi_area(prev, date_index, macd_bar)
        a_curr = bi_area(curr, date_index, macd_bar)
        new_ext = ((curr['dir'] == 'down'
                    and curr['end']['price'] < prev['end']['price']) or
                   (curr['dir'] == 'up'
                    and curr['end']['price'] > prev['end']['price']))
        if new_ext and a_prev > 0 and a_curr < a_prev:
            ratio = a_curr / a_prev
            tag = ('bottom_divergence' if curr['dir'] == 'down'
                   else 'top_divergence')
            out['completed'] = '%s@%.2f' % (tag, ratio)

    # ── 2. 未完成笔的动态背驰（盘中核心信号） ──
    prev_same = [b for b in bis[:-1] if b['dir'] == last_bi['dir']]
    if prev_same:
        prev = prev_same[-1]
        a_prev = bi_area(prev, date_index, macd_bar)
        cur_ext_price = (min(last_close, last_bi['start']['price'])
                         if last_bi['dir'] == 'down'
                         else max(last_close, last_bi['start']['price']))
        fake_end = dict(last_bi['end'])
        fake_end['price'] = cur_ext_price
        fake_bi = {'start': last_bi['start'], 'end': fake_end,
                   'dir': last_bi['dir']}
        a_cur = bi_area(fake_bi, date_index, macd_bar, end_key=last_key)
        new_ext = ((last_bi['dir'] == 'down'
                    and last_close < prev['end']['price']) or
                   (last_bi['dir'] == 'up'
                    and last_close > prev['end']['price']))
        if new_ext and a_prev > 0 and a_cur < a_prev:
            out['dyn_ratio'] = a_cur / a_prev
            out['dynamic'] = ('pending_bottom_divergence'
                              if last_bi['dir'] == 'down'
                              else 'pending_top_divergence')
    return out


def analyze(bars, min_bi_gap=4, min_bi_pct=0.5, min_bars=40):
    """单标的的完整缠论分析。

    bars: [{'date': str/int, 'open','high','low','close','vol'}, ...] 按时间升序。
    """
    if len(bars) < min_bars:
        return None
    closes = [b['close'] for b in bars]
    _dif, _dea, macd_bar = calc_macd(closes)
    date_index = {_key(b): i for i, b in enumerate(bars)}

    merged = merge_klines(bars)
    fx = find_fenxing(merged)
    bis = build_bi(fx, min_gap=min_bi_gap, min_pct=min_bi_pct)
    if len(bis) < 2:
        return None

    last_bi = bis[-1]
    last_close = closes[-1]
    last_date = bars[-1]['date']
    last_key = _key(bars[-1])
    div = detect_divergence(bis, date_index, macd_bar, last_key, last_close)
    zs = find_zs(bis)

    return dict(
        last_date=last_date, close=last_close,
        bi_dir=last_bi['dir'],
        bi_start_date=last_bi['start']['date'],
        bi_start_price=last_bi['start']['price'],
        bi_end_date=last_bi['end']['date'],
        bi_end_price=last_bi['end']['price'],
        bi_pct=last_bi['pct'],
        completed_divergence=div['completed'],
        dynamic_divergence=div['dynamic'],
        dyn_area_ratio=round(div['dyn_ratio'], 2) if div['dyn_ratio'] else None,
        macd_bar=round(macd_bar[-1], 4),
        n_bi=len(bis),
        n_zs=len(zs),
        zs_last=zs[-1] if zs else None,
    )


# ──────────────────────────────────────────────
#  周期合成
# ──────────────────────────────────────────────

def resample(bars, step):
    """把 5 分钟 bar 合成更大周期。

    <b>step</b>：目标周期的分钟数（15 / 30 / 60）。

    <b>坑 1</b>：bar 的时间戳是<b>结束时间</b>（如 09:35 那根 = 09:30~09:35），
    故分桶要先把结束时间换算回<b>开始时间</b>，否则跨边界的那根会归错桶。

    <b>坑 2</b>：<b>午休无 bar</b>（11:35~13:00 缺失），
    且分桶要<b>按交易时段起点对齐</b>，而不是按自然时钟 ——
    否则 30 分钟 bar 的边界会落在 10:00 / 10:20 这种地方，
    而 A 股惯例是 09:30-10:00 / 10:00-10:30。

    <b>坑 3</b>：<code>hm</code> 是 <b>HHMM 整数</b>（935 = 09:35），
    不是「当日分钟数」，做算术前必须先换算。
    """
    if step <= 5:
        return bars
    out = []
    bucket = []
    bucket_key = None
    for b in bars:
        key = (b['date'],) + _session_bucket(b.get('hm', 0), step)
        if bucket_key is None:
            bucket_key = key
        if key != bucket_key:
            if bucket:
                out.append(_merge_bucket(bucket))
            bucket = []
            bucket_key = key
        bucket.append(b)
    if bucket:
        out.append(_merge_bucket(bucket))
    return out


MORNING_START = 9 * 60 + 30
AFTERNOON_START = 13 * 60
BAR_SPAN = 5          # 源 bar 的长度（分钟）


def _hm_to_min(hm):
    """HHMM 整数 → 当日分钟数（935 → 575）。"""
    return (hm // 100) * 60 + (hm % 100)


def _session_bucket(hm, step):
    """按交易时段起点对齐分桶，返回 (上午/下午, 桶序号)。

    先把 bar 的**结束**时间换算成**开始**时间，再相对时段起点取整。
    """
    start = _hm_to_min(hm) - BAR_SPAN
    if start < AFTERNOON_START:
        base = MORNING_START
    else:
        base = AFTERNOON_START
    idx = max(0, (start - base)) // step
    return ('am' if base == MORNING_START else 'pm', int(idx))


def _merge_bucket(bucket):
    return dict(
        key=bucket[-1].get('key') or bucket[-1]['date'],
        date=bucket[-1]['date'],
        open=bucket[0]['open'], close=bucket[-1]['close'],
        high=max(x['high'] for x in bucket),
        low=min(x['low'] for x in bucket),
        vol=sum(x.get('vol', 0) for x in bucket),
        hm=bucket[-1]['hm'])


# ──────────────────────────────────────────────
#  一致性自检
# ──────────────────────────────────────────────

def self_check():
    """内置的一致性检查：跑通即可说明结构函数自洽。

    返回 (通过项数, 失败说明列表)。
    """
    fails = []

    # 1. EMA 的递推性质
    ema = calc_ema([1.0] * 30, 12)
    if abs(ema[-1] - 1.0) > 1e-9:
        fails.append('EMA 常数序列应保持常数')

    # 2. MACD 柱在常数序列上为 0
    _d, _e, bar = calc_macd([5.0] * 60)
    if abs(bar[-1]) > 1e-9:
        fails.append('常数序列的 MACD 柱应为 0')

    # 3. 包含合并：全是包含关系时应收敛为 1 根
    bars = [{'date': i, 'open': 10, 'high': 10 + i * 0.1, 'low': 9 - i * 0.1,
             'close': 10, 'vol': 1} for i in range(10)]
    merged = merge_klines(bars)
    if len(merged) != 1:
        fails.append('全包含序列应合并为 1 根，实得 %d' % len(merged))

    # 4. 分型：构造一个明确的顶分型
    m = [{'date': 0, 'key': 0, 'high': 10, 'low': 8, 'close': 9, 'vol': 1},
         {'date': 1, 'key': 1, 'high': 12, 'low': 9, 'close': 11, 'vol': 1},
         {'date': 2, 'key': 2, 'high': 10, 'low': 8, 'close': 9, 'vol': 1}]
    fx = find_fenxing(m)
    if len(fx) != 1 or fx[0]['type'] != 'top':
        fails.append('应识别出 1 个顶分型')

    # 5. 构笔：顶→底需要足够间隔与幅度
    fx2 = [{'i': 0, 'type': 'top', 'price': 20, 'date': 0, 'key': 0},
           {'i': 10, 'type': 'bot', 'price': 10, 'date': 10, 'key': 10},
           {'i': 20, 'type': 'top', 'price': 25, 'date': 20, 'key': 20}]
    bis = build_bi(fx2, min_gap=4, min_pct=0.5)
    if len(bis) != 2:
        fails.append('应构成 2 笔，实得 %d' % len(bis))
    if bis and bis[0]['dir'] != 'down':
        fails.append('顶→底 应为下跌笔')

    # 6. 笔面积：下跌笔取绿柱
    # <b>区间是闭区间</b>（s 到 e 含两端），故三根绿柱全部计入
    d_index = {0: 0, 1: 1, 2: 2}
    bars_test = [-1.0, -2.0, -0.5]
    bi_dn = {'start': {'date': 0, 'key': 0, 'price': 10},
             'end': {'date': 2, 'key': 2, 'price': 5}, 'dir': 'down'}
    a = bi_area(bi_dn, d_index, bars_test)
    if abs(a - 3.5) > 1e-9:
        fails.append('下跌笔面积应为 1+2+0.5=3.5，实得 %s' % a)
    # 上涨笔只取红柱
    bi_up = {'start': {'date': 0, 'key': 0, 'price': 5},
             'end': {'date': 2, 'key': 2, 'price': 10}, 'dir': 'up'}
    a2 = bi_area(bi_up, d_index, bars_test)
    if abs(a2) > 1e-9:
        fails.append('上涨笔在无红柱时面积应为 0，实得 %s' % a2)

    # 7. 周期合成：11:30 之后应切到下午的第一桶
    bars_5m = [
        {'date': 1, 'hm': 935, 'open': 1, 'high': 2, 'low': 0, 'close': 1, 'vol': 1},
        {'date': 1, 'hm': 940, 'open': 1, 'high': 3, 'low': 0, 'close': 2, 'vol': 1},
        {'date': 1, 'hm': 945, 'open': 1, 'high': 2, 'low': 0, 'close': 1, 'vol': 1},
        {'date': 1, 'hm': 1305, 'open': 1, 'high': 5, 'low': 0, 'close': 4, 'vol': 1},
        {'date': 1, 'hm': 1310, 'open': 1, 'high': 4, 'low': 0, 'close': 3, 'vol': 1},
    ]
    r30 = resample(bars_5m, 30)
    if len(r30) != 2:
        fails.append('30分钟合成应得 2 根（上午1+下午1），实得 %d' % len(r30))
    if r30 and r30[0]['high'] != 3:
        fails.append('上午桶的最高应为 3，实得 %s' % r30[0]['high'])

    # 8. 分桶必须按交易时段起点对齐：
    #    09:30~10:00 第 1 桶（含结束于 09:35~10:00 的 6 根），
    #    10:00~10:30 第 2 桶（含结束于 10:05/10:30 的 2 根）
    hm_seq = [935, 940, 945, 950, 955, 1000, 1005, 1030]
    seq = [{'date': 1, 'hm': h, 'open': 1, 'high': 1, 'low': 0, 'close': 1,
            'vol': 1} for h in hm_seq]
    b30 = resample(seq, 30)
    if len(b30) != 2:
        fails.append('30分钟应按 09:30 起点分成 2 桶，实得 %d' % len(b30))
    if len(b30) == 2:
        if b30[0]['vol'] != 6 or b30[1]['vol'] != 2:
            fails.append('30分钟桶的根数应为 6/2，实得 %s/%s'
                         % (b30[0]['vol'], b30[1]['vol']))

    # 9. 下午的桶独立编号：13:05 应归下午第 1 桶
    pm = resample([{'date': 1, 'hm': 1305, 'open': 1, 'high': 1, 'low': 0,
                    'close': 1, 'vol': 1}], 30)
    if len(pm) != 1:
        fails.append('下午首根应单独成桶，实得 %d' % len(pm))

    return len(fails) == 0, fails
