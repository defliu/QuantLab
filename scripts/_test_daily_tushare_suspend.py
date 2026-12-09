# -*- coding: utf-8 -*-
"""refresh_daily_tushare 停牌/复牌口径的回归测试（2026-11-24 立）。

背景：pro.daily 不返回停牌日，而离线包（= 回测口径）在停牌**首日**保留一行
（open/high/low=0、close=pre_close=前收、vol/amount=0、daily_basic 估值列空、
涨跌停与 adj_factor 照常、suspend_type='S'），连续停牌后续日不落行，复牌日保留
正常行并置 suspend_type='R'。回测按 suspend_timing/vol=0 判停牌
（scan_rotate_cost.py），在线链缺这些行会让实盘交易日与回测口径不一致。

用桩 pro 覆盖：
  1. 停牌首日（前一日有成交）→ 补出与包同模板的一行；
  2. 连续停牌（前一日 vol=0 / 无记录）→ 不落行；
  3. 复牌日 → 正常行打 R；未停牌行保持空串；
  4. suspend_d 抛异常 / 返回空 → 降级为不补，不阻断主流程；
  5. 输出列顺序/集合与 COLS 一致。
"""
import os
import sys

import pandas as pd

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import refresh_daily_tushare as R  # noqa: E402

FAILED = []
DAY = '20261120'


def check(name, cond, detail=''):
    if cond:
        print('  ok   %s' % name)
    else:
        print('  FAIL %s  %s' % (name, detail))
        FAILED.append(name)


class FakePro(object):
    def __init__(self):
        self.sd_error = None
        self.sd_empty = False
        self.nc_changes = None      # namechange(start_date,end_date) 返回：day 之后的变更
        self.nc_hist = {}           # namechange(ts_code=...) 返回：单股历史
        self.basic_names = {}       # stock_basic 现名覆盖

    def namechange(self, ts_code='', start_date='', end_date='', fields=None):
        if ts_code:
            return self.nc_hist.get(ts_code, pd.DataFrame())
        return self.nc_changes if self.nc_changes is not None else pd.DataFrame()

    def _day(self, rows):
        cols = ['ts_code', 'trade_date', 'open', 'high', 'low', 'close', 'pre_close',
                'change', 'pct_chg', 'vol', 'amount']
        return pd.DataFrame(rows, columns=cols)

    def daily(self, trade_date=None):
        # 600000 正常交易；000001 复牌（有成交）
        return self._day([
            ['600000.SH', DAY, 10.0, 10.5, 9.8, 10.2, 10.0, 0.2, 2.0, 12345.0, 1.2e5],
            ['000001.SZ', DAY, 20.0, 21.0, 19.5, 20.5, 20.0, 0.5, 2.5, 22345.0, 4.5e5],
        ])

    def daily_basic(self, trade_date=None):
        return pd.DataFrame({
            'ts_code': ['600000.SH', '000001.SZ'],
            'trade_date': [DAY, DAY],
            'turnover_rate': [0.5, 0.6],
            'pe_ttm': [5.0, 6.0],
        })

    def stk_limit(self, trade_date=None):
        # 停牌股也有涨跌停（包口径：停牌首日照常给）
        return pd.DataFrame({
            'ts_code': ['600000.SH', '000001.SZ', '600519.SH', '688111.SH'],
            'trade_date': [DAY] * 4,
            'up_limit': [11.0, 22.0, 110.0, 88.0],
            'down_limit': [9.0, 18.0, 90.0, 72.0],
        })

    def adj_factor(self, trade_date=None):
        return pd.DataFrame({
            'ts_code': ['600000.SH', '000001.SZ', '600519.SH', '688111.SH'],
            'trade_date': [DAY] * 4,
            'adj_factor': [1.5, 2.5, 4.2141, 3.0],
        })

    def stock_basic(self, exchange='', list_status='L', fields=None):
        codes = ['600000.SH', '000001.SZ', '600519.SH', '688111.SH']
        names = ['浦发银行', '平安银行', '*ST测试', '科创连续停']
        return pd.DataFrame({
            'ts_code': codes,
            'name': [self.basic_names.get(c, n) for c, n in zip(codes, names)],
            'list_date': ['19991110', '19910403', '20010827', '20190722'],
        })

    def suspend_d(self, trade_date=None):
        if self.sd_error:
            raise RuntimeError(self.sd_error)
        if self.sd_empty:
            return pd.DataFrame()
        # 600519 首日停（前日有成交）；688111 连续停（前日无成交）；000001 复牌
        return pd.DataFrame({
            'ts_code': ['600519.SH', '688111.SH', '000001.SZ'],
            'trade_date': [DAY] * 3,
            'suspend_timing': ['', '', ''],
            'suspend_type': ['S', 'S', 'R'],
        })


def fetch(pro, prev_close):
    return R._fetch_day(pro, DAY, prev_close)


def main():
    prev_close = {'600519.SH': 100.0, '600000.SH': 10.0, '000001.SZ': 20.0}

    print('== 1. 停牌首日补行 ==')
    df = fetch(FakePro(), prev_close)
    check('输出列与 COLS 完全一致', list(df.columns) == R.COLS,
          str(list(df.columns)))
    s = df[df['ts_code'] == '600519.SH']
    check('600519.SH 补出 1 行', len(s) == 1, 'rows=%d' % len(s))
    if len(s) == 1:
        r = s.iloc[0]
        check('open/high/low 为 0',
              r['open'] == 0 and r['high'] == 0 and r['low'] == 0)
        check('close=pre_close=前收 100.0',
              r['close'] == 100.0 and r['pre_close'] == 100.0)
        check('change/pct_chg/vol/amount 为 0',
              r['change'] == 0 and r['pct_chg'] == 0
              and r['vol'] == 0 and r['amount'] == 0)
        check('suspend_type=S、suspend_timing 空串',
              r['suspend_type'] == 'S' and r['suspend_timing'] == '')
        check('涨跌停取 stk_limit', r['up_limit'] == 110.0 and r['down_limit'] == 90.0)
        check('adj_factor 取 adj_factor', abs(r['adj_factor'] - 4.2141) < 1e-12)
        check('daily_basic 估值列留空（NaN）', pd.isna(r['turnover_rate']))
        check('is_st 由 stock_basic 名称现算', r['is_st'] == 1.0)
        check('listed_days 为正数', r['listed_days'] > 0)
        check('trade_date 为 Timestamp', isinstance(r['trade_date'], pd.Timestamp))

    print('== 2. 连续停牌不落行 ==')
    check('688111.SH（前日无成交）不落行',
          len(df[df['ts_code'] == '688111.SH']) == 0)

    print('== 3. 复牌日打 R ==')
    resumed = df[df['ts_code'] == '000001.SZ']
    check('000001.SZ 保持正常交易行且 suspend_type=R',
          len(resumed) == 1 and resumed.iloc[0]['suspend_type'] == 'R'
          and resumed.iloc[0]['vol'] == 22345.0)
    normal = df[df['ts_code'] == '600000.SH']
    check('未停牌行 suspend_type 为空串',
          len(normal) == 1 and normal.iloc[0]['suspend_type'] == '')
    check('总行数 = 2 正常/复牌 + 1 首停', len(df) == 3, 'rows=%d' % len(df))

    print('== 4. suspend_d 降级 ==')
    p = FakePro()
    p.sd_error = 'no permission'
    df_err = fetch(p, prev_close)
    check('抛异常时仍返回正常行、不补停牌行',
          len(df_err) == 2 and '600519.SH' not in set(df_err['ts_code']))
    check('抛异常时不打 R（suspend_type 全空）',
          set(df_err['suspend_type']) == {''})
    p2 = FakePro()
    p2.sd_empty = True
    check('返回空表时同样降级', len(fetch(p2, prev_close)) == 2)

    print('== 5. prev_close 缺失时保守不补 ==')
    df_none = fetch(FakePro(), {})
    check('prev_close 为空 → 不补首停行（无法确定前收）',
          len(df_none) == 2, 'rows=%d' % len(df_none))
    check('但复牌 R 标记仍生效',
          df_none.loc[df_none['ts_code'] == '000001.SZ', 'suspend_type'].iloc[0] == 'R')

    print('== 6. 历史日 is_st 用「当日名称」 ==')
    p3 = FakePro()
    # 600519.SH 于 11-23 起改名 *ST测试（现名含 ST），11-20 当日名为「贵州茅台」
    p3.nc_changes = pd.DataFrame({'ts_code': ['600519.SH'], 'name': ['*ST测试'],
                                  'start_date': ['20261123']})
    p3.nc_hist = {'600519.SH': pd.DataFrame({
        'ts_code': ['600519.SH', '600519.SH'],
        'name': ['贵州茅台', '*ST测试'],
        'start_date': ['20200101', '20261123'],
    })}
    df_hist = fetch(p3, prev_close)
    row = df_hist[df_hist['ts_code'] == '600519.SH'].iloc[0]
    check('回补 11-20 时按当日名判 is_st=0（不按现名 *ST）', row['is_st'] == 0.0,
          'is_st=%r' % row['is_st'])
    check('其他股票 is_st 不受影响',
          df_hist.loc[df_hist['ts_code'] == '600000.SH', 'is_st'].iloc[0] == 0.0)
    df_now = fetch(FakePro(), prev_close)
    check('无历史变更时 is_st 仍按现名（*ST→1）',
          df_now.loc[df_now['ts_code'] == '600519.SH', 'is_st'].iloc[0] == 1.0)

    print('== 7. 改名生效当日 stock_basic 滞后 ==')
    p4 = FakePro()
    p4.basic_names = {'600519.SH': '贵州茅台'}     # 现名仍是旧名（stock_basic 未切换）
    p4.nc_changes = pd.DataFrame({'ts_code': ['600519.SH'], 'name': ['*ST测试'],
                                  'start_date': [DAY]})
    df_eff = fetch(p4, prev_close)
    row_eff = df_eff[df_eff['ts_code'] == '600519.SH'].iloc[0]
    check('生效日=当日时按 namechange 判 is_st=1（不信滞后的现名）',
          row_eff['is_st'] == 1.0, 'is_st=%r' % row_eff['is_st'])

    print()
    if FAILED:
        print('FAILED=%d: %s' % (len(FAILED), ','.join(FAILED)))
        return 1
    print('ALL OK')
    return 0


if __name__ == '__main__':
    sys.exit(main())
