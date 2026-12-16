# coding=utf-8
"""P16 执行壳成交标识回归。

覆盖四份受影响壳：G2 UTF-8 源、G2 构建产物、G2 沙箱产物、V13 构建产物。
原始缺陷：同一委托拆成 400/300/400 三笔同价同量成交时，旧
(code, vol, price, remark) 键把两笔 400 合并成一笔，账本永久少记。
"""
import importlib.util
import sys
from pathlib import Path

import pytest


ROOT = Path(__file__).resolve().parents[1]
P16 = ROOT / "projects" / "Project_16_LightGBM股票大师"
SHELLS = [
    P16 / "strategy_p16_g2_exec.py",
    P16 / "build" / "strategy_p16_g2_exec.py",
    P16 / "build" / "strategy_p16_v13_exec.py",
    P16 / "build" / "strategy_p16_g2_exec_70180771.py",
]

SID = "g2-20261216-abcdef12"
REMARK = SID + "-1"


class Deal(object):
    def __init__(self, code="605155.SH", vol=400, px=11.02,
                 remark=REMARK, opt="证券买入", trade_date=None,
                 trade_time=None):
        self.m_strInstrumentID = code.split(".")[0]
        self.m_strExchangeID = code.split(".")[1]
        self.m_nVolume = vol
        self.m_dPrice = px
        self.m_strRemark = remark
        self.m_strOptName = opt
        if trade_date is not None:
            self.m_strTradeDate = trade_date
        if trade_time is not None:
            self.m_strTradeTime = trade_time


class DealContext(object):
    def __init__(self, deals):
        self.deals = list(deals)

    def get_current_time(self):
        return "20261216103000"

    def get_trade_detail_data(self, account, account_type, kind):
        return self.deals if kind == "deal" else []


def _load_shell(path, index):
    name = "p16_exec_fill_identity_%d" % index
    spec = importlib.util.spec_from_file_location(name, str(path))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture(params=SHELLS, ids=lambda p: p.name)
def shell(request, monkeypatch):
    module = _load_shell(request.param, SHELLS.index(request.param))
    module._g["fills_seen"] = set()
    module._g["unattr_seen"] = set()
    module._g["pending_reports"] = []
    module._g["fill_no_remark_warned"] = False
    module._g["legs_side"] = {}
    reports = []
    monkeypatch.setattr(module, "_report_fills",
                        lambda fills: reports.append([dict(x) for x in fills]))
    monkeypatch.setattr(module, "_log", lambda msg: None)
    return module, reports


def _flat(reports):
    return [item for batch in reports for item in batch]


def _legacy_report_count(deals):
    """在测试中显式重放修复前的 (code, vol, price, remark) 去重逻辑。"""
    seen = set()
    accepted = []
    for deal in deals:
        key = tuple(deal[:4])
        if key in seen:
            continue
        seen.add(key)
        accepted.append(key)
    return len(accepted)


def test_incident_400_300_400_legacy_key_loses_one_but_fix_keeps_three(shell):
    module, reports = shell
    deals = [Deal(vol=400), Deal(vol=300), Deal(vol=400)]

    extracted = module._extract_deals(deals)
    assert _legacy_report_count(extracted) == 2

    module._log_new_fills(DealContext(deals), SID)
    fills = _flat(reports)

    assert len(fills) == 3
    assert [item["vol"] for item in fills] == [400, 300, 400]
    assert len({item["fill_id"] for item in fills}) == 3


def test_cumulative_snapshot_repeat_is_idempotent_and_append_reports_only_new(shell):
    module, reports = shell
    first = [Deal(vol=400), Deal(vol=300), Deal(vol=400)]

    module._log_new_fills(DealContext(first), SID)
    assert len(_flat(reports)) == 3

    module._log_new_fills(DealContext(first), SID)
    assert len(_flat(reports)) == 3

    module._g["fills_seen"] = set()
    module._g["unattr_seen"] = set()
    reports[:] = []
    module._log_new_fills(DealContext(first[:2]), SID)
    module._log_new_fills(DealContext(first), SID)
    assert [item["vol"] for item in _flat(reports)] == [400, 300, 400]


def test_missing_time_is_deterministic_and_time_separates_same_signature(shell):
    module, _ = shell
    no_time = [Deal(vol=400), Deal(vol=400), Deal(vol=400)]
    first_ids = [fid for _, fid in module._deal_identities(module._extract_deals(no_time))]
    second_ids = [fid for _, fid in module._deal_identities(module._extract_deals(no_time))]
    assert first_ids == second_ids
    assert len(set(first_ids)) == 3

    timed = [Deal(vol=400, trade_time="093000"),
             Deal(vol=400, trade_time="093001")]
    timed_ids = [fid for _, fid in module._deal_identities(module._extract_deals(timed))]
    assert timed_ids[0] != timed_ids[1]


def test_deal_trade_date_wins_over_current_day(shell):
    module, _ = shell
    extracted = module._extract_deals([
        Deal(vol=400, trade_date="20261209", trade_time="093000")
    ])
    day_one = module._deal_identities(extracted, trade_day="20261216")[0][1]
    day_two = module._deal_identities(extracted, trade_day="20261217")[0][1]
    assert day_one == day_two


def test_foreign_fill_never_reports(shell):
    module, reports = shell
    deal = Deal(remark="v13-20261216-deadbeef-1")
    module._log_new_fills(DealContext([deal]), SID)
    module._log_new_fills(DealContext([deal]), SID)
    assert reports == []
    assert len(module._g["fills_seen"]) == 1


def test_no_remark_never_reports(shell):
    module, reports = shell
    module._log_new_fills(DealContext([Deal(remark="")]), SID)
    assert reports == []
    assert module._g["fills_seen"] == set()


def test_sid_unavailable_rescan_reports_once(shell):
    module, reports = shell
    deals = [Deal(vol=400), Deal(vol=300), Deal(vol=400)]

    module._log_new_fills(DealContext(deals), "")
    assert reports == []
    assert len(module._g["unattr_seen"]) == 3

    module._log_new_fills(DealContext(deals), SID)
    assert len(_flat(reports)) == 3
    assert module._g["unattr_seen"] == set()

    module._log_new_fills(DealContext(deals), SID)
    assert len(_flat(reports)) == 3


def test_pending_retry_preserves_fill_id(shell, monkeypatch):
    module, _ = shell
    fill_id = "a" * 64
    fill = {"code": "605155.SH", "side": "BUY", "vol": 400,
            "price": 11.02, "fill_id": fill_id}
    module._g["pending_reports"] = [dict(fill)]
    calls = []
    responses = ["offline", None]

    def fake_post(fills):
        calls.append([dict(x) for x in fills])
        return responses.pop(0)

    monkeypatch.setattr(module, "_post_fills", fake_post)
    module._retry_pending()
    assert module._g["pending_reports"] == [fill]

    module._retry_pending()
    assert module._g["pending_reports"] == []
    assert calls[1][0]["fill_id"] == fill_id


def test_sandbox_70180771_has_modern_sid_rescan_and_pending_hooks():
    module = _load_shell(P16 / "build" / "strategy_p16_g2_exec_70180771.py", 99)
    assert "unattr_seen" in module._g
    assert "pending_reports" in module._g
    assert "PENDING_REPORTS_MAX" in module.__dict__
    assert callable(module._retry_pending)
    source = (P16 / "build" / "strategy_p16_g2_exec_70180771.py").read_bytes().decode("gbk")
    assert source.index("\n            _retry_pending()") < source.index("\n            _log_new_fills(C")
