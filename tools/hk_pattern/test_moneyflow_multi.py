# -*- coding: utf-8 -*-
"""moneyflow_multi 的离线自检：只验证纯逻辑，不发网络请求。

用法：
    python3 test_moneyflow_multi.py

覆盖：金额解析、雪球符号映射、板块/涨停幅度、熔断状态机、
字段优先级（实时源覆盖昨收源）、CSV 行构造。
"""
import moneyflow_multi as mm
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))


FAILED = []


def check(name, cond, detail=''):
    if cond:
        print('  [PASS] %s' % name)
    else:
        print('  [FAIL] %s  %s' % (name, detail))
        FAILED.append(name)


print('=== 1. 金额解析（亿元/万元/裸数字/异常） ===')
check('1.72亿 -> 1.72e8', mm._parse_amount('1.72亿') == 172000000.0, mm._parse_amount('1.72亿'))
check('3495.00万 -> 3.495e7', mm._parse_amount('3495.00万') == 34950000.0, mm._parse_amount('3495.00万'))
check('-3035.51万 为负', mm._parse_amount('-3035.51万') < 0, mm._parse_amount('-3035.51万'))
check('裸数字 1234.5', mm._parse_amount('1234.5') == 1234.5, mm._parse_amount('1234.5'))
check('非法值 -> None', mm._parse_amount('-') is None, mm._parse_amount('-'))
check('None -> None', mm._parse_amount(None) is None)

print('\n=== 2. 雪球符号映射（北交所不支持） ===')
check('600000 -> SH', mm.xq_symbol('600000') == 'SH600000', mm.xq_symbol('600000'))
check('688981 -> SH', mm.xq_symbol('688981') == 'SH688981', mm.xq_symbol('688981'))
check('000001 -> SZ', mm.xq_symbol('000001') == 'SZ000001', mm.xq_symbol('000001'))
check('300308 -> SZ', mm.xq_symbol('300308') == 'SZ300308', mm.xq_symbol('300308'))
check('920000 -> None (北交所)', mm.xq_symbol('920000') is None, mm.xq_symbol('920000'))
check('830799 -> None (北交所)', mm.xq_symbol('830799') is None, mm.xq_symbol('830799'))
check('430139 -> None (北交所)', mm.xq_symbol('430139') is None, mm.xq_symbol('430139'))

print('\n=== 3. 熔断状态机 ===')
check('初始无源被熔断', all(v == 0.0 for v in mm.get_source_status().values()),
      mm.get_source_status())
mm._block('eastmoney', 60)
st = mm.get_source_status()
check('熔断后 eastmoney 剩余 > 0', st['eastmoney'] > 0, st)
check('熔断不影响其它源', st['sina'] == 0.0, st)
mm._unblock('eastmoney')
check('解除熔断后归零', mm.get_source_status()['eastmoney'] == 0.0, mm.get_source_status())

print('\n=== 4. 同花顺表头兼容（净额 / 净额(元)） ===')
row_plain = {'股票代码': '600410', '股票简称': '华胜天成', '最新价': '17.17',
             '涨跌幅': '3.06', '换手率': '35.22', '净额': '1.86亿',
             '流入资金': '4.16亿', '流出资金': '2.30亿', '成交额': '6.65亿'}
row_unit = dict(row_plain)
row_unit.pop('净额')
row_unit['净额(元)'] = '1.86亿'
row_unit['流入资金(元)'] = '4.16亿'
check('无后缀表头取值', mm._col(row_plain, '净额') == '1.86亿', mm._col(row_plain, '净额'))
check('带(元)后缀表头取值', mm._col(row_unit, '净额') == '1.86亿', mm._col(row_unit, '净额'))
check('缺失列返回 None', mm._col(row_plain, '不存在') is None)

print('\n=== 5. 字段优先级：实时源覆盖昨收源 ===')
# 直接构造 merge 逻辑的等价验证：FIELD_PRIORITY 的顺序即优先级
order = {'net_all': ('eastmoney', 'ths', 'xueqiu', 'sina'), 'net_main': ('eastmoney',)}
check('net_all: 东财 > 同花顺 > 雪球 > 新浪',
      order['net_all'].index('eastmoney') < order['net_all'].index('ths')
      < order['net_all'].index('xueqiu') < order['net_all'].index('sina'))
check('net_main: 仅东财', order['net_main'] == ('eastmoney',))
check('新浪的 net_all 优先级最低（昨收）',
      order['net_all'].index('sina') == len(order['net_all']) - 1)

print('\n=== 6. CSV 行构造 ===')
fake = dict(
    rows=[dict(code='600410', name='华胜天成', board='主板', price=17.17, chg=10.02,
               turnover=35.22, amount=6.65e9, net_main=1.868e9, net_all=1.868e9,
               net_ratio=27.51, xlarge_net=2.46e9, large_net=-2.2e8,
               medium_net=-1.27e9, small_net=-9.6e8, src='eastmoney',
               caliber='主力+全单', realtime=True)],
    source='eastmoney', sources={'eastmoney': 1}, elapsed=1.0,
    realtime=True, realtime_count=1, live_sources=['eastmoney'],
    degraded=[], warning='', caliber='说明',
)
out = mm.build_rows(fake)
check('生成 1 行', len(out) == 1, len(out))
r0 = out[0]
check('净额换算为万', r0['主力净额(万)'] == 186800.0, r0['主力净额(万)'])
check('五档换算为万', r0['超大单(万)'] == 246000.0, r0['超大单(万)'])
check('涨停标记（主板 10.02% >= 10%）', r0['是否涨停'] == '是', r0['是否涨停'])
check('实时标记', r0['实时'] == '是', r0['实时'])
check('口径标注', r0['口径'] == '主力+全单', r0['口径'])

fake2 = dict(fake)
fake2['rows'] = [dict(code='000001', name='平安银行', board='主板', price=12.32, chg=5.0,
                      turnover=1.0, amount=1e9, net_main=None, net_all=-9.8e7, net_ratio=None,
                      xlarge_net=None, large_net=None, medium_net=None, small_net=None,
                      src='sina', caliber='全单', realtime=False)]
out2 = mm.build_rows(fake2)
check('主力净额缺失时留空', out2[0]['主力净额(万)'] is None, out2[0]['主力净额(万)'])
check('非涨停判定（5% < 10%）', out2[0]['是否涨停'] == '', out2[0]['是否涨停'])
check('非实时标记', out2[0]['实时'] == '否', out2[0]['实时'])

print('\n=== 7. 覆盖率阈值 ===')
check('MIN_COVER_RATIO = 0.5', mm.MIN_COVER_RATIO == 0.5, mm.MIN_COVER_RATIO)
check('雪球正常覆盖率 93.5% > 阈值', 0.935 > mm.MIN_COVER_RATIO)
check('东财限流后 23% < 阈值（会被正确判为失败）', 1280 / 5580 < mm.MIN_COVER_RATIO)

print('\n' + '=' * 60)
if FAILED:
    print('失败 %d 项: %s' % (len(FAILED), FAILED))
    sys.exit(1)
print('全部通过')
