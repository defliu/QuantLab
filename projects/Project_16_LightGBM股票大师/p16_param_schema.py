# coding: utf-8
"""P16 参数单一事实源（G2 / ENS / V1.3 + 内置 SIGNAL_*）。

背景（T-20261129 批次 B3）：
  同一组交易参数长期散落在 g2_config.py、g2_ens_config.py、qmt_config.py 以及
  两个内置策略源码的 SIGNAL_* 常量中。任何一处改动若漏同步，外部计划层与内置
  执行层就会用不同口径交易，且现有测试很难发现。

本模块只做三件事：
  1. 用声明式 PROFILES 保存默认值（唯一的代码事实源）；
  2. 支持显式白名单环境变量覆盖（沿用既有 PF_MODE_* / GAP_* / G2_TIER_* 变量）；
  3. 在导入配置时校验单 profile 与跨 profile 一致性，内置源码则用 AST 复核。

注意：
  - 不 import g2_config / g2_ens_config / qmt_config，避免循环依赖；
  - 不读写任何交易账本、不做部署、不修改 build/ 产物；
  - 内置策略源码运行在 QMT 沙箱内，保持自包含，不在产物里 import 本模块；
    构建/生成阶段用 validate_builtin_sources() 复核字面量与 schema 一致。
"""
from __future__ import annotations

import argparse
import ast
import copy
import json
import os
import sys
from typing import Any, Mapping, Optional


class ParamSchemaError(ValueError):
    """参数缺失、冲突或与内置源码不一致。"""


CANONICAL_ACCOUNT_ID = "67014907"
PROFILE_NAMES = ("g2", "ens", "v13")
POSFILTER_MODES = ("", "lite", "full")


# fmt: off
PROFILES: dict[str, dict[str, Any]] = {
    "g2": {
        "account_id": "67014907",
        "start_capital": 100000.0,
        "top_n": 3,
        "select_top": 10,
        "reserve_cash_pct": 0.02,
        "min_order_vol": 100,
        "redline": 60.0,
        "hold_days": 15,
        "posfilter_mode": "",
        "gap_hard_pct": -5.0,
        "gap_open_pct": -3.0,
        "gap_vr": 3.3,
        "tier_stop_pct": -1.5,
        "tier_half_pct": -1.0,
        "deploy_pct": 0.98,
        "half_deploy_pct": 0.50,
        "signal": {
            "enabled": True,
            "hm": "09:50",
            "deadline_hm": "09:58",
            "redline_prob": 0.60,
            "top_n": 3,
            "select_top": 10,
            "hold_days": 15,
            "min_vol": 100,
            "deploy_pct": 0.98,
            "half_deploy_pct": 0.50,
            "tier_stop_pct": -1.5,
            "tier_half_pct": -1.0,
            "trade_hours": 5,
            "min_bars": 250,
            "batch": 200,
            "hs300_syms": ("000300.SH", "399300.SZ"),
        },
    },
    "ens": {
        "account_id": "67014907",
        "start_capital": 100000.0,
        "top_n": 5,
        "select_top": 10,
        "reserve_cash_pct": 0.02,
        "min_order_vol": 100,
        "redline": 60.0,
        "hold_days": 10,
        "posfilter_mode": "",
        "gap_hard_pct": -5.0,
        "gap_open_pct": -3.0,
        "gap_vr": 3.3,
        "tier_stop_pct": -1.5,
        "tier_half_pct": -1.0,
        "deploy_pct": 0.98,
        "half_deploy_pct": 0.50,
        "signal": {
            "enabled": False,
            "hm": "09:31",
            "deadline_hm": "09:39",
            "redline_prob": 0.60,
            "top_n": 5,
            "select_top": 10,
            "hold_days": 10,
            "min_vol": 100,
            "deploy_pct": 0.98,
            "half_deploy_pct": 0.50,
            "tier_stop_pct": -1.5,
            "tier_half_pct": -1.0,
            "trade_hours": 5,
            "min_bars": 250,
            "batch": 200,
            "hs300_syms": ("000300.SH", "399300.SZ"),
        },
    },
    "v13": {
        "account_id": "67014907",
        "start_capital": 100000,
        "max_position_pct": 0.50,
        "max_position_num": 2,
        "reserve_cash_pct": 0.02,
        "min_order_amount": 2000.0,
        "min_order_vol": 100,
        "posfilter_mode": "lite",
        "gap_hard_pct": -5.0,
        "gap_open_pct": -3.0,
        "gap_vr": 3.3,
        "comm_rate": 0.0002,
        "comm_min": 5.0,
        "stamp_rate": 0.0005,
        "trans_rate": 0.00001,
        "stop_loss_pct": -0.07,
        "take_profit_pct": 0.15,
        "trailing_pct": 0.08,
        "trailing_activate_pct": 0.08,
    },
}
# fmt: on


# 环境变量覆盖白名单：只保留既有的、经实盘验证过的开关，避免任意参数被
# 环境变量悄悄改写。GAP_* / G2_TIER_* 同时作用于 G2/ENS，保证共享口径一致。
ENV_OVERRIDES: dict[str, dict[str, str]] = {
    "g2": {
        "posfilter_mode": "PF_MODE_G2",
        "gap_hard_pct": "GAP_HARD_PCT",
        "gap_open_pct": "GAP_OPEN_PCT",
        "gap_vr": "GAP_VR",
        "tier_stop_pct": "G2_TIER_STOP",
        "tier_half_pct": "G2_TIER_HALF",
    },
    "ens": {
        "gap_hard_pct": "GAP_HARD_PCT",
        "gap_open_pct": "GAP_OPEN_PCT",
        "gap_vr": "GAP_VR",
        "tier_stop_pct": "G2_TIER_STOP",
        "tier_half_pct": "G2_TIER_HALF",
    },
    "v13": {
        "posfilter_mode": "PF_MODE_V13",
        "gap_hard_pct": "GAP_HARD_PCT",
        "gap_open_pct": "GAP_OPEN_PCT",
        "gap_vr": "GAP_VR",
    },
}


SIGNAL_KEY_MAP = {
    "enabled": "SIGNAL_ENABLED",
    "hm": "SIGNAL_HM",
    "deadline_hm": "SIGNAL_DEADLINE_HM",
    "redline_prob": "SIGNAL_REDLINE_PROB",
    "top_n": "SIGNAL_TOP_N",
    "select_top": "SIGNAL_SELECT_TOP",
    "hold_days": "SIGNAL_HOLD_DAYS",
    "min_vol": "SIGNAL_MIN_VOL",
    "deploy_pct": "SIGNAL_DEPLOY_PCT",
    "half_deploy_pct": "SIGNAL_HALF_DEPLOY_PCT",
    "tier_stop_pct": "SIGNAL_TIER_STOP_PCT",
    "tier_half_pct": "SIGNAL_TIER_HALF_PCT",
    "trade_hours": "SIGNAL_TRADE_HOURS",
    "min_bars": "SIGNAL_MIN_BARS",
    "batch": "SIGNAL_BATCH",
    "hs300_syms": "SIGNAL_HS300_SYMS",
}


def _fail(profile: str, message: str) -> None:
    raise ParamSchemaError("[PARAM-SCHEMA][%s] %s" % (profile, message))


def _coerce(current: Any, raw: str, env_name: str) -> Any:
    """按默认值类型转换环境变量；空串仅允许用于字符串参数。"""
    if isinstance(current, bool):
        low = raw.strip().lower()
        if low in ("1", "true", "yes", "on"):
            return True
        if low in ("0", "false", "no", "off"):
            return False
        raise ParamSchemaError("%s=%r 不是合法布尔值" % (env_name, raw))
    if isinstance(current, int):
        try:
            return int(raw.strip())
        except ValueError:
            raise ParamSchemaError("%s=%r 不是合法整数" % (env_name, raw))
    if isinstance(current, float):
        try:
            return float(raw.strip())
        except ValueError:
            raise ParamSchemaError("%s=%r 不是合法浮点数" % (env_name, raw))
    if isinstance(current, str):
        return raw
    raise ParamSchemaError("%s 不支持环境变量覆盖（类型 %s）"
                           % (env_name, type(current).__name__))


def _resolve_profile(name: str, environ: Optional[Mapping[str, str]] = None) -> dict[str, Any]:
    if name not in PROFILES:
        raise ParamSchemaError("未知 profile：%s（可选 %s）"
                               % (name, ", ".join(PROFILE_NAMES)))
    env = os.environ if environ is None else environ
    data = copy.deepcopy(PROFILES[name])
    for key, env_name in ENV_OVERRIDES.get(name, {}).items():
        if env_name not in env:
            continue
        data[key] = _coerce(data[key], str(env[env_name]), env_name)
    # TIER 门控同时被外部计划层与内置 SIGNAL_* 使用；环境变量覆盖必须一起同步。
    sig = data.get("signal")
    if isinstance(sig, dict):
        for key in ("tier_stop_pct", "tier_half_pct"):
            if key in data:
                sig[key] = data[key]
    return data


def _require(profile: str, cond: bool, message: str) -> None:
    if not cond:
        _fail(profile, message)


def _near(a: float, b: float, tol: float = 1e-9) -> bool:
    return abs(float(a) - float(b)) <= tol


def _parse_hm(value: Any, profile: str, field: str) -> int:
    text = str(value)
    parts = text.split(":")
    _require(profile, len(parts) == 2 and all(p.isdigit() for p in parts),
             "%s=%r 不是 HH:MM" % (field, value))
    hour, minute = int(parts[0]), int(parts[1])
    _require(profile, 0 <= hour <= 23 and 0 <= minute <= 59,
             "%s=%r 超出 00:00-23:59" % (field, value))
    return hour * 60 + minute


def _validate_signal(profile: str, data: Mapping[str, Any]) -> None:
    sig = data.get("signal")
    _require(profile, isinstance(sig, Mapping), "缺少 signal 段")
    assert isinstance(sig, Mapping)

    enabled = sig.get("enabled")
    _require(profile, isinstance(enabled, bool), "signal.enabled 必须是 bool")
    hm_min = _parse_hm(sig.get("hm"), profile, "signal.hm")
    deadline_min = _parse_hm(sig.get("deadline_hm"), profile, "signal.deadline_hm")
    _require(profile, hm_min < deadline_min,
             "signal.hm(%s) 必须早于 signal.deadline_hm(%s)"
             % (sig.get("hm"), sig.get("deadline_hm")))

    redline_prob = float(sig.get("redline_prob", 0))
    _require(profile, 0.0 < redline_prob < 1.0,
             "signal.redline_prob 必须在 (0,1)，当前 %r" % redline_prob)
    top_n = int(sig.get("top_n", 0))
    select_top = int(sig.get("select_top", 0))
    hold_days = int(sig.get("hold_days", 0))
    min_vol = int(sig.get("min_vol", 0))
    _require(profile, top_n > 0, "signal.top_n 必须 > 0")
    _require(profile, select_top >= top_n,
             "signal.select_top(%d) 必须 >= signal.top_n(%d)" % (select_top, top_n))
    _require(profile, hold_days > 0, "signal.hold_days 必须 > 0")
    _require(profile, min_vol > 0 and min_vol % 100 == 0,
             "signal.min_vol(%d) 必须是 100 的正整数倍" % min_vol)

    deploy = float(sig.get("deploy_pct", 0))
    half = float(sig.get("half_deploy_pct", 0))
    reserve = float(data.get("reserve_cash_pct", 0))
    _require(profile, 0.0 < half < deploy <= 1.0,
             "signal 部署比例必须满足 0 < half_deploy_pct < deploy_pct <= 1")
    _require(profile, _near(deploy, 1.0 - reserve),
             "signal.deploy_pct(%.4f) 必须约等于 1-reserve_cash_pct(%.4f)"
             % (deploy, 1.0 - reserve))

    tier_stop = float(sig.get("tier_stop_pct", 0))
    tier_half = float(sig.get("tier_half_pct", 0))
    _require(profile, tier_stop < tier_half < 0.0,
             "signal TIER 阈值必须满足 tier_stop_pct < tier_half_pct < 0")
    _require(profile, int(sig.get("trade_hours", 0)) > 0, "signal.trade_hours 必须 > 0")
    _require(profile, int(sig.get("min_bars", 0)) > 0, "signal.min_bars 必须 > 0")
    _require(profile, int(sig.get("batch", 0)) > 0, "signal.batch 必须 > 0")
    syms = sig.get("hs300_syms")
    _require(profile, isinstance(syms, (tuple, list)) and len(syms) > 0,
             "signal.hs300_syms 必须是非空序列")

    # 内置 SIGNAL_* 必须与外部配置同源；enabled/hm/deadline 允许各臂不同。
    pairs = (
        ("top_n", "top_n"),
        ("select_top", "select_top"),
        ("hold_days", "hold_days"),
        ("min_order_vol", "min_vol"),
        ("deploy_pct", "deploy_pct"),
        ("half_deploy_pct", "half_deploy_pct"),
        ("tier_stop_pct", "tier_stop_pct"),
        ("tier_half_pct", "tier_half_pct"),
    )
    for outer_key, sig_key in pairs:
        outer = data.get(outer_key)
        inner = sig.get(sig_key)
        if isinstance(outer, float):
            same = _near(outer, float(inner))
        else:
            same = outer == inner
        _require(profile, same,
                 "signal.%s(%r) 必须等于 profile.%s(%r)"
                 % (sig_key, inner, outer_key, outer))
    _require(profile, _near(float(data.get("redline", 0)), redline_prob * 100.0),
             "signal.redline_prob(%.4f) 必须等于 profile.redline/100(%.4f)"
             % (redline_prob, float(data.get("redline", 0)) / 100.0))


def _validate_external(profile: str, data: Mapping[str, Any]) -> None:
    account = str(data.get("account_id", "")).strip()
    _require(profile, account == CANONICAL_ACCOUNT_ID,
             "account_id=%r 必须等于 %s" % (account, CANONICAL_ACCOUNT_ID))
    _require(profile, float(data.get("start_capital", 0)) > 0, "start_capital 必须 > 0")

    reserve = float(data.get("reserve_cash_pct", -1))
    _require(profile, 0.0 <= reserve < 1.0, "reserve_cash_pct 必须在 [0,1)")
    top_n = int(data.get("top_n", 0))
    select_top = int(data.get("select_top", 0))
    _require(profile, top_n > 0, "top_n 必须 > 0")
    _require(profile, select_top >= top_n, "select_top(%d) 必须 >= top_n(%d)"
             % (select_top, top_n))
    hold_days = int(data.get("hold_days", 0))
    _require(profile, hold_days > 0, "hold_days 必须 > 0")
    min_vol = int(data.get("min_order_vol", 0))
    _require(profile, min_vol > 0 and min_vol % 100 == 0,
             "min_order_vol(%d) 必须是 100 的正整数倍" % min_vol)
    _require(profile, float(data.get("redline", 0)) > 0, "redline 必须 > 0")

    deploy = float(data.get("deploy_pct", 0))
    half = float(data.get("half_deploy_pct", 0))
    _require(profile, 0.0 < half < deploy <= 1.0,
             "部署比例必须满足 0 < half_deploy_pct < deploy_pct <= 1")
    _require(profile, _near(deploy, 1.0 - reserve),
             "deploy_pct(%.4f) 必须约等于 1-reserve_cash_pct(%.4f)"
             % (deploy, 1.0 - reserve))

    gap_hard = float(data.get("gap_hard_pct", 0))
    gap_open = float(data.get("gap_open_pct", 0))
    gap_vr = float(data.get("gap_vr", 0))
    _require(profile, gap_hard < gap_open < 0.0,
             "GAP 阈值必须满足 gap_hard_pct < gap_open_pct < 0")
    _require(profile, gap_vr > 0, "gap_vr 必须 > 0")
    tier_stop = float(data.get("tier_stop_pct", 0))
    tier_half = float(data.get("tier_half_pct", 0))
    _require(profile, tier_stop < tier_half < 0.0,
             "TIER 阈值必须满足 tier_stop_pct < tier_half_pct < 0")
    _require(profile, data.get("posfilter_mode") in POSFILTER_MODES,
             "posfilter_mode=%r 不在 %s" % (data.get("posfilter_mode"), POSFILTER_MODES))
    _validate_signal(profile, data)


def _validate_v13(data: Mapping[str, Any]) -> None:
    profile = "v13"
    account = str(data.get("account_id", "")).strip()
    _require(profile, account == CANONICAL_ACCOUNT_ID,
             "account_id=%r 必须等于 %s" % (account, CANONICAL_ACCOUNT_ID))
    _require(profile, float(data.get("start_capital", 0)) > 0, "start_capital 必须 > 0")
    max_pct = float(data.get("max_position_pct", 0))
    max_num = int(data.get("max_position_num", 0))
    reserve = float(data.get("reserve_cash_pct", -1))
    _require(profile, 0.0 < max_pct <= 1.0, "max_position_pct 必须在 (0,1]")
    _require(profile, max_num > 0, "max_position_num 必须 > 0")
    _require(profile, 0.0 <= reserve < 1.0, "reserve_cash_pct 必须在 [0,1)")
    total_pct = max_pct * max_num
    _require(profile, total_pct + 1e-9 >= 1.0 - reserve,
             "max_position_pct*max_position_num(%.4f) 必须覆盖 1-reserve(%.4f)"
             % (total_pct, 1.0 - reserve))
    _require(profile, total_pct <= 1.0 + 1e-9,
             "max_position_pct*max_position_num(%.4f) 不得超过 1" % total_pct)
    _require(profile, float(data.get("min_order_amount", 0)) > 0,
             "min_order_amount 必须 > 0")
    min_vol = int(data.get("min_order_vol", 0))
    _require(profile, min_vol > 0 and min_vol % 100 == 0,
             "min_order_vol(%d) 必须是 100 的正整数倍" % min_vol)
    _require(profile, data.get("posfilter_mode") in POSFILTER_MODES,
             "posfilter_mode=%r 不在 %s" % (data.get("posfilter_mode"), POSFILTER_MODES))
    gap_hard = float(data.get("gap_hard_pct", 0))
    gap_open = float(data.get("gap_open_pct", 0))
    _require(profile, gap_hard < gap_open < 0.0,
             "GAP 阈值必须满足 gap_hard_pct < gap_open_pct < 0")
    _require(profile, float(data.get("gap_vr", 0)) > 0, "gap_vr 必须 > 0")

    for key in ("comm_rate", "comm_min", "stamp_rate", "trans_rate"):
        _require(profile, float(data.get(key, -1)) >= 0, "%s 必须 >= 0" % key)
    _require(profile, 0.0 < float(data.get("comm_rate", 0)) < 1.0,
             "comm_rate 必须在 (0,1)")
    _require(profile, 0.0 <= float(data.get("stamp_rate", 0)) < 1.0,
             "stamp_rate 必须在 [0,1)")
    _require(profile, 0.0 <= float(data.get("trans_rate", 0)) < 1.0,
             "trans_rate 必须在 [0,1)")
    _require(profile, float(data.get("stop_loss_pct", 0)) < 0, "stop_loss_pct 必须 < 0")
    _require(profile, float(data.get("take_profit_pct", 0)) > 0,
             "take_profit_pct 必须 > 0")
    _require(profile, float(data.get("trailing_pct", 0)) > 0, "trailing_pct 必须 > 0")
    _require(profile, float(data.get("trailing_activate_pct", 0)) > 0,
             "trailing_activate_pct 必须 > 0")


def validate_profile(name: str, values: Optional[Mapping[str, Any]] = None) -> None:
    """校验单个 profile；values 为空时按当前环境解析默认值。"""
    data = _resolve_profile(name) if values is None else values
    if name in ("g2", "ens"):
        _validate_external(name, data)
    elif name == "v13":
        _validate_v13(data)
    else:
        raise ParamSchemaError("未知 profile：%s" % name)


def _validate_cross(all_values: Mapping[str, Mapping[str, Any]]) -> None:
    accounts = {name: str(all_values[name].get("account_id", "")).strip()
                for name in PROFILE_NAMES}
    if len(set(accounts.values())) != 1:
        raise ParamSchemaError("[PARAM-SCHEMA][cross] 账号不一致：%r" % accounts)
    if accounts["g2"] != CANONICAL_ACCOUNT_ID:
        raise ParamSchemaError("[PARAM-SCHEMA][cross] account_id=%r 必须等于 %s"
                               % (accounts["g2"], CANONICAL_ACCOUNT_ID))

    shared = ("reserve_cash_pct", "min_order_vol", "redline", "gap_hard_pct",
              "gap_open_pct", "gap_vr", "tier_stop_pct", "tier_half_pct",
              "deploy_pct", "half_deploy_pct")
    for key in shared:
        g2 = all_values["g2"].get(key)
        ens = all_values["ens"].get(key)
        same = _near(g2, ens) if isinstance(g2, float) or isinstance(ens, float) else g2 == ens
        if not same:
            raise ParamSchemaError(
                "[PARAM-SCHEMA][cross] G2/ENS 共享参数 %s 不一致：%r vs %r"
                % (key, g2, ens))

    g2_sig = all_values["g2"]["signal"]
    ens_sig = all_values["ens"]["signal"]
    signal_shared = ("redline_prob", "select_top", "min_vol", "deploy_pct",
                     "half_deploy_pct", "tier_stop_pct", "tier_half_pct",
                     "trade_hours", "min_bars", "batch", "hs300_syms")
    for key in signal_shared:
        g2 = g2_sig.get(key)
        ens = ens_sig.get(key)
        same = _near(g2, ens) if isinstance(g2, float) or isinstance(ens, float) else g2 == ens
        if not same:
            raise ParamSchemaError(
                "[PARAM-SCHEMA][cross] G2/ENS 内置 SIGNAL 共享参数 %s 不一致：%r vs %r"
                % (key, g2, ens))


def validate_all(environ: Optional[Mapping[str, str]] = None) -> dict[str, dict[str, Any]]:
    """解析并校验全部 profile，返回 {profile: values}；任一不一致即抛异常。"""
    values = {name: _resolve_profile(name, environ) for name in PROFILE_NAMES}
    for name in PROFILE_NAMES:
        validate_profile(name, values[name])
    _validate_cross(values)
    return values


def load_profile(name: str, environ: Optional[Mapping[str, str]] = None) -> dict[str, Any]:
    """解析单个 profile；调用方若需要跨 profile 校验请用 validate_all()。"""
    values = _resolve_profile(name, environ)
    validate_profile(name, values)
    return values


def _literal_assignments_from_text(text: str, label: str) -> dict[str, Any]:
    try:
        tree = ast.parse(text, filename=label)
    except SyntaxError as e:
        raise ParamSchemaError("内置源码语法错误 %s：%s" % (label, e))
    out: dict[str, Any] = {}
    for node in tree.body:
        if not isinstance(node, ast.Assign) or len(node.targets) != 1:
            continue
        target = node.targets[0]
        if not isinstance(target, ast.Name):
            continue
        try:
            out[target.id] = ast.literal_eval(node.value)
        except (ValueError, SyntaxError):
            continue
    return out


def _literal_assignments(path: str) -> dict[str, Any]:
    try:
        with open(path, "r", encoding="utf-8") as f:
            text = f.read()
    except OSError as e:
        raise ParamSchemaError("无法读取内置源码 %s：%s" % (path, e))
    return _literal_assignments_from_text(text, path)


def _same_value(expected: Any, actual: Any) -> bool:
    if isinstance(expected, float) or isinstance(actual, float):
        try:
            return _near(expected, actual)
        except (TypeError, ValueError):
            return False
    if isinstance(expected, (tuple, list)) or isinstance(actual, (tuple, list)):
        return tuple(expected or ()) == tuple(actual or ())
    return expected == actual


def _check_builtin_assignments(
    profile: str,
    actual: Mapping[str, Any],
    label: str,
    environ: Optional[Mapping[str, str]],
) -> dict[str, Any]:
    data = _resolve_profile(profile, environ)
    validate_profile(profile, data)
    missing = []
    mismatched = []
    for key, const_name in SIGNAL_KEY_MAP.items():
        if const_name not in actual:
            missing.append(const_name)
            continue
        expected = data["signal"][key]
        if not _same_value(expected, actual[const_name]):
            mismatched.append("%s: schema=%r source=%r"
                              % (const_name, expected, actual[const_name]))
    if missing or mismatched:
        raise ParamSchemaError(
            "[PARAM-SCHEMA][builtin:%s] 内置源码与 schema 不一致 %s\n  缺失: %s\n  不一致: %s"
            % (profile, label, ", ".join(missing) or "-", "; ".join(mismatched) or "-"))
    account = actual.get("ACCOUNT_ID")
    if account is not None and str(account) != CANONICAL_ACCOUNT_ID:
        raise ParamSchemaError("[PARAM-SCHEMA][builtin:%s] ACCOUNT_ID=%r 必须等于 %s"
                               % (profile, account, CANONICAL_ACCOUNT_ID))
    return {"profile": profile, "path": label, "checked": len(SIGNAL_KEY_MAP)}


def _check_builtin(profile: str, path: str, environ: Optional[Mapping[str, str]]) -> dict[str, Any]:
    return _check_builtin_assignments(profile, _literal_assignments(path), path, environ)


def validate_builtin_source_text(
    profile: str,
    text: str,
    label: str = "<memory>",
    environ: Optional[Mapping[str, str]] = None,
) -> dict[str, Any]:
    """校验内存中的内置源码文本（生成器写盘前使用）。"""
    return _check_builtin_assignments(
        profile, _literal_assignments_from_text(text, label), label, environ)


def validate_builtin_sources(
    g2_path: Optional[str] = None,
    ens_path: Optional[str] = None,
    environ: Optional[Mapping[str, str]] = None,
    profiles: tuple[str, ...] = ("g2", "ens"),
) -> dict[str, dict[str, Any]]:
    """AST 复核两个内置策略源码的 SIGNAL_* 字面量是否与 schema 一致。"""
    here = os.path.dirname(os.path.abspath(__file__))
    g2_path = g2_path or os.path.join(here, "strategy", "strategy_p16_g2_selfcontained_src.py")
    ens_path = ens_path or os.path.join(here, "strategy", "strategy_p16_ens_selfcontained_src.py")
    validate_all(environ)
    paths = {"g2": g2_path, "ens": ens_path}
    out: dict[str, dict[str, Any]] = {}
    for name in profiles:
        if name not in paths:
            raise ParamSchemaError("validate_builtin_sources 不支持的 profile：%s" % name)
        out[name] = _check_builtin(name, paths[name], environ)
    return out


def _main(argv: Optional[list[str]] = None) -> int:
    ap = argparse.ArgumentParser(description="P16 参数 schema 校验（只读）")
    ap.add_argument("--profile", choices=PROFILE_NAMES, default=None,
                    help="只打印单个 profile")
    ap.add_argument("--check-builtin", action="store_true",
                    help="同时 AST 复核内置策略源码")
    ap.add_argument("--json", action="store_true", help="JSON 输出")
    args = ap.parse_args(argv)
    try:
        if args.profile:
            values = load_profile(args.profile)
            if args.check_builtin:
                validate_builtin_sources()
            payload = values
        else:
            payload = validate_all()
            if args.check_builtin:
                payload = {"profiles": payload,
                           "builtin": validate_builtin_sources()}
    except ParamSchemaError as e:
        print(str(e), file=sys.stderr)
        return 2
    if args.json:
        print(json.dumps(payload, ensure_ascii=False, indent=2, default=list))
    else:
        print("[PARAM-SCHEMA] OK")
    return 0


if __name__ == "__main__":
    sys.exit(_main())
