# coding=utf-8
"""
g2 大QMT 文件桥 · 内置执行器（Python 3.6.8 单文件源码）

外部信号层把买卖指令写到文件桥，本策略在大QMT内轮询读取指令 → 委托 → 反查 → 超时撤单重试 → 状态回写。

数据流：
    外部(选股/风控, Python3.10)                内置执行器(大QMT, Python3.6)
            | 写 cmd/orders_<date>.json  -->  读指令(seq幂等)
            | 写 cmd/cancel_<date>.json  -->  撤单处理
            | <-- 写 state/fills_<date>.json    委托/成交/失败回写
            | <-- 写 state/positions_<date>.json 持仓快照
            | <-- 写 state/asset_<date>.json    资产快照
            | <-- 写 state/heart_<date>.json    心跳+已处理seq
"""
import json
import os
import time
import traceback
from datetime import datetime

# ============================================================
# 常量
# ============================================================
BUILD_TAG = "20260831-000000"

BRIDGE_DIR = "D:/QMT_POOL/g2_bridge"
CMD_DIR = os.path.join(BRIDGE_DIR, "cmd")
STATE_DIR = os.path.join(BRIDGE_DIR, "state")

ACCOUNT_ID = "67014907"

# passorder 常量（对齐ATR战备模板：prType=5最新价，第8参=remark对账标识，第9参=2，第11参=C）
OP_BUY = 23
OP_SELL = 24
ORDER_TYPE_VOL = 1101
PRTYPE_LATEST = 5
ORDER_REMARK = "P16G2I桥"
# 旧 remark 兼容（2026-10-20 改名，T-20261020-004）：改名前（文件桥版，10-16 前）下的
# 委托 remark 是 "P16G2桥"。同日重启/当日 order 反查若只认新值，会把**改名当天之前**
# 挂出的未成交委托当作「非本策略」→ risk_sold 重建漏项 → 可能重复卖出。
# 故反查/重建一律用 ORDER_REMARK_ALL 做「任一命中」判定；下单只写新值。
ORDER_REMARK_LEGACY = ("P16G2桥",)
ORDER_REMARK_ALL = (ORDER_REMARK,) + ORDER_REMARK_LEGACY

# ★ 2026-10-23 外部下单 remark（T-20261023-002，拍板 F 配套）
# 拍板 F 后信号与下单全部移到外部 Python（rebalance_g2.py），内置侧只做风控。
# 外部用 g2_config.REMARK_BUY / REMARK_SELL 下单，与内置原 remark 完全不同 →
# 若不自查这两个值，内置风控会：
#   ① 白名单永远漏掉外部新买入的票 → 零止损覆盖（T-20261020-005 同型 P0）；
#   ② risk_sold 重建漏项 → 重启后可能重复卖出。
# 解法（对齐官方《QMT内置Python外部读写权限调整说明》§06「通过订单备注建立幂等控制」）：
#   init 时扫「当日 order」，凡 remark 命中 EXTERNAL_REMARK_BUY 的票自动并入白名单。
EXTERNAL_REMARK_BUY = "p16_g2_new"
EXTERNAL_REMARK_SELL = "p16_g2_risk"
EXTERNAL_REMARK_ALL = (EXTERNAL_REMARK_BUY, EXTERNAL_REMARK_SELL)
# 全量 remark（内置自身 + 外部）→ 用于 risk_sold 重建
ALL_REMARKS = ORDER_REMARK_ALL + EXTERNAL_REMARK_ALL


# pending 超时与重试（买卖统一：300秒/3次，防「30秒即放弃永不补单」）
PENDING_TIMEOUT = 300
MAX_RETRY = 3
REJECT_BACKOFF_SECONDS = (60, 120, 180, 300)   # W34:用完取末档,直到窗口结束
RISK_MAX_ATTEMPTS = 5   # 同 code 同规则当日最多尝试(含柜台拒绝),防无限重打
COUNTER_PROBE_INTERVAL = 30.0   # 探测节流秒;只查 account,禁 passorder 试单
RISK_WINDOW_END_HM = "14:57"    # 风控窗口终点

# 订单状态码（对齐 QMT撤单重委托方案调研.md 标准表）：
# 活跃={48未报,49待报,50已报,51已报待撤,52部成待撤,55部成}；终态={53部撤,54已撤,56全成,57废单}
CANCEL_STATUS = (53, 54)
CONFIRM_DEAD_STATUS = (53, 54, 57)   # 撤单死透=部撤/已撤/废单（55部成是活跃态不能算死）
ACTIVE_SKIP_STATUS = (53, 54, 57)    # active_only 时跳过终态（55部成是活跃态不能排除；调研 4.2 原写 54,55,57 有 bug）

# 内置实时风控参数（自 qmt_monitor.py 迁移，纯行情驱动）
STOP_LOSS_PCT = 0.07
TAKE_PROFIT_PCT = 0.15
TRAILING_PCT = 0.08
TRAIL_ACTIVATE_PCT = 0.08   # 追盈激活阈值（2026-09-07 修复，T-20260907-002）：峰值≥成本×(1+阈值)才追踪，防"追盈=追跌"
PEAK_STALE_HOURS = 24.0     # peak.json 距上次写盘超过此小时数视为 stale，init 跳过恢复（T-20260928-002：防桥宕机多日后拿陈旧 peak 判追盈→追认止损）

# ===== 自闭环纯风控版（2026-10-16，QMT 沙箱 m_nPythonOpFile=1 下零文件读写，方案 §4.2 Step 1）=====
# 持仓白名单：白名单 ∩ 账户 position = 纳管集；白名单外持仓绝不触碰（资金分配红线）。
# 空 = 部署未填 = 完全被动模式（不评估不下单）。
# ★ 2026-10-23（T-20261023-002）：拍板 F 后改为**外部下单 + 内置风控**，
#   白名单不再靠人工硬编码，而是 init 时从「当日 order 的 remark=p16_g2_new」自动反推
#   （见 _rebuild_state 步骤 2.5）。本常量仅保留"历史存量票"用途。
#   2026-10-23 现状：67014907 已清空（V2 清仓后 0 只），故置空。
#   → 若当日有外部买入，会自动并入；若无持仓且无买入，进入"只监控模式"（安全）。
G2_CODES = ()


# 追盈历史峰值快照（跨日延续，T-20260910 只升不降语义）：{代码: 峰值}。
# PEAK_SNAPSHOT_DATE = 快照取数日（YYYYMMDD）；距今 > PEAK_STALE_HOURS 不恢复（T-20260928-002 防追认止损）。
# 快照缺失/过期的票运行中以当日 high 重锚（偏保守，方案 §5.6）。
PEAK_SNAPSHOT = {}
PEAK_SNAPSHOT_DATE = "20261015"
# ★ 2026-12-05 W30：PEAK 跨日化契约（hub /peak/g2sbx）。
# ★ T-20260928-002 边界：这些峰值只用于追盈 trailing，不得用于止损的跨日追认；
#   止损永远只认当日成本锚，禁止拿历史峰值反推「曾经该止损」。
PEAK_POST_HM = "14:57"
PEAK_HTTP_PATH = "/peak/g2sbx"
# T+1 补报：上报失败的日子留在内存里，次日重试仍按原交易日 date 上报；最多保留 5 天防无限堆积。
PEAK_PENDING_MAX_DAYS = 5

# 反查参数
LOOKUP_RETRIES = 6
LOOKUP_INTERVAL = 0.25

# 成交均价/跳空/滑点保护（2026-10-02 第3项，与 V1.3 同口径）
# deal 明细查询：QMT 约 100ms 分配 order_id 延迟 → 短轮询等成交落库
DEAL_QUERY_RETRIES = 2
DEAL_QUERY_INTERVAL = 0.2
DEAL_QUERY_MAX_ERR = 3      # 连续异常达此数 → 判定 deal 接口永久不可用，不再重试
MAX_ADVERSE_SLIPPAGE_PCT = 0.03   # 不利滑点告警阈值（卖出低于参考价 3%）
MAX_GAP_TOLERANCE_PCT = 0.02      # 跳空破位容忍阈值（现价低于止损线 2% 以上）

# 持仓/资产刷新间隔(秒)
POSITION_REFRESH_INTERVAL = 10

# ============================================================
# 全局状态
# ============================================================
_g_pending = {}
_g_last_cmd_seq = 0
_g_last_position_refresh = 0.0
_g_last_asset_refresh = 0.0
_g_last_bind_try = 0.0   # 被动模式延迟绑定白名单的上次尝试时刻（T-20261023-002，30s 节流）
_g_today = ""
_g_today_order_count = 0
_g_today_fill_count = 0
_g_day_fill_count = 0   # W34
_g_today_abandon_count = 0
_g_today_risk_count = 0
_g_positions = {}
_g_risk_sold = set()
_g_last_cfg_load = 0.0   # 孤儿自校准节流（cost=0 持仓重读当日成本表的时间戳，T-20260908）
_g_cfg_fallback_logged = False   # 成本表回退提示只打一次（T-20260910）
_g_diag_printed = False
_g_passive = False         # IO 预检失败后转被动（T-20261015-004，防沙箱下活跃实例盲跑）
_g_whitelist = set()       # 自闭环白名单（G2_CODES 归一化，init 填充；空=被动）
_g_peak_snap = {}          # L3 追盈峰值快照（PEAK_SNAPSHOT 归一化）
_g_peak_buy_dates = {}     # 快照 buy_date {code: YYYYMMDD}（2026-12-15 起 hub /peak 恢复源，buy_date 匹配防隔代峰值）
_g_peak_loaded = False     # 峰值快照是否已从 hub 恢复（重启后 False，闸前节流重试）
_g_peak_load_ts = 0.0      # 上次恢复尝试时刻（节流重试，防 hub 未就绪时每轮刷一次）
_g_peak_load_err = ""      # 上次恢复失败原因（变化才打日志）
_g_peak_save_ts = 0.0      # 上次峰值上报时刻
_g_last_heart_ts = 0.0      # print 心跳节流（60秒，tick 级 handlebar 全量打印会刷爆日志）
_g_report_pending = []      # 成交回报队列（POST hub /report/g2sbx，失败下轮重试）
_g_risk_attempts = {}       # 当日风控尝试计数 {code|rule: n}，防柜台持续拒绝时无限重打（W30）
_g_counter_ready = True     # 柜台交易是否就绪（-61/120141 置 False，轻量 account 查询探测解除）
_g_counter_probe_ts = 0.0   # 上次柜台就绪探测时刻（COUNTER_PROBE_INTERVAL 节流）
_g_peak_posted_date = ""    # 当日峰值已 POST 上报标记（同日去重，W30 PEAK 跨日化）
_g_peak_fail_noted = set()  # 已告警过的峰值上报失败日期（hub 15:10-次日09:15 不在，每天只告警一次防刷屏）
_g_peak_pending = {}        # 未上报成功的峰值 {date: {code: peak}}，跨日保留做 T+1 补报（内存态，重启即丢）

# deal 明细接口三态可用性 + 当日滑点/跳空告警计数（2026-10-02 第3项）
_g_deal_ok = None          # None=尚未探测 / True=可用 / False=永久不可用
_g_deal_err_count = 0      # 连续异常次数，达 DEAL_QUERY_MAX_ERR 熔断
_g_deal_no_oid = False     # 「deal 无委托号」告警只打一次
_g_slippage_alert_count = 0


# ============================================================
# [信号内产版 s4-5d] 静态常量与全局状态
#   方案 §4.2 Step2：信号引擎内移到 handlebar 时间闸门（09:50 对齐原换仓时点），
#   取数 -> 21 特征 -> 模型打分 -> 目标持仓 diff -> 既有订单执行链。
#   全部输入来自 QMT 内部 API + 源码内嵌快照（_g2_signal_snapshots.py 构建期生成）。
# ============================================================
# 信号时点（HH:MM，对齐原 09:50 G2 换仓任务）与执行窗口
# ★ 2026-10-22 拍板 F：信号改为**外部 Python 算完整评分卡 F1~F6**，本内置策略只保留风控段。
#   内置侧拿不到 F2/F5/F6（需外部网络），内产信号只能退化为 prob 单维 → 口径降级。
# ★ 2026-11-25 用户拍板「直接」：恢复执行。SIGNAL_ENABLED=True，口径为 prob-only（prob>=0.60），
#   接受相对外部评分卡的口径降级；空账本冷启动不再转被动（见 _rebuild_state），
#   成交经 SIGNAL_REPORT_URL 回报 hub，由 hub 回补沙箱建仓日账本（跨客户端重启持久化）。
SIGNAL_ENABLED = True
SIGNAL_HM = "09:50"
SIGNAL_DEADLINE_HM = "09:58"      # 过点未跑则当日放弃（防盘中重复触发）
# 简化红线（拍板：内移版只带 prob + 简化红线；F2/F5/F6 沙箱内不可得）
# 依据：门禁 _top2_sim(train_g2.py:239) 用 score=prob*100 >= 60 即 prob>=0.60，
#       B21 k=1500 的 top2_ret=+0.04095 即该口径；与现役 total_new>=60 的外部红线
#       相比漏掉评分卡 F2/F5/F6 加成，属拍板接受的口径差（s4-5e 信号对齐 diff 验证）。
SIGNAL_REDLINE_PROB = 0.60
SIGNAL_TOP_N = 3                  # g2_config.TOP_N（等权目标只数）
SIGNAL_SELECT_TOP = 10             # 候选池（prob TopN，对齐 g2_config.SELECT_TOP）
SIGNAL_HOLD_DAYS = 15              # g2_config.HOLD_DAYS 持有期
SIGNAL_MIN_VOL = 100               # 整手
SIGNAL_DEPLOY_PCT = 0.98           # 满仓部署（保留 2% 现金）
SIGNAL_HALF_DEPLOY_PCT = 0.50      # 半仓（T=1）
# ★ 2026-11-27 诚哥拍板「临时补仓、一次性行为」：仅在 ONE_SHOT_TOPUP_DATE 当日，把 kept 现有持仓
#   补到等权目标（capital*deploy/TOP_N）；只加已有持仓、不新建仓、不改持有到期日（setdefault 保原值）。
#   这不是永久策略：执行确认后必须把该常量置空（""）并重建部署回滚本段（T-20261127-002）。
#   空串 = 关闭。日期口径 = QMT 行情日期字符串 YYYYMMDD。
#   判据用 date >= ONE_SHOT_TOPUP_DATE（不是等号）：本地交易日历 ashare_trade_dates.txt 只到
#   2026-11-26，等号一旦踩到非交易日就永远不触发；用 >= 时补仓本身就是幂等的——补到等权目标后
#   次日 diff<100 自动跳过，不会重复加仓。
ONE_SHOT_TOPUP_DATE = ""  # 2026-11-30 已执行完毕，关闭
# 生效截止日（含）：超过此日即使常量没清也一律不补，防「忘记回滚 + 价格下跌」把一次性补仓变成
# 长期低吸。正常路径是 11-30 成交后立刻回滚代码，这里只是第二条安全带。
ONE_SHOT_TOPUP_DEADLINE = "20261204"
SIGNAL_TIER_STOP_PCT = -1.5        # T=0 停买线
SIGNAL_TIER_HALF_PCT = -1.0        # T=1 半仓线
SIGNAL_TRADE_HOURS = 5             # 换仓交易日历按 5 小时/日折算（原 is_trade_day 由行情日历替代）
SIGNAL_MIN_BARS = 250              # dist_250_low 需 250 根
# ★ 2026-12-16（item 59 返工）：get_market_data_ex 是不可中断的 C++ 同步调用，撞订阅配额墙
#   后内部逐票等 10s 订阅 ack。批量只决定单次阻塞上界，不改总耗时（总耗时恒为 n × 10s）：
#   batch=200 时单批 2000s（33 分钟）才会回到检查点；降到 20 后单批上界 ~200s。
SIGNAL_BATCH = 20                  # get_market_data_ex 分批（原 200，撞墙单批 2000s 过大）
# 整轮信号总预算（秒）：09:50 起跑最迟 ~09:57 到点，给 09:58 截止留余量。
# 在每批之间检查：已用 >= 预算 或 已过 09:58 → SIG-ABORT，放弃剩余票、不提交任何订单、不做账本上报。
# 先按最坏单票 ack 10s 计算「剩余预算还能安全容纳几只」，再决定本批大小；已在飞的单次调用不可中断。
SIGNAL_TOTAL_BUDGET_SEC = 420.0
SIGNAL_ACK_TIMEOUT_SEC = 10.0      # 实测 C++ 层单票订阅 ack 等待上限（根因报告 §2.2，只用于估算）
SIGNAL_CALL_MARGIN_SEC = 1.0       # 每次按最坏 10s/只估算时预留的安全余量（总预算与 09:58 截止各留一份）
SIGNAL_BATCH_SLOW_SEC = 5.0        # 健康 20 只批约 1s；单批 ≥5s 视为已撞墙/进入慢拒态，立刻停剩余票
SIGNAL_HS300_SYMS = ("000300.SH", "399300.SZ")   # 沪深300（QMT 内部行情，交替兜底）
# 成交回报（2026-11-25 拍板「直接」）：QMT 内置侧 open() 全封，跨客户端重启后账本只能靠外部持久化。
# 回报 hub /report/g2sbx → hub 原子追加沙箱账本 + 回补建仓日（--sbx-hold-dates），
# 构建期把 URL 写成账号专属路由；账号不符 hub 直接 403 拒收。
SIGNAL_REPORT_URL = "http://127.0.0.1:58610/report/g2sbx"
SIGNAL_REPORT_TIMEOUT = 3.0
SIGNAL_REPORT_MAX_PENDING = 200

# 追盈峰值跨日持久化（2026-12-15 / T-20261215-00X）：峰值快照落 hub /peak/g2sbx。
# 客户端每日重启后从 hub 恢复「持仓期累计峰值」（buy_date 匹配才恢复，防隔代峰值）；
# hub 晚于客户端启动/网络抖动时降级重试，不阻塞、不转被动（本次修复目标）。
SIGNAL_PEAK_URL = "http://127.0.0.1:58610/peak/g2sbx"
SIGNAL_PEAK_TIMEOUT = 3.0
PEAK_LOAD_RETRY_SEC = 60.0   # 峰值恢复失败重试节流（hub 晚启动/网络抖动，不阻塞不转被动）
PEAK_SAVE_SEC = 60.0         # 峰值上报节流（只升不降，慢半分钟上报不丢高点）

# 信号版全局状态
_g_snap = None             # 解压后的快照字典（init 构建一次）
_g_signal_done = False     # 当日信号是否已执行（新交易日重置）
_g_signal_stage = ""       # 当日信号阶段标记（用于日志/诊断）
_g_signal_prob = {}        # 当日打分 {code: prob}（TopN 缓存，供日志）
_g_hold_dates = {}         # L3 期初持仓建仓日 {code: YYYYMMDD}（快照 init 载入）
_g_oppo_blocked = set()    # 对方策略持仓（买入互斥，替代原读对方账本文件；快照 OPPONENT_HOLDS）
_g_signal_capital = 0.0    # 资金池（L3 快照；运行中以 position 推算更新）
_g_fs_map = None           # float_share 快照 {code: 万股}（每日信号前构建一次）
_g_st_codes = set()        # ST 名单（SNAP_BLOB 尾块，_snap_load 填充）
_g_signal_bars = None      # 当日 bars 缓存（_compute_scores 填充，供低开量比校验/取价）
_g_signal_bought = set()   # 当日信号已买 code（同日重启防重复，order 反查重建）
_g_signal_seq = 0          # 当日信号订单序号水位（sid = P16_<date>_<seq>）
_g_trade_dates = None      # 近期交易日集合（持有期计数，init 取行情日历）

# ★ QMT 嵌入安全（AGENTS 红线：import 必须 try/except）：信号引擎依赖 numpy/pandas
#   （白名单内置库），缺失时置 None -> 信号段调用期抛 AttributeError -> 转被动 fail-safe。
try:
    import numpy as np
except Exception:
    np = None
try:
    import pandas as pd
except Exception:
    pd = None

# ---- vendor 注入占位（build_p16_g2_selfcontained.py 构建期替换为文件全文）----
# __VENDOR__:snapshot
# __VENDOR__:features
# __VENDOR__:model
# __VENDOR__:planning


# ============================================================
# 工具函数
# ============================================================
def _atomic_write_json(path, data):
    """[自闭环] 文件写已废止（QMT 沙箱 m_nPythonOpFile=1：open 已存在文件被拒，
    新建可写但读回被拒、不可依赖，方案 §1.1）。保留空壳供旧调用点安全通过；
    真实监控走 print → XtClient_FormulaOutput 日志（沙箱外旁路 grep）。"""
    return


def _write_cmd_alert(date, kind, path):
    """[自闭环] 告警落盘已废止 → 改 print（桥无推送能力，唯一通道是 QMT 日志）。"""
    print("[P16G2I][ALERT] kind=%s path=%s (文件落盘已废止，走print通道)" % (kind, path))


def _read_json(path):
    """[自闭环] 文件读已废止（沙箱下 open 已存在文件必拒）。恒返回 None；
    调用方（cmd 消费/heart/peak/cfg）在纯风控版中已全部停用或改为账户接口。"""
    return None


def _today_str():
    return time.strftime("%Y%m%d")


def _now_str():
    return time.strftime("%Y-%m-%d %H:%M:%S")


def _to_qmt_code(code):
    """QMT passorder 下单代码：600522.SH（数字在前）原样返回。
    勿翻转为 SH.600522 —— QMT 解析 SH.600522 为 600522SH 判「代码不合法」废单（T-20260831-002，
    QMT 主日志实锤: orderCode:600522SH 不合法!；ATR/Project_10 均以 600522.SH 实盘成交）。"""
    parts = code.split(".")
    if len(parts) != 2:
        return None
    num, ex = parts[0], parts[1]
    if ex == "SH" and (num.startswith("6") or num.startswith("688")):
        return "%s.SH" % num
    if ex == "SZ" and (num.startswith("0") or num.startswith("3")):
        return "%s.SZ" % num
    return None


def _to_bridge_code(code):
    """QMT代码(SH.600522) 转回桥协议代码(600522.SH)，供 fills 回写外部对账。"""
    if "." in code:
        ex, num = code.split(".", 1)
        if ex == "SH" and num.startswith("6"):
            return "%s.SH" % num
        if ex == "SZ" and (num.startswith("0") or num.startswith("3")):
            return "%s.SZ" % num
    return code


def _norm_code(code):
    """代码归一化：统一返回裸数字段用于跨格式比较。
    'SH.600522' / '600522.SH' / '600522' 均 → '600522'。QMT m_strInstrumentID 返回裸码，
    而指令为 SH.600522 / 桥协议 600522.SH，直接 o_code != code 比较必失配（T-20260831-001）。"""
    c = str(code or "").strip()
    if "." in c:
        return c.split(".")[0]
    return c


def _valid_bridge_code(code):
    """桥协议代码是否可转为QMT代码。"""
    parts = code.split(".")
    if len(parts) != 2:
        return False
    num, ex = parts[0], parts[1]
    if ex == "SH" and (num.startswith("6") or num.startswith("688")):
        return True
    if ex == "SZ" and (num.startswith("0") or num.startswith("3")):
        return True
    return False


def _fills_path(date):
    return os.path.join(STATE_DIR, "fills_%s.json" % date)


def _positions_path(date):
    return os.path.join(STATE_DIR, "positions_%s.json" % date)


def _asset_path(date):
    return os.path.join(STATE_DIR, "asset_%s.json" % date)


def _heart_path(date):
    return os.path.join(STATE_DIR, "heart_%s.json" % date)


def _orders_cmd_path(date):
    return os.path.join(CMD_DIR, "orders_%s.json" % date)


def _cancel_cmd_path(date):
    return os.path.join(CMD_DIR, "cancel_%s.json" % date)


def _orders_archive_path(date, seq):
    return os.path.join(CMD_DIR, "orders_%s_done_%s.json" % (date, seq))


def _cancel_archive_path(date, seq):
    return os.path.join(CMD_DIR, "cancel_%s_done_%s.json" % (date, seq))


def _positions_cfg_path(date):
    return os.path.join(CMD_DIR, "positions_cfg_%s.json" % date)


def _find_latest_cfg():
    """扫描 cmd 目录找最近一份 positions_cfg_*.json（按文件名日期倒序，T-20260910）。"""
    try:
        names = [n for n in os.listdir(CMD_DIR)
                 if n.startswith("positions_cfg_") and n.endswith(".json")]
        if not names:
            return None
        names.sort(reverse=True)
        return _read_json(os.path.join(CMD_DIR, names[0]))
    except Exception:
        return None


def _load_positions_cfg(date):
    """优先读当日成本表；缺失/账号不符时回退最近一份历史表（T-20260910 兜底）。
    背景：成本表由外部任务收盘后（约15:47）生成，盘中当日表不存在 → 孤儿校准打空 →
    cost=0 风控全天静默（peak.json=0.0）。持仓未变时历史成本仍有效，回退可恢复风控。
    回退提示每个进程只打一次，避免刷屏。"""
    global _g_cfg_fallback_logged
    cfg = _read_json(_positions_cfg_path(date))
    if cfg and str(cfg.get("account_id", "") or "") == ACCOUNT_ID:
        return cfg
    fb = _find_latest_cfg()
    if fb and str(fb.get("account_id", "") or "") == ACCOUNT_ID:
        if not _g_cfg_fallback_logged:
            _g_cfg_fallback_logged = True
            print("[P16G2I][CFG-FALLBACK] 当日成本表缺失，回退最近表 date=%s（持仓未变时成本仍有效）"
                  % str(fb.get("date", "")))
        return fb
    return None


def _peak_path():
    return os.path.join(STATE_DIR, "peak.json")


def _archive_cmd(path, date, seq, prefix):
    """归档已处理的cmd文件。目标已存在则先删除。"""
    if prefix == "orders":
        dest = _orders_archive_path(date, seq)
    else:
        dest = _cancel_archive_path(date, seq)
    if os.path.exists(dest):
        try:
            os.remove(dest)
        except Exception:
            pass
    try:
        os.rename(path, dest)
    except Exception:
        pass


def _scan_stale_orders():
    """启动时扫描未归档的 orders/cancel 命令文件（只告警不补执行：
    价格可能已 stale，宁可丢单不可重复。供人工/外部监控处置）。"""
    try:
        if not os.path.isdir(CMD_DIR):
            return
        for name in sorted(os.listdir(CMD_DIR)):
            if not name.endswith(".json"):
                continue
            if "_done_" in name:
                continue
            if not (name.startswith("orders_") or name.startswith("cancel_")):
                continue
            full = os.path.join(CMD_DIR, name)
            print("[P16G2I][STALE-CMD] 未归档命令文件: %s" % full)
            try:
                _atomic_write_json(
                    os.path.join(STATE_DIR, "stale_cmd_alert.json"),
                    {"file": full, "time": _now_str(), "account_id": ACCOUNT_ID},
                )
            except Exception:
                pass
    except Exception:
        pass


# ============================================================
# fills 回写
# ============================================================
def _read_fills(date):
    return _read_json(_fills_path(date)) or {"account_id": ACCOUNT_ID, "date": date, "updated_at": "", "fills": []}


def _write_fills(date, fills_data):
    fills_data["account_id"] = ACCOUNT_ID
    fills_data["date"] = date
    fills_data["updated_at"] = _now_str()
    _atomic_write_json(_fills_path(date), fills_data)


def _add_or_update_fill(date, fill_info):
    """向fills中追加或更新一条记录。同一strategy_order_id只保留最新状态。"""
    data = _read_fills(date)
    existing = None
    for i, f in enumerate(data.get("fills", [])):
        if f.get("strategy_order_id") == fill_info.get("strategy_order_id"):
            existing = i
            break
    if existing is not None:
        data["fills"][existing] = fill_info
    else:
        if "fills" not in data:
            data["fills"] = []
        data["fills"].append(fill_info)
    _write_fills(date, data)


# ============================================================
# 下单
# ============================================================
def _do_passorder(C, action, code, vol, price, prtype=PRTYPE_LATEST):
    """调用passorder全局函数。11参形式（对齐ATR战备模板）：
    (op, 1101, account, code, prType, 第6参=价格, 第7参=股数, remark, quickTrade=2, '', C)。
    prtype: 5=最新价(默认,忽略price按市价) / 11=指定价(用price做限价,可造不可成交单测撤单)。"""
    if action == "BUY":
        op = OP_BUY
    else:
        op = OP_SELL
    try:
        ret = passorder(op, ORDER_TYPE_VOL, ACCOUNT_ID, code, prtype, price, vol, ORDER_REMARK, 2, "", C)
        return ret
    except Exception as e:
        print("[P16G2I][PASSORDER-ERR] %s %s: %s" % (action, code, e))
        return None


# ============================================================
# 反查订单
# ============================================================
def _extract_order_id(matched):
    """从QMT订单对象提取撤单用委托标识。字段名随QMT版本变化，多字段兜底。
    参考 qmt_wrapper 用 m_nOrderID（真实 QMT 平台委托号，撤单已验证可用）→ 优先取；
    D:\\QMT交易端模拟 模拟端无 m_nOrderID（DIAG 实锤），只有 m_strOrderRef（passorder ref）
    与 m_strOrderSysID（sys号）——但实测**模拟端 passorder(24) 撤单两个都不认**（被当价格解析、
    报「下单数量为0」），模拟端撤单只能走 QMT 界面手动；取到仅用于 pending 记录/诊断。"""
    if matched is None:
        return ""
    for attr in ("m_nOrderID", "m_strOrderID", "m_strOrderRef", "m_strOrderSysID", "m_strSysid", "m_nOrderRef", "m_strUserOrderId"):
        try:
            v = getattr(matched, attr, "")
            if v:
                return str(v)
        except Exception:
            continue
    return ""


def _extract_deal_volume(matched, fallback_vol=0):
    """从QMT订单对象提取已成交量。多字段兜底；全部取不到但 status=56(已成) 时按目标量视为全成。"""
    if matched is None:
        return 0
    for attr in ("m_nDealVolume", "m_nTradedVolume", "m_nVolumeTraded", "m_nCumDealVolume", "m_nDealVol", "m_nTradeVolume", "m_nVolTraded"):
        try:
            v = getattr(matched, attr, 0) or 0
            if int(v) > 0:
                return int(v)
        except Exception:
            continue
    try:
        st = int(getattr(matched, "m_nOrderStatus", 0) or 0)
        if st == 56:
            return int(fallback_vol)
    except Exception:
        pass
    return 0


def _deal_oid(d):
    """从成交明细对象提取委托号；返回 (值, 是否该对象具备委托号字段)。"""
    for attr in ("m_nOrderID", "m_strOrderSysID", "m_strOrderID", "m_strOrderRef", "m_nOrderRef", "m_strSysid"):
        try:
            v = getattr(d, attr, "")
        except Exception:
            continue
        if v not in (None, "", 0):
            return str(v), True
    return "", False


def _query_deals(C, code, oids):
    """查询本次守护委托的真实成交明细，返回 [(委托号, 量, 价)]（查不到返回空列表）。
    大 QMT get_trade_detail_data(acct,'stock','deal') 返回成交对象；字段名随版本变化，多字段兜底。
    过滤硬条件：标的代码一致 AND 委托号 ∈ 本次 oids（remark 只作候选优先信号，绝不硬过滤）。
    可用性探测语义（三态，T-20261002）：
      · 接口不存在            → _g_deal_ok=False（永久降级）
      · 调用抛异常连续 DEAL_QUERY_MAX_ERR 次 → _g_deal_ok=False（单次异常视为抖动，不永久降级）
      · 返回空列表            → 仅「尚未落库」，保留重试资格
      · 当日 deal 全无委托号   → 无法把成交归属到本次委托（可能混入同标的其它单的历史成交），
        必须返回 [] 拒绝使用，而不是放行同标的全部记录 —— 宁可降级到 order_obj，也不用错误均价记账。
    """
    global _g_deal_ok, _g_deal_err_count, _g_deal_no_oid
    if _g_deal_ok is False:
        return []
    f_get = globals().get("get_trade_detail_data")
    if f_get is None:
        f_get = getattr(C, "get_trade_detail_data", None)
    if f_get is None:
        _g_deal_ok = False
        print("[P16G2I][DEAL-API-UNAVAIL] 无 get_trade_detail_data，成交价降级为订单对象价")
        return []
    try:
        deals = f_get(ACCOUNT_ID, "stock", "deal")
    except Exception as e:
        _g_deal_err_count += 1
        if _g_deal_err_count >= DEAL_QUERY_MAX_ERR:
            _g_deal_ok = False
        print("[P16G2I][DEAL-API-ERR] get_trade_detail_data 抛异常(%d/%d): %s%s" % (
            _g_deal_err_count, DEAL_QUERY_MAX_ERR, e,
            "，成交价降级为订单对象价" if _g_deal_ok is False else "，本次按无明细处理"))
        return []
    _g_deal_err_count = 0
    if not deals:
        return []
    _g_deal_ok = True
    target = _norm_code(code)
    rows = []
    any_oid = False
    for d in deals:
        try:
            d_code = _norm_code(getattr(d, "m_strInstrumentID", "") or getattr(d, "m_strStockCode", ""))
            # 无标的字段 = 无法确认是本标的成交 → 拒绝（不能因为"代码缺失"就放行，那会混入其它股票）
            if not d_code or d_code != target:
                continue
            d_oid, has_oid = _deal_oid(d)
            if has_oid:
                any_oid = True
            d_vol = 0
            for attr in ("m_nVolume", "m_nDealVolume", "m_nTradedVolume", "m_nVolumeTraded"):
                v = getattr(d, attr, 0) or 0
                if int(v) > 0:
                    d_vol = int(v)
                    break
            d_px = 0.0
            for attr in ("m_dAvgPrice", "m_dPrice"):
                v = float(getattr(d, attr, 0) or 0)
                if v > 0:
                    d_px = v
                    break
            if d_vol <= 0 or d_px <= 0:
                continue
            rows.append((d_oid, has_oid, d_vol, d_px))
        except Exception:
            continue
    if not rows:
        return []
    # 两遍决策：先扫全量确认「本次明细里是否存在带委托号的记录」，再决定是否启用委托号过滤，
    # 避免遍历顺序决定结果（否则前面几条无委托号的脏成交会先被放行）。
    if not any_oid:
        # 全无委托号 → 无法归属本次委托，拒绝使用（fail-safe：宁可降级，也不用可能混入历史成交的均价记账）
        if not _g_deal_no_oid:
            _g_deal_no_oid = True
            print("[P16G2I][DEAL-NO-OID] 成交明细无任何委托号字段，无法归属本次委托，"
                  "成交均价降级为订单对象价（不猜测归属）")
        return []
    if not oids:
        return []
    return [(r[0], r[2], r[3]) for r in rows if r[1] and r[0] in oids]


def _resolve_fill_avg(C, code, oids, expect_vol):
    """真实成交加权均价：Σ(量×价)/Σ量。命中成交量必须覆盖 expect_vol，否则返回 0（降级）。
    oids 必须累计本次守护期间**全部**成功委托号（多轮重挂/撤单重报），否则部分成交会漏算。
    deal 明细有写入延迟，最多重试 DEAL_QUERY_RETRIES 次。"""
    if expect_vol <= 0 or not oids:
        return 0.0
    for attempt in range(DEAL_QUERY_RETRIES):
        deals = _query_deals(C, code, oids)
        tot_v = 0
        tot_amt = 0.0
        for _oid, dv, dp in deals:
            tot_v += dv
            tot_amt += dv * dp
        if tot_v >= expect_vol and tot_amt > 0:
            return tot_amt / tot_v
        if attempt + 1 < DEAL_QUERY_RETRIES:
            time.sleep(DEAL_QUERY_INTERVAL)
    return 0.0


def _order_obj_price(matched):
    """从订单对象取价格（多字段兜底）。注意：m_dPrice 语义未实测（可能是委托价而非成交均价），
    因此这里的取值只作为 deal 明细不可用时的次级降级，且会在 fills 里标注 px_source。"""
    if matched is None:
        return 0.0
    for attr in ("m_dAvgPrice", "m_dPrice"):
        try:
            v = float(getattr(matched, attr, 0) or 0)
            if v > 0:
                return v
        except Exception:
            continue
    return 0.0


def _adverse_slippage(action, ref_price, fill_price):
    """不利滑点：卖出看"卖低了"、买入看"买高了"，统一返回正数百分比。
    参考价缺失或非正时返回 0（无基准不臆造滑点）。"""
    if ref_price <= 0 or fill_price <= 0:
        return 0.0
    if action == "SELL":
        return (ref_price - fill_price) / ref_price
    return (fill_price - ref_price) / ref_price


def _resolve_px(C, code, action, oids, expect_vol, matched, ref_price):
    """统一成交价协议：fill_avg(真实成交均价) → order_obj(订单对象价) → ref_price(触发/最新价)。
    返回 (price, px_source, adverse_slip)。price 恒 > 0 时才可被 fills 消费方记账。"""
    avg = _resolve_fill_avg(C, code, oids, expect_vol)
    if avg > 0:
        return avg, "fill_avg", _adverse_slippage(action, ref_price, avg)
    opx = _order_obj_price(matched)
    if opx > 0:
        return opx, "order_obj", _adverse_slippage(action, ref_price, opx)
    if ref_price > 0:
        return ref_price, "ref_price", 0.0
    return 0.0, "unresolved", 0.0


def _gap_pct(cost_price, trigger_price):
    """跳空幅度：触发时现价已跌破成本止损线的幅度（正数 = 跳空破位）。
    跳空说明「按 -7% 应该成交但实际开盘就在线下」，此时市价止损的实际亏损会超过 7%，
    需单独留痕以便事后区分「止损失效」与「跳空超额亏损」。"""
    if cost_price <= 0 or trigger_price <= 0:
        return 0.0
    line = cost_price * (1.0 - STOP_LOSS_PCT)
    if trigger_price >= line:
        return 0.0
    return (line - trigger_price) / cost_price


def _slippage_alert(sid, code, action, px_source, ref_price, fill_price, adverse, gap=0.0):
    """不利滑点 / 跳空破位告警：**只告警留痕，绝不拦单**（卖出风控优先级高于一切优化）。
    返回可写入 fills 的告警文本（空串=正常）。
    注意 %-格式化与 * 的优先级：必须写成 "%s" % (adverse * 100)，写成 "%s" % adverse * 100
    会先格式化再重复 100 次（T-20261002 修复）。"""
    global _g_slippage_alert_count
    notes = []
    if adverse > MAX_ADVERSE_SLIPPAGE_PCT:
        notes.append("不利滑点%.2f%%>阈值%.0f%%" % (
            adverse * 100, MAX_ADVERSE_SLIPPAGE_PCT * 100))
    if gap > MAX_GAP_TOLERANCE_PCT:
        notes.append("跳空破位%.2f%%>容忍%.0f%%" % (
            gap * 100, MAX_GAP_TOLERANCE_PCT * 100))
    if not notes:
        return ""
    _g_slippage_alert_count += 1
    print("[P16G2I][SLIPPAGE-ALERT] %s %s %s px_source=%s ref=%.3f fill=%.3f adverse=%.2f%% gap=%.2f%% | %s" % (
        sid, code, action, px_source, ref_price, fill_price, adverse * 100, gap * 100, "; ".join(notes)))
    tail = " adverse_slippage=%.2f%%" % (adverse * 100) if adverse > MAX_ADVERSE_SLIPPAGE_PCT else ""
    if gap > MAX_GAP_TOLERANCE_PCT:
        tail += " gap_exceeded=%.2f%%" % (gap * 100)
    return tail


def _refresh_last_price(C, code, fallback=0.0):
    """重试前刷新最新价：避免用陈旧触发价重挂。取不到行情才退回 fallback（fail-safe 不阻断重试）。"""
    try:
        tick = C.get_full_tick([code])
        if tick:
            t = tick.get(code)
            if t:
                p = float(t.get("lastPrice", 0) or 0)
                if p > 0:
                    return p
    except Exception:
        pass
    return fallback


def _acc_order_id(info, oid):
    """把委托号累计进 pending.order_ids（多轮重挂/撤单重报都要留痕）。
    真实成交均价查询必须拿全部委托号，否则中途重挂前的部分成交会被漏算，
    导致「明细量<已确认量」误判降级、或者用残缺明细冒充真实均价。"""
    if not oid:
        return
    oid = str(oid)
    ids = info.setdefault("order_ids", [])
    if oid not in ids:
        ids.append(oid)


def _post_fills(fills):
    """把成交 POST 回 hub（沙箱账本唯一持久化通道）。成功返回 None，失败返回错误串。"""
    try:
        import json as _json
        try:
            from urllib.request import Request, urlopen
        except ImportError:
            from urllib2 import Request, urlopen
        payload = _json.dumps({
            "account_id": ACCOUNT_ID,
            "signal_id": "",
            "reason": "selfcontained",
            "strategy": "Project_16_g2",
            "fills": fills,
        }).encode("utf-8")
        req = Request(SIGNAL_REPORT_URL, data=payload,
                      headers={"Content-Type": "application/json"})
        resp = urlopen(req, timeout=SIGNAL_REPORT_TIMEOUT)
        body = resp.read()
        resp.close()
        print("[P16G2I][REPORT] fills=%d -> %s" % (
            len(fills), body.decode("utf-8", "replace")[:120]))
        return None
    except Exception as e:
        return str(e)[:120]


def _peak_url():
    """hub PEAK 端点：SIGNAL_REPORT_URL 形如 http://127.0.0.1:58610/report/g2sbx。"""
    return SIGNAL_REPORT_URL.rsplit("/report/", 1)[0] + PEAK_HTTP_PATH


def _peak_dates_to_try(date):
    """GET 候选日期：当日优先；当日无数据时回退上一交易日。

    夜间 21:10 构建重启时，当日峰值已在 14:57 上报，走当日分支即可；
    早盘重启（当日尚未上报）必须回退到 T-1 的按日快照，否则跨日恢复形同虚设。
    asof 仍由 PEAK_STALE_HOURS=24 复核，陈旧数据不会被误用（T-20260928-002）。
    """
    out = [date]
    try:
        prev = [d for d in (_g_trade_dates or []) if d < date]
        if prev:
            out.append(prev[-1])
    except Exception:
        pass
    return out


def _peak_get(date):
    """GET 某日峰值表。返回 {qmt_code: peak}（可能为空 dict）；无数据/失败返回 None。"""
    try:
        import json as _json
        try:
            from urllib.request import urlopen
        except ImportError:
            from urllib2 import urlopen
        url = "%s?account_id=%s&date=%s" % (_peak_url(), ACCOUNT_ID, date)
        resp = urlopen(url, timeout=SIGNAL_REPORT_TIMEOUT)
        body = resp.read()
        resp.close()
        data = _json.loads(body.decode("utf-8", "replace"))
        if not data.get("ok"):
            _reason = str(data.get("reason", "") or "")
            # no_data 是「当日还没有任何峰值」的正常态（首次部署/早盘），交给上一交易日回退处理，不刷告警
            if _reason != "no_data":
                print("[P16G2I][PEAK-RESTORE-FAIL] hub ok=false reason=%s date=%s" % (
                    _reason, date))
            return None
        out = {}
        for c, item in (data.get("peaks") or {}).items():
            qc = _to_qmt_code_any(str(c))
            if not qc:
                continue
            try:
                pv = float((item or {}).get("peak", 0) or 0)
            except Exception:
                continue
            if pv <= 0:
                continue
            asof = str((item or {}).get("asof", "") or "")
            if not asof:
                print("[P16G2I][PEAK-RESTORE-SKIP] %s 缺 asof，无法复核新鲜度" % qc)
                continue
            try:
                age_h = (datetime.now() - datetime.strptime(asof, "%Y%m%d %H:%M:%S")).total_seconds() / 3600.0
            except Exception:
                print("[P16G2I][PEAK-RESTORE-SKIP] %s asof 解析失败: %r" % (qc, asof))
                continue
            if age_h > PEAK_STALE_HOURS:
                print("[P16G2I][PEAK-RESTORE-SKIP] %s asof=%s age=%.1fh > %gh" % (
                    qc, asof, age_h, PEAK_STALE_HOURS))
                continue
            out[qc] = pv
        return out
    except Exception as e:
        print("[P16G2I][PEAK-RESTORE-FAIL] %s date=%s" % (e, date))
        return None


def _peak_fetch(date):
    """init 拉取 hub 跨日追盈峰值（W30）。返回 {qmt_code: peak}，全部失败返回 None。

    GET /peak/g2sbx?account_id=&date=；当日无数据自动回退上一交易日（早盘重启场景）。
    404/超时/ok:false/解析失败打 [PEAK-RESTORE-FAIL] 并回退原有静态快照。
    逐码按 PEAK_STALE_HOURS 复核 asof。
    ★ T-20260928-002 边界：峰值只用于追盈 trailing，不得用于止损跨日追认。
    """
    for _d in _peak_dates_to_try(date):
        out = _peak_get(_d)
        if out:
            if _d != date:
                print("[P16G2I][PEAK-RESTORE-PREV] date=%s 无当日数据，回退上一交易日 %s"
                      "（asof 仍按 %gh 复核）" % (date, _d, PEAK_STALE_HOURS))
            return out
    return None


def _peak_post(date, peaks):
    """POST 一批峰值到 hub；成功返回 True，失败返回 False（不抛异常）。"""
    global _g_peak_fail_noted
    try:
        import json as _json
        try:
            from urllib.request import Request, urlopen
        except ImportError:
            from urllib2 import Request, urlopen
        payload = _json.dumps({
            "account_id": ACCOUNT_ID,
            "strategy": "Project_16_g2",
            "date": date,
            "peaks": peaks,
        }).encode("utf-8")
        req = Request(_peak_url(), data=payload,
                      headers={"Content-Type": "application/json"})
        resp = urlopen(req, timeout=SIGNAL_REPORT_TIMEOUT)
        body = resp.read()
        resp.close()
        data = _json.loads(body.decode("utf-8", "replace"))
        if data.get("ok"):
            print("[P16G2I][PEAK-POST] %s peaks=%d stored=%s rejected=%s" % (
                date, len(peaks), data.get("stored", ""), data.get("rejected", "")))
            return True
        if date not in _g_peak_fail_noted:
            _g_peak_fail_noted.add(date)
            print("[P16G2I][PEAK-POST-FAIL] %s ok=false %s（同日不再重复告警，继续重试）" % (
                date, body.decode("utf-8", "replace")[:120]))
    except Exception as e:
        if date not in _g_peak_fail_noted:
            _g_peak_fail_noted.add(date)
            print("[P16G2I][PEAK-POST-FAIL] %s %s（同日不再重复告警，继续重试）" % (date, e))
    return False


def _peak_report(date):
    """收盘后一次性上报当日峰值到 hub（同日去重；失败入 pending，T+1 补报）。

    失败告警按 date 只打一次：hub 在 15:10-次日 09:15 不在线属预期，
    重试继续但不再逐轮刷 [PEAK-POST-FAIL]（W32 契约：静默降级）。
    T+1 补报：失败的日子留在 _g_peak_pending，次日重试时 date 仍传原交易日，
    hub 按日分文件存储，不会把 T 日峰值串写进 T+1。
    """
    global _g_peak_posted_date
    # 1) 先补历史欠账（date 传原交易日，符合 hub 契约）
    for _d in sorted(list(_g_peak_pending.keys())):
        if _d == date:
            continue
        if _peak_post(_d, _g_peak_pending[_d]):
            _g_peak_pending.pop(_d, None)
    if _g_peak_posted_date == date:
        return
    peaks = {}
    for code, info in _g_positions.items():
        try:
            pv = float(info.get("peak", 0) or 0)
        except Exception:
            continue
        if pv > 0:
            peaks[code] = round(pv, 4)
    if not peaks:
        return
    if _peak_post(date, peaks):
        _g_peak_posted_date = date
        _g_peak_pending.pop(date, None)
        return
    _g_peak_pending[date] = peaks
    while len(_g_peak_pending) > PEAK_PENDING_MAX_DAYS:
        _g_peak_pending.pop(sorted(_g_peak_pending.keys())[0], None)


def _report_fill(rec, action, vol, price):
    """成交回报：只报 FILLED 且价量有效的记录；失败入队下轮重试（hub 去重键防双写）。

    为什么必须报：QMT 内置 open() 全封、客户端每日重启，_g_hold_dates 只有构建期快照
    一份 —— 不回传则次日重启后信号持仓变孤儿（无持有期、无风控纳管）。
    """
    if not SIGNAL_ENABLED:
        return
    try:
        if str(rec.get("status", "")) != "FILLED":
            return
        px = float(price or 0)
        v = int(vol or 0)
        if px <= 0 or v <= 0:
            return
        item = {"code": str(rec.get("code", "")), "side": str(action).upper(),
                "vol": v, "price": px}
        if not item["code"]:
            return
        err = _post_fills([item])
        if err:
            _g_report_pending.append(item)
            if len(_g_report_pending) > SIGNAL_REPORT_MAX_PENDING:
                _g_report_pending[:] = _g_report_pending[-SIGNAL_REPORT_MAX_PENDING:]
            print("[P16G2I][REPORT-FAIL] pending=%d %s（下轮重试）" % (
                len(_g_report_pending), err))
    except Exception as e:
        print("[P16G2I][REPORT-ERR] %r" % (e,))


def _positions_for_ledger():
    """当前账户内本策略实际持仓（白名单 ∩ position）；查询失败返回 None（fail-safe 跳过上报）。

    ledger_sync 的真相源必须是「账户实际持仓 ∩ 白名单」，不是 _g_hold_dates 内存账本：
    风控卖出真实成交后（_risk_settle 已摘除 hold_dates），此处再按持仓过滤是第二道保险，
    防内存账本里残留的已卖票（幽灵账本）随整档覆盖写回 hub 侧建仓日文件。
    """
    f_get = globals().get("get_trade_detail_data")
    if f_get is None:
        return None
    try:
        positions = f_get(ACCOUNT_ID, "stock", "position")
    except Exception:
        return None
    if positions is None:
        return None
    held = {}
    if positions:
        for p in positions:
            code = str(getattr(p, "m_strInstrumentID", "") or getattr(p, "m_strSecurityCode", "") or "")
            if not code:
                continue
            if "." not in code:
                if code.startswith("6"):
                    code = "%s.SH" % code
                else:
                    code = "%s.SZ" % code
            if code not in _g_whitelist:
                continue
            vol = int(getattr(p, "m_nVolume", 0) or 0)
            if vol <= 0:
                continue
            held[code] = vol
    return held


def _sync_ledger_report(date):
    """把当日权威持仓账本（账户实际持仓 ∩ hold_dates）整档上报 hub → hub 覆盖沙箱建仓日文件。

    为什么必须整档上报：成交回报只能「补缺」，到期/止损卖出后账本条目不会被删，
    次日构建把已卖票当 kept（持有中）→ 目标仓位少配且该票永不再买。
    ★ 2026-12-16（item 59 返工）：只报账户实际持仓（白名单内）∩ hold_dates：
      风控卖出真实成交后若内存账本残留（旧版 _risk_settle 不清 hold_dates），整档上报会把
      已卖票（603458.SH）反复写回 hub 建仓日文件，次日构建把已卖票当 kept，kept 占满
      SIGNAL_TOP_N、n_slots 恒 0 → 候选池有票也买不进。
      持仓查询失败 LEDGER-SYNC-SKIP；账号已无持仓而内存账本非空 LEDGER-SYNC-EMPTY（防误清 hub）。
    """
    if not SIGNAL_ENABLED:
        return
    try:
        import json as _json
        try:
            from urllib.request import Request, urlopen
        except ImportError:
            from urllib2 import Request, urlopen
        held = _positions_for_ledger()
        if held is None:
            print("[P16G2I][LEDGER-SYNC-SKIP] %s 账户持仓查询失败，跳过整档上报（hub 保留旧档，需人工核对）" % date)
            return
        removed = sorted(set(_g_hold_dates) - set(held))
        if removed:
            print("[P16G2I][LEDGER-SYNC-DROP] %s 已不在持仓，账本剔除 %d 只: %s" % (
                date, len(removed), ",".join(removed)))
        hold_dates = dict((c, _g_hold_dates[c]) for c in held if c in _g_hold_dates)
        if not hold_dates and _g_hold_dates:
            print("[P16G2I][LEDGER-SYNC-EMPTY] %s 持仓为空但内存账本非空，跳过整档覆盖（防误清 hub）" % date)
            return
        payload = _json.dumps({
            "account_id": ACCOUNT_ID,
            "reason": "ledger_sync",
            "strategy": "Project_16_g2",
            "hold_dates": hold_dates,
            "fills": [],
        }).encode("utf-8")
        req = Request(SIGNAL_REPORT_URL, data=payload,
                      headers={"Content-Type": "application/json"})
        resp = urlopen(req, timeout=SIGNAL_REPORT_TIMEOUT)
        body = resp.read()
        resp.close()
        print("[P16G2I][LEDGER-SYNC] %s hold_dates=%d -> %s" % (
            date, len(hold_dates), body.decode("utf-8", "replace")[:120]))
    except Exception as e:
        print("[P16G2I][LEDGER-SYNC-FAIL] %s（次日构建将沿用旧账本，需人工核对）" % (e,))


def _retry_reports():
    """handlebar 每轮重试未送达的成交回报；整批重发安全（hub 按日期+code+side+vol+price 去重）。"""
    if not SIGNAL_ENABLED or not _g_report_pending:
        return
    err = _post_fills(list(_g_report_pending))
    if err:
        print("[P16G2I][REPORT-RETRY-FAIL] pending=%d %s" % (len(_g_report_pending), err))
        return
    _g_report_pending[:] = []
    print("[P16G2I][REPORT-RETRY-OK] pending 清空")


def _peak_http_get(url, account_id, date):
    """GET /peak/g2sbx?account_id=..&date=..。返回 (body, err) 二元组（失败时 body 为 None）。

    2026-12-16 合并改名：本地 W30 版已有 `_peak_get(date)`（解析 asof 后返回 {code: peak}），
    两者语义不同不能同名——保留本地名给 `_peak_fetch`，本函数只服务 origin 的 buy_date 恢复链。
    """
    try:
        import json as _json
        try:
            from urllib.request import urlopen
        except ImportError:                       # py2 兜底（与 _post_fills 同款）
            from urllib2 import urlopen
        u = "%s?account_id=%s&date=%s" % (url, account_id, date)
        resp = urlopen(u, timeout=SIGNAL_PEAK_TIMEOUT)
        body = resp.read()
        code = getattr(resp, "getcode", lambda: 200)()
        resp.close()
        if code != 200:
            return None, "http_%s" % code
        env = _json.loads(body.decode("utf-8"))
        if not isinstance(env, dict):
            return None, "not_object"
        return env, None
    except Exception as e:
        return None, "peak_get_error:%s" % str(e)[:120]


def _peak_fetch_snap(date):
    """先 GET date=<today>（同日可能已上报），no_data 回退 date=latest。
    返回 (snap, err) 二元组（失败时 snap 为 None）。err=="no_data" = hub 在线但确实无历史（首次建仓），
    与 hub 未就绪（网络错误）区分：前者置 loaded，后者下轮节流重试。"""
    for d in (date, "latest"):
        env, err = _peak_http_get(SIGNAL_PEAK_URL, ACCOUNT_ID, d)
        if err:
            return None, err
        if env.get("ok"):
            return env, None
        reason = str(env.get("reason") or "")
        if reason == "no_data":
            continue
        if reason.startswith("bad"):
            return None, "bad_request:%s" % reason
        return None, "unknown_response:%s" % reason
    return None, "no_data"


def _peak_load_once(date):
    """追盈峰值跨日恢复（T-20261215-00X）：GET hub /peak/g2sbx 灌 _g_peak_snap。
    hub 未就绪/网络抖动时降级重试，不阻塞、不转被动（handlebar 每轮节流再试）。

    恢复语义（与执行壳 _peak_load_once 对齐）：
      * 快照 buy_date == 当前 _g_hold_dates[code] 才回填该 code 峰值（防隔代峰值）；
      * 快照里的 code 不在账本/已卖出：峰值保留在 _g_peak_snap，POS-NEW 时按
        buy_date 匹配决定是否启用（换仓重建/重新买入 = 新 buy_date = 峰值归零重锚）；
      * no_data = 首次建仓/无历史：置 loaded，从当日起锚。
    """
    global _g_peak_loaded, _g_peak_load_ts, _g_peak_load_err, _g_peak_snap, _g_peak_buy_dates
    if _g_peak_loaded:
        return
    now = time.time()
    if now - _g_peak_load_ts < PEAK_LOAD_RETRY_SEC:
        return
    _g_peak_load_ts = now
    snap, err = _peak_fetch_snap(date)
    if snap is None:
        if err == "no_data":
            _g_peak_loaded = True
            if err != _g_peak_load_err:
                _g_peak_load_err = err
                print("[P16G2I][PEAK-LOAD] no_data（无历史快照，峰值从当日起锚）")
            return
        if err != _g_peak_load_err:
            _g_peak_load_err = err
            print("[P16G2I][PEAK-LOAD-FAIL] %s（hub 未就绪/网络抖动，本轮不阻塞，下轮重试）" % err)
        return
    _g_peak_load_err = ""
    peaks = snap.get("peaks") or {}
    bds = snap.get("buy_dates") or {}
    n = 0
    for sc, item in peaks.items():
        qc = _to_qmt_code_any(sc)
        if not qc:
            continue
        try:
            pv = float((item or {}).get("peak") or 0.0)
        except Exception:
            continue
        if pv <= 0:
            continue
        old_snap = float(_g_peak_snap.get(qc) or 0.0)
        _g_peak_snap[qc] = max(old_snap, pv)
        _bd = str(bds.get(sc) or bds.get(qc) or "")
        if _bd:
            _g_peak_buy_dates[qc] = _bd
        cur_bd = str(_g_hold_dates.get(qc) or "")
        if cur_bd and _bd and cur_bd == _bd:
            if qc in _g_positions and pv > float(_g_positions[qc].get("peak", 0.0) or 0.0):
                _g_positions[qc]["peak"] = pv
            n += 1
    _g_peak_loaded = True
    print("[P16G2I][PEAK-LOAD] date=%s snapshot=%d matched=%d（buy_date 匹配恢复）" % (
        snap.get("date"), len(peaks), n))


def _peak_restore_for(code, base_peak=0.0):
    """返回当前持仓期可用的恢复峰值；buy_date 不匹配时只保留 base_peak。"""
    base = float(base_peak or 0.0)
    cur_bd = str(_g_hold_dates.get(code) or "")
    snap_bd = str(_g_peak_buy_dates.get(code) or "")
    if not (cur_bd and snap_bd and cur_bd == snap_bd):
        return base
    try:
        return max(base, float(_g_peak_snap.get(code, 0) or 0))
    except Exception:
        return base


def _peak_strategy():
    """按 SIGNAL_PEAK_URL 路由段推导策略名（g2sbx -> Project_16_g2sbx，仅快照元数据）。"""
    try:
        r = SIGNAL_PEAK_URL.rstrip("/").rsplit("/", 1)[-1]
    except Exception:
        r = ""
    return ("Project_16_%s" % r) if r else "Project_16_g2sbx"


def _peak_http_post(url, account_id, strategy, date, peaks, buy_dates):
    """POST /peak/g2sbx（hub 幂等合并，只升不降）。成功返回 None，失败返回错误串。

    2026-12-16 合并改名：本地 W30 版 `_peak_post(date, peaks)` 返回 bool 并带同日告警去重，
    两者返回契约不同不能同名——本函数只服务 origin 的节流上报链。
    """
    try:
        import json as _json
        try:
            from urllib.request import Request, urlopen
        except ImportError:                       # py2 兜底（与 _post_fills 同款）
            from urllib2 import Request, urlopen
        payload = _json.dumps({
            "account_id": account_id,
            "strategy": strategy,
            "date": date,
            "peaks": peaks,
            "buy_dates": buy_dates,
        }).encode("utf-8")
        req = Request(url, data=payload, headers={"Content-Type": "application/json"})
        resp = urlopen(req, timeout=SIGNAL_PEAK_TIMEOUT)
        resp.read()
        resp.close()
        return None
    except Exception as e:
        return str(e)[:120]


def _peak_save_once(date):
    """风控评估后节流上报峰值（只升不降，hub 幂等合并；失败静默留痕下轮再报）。

    峰值取 _g_positions 各持仓当前 peak（当日 tick high/last 已并入），
    buy_dates 取 _g_hold_dates —— 恢复侧据此做「换仓重建/重新买入 => 峰值归零」。
    """
    global _g_peak_save_ts
    peaks = {}
    bds = {}
    for code, info in _g_positions.items():
        try:
            pv = float(info.get("peak", 0.0) or 0.0)
        except Exception:
            continue
        if pv <= 0:
            continue
        peaks[code] = pv
        bd = str(_g_hold_dates.get(code) or "")
        if bd:
            bds[code] = bd
    if not peaks:
        return
    now = time.time()
    if now - _g_peak_save_ts < PEAK_SAVE_SEC:
        return
    _g_peak_save_ts = now
    err = _peak_http_post(SIGNAL_PEAK_URL, ACCOUNT_ID, _peak_strategy(), date, peaks, bds)
    if err:
        print("[P16G2I][PEAK-SAVE-FAIL] %s（只升不降，下轮再报不丢高点）" % err)


def _write_fill(C, date, sid, info, code, action, vol, status, sysid, reason,
                matched=None, extra=None):
    """统一写 fills 收尾记录（成交价协议 + 跳空/滑点留痕的唯一出口）。
    价源优先级：deal明细真实均价(fill_avg) → 订单对象价(order_obj) → 触发/参考价(ref_price)。
    参考价=触发时现价（_resolve_px 传入 info['trigger_price']），滑点基准必须用它而非委托价，
    否则市价单的「委托价=触发价」会把真实跳空亏损算成 0 滑点（掩盖问题）。
    返回写入记录的 dict（调用方可继续打日志）。"""
    global _g_day_fill_count
    ref_price = float(info.get("trigger_price", 0) or info.get("price", 0) or 0)
    oids = list(info.get("order_ids", []))
    oid_now = info.get("order_id", "")
    if oid_now and str(oid_now) not in oids:
        oids.append(str(oid_now))
    price, px_source, adverse = _resolve_px(
        C, code, action, oids, vol, matched, ref_price)
    gap = _gap_pct(float(info.get("cost_price", 0) or 0), float(info.get("trigger_price", 0) or 0))
    alert = _slippage_alert(sid, code, action, px_source, ref_price, price, adverse, gap)
    rec = {
        "strategy_order_id": sid,
        "code": info.get("bridge_code", code),
        "action": action,
        "vol": vol,
        "price": price,
        "status": status,
        "sysid": sysid,
        "reason": (reason or "") + alert,
        "ts": _now_str(),
        "px_source": px_source,
        "trigger_price": ref_price,
        "adverse_slippage": round(adverse, 6),
        "gap_pct": round(gap, 6),
        "order_ids": oids,
        "retry": info.get("retry", 0),
    }
    if extra:
        rec.update(extra)
    if status == "FILLED":   # W34 唯一计数点
        _g_day_fill_count += 1
    # 自闭环版（2026-10-20，T-20261020-001）：fills 文件回写已废止（沙箱禁 open，
    # _atomic_write_json 是空壳），若不在此 print，成交记录会**彻底消失**——
    # 外部 sync_*/对账/飞书成交卡全部断供（V13 早已有 [P16V13][FILL]，G2/ENS 漏了）。
    # 格式与 V13 逐字段对齐，外部解析器可复用同一正则。
    print("[P16G2I][FILL] %s %s %s %s vol=%d px=%.4f src=%s status=%s ref=%.3f slip=%.2f%% gap=%.2f%% retry=%d oids=%s | %s" % (
        date, sid, rec.get("code", code), action, vol, price, px_source, status,
        ref_price, adverse * 100, gap * 100, rec.get("retry", 0), ",".join(oids), reason))
    _add_or_update_fill(date, rec)
    _report_fill(rec, action, vol, price)
    return rec


def _lookup_order(C, code, vol, action, sid="", active_only=True):
    """短轮询反查订单（对齐ATR战备模板）。
    全局函数优先、小写'stock'、m_strOrderID优先、量容差相对化(0.10)。
    active_only=True: 跳过终态(54,55,57)，用于下单反查/重报反查。
    active_only=False: 不过滤终态，用于跟踪/撤单确认/超时确认。
    候选排序: 活跃态优先 > sid > remark > 时间最新（防盯死同 remark/量的旧57单）。
    """
    f_get = globals().get("get_trade_detail_data")
    if f_get is None:
        f_get = getattr(C, "get_trade_detail_data", None)
    if f_get is None:
        return None, None
    dir_cn = "买入" if action == "BUY" else "卖出"
    for _ in range(LOOKUP_RETRIES):
        time.sleep(LOOKUP_INTERVAL)
        try:
            orders = f_get(ACCOUNT_ID, "stock", "order")
            if not orders:
                continue
            candidates = []
            for o in orders:
                try:
                    o_code = str(getattr(o, "m_strInstrumentID", "") or "")
                    o_vol = int(getattr(o, "m_nOrderVolume", 0) or 0)
                    o_opt = str(getattr(o, "m_strOptName", "") or "")
                    o_status = int(getattr(o, "m_nOrderStatus", 0) or 0)
                except Exception:
                    continue
                if _norm_code(o_code) != _norm_code(code):
                    continue
                if dir_cn not in o_opt:
                    continue
                if active_only and o_status in ACTIVE_SKIP_STATUS:
                    continue
                if vol > 0 and o_vol > 0 and abs(o_vol - vol) > float(max(o_vol, vol)) * 0.10:
                    continue
                candidates.append(o)
            if candidates:
                def _key(o):
                    uid = str(getattr(o, "m_strUserOrderId", "") or "")
                    remark = str(getattr(o, "m_strRemark", "") or "")
                    o_st = int(getattr(o, "m_nOrderStatus", 0) or 0)
                    return (
                        1 if o_st not in CONFIRM_DEAD_STATUS else 0,
                        1 if sid and uid == sid else 0,
                        1 if any(rk in remark for rk in ORDER_REMARK_ALL) else 0,
                        str(getattr(o, "m_strInsertTime", "") or ""),
                    )
                candidates.sort(key=_key, reverse=True)
                matched = candidates[0]
                order_id = _extract_order_id(matched)
                # 一次性诊断：打印匹配订单的 ID/状态类字段，确认真实委托号字段名
                global _g_diag_printed
                if not _g_diag_printed:
                    _g_diag_printed = True
                    try:
                        attrs = [a for a in dir(matched)
                                 if ("order" in a.lower()) or ("sys" in a.lower()) or ("id" in a.lower())
                                 or ("deal" in a.lower()) or ("vol" in a.lower()) or ("trade" in a.lower())
                                 or ("price" in a.lower()) or ("amount" in a.lower())]
                        diag = {a: str(getattr(matched, a, ""))[:40] for a in attrs}
                        print("[P16G2I][DIAG-ORDER] 匹配订单字段=%s" % diag)
                    except Exception:
                        pass
                return order_id, matched
        except Exception:
            continue
    return None, None


def _cancel_order_by_id(C, code, order_id, sysid=""):
    """官方撤单 cancel()（对齐 QMT撤单重委托方案调研.md：passorder opType 无撤单值（24=卖出），
    cancel(orderId, accountId, accountType, C) 是官方撤单唯一入口；先 can_cancel_order 预检）。
    顺序：can_cancel_order 预检 → cancel() 发指令（返回成功仅=指令送达柜台）→ 确认态轮询终态。
    order_id 优先用 sysid（m_strOrderSysID 柜台合同号，调研实战文多用），否则用 order_id。"""
    oid = sysid or order_id
    if not oid:
        return None
    try:
        if not can_cancel_order(oid, ACCOUNT_ID, "stock"):
            print("[P16G2I][CANCEL-NOT-CANCELABLE] %s %s 当前不可撤" % (code, oid))
            return None
    except Exception:
        pass
    try:
        r = cancel(oid, ACCOUNT_ID, "stock", C)
        print("[P16G2I][CANCEL] code=%s order_id=%s 返回:%s" % (code, oid, r))
        return r
    except Exception as e:
        print("[P16G2I][CANCEL-ERR] code=%s order_id=%s: %s" % (code, oid, e))
        return None


# ============================================================
# 执行单笔指令
# ============================================================
def _execute_order(C, order, date):
    """处理单条买卖指令，记入pending。"""
    global _g_today_order_count
    action = order.get("action", "")
    code = order.get("code", "")
    vol = int(order.get("vol", 0) or 0)
    price = float(order.get("price", 0) or 0)
    strategy_order_id = order.get("strategy_order_id", "")

    # 无效指令检查
    if vol <= 0 or price <= 0:
        print("[P16G2I][REJECTED] %s %s vol=%d price=%.3f reason=无效参数" % (action, code, vol, price))
        _add_or_update_fill(date, {
            "strategy_order_id": strategy_order_id,
            "code": code,
            "action": action,
            "vol": vol,
            "price": price,
            "status": "REJECTED",
            "sysid": "",
            "reason": "vol<=0 or price<=0",
            "ts": _now_str(),
        })
        return

    # 代码格式转换
    qmt_code = _to_qmt_code(code)
    if qmt_code is None:
        print("[P16G2I][REJECTED] %s %s reason=代码格式无法转换" % (action, code))
        _add_or_update_fill(date, {
            "strategy_order_id": strategy_order_id,
            "code": code,
            "action": action,
            "vol": vol,
            "price": price,
            "status": "REJECTED",
            "sysid": "",
            "reason": "code format invalid: %s" % code,
            "ts": _now_str(),
        })
        return

    # 幂等：已在pending中则跳过
    if strategy_order_id in _g_pending:
        print("[P16G2I][SKIP] %s %s 已在pending中" % (action, strategy_order_id))
        return

    # 下单（prtype 可覆盖为 11 指定价，用于测试不可成交单）
    prtype = int(order.get("prtype", PRTYPE_LATEST) or PRTYPE_LATEST)
    ret = _do_passorder(C, action, qmt_code, vol, price, prtype)
    print("[P16G2I][ORDER] %s %s %s %d股 @%.3f prtype=%d ret=%s" % (action, strategy_order_id, qmt_code, vol, price, prtype, ret))
    _g_today_order_count += 1
    # 信号内产版：新买入票立即纳入白名单（否则成交后 _check_risk_signals 按
    # 白名单过滤不纳管 -> 止损/止盈永不触发 = 孤儿持仓，实盘红线）。
    if action == "BUY" and qmt_code:
        _g_whitelist.add(qmt_code)

    # 反查确认（同tick内撤单需要 sysid=柜台合同号；m_strOrderSysID 优先，与 _check_pending_orders 一致）
    oid, matched = _lookup_order(C, qmt_code, vol, action, sid=strategy_order_id)
    sysid = ""
    if matched:
        sysid = str(getattr(matched, "m_strSysid", "") or getattr(matched, "m_strOrderSysID", "") or "")

    # 写入pending（vol=目标总量, cur_vol=当前活跃单量, filled_so_far=历史已成交累计）
    _g_pending[strategy_order_id] = {
        "code": qmt_code,
        "bridge_code": code,
        "action": action,
        "vol": vol,
        "cur_vol": vol,
        "filled_so_far": 0,
        "price": price,
        # 滑点基准=下单时参考价（T-20261002）；指令单无持仓成本锚，cost_price=0 表示不参与跳空判定
        "trigger_price": price,
        "cost_price": 0.0,
        "last_price": price,
        "time": time.time(),
        "retry": 0,
        "order_id": oid or "",
        "order_ids": [oid] if oid else [],
        "sysid": sysid,
        "status": "PENDING",
        "window_end": SIGNAL_DEADLINE_HM,
    }


# ============================================================
# 撤单处理
# ============================================================
def _process_cancels(C, cancel_data, date):
    """处理撤单指令：先查deal——已全部成交则撤太迟按FILLED收尾；否则撤单后CANCELED。"""
    if not cancel_data:
        return
    cancels = cancel_data.get("cancels", [])
    for c in cancels:
        sid = c.get("strategy_order_id", "")
        info = _g_pending.get(sid)
        if info is None:
            print("[P16G2I][CANCEL-SKIP] %s 不在pending中" % sid)
            continue
        code = info["code"]
        action = info["action"]
        vol = info.get("vol", 0)
        cur_vol = info.get("cur_vol", vol)
        filled_so_far = info.get("filled_so_far", 0)
        oid = info.get("order_id", "")
        deal_vol = 0
        # 无论 order_id 是否已知，先反查订单当前状态（2026-09-01 竞态：模拟盘下单 0.1s 即成交，
        # 撤单指令到达时订单可能已成交 → 必须按 FILLED 收尾，绝不写假 CANCELED）
        _oid, m = _lookup_order(C, code, cur_vol, action, sid=sid, active_only=False)
        if m is not None:
            oid = _extract_order_id(m) or oid
            # 首反查才拿到委托号时必须立即累计，否则 _write_fill 的 deal 查询会遗漏该笔明细
            _acc_order_id(info, oid)
            if not info.get("order_id"):
                info["order_id"] = oid
            deal_vol = _extract_deal_volume(m, fallback_vol=cur_vol)
            st_now = int(getattr(m, "m_nOrderStatus", 0) or 0)
            # 补录 sysid（柜台合同号，cancel() 需要；_execute_order 若未捕获这里兜底）
            _sid_now = str(getattr(m, "m_strSysid", "") or getattr(m, "m_strOrderSysID", "") or info.get("sysid", ""))
            if _sid_now:
                info["sysid"] = _sid_now
            if deal_vol >= cur_vol or st_now == 56:
                total_deal = filled_so_far + deal_vol
                _write_fill(C, date, sid, info, code, action, total_deal, "FILLED",
                            info.get("sysid", ""),
                            info.get("risk_reason", "filled before cancel"),
                            matched=m)
                _risk_settle(info, "FILLED", total_deal)
                _g_pending.pop(sid, None)
                print("[P16G2I][CANCEL-TOO-LATE] %s 已全部成交 deal=%d" % (sid, total_deal))
                continue
        if oid:
            # 官方撤单 cancel()（调研 QMT撤单重委托方案.md），进入 cancel_requested 确认态
            _cancel_order_by_id(C, code, oid, info.get("sysid", ""))
            info["order_id"] = oid
            info["cancel_requested"] = True
            info["time"] = time.time()
            print("[P16G2I][CANCEL-SENT] %s %s 撤单已发 order_id=%s，等待确认" % (sid, code, oid))
            continue
        # 拿不到真实 order_id：绝不假写 CANCELED（否则 QMT 真单变孤儿），保留 pending 延后复查
        print("[P16G2I][CANCEL-NOID] %s %s 无法定位order_id，保留pending复查" % (sid, code))
        continue


# ============================================================
# 风控终态结算 / 柜台就绪探测（2026-12-05 W30）
# ============================================================
def _order_error_text(matched):
    """拼出订单对象上的错误文本（字段名跨 QMT 版本不一致，逐个兜底）。"""
    if matched is None:
        return ""
    parts = []
    for attr in ("m_strStatusMsg", "m_strErrorMsg", "m_strErrMsg", "m_strError",
                 "m_strXTTrade", "m_nErrorID", "m_nErrorCode", "m_nErrCode"):
        try:
            val = getattr(matched, attr, "")
        except Exception:
            continue
        if val is None or val == "":
            continue
        parts.append("%s=%s" % (attr, val))
    return " ".join(parts)


def _is_counter_down_order(matched):
    """判定委托失败是否属「柜台未就绪」（可恢复），而非参数/风控类废单。"""
    if matched is None:
        return False
    for attr in ("m_nErrorID", "m_nErrorCode", "m_nErrCode"):
        try:
            if int(getattr(matched, attr, 0) or 0) < 0:
                return True
        except Exception:
            pass
    text = _order_error_text(matched)
    if "-61" in text or "120141" in text or "证券交易未初始化" in text:
        return True
    return False


def _note_order_error(matched):
    """把订单错误文本记进柜台就绪状态；返回文本供日志复用。"""
    global _g_counter_ready
    text = _order_error_text(matched)
    if _is_counter_down_order(matched):
        if _g_counter_ready:
            print("[P16G2I][COUNTER-DOWN] 检测到柜台未就绪（-61/120141），暂停风控评估并探测恢复 | %s" % text[:160])
        _g_counter_ready = False
    return text


def _is_counter_not_ready_phenomenon(info, matched):
    # 现象判据:57废单+deal0+当日零成交(与错误文本解耦,沙箱内读不到 -61/120141)
    try:
        return (int(getattr(matched, "m_nOrderStatus", 0) or 0) == 57 and
                int(_extract_deal_volume(matched, fallback_vol=0) or 0) == 0 and
                not (info.get("filled_so_far", 0) or _g_day_fill_count))
    except Exception:
        return False


def _probe_counter_ready(C):
    # 仅提示,权威是现象判据;禁 passorder 试单
    try:
        r = (globals().get("get_trade_detail_data")
             or getattr(C, "get_trade_detail_data"))(ACCOUNT_ID, "stock", "account")[0]
        return any(float(getattr(r, a, 0) or 0) > 0 for a in ("m_dBalance", "m_dAvailable"))
    except Exception:
        return False


def _risk_attempt_count(code, rule):
    """当日尝试数 = 本规则精确计数 + 重启后按当日 RSK 委托恢复的兜底计数。"""
    exact = int(_g_risk_attempts.get("%s|%s" % (code, rule), 0) or 0)
    restored = int(_g_risk_attempts.get("%s|*" % code, 0) or 0)
    return exact + restored


def _risk_attempt_inc(code, rule):
    key = "%s|%s" % (code, rule)
    n = int(_g_risk_attempts.get(key, 0) or 0) + 1
    _g_risk_attempts[key] = n
    return _risk_attempt_count(code, rule)


def _risk_settle(info, outcome, filled):
    """风控卖单终态结算：只有真实成交/未知才写 risk_sold；全废/全撤/放弃则回收。

    outcome: FILLED=成交收尾 / CLOSED=废单撤单放弃 / UNKNOWN=查不到状态。
    UNKNOWN 必须保留 risk_sold：真单可能仍在柜台，重复卖出会造成超卖。
    回收后由 RISK_MAX_ATTEMPTS 兜底，允许当日重新评估但不会无限重打。
    ★ 2026-12-16（item 59 返工）：FILLED/足额成交同时把该票从 _g_hold_dates 摘除——
      _plan_signal 的 kept 用 hold_dates ∩ 账户持仓计算，已卖票残留账本会让 kept 占满
      SIGNAL_TOP_N、n_slots 恒 0，候选池有票也买不进（603458.SH 12-09 全卖后仍占位）。
      部分成交/UNKNOWN/CLOSED 保留 hold_dates（沿用 risk_sold 终态语义，防超卖/重复卖）。
    """
    if not info.get("is_risk"):
        return
    code = info.get("code", "")
    if not code:
        return
    if outcome == "UNKNOWN":
        _g_risk_sold.add(code)
        return
    vol = int(info.get("vol", 0) or 0)
    got = int(filled or 0)
    if outcome == "FILLED" or (vol > 0 and got >= vol):
        _g_risk_sold.add(code)
        _g_hold_dates.pop(code, None)
    else:
        _g_risk_sold.discard(code)


def _hms(ts=None):
    try:
        return time.strftime("%H:%M:%S", time.localtime(time.time() if ts is None else ts))
    except Exception:
        return _now_str()[11:19]


def _arm_backoff(info, now, window_end, vol, gate):
    bn = info["backoff_n"] = int(info.get("backoff_n", 0) or 0) + 1
    nts = now + REJECT_BACKOFF_SECONDS[min(bn - 1, 3)]
    lt = time.localtime(now)
    cap = now - lt.tm_hour * 3600 - lt.tm_min * 60 - lt.tm_sec + int(window_end[:2]) * 3600 + int(window_end[3:5]) * 60
    if 0 < cap < nts:
        nts = cap
    info["repost_at"] = nts
    info["next_try_ts"] = nts if gate else 0
    info["time"] = now
    print("[P16G2I][COUNTER-WAIT] code=%s vol=%d try=%d next=%s window_end=%s" % (
        info.get("code", ""), vol, int(info.get("try_n", 1) or 1), _hms(nts), window_end))


# ============================================================
# pending 状态机
# ============================================================
def _handle_rejected_retry(C, date, sid, info, now, deal_vol):
    """status=57 真废单：先确认原单死透才重报剩余量；原单仍活跃则延后复查绝不重报。
    2026-09-02 P0 修复：55=部成(活跃态，原单仍在成交)曾被误当废单直接重报 → 原单+重报单双成交
    = 双倍建仓（实锤 600262 3000→6400）。对齐 timeout_retry 纪律：死透(53/54/57或查不到)才重报。
    注意调用方已限定 status==57；此处二次确认是双保险，防模拟端状态码语义漂移。"""
    global _g_today_fill_count, _g_today_abandon_count, _g_counter_ready
    code = info["code"]
    action = info["action"]
    vol = info.get("vol", 0)
    cur_vol = info.get("cur_vol", vol)
    retry = info.get("retry", 0)

    # 死透确认（短轮询4×0.5s）：原单仍活跃/已成交满，绝不重报
    dead = False
    saw_order = False
    filled_now = 0
    last_m = None
    for _ in range(4):
        time.sleep(0.5)
        _oid2, m2 = _lookup_order(C, code, cur_vol, action, sid=sid, active_only=False)
        if m2 is None:
            continue
        last_m = m2
        saw_order = True
        st2 = int(getattr(m2, "m_nOrderStatus", 0) or 0)
        dv2 = _extract_deal_volume(m2, fallback_vol=cur_vol)
        if dv2 >= cur_vol:
            filled_now = dv2
            break
        if st2 in CONFIRM_DEAD_STATUS:
            dead = True
            break
    if not saw_order:
        dead = True
    # 原单实际已全成交 → FILLED 收尾，绝不重报
    if filled_now > 0:
        total_deal = info.get("filled_so_far", 0) + filled_now
        print("[P16G2I][FILLED] %s %s 原单已全成交 deal=%d" % (sid, code, total_deal))
        _write_fill(C, date, sid, info, code, action, total_deal, "FILLED",
                    info.get("sysid", ""),
                    info.get("risk_reason", "filled, original still active"),
                    matched=m2)
        _risk_settle(info, "FILLED", total_deal)
        _g_pending.pop(sid, None)
        _g_today_fill_count += 1
        return
    if not dead:
        # 原单未确认死透（仍活跃）→ 延后60s复查，不重报不计数（防双倍持仓）
        print("[P16G2I][REJECTED-UNCONFIRMED] %s %s 原单未死透，延后60s复查" % (sid, code))
        info["time"] = now - PENDING_TIMEOUT + 60
        return

    filled_so_far = info.get("filled_so_far", 0) + deal_vol
    info["filled_so_far"] = filled_so_far
    # W34:未就绪→退避,不占 MAX_RETRY,不 ABANDON,直到窗口结束
    _phenomenon = _is_counter_not_ready_phenomenon(info, last_m)
    _backoff = bool(_phenomenon or _is_counter_down_order(last_m) or (not _g_counter_ready))
    _wend = info.get("window_end") or RISK_WINDOW_END_HM
    if _backoff:
        _note_order_error(last_m)
        if _phenomenon:
            _g_counter_ready = False
        _tn = info["try_n"] = int(info.get("try_n", 0) or (int(info.get("backoff_n", 0) or 0) + 1))
        if _hms(now)[:5] >= _wend:
            print("[P16G2I][COUNTER-WAIT-END] %s %s window_end=%s try=%d" % (sid, code, _wend, _tn))
            _write_fill(C, date, sid, info, code, action, filled_so_far, "REJECTED",
                        info.get("sysid", ""),
                        "%s counter_not_ready_until_window_end" % info.get("risk_reason", ""))
            _risk_settle(info, "CLOSED", filled_so_far)
            _g_pending.pop(sid, None)
            _g_today_abandon_count += 1
            return
        _ra = float(info.get("repost_at", 0) or 0)
        if _ra <= 0:
            _arm_backoff(info, now, _wend, cur_vol, True)
            return
        if now < _ra:
            info["next_try_ts"] = _ra
            info["time"] = now
            return
        info["next_try_ts"] = 0
    if retry >= MAX_RETRY and not _backoff:
        print("[P16G2I][ABANDON] %s %s 废单retry=%d filled=%d" % (sid, code, retry, filled_so_far))
        _write_fill(C, date, sid, info, code, action, filled_so_far, "ABANDONED",
                    info.get("sysid", ""),
                    info.get("risk_reason", "rejected status=57, retry exhausted"))
        _risk_settle(info, "CLOSED", filled_so_far)
        _g_pending.pop(sid, None)
        _g_today_abandon_count += 1
        return
    remaining = vol - filled_so_far
    if remaining <= 0:
        _risk_settle(info, "CLOSED", filled_so_far)
        _g_pending.pop(sid, None)
        return
    # 重试前刷新最新价：市价单用陈旧触发价虽不影响成交价，但会让滑点基准失真、且限价兜底场景会挂错价
    retry_px = _refresh_last_price(C, code, float(info.get("price", 0) or 0))
    info["last_price"] = retry_px
    ret = _do_passorder(C, action, code, remaining, retry_px)
    if _backoff:
        _tn = info["try_n"] = int(info.get("try_n", 1) or 1) + 1
        print("[P16G2I][COUNTER-REPOST] %s %s %d股 px=%.3f ret=%s try=%d" % (
            sid, code, remaining, retry_px, ret, _tn))
    else:
        print("[P16G2I][REJECTED-RETRY-%d] %s %s %d股 px=%.3f ret=%s" % (
            retry + 1, sid, code, remaining, retry_px, ret))
    oid3, m3 = _lookup_order(C, code, remaining, action, sid=sid)
    sysid3 = ""
    if m3:
        sysid3 = str(getattr(m3, "m_strSysid", "") or "")
    _acc_order_id(info, oid3 or _extract_order_id(m3))
    info["time"] = now
    if not _backoff:
        info["retry"] = retry + 1
    info["cur_vol"] = remaining
    info["order_id"] = oid3 or ""
    info["sysid"] = sysid3
    if _backoff:
        _arm_backoff(info, now, _wend, remaining, False)


def _handle_timeout_retry(C, date, sid, info, now):
    """超时处理：撤旧单 → 确认死透才重报剩余量；撤单未确认则延后60s复查（绝不重复报）。
    关键：撤前若已全部成交(dv2>=cur_vol) → 按FILLED收尾绝不重报；死透才重报 remaining=vol-filled_so_far。"""
    global _g_today_fill_count, _g_today_abandon_count
    code = info["code"]
    action = info["action"]
    vol = info.get("vol", 0)
    cur_vol = info.get("cur_vol", vol)
    filled_so_far = info.get("filled_so_far", 0)
    retry = info.get("retry", 0)
    oid = info.get("order_id", "")
    if not oid:
        # order_id 未知：先反查补齐真实委托号再撤（防空ID撤不掉→旧单未死透→误重报双倍持仓）
        _oid0, _m0 = _lookup_order(C, code, cur_vol, action, sid=sid, active_only=False)
        if _m0 is not None:
            oid = _extract_order_id(_m0) or _oid0 or ""
            # 首反查才拿到委托号时必须立即累计，否则后续 _write_fill 的 deal 查询会遗漏该笔明细
            _acc_order_id(info, oid)
            if not info.get("order_id"):
                info["order_id"] = oid
    print("[P16G2I][TIMEOUT] %s %s elapsed>%ds retry=%d cur_vol=%d filled=%d" % (
        sid, code, PENDING_TIMEOUT, retry, cur_vol, filled_so_far))
    if oid:
        _cancel_order_by_id(C, code, oid, info.get("sysid", ""))
    # 短轮询确认撤单死透（4次×0.5s）：dv2>=cur_vol → 撤前已全成交；状态码进入终态 → 死透
    dead = False
    filled_before_cancel = 0
    saw_order = False
    for _ in range(4):
        time.sleep(0.5)
        oid2, m2 = _lookup_order(C, code, cur_vol, action, sid=sid, active_only=False)
        if m2 is None:
            continue
        saw_order = True
        st2 = int(getattr(m2, "m_nOrderStatus", 0) or 0)
        dv2 = _extract_deal_volume(m2, fallback_vol=cur_vol)
        if dv2 >= cur_vol:
            filled_before_cancel = dv2
            break
        if st2 in CONFIRM_DEAD_STATUS:
            dead = True
            break
    if not saw_order:
        dead = True
    if filled_before_cancel > 0:
        total_deal = filled_so_far + filled_before_cancel
        print("[P16G2I][FILLED] %s %s 撤前已全成交 deal=%d" % (sid, code, total_deal))
        _write_fill(C, date, sid, info, code, action, total_deal, "FILLED",
                    info.get("sysid", ""),
                    info.get("risk_reason", "filled before cancel"),
                    matched=m2)
        _risk_settle(info, "FILLED", total_deal)
        _g_pending.pop(sid, None)
        _g_today_fill_count += 1
        return
    if not dead:
        # 撤单未确认死透 → 延后60s复查，不重报不计数（防双倍持仓）
        print("[P16G2I][TIMEOUT-UNCONFIRMED] %s 撤单未确认，延后60s复查" % sid)
        info["time"] = now - PENDING_TIMEOUT + 60
        return
    if retry >= MAX_RETRY:
        print("[P16G2I][ABANDON] %s %s 超时retry=%d filled=%d" % (sid, code, retry, filled_so_far))
        _write_fill(C, date, sid, info, code, action, filled_so_far, "ABANDONED",
                    info.get("sysid", ""),
                    info.get("risk_reason", "timeout, retry exhausted"))
        _risk_settle(info, "CLOSED", filled_so_far)
        _g_pending.pop(sid, None)
        _g_today_abandon_count += 1
        return
    remaining = vol - filled_so_far
    if remaining <= 0:
        _risk_settle(info, "CLOSED", filled_so_far)
        _g_pending.pop(sid, None)
        return
    retry_px = _refresh_last_price(C, code, float(info.get("price", 0) or 0))
    info["last_price"] = retry_px
    ret = _do_passorder(C, action, code, remaining, retry_px)
    print("[P16G2I][RETRY-%d] %s %s %d股 px=%.3f ret=%s" % (
        retry + 1, sid, code, remaining, retry_px, ret))
    oid3, m3 = _lookup_order(C, code, remaining, action, sid=sid)
    sysid3 = ""
    if m3:
        sysid3 = str(getattr(m3, "m_strSysid", "") or "")
    _acc_order_id(info, oid3 or _extract_order_id(m3))
    info["time"] = now
    info["retry"] = retry + 1
    info["cur_vol"] = remaining
    info["order_id"] = oid3 or ""
    info["sysid"] = sysid3


def _handle_cancel_confirm(C, date, sid, info, now):
    """撤单已发后确认终态（2026-09-01 实锤定稿）。
    已成(status56/deal>=cur_vol)→FILLED；已撤(53/54)→CANCELED；废单(55/57)→REJECTED；
    仍活跃→撤单未生效，保留 pending + 90s 重发（绝不假写 CANCELED，fail-loud）；
    查不到订单→状态未知，写 UNCONFIRMED（外部以 positions 兜底，绝不写假 CANCELED）。"""
    global _g_today_fill_count
    code = info["code"]
    action = info["action"]
    cur_vol = info.get("cur_vol", info.get("vol", 0))
    filled_so_far = info.get("filled_so_far", 0)
    _oid, m = _lookup_order(C, code, cur_vol, action, sid=sid, active_only=False)
    if m is not None:
        # 首反查才拿到委托号时必须立即累计，否则 _write_fill 的 deal 查询会遗漏该笔明细
        _acc_order_id(info, _extract_order_id(m) or _oid or "")
        st = int(getattr(m, "m_nOrderStatus", 0) or 0)
        dv = _extract_deal_volume(m, fallback_vol=cur_vol)
        # 补录 sysid（m_strOrderSysID 柜台合同号，官方 cancel() 撤单用）
        _sid_now = str(getattr(m, "m_strSysid", "") or getattr(m, "m_strOrderSysID", "") or info.get("sysid", ""))
        if _sid_now:
            info["sysid"] = _sid_now
        if dv >= cur_vol or st == 56:
            total_deal = filled_so_far + dv
            _write_fill(C, date, sid, info, code, action, total_deal, "FILLED",
                        info.get("sysid", ""),
                        info.get("risk_reason", "filled while canceling"),
                        matched=m)
            _risk_settle(info, "FILLED", total_deal)
            _g_pending.pop(sid, None)
            _g_today_fill_count += 1
            print("[P16G2I][CANCEL-CONFIRM-FILLED] %s %s deal=%d" % (sid, code, total_deal))
            return
        if st in (53, 54):
            _write_fill(C, date, sid, info, code, action, filled_so_far + dv, "CANCELED",
                        info.get("sysid", ""),
                        info.get("risk_reason", "cancel confirmed"),
                        matched=m)
            _risk_settle(info, "CLOSED", filled_so_far + dv)
            _g_pending.pop(sid, None)
            print("[P16G2I][CANCEL-CONFIRMED] %s %s status=%d" % (sid, code, st))
            return
        if st == 57:
            _note_order_error(m)
            _write_fill(C, date, sid, info, code, action, filled_so_far + dv, "REJECTED",
                        info.get("sysid", ""), "cancel rejected status=%d" % st,
                        matched=m)
            _risk_settle(info, "CLOSED", filled_so_far + dv)
            _g_pending.pop(sid, None)
            print("[P16G2I][CANCEL-REJECTED] %s %s status=%d" % (sid, code, st))
            return
        # 55=部成是活跃态（原单仍在成交），不能当 REJECTED 弹出 pending（假终态=真单孤儿）
        # 仍活跃（2/48/49/50 等非终态）：撤单未生效！保留 pending（fail-loud），90s 后重发最多2次
        print("[P16G2I][CANCEL-NOT-EFFECTIVE] %s %s status=%d 撤单未生效，订单仍活跃，保留pending复查" % (sid, code, st))
        if now - info.get("time", now) > 90 and info.get("cancel_retry", 0) < 2:
            info["cancel_retry"] = info.get("cancel_retry", 0) + 1
            info["time"] = now
            _cancel_order_by_id(C, code, _extract_order_id(m) or info.get("order_id", ""), info.get("sysid", ""))
            print("[P16G2I][CANCEL-RETRY] %s %s 重发撤单 %d/2" % (sid, code, info["cancel_retry"]))
        return
    # m is None：查不到订单（可能已撤/已成交/列表过期）→ UNCONFIRMED，外部以 positions 兜底
    print("[P16G2I][CANCEL-UNKNOWN] %s %s 撤单后订单查不到，状态未知，写UNCONFIRMED（外部以positions兜底）" % (sid, code))
    _write_fill(C, date, sid, info, code, action, filled_so_far, "UNCONFIRMED",
                info.get("sysid", ""),
                "cancel state unknown (may be canceled or filled), rely on positions")
    _risk_settle(info, "UNKNOWN", filled_so_far)
    _g_pending.pop(sid, None)


def _check_pending_orders(C, date):
    """检查所有pending订单状态。主判据=成交量(m_nDealVolume)，状态码仅辅助收尾。
    1a) filled_so_far+deal_vol >= vol → FILLED（成交量硬事实优先于一切状态码）
    1b) status=57 废单 → 计retry重报剩余量（55=部成是活跃态，绝不当废单）
    1c) status in (53,54) → CANCELED 收尾(vol=total_deal)
    1d) deal>0 → PARTIAL_FILLED 进度回写
    然后超时判断 → 撤单→确认死透→重报剩余量；未确认延后复查。"""
    global _g_today_fill_count, _g_today_abandon_count
    now = time.time()
    for sid in list(_g_pending.keys()):
        info = _g_pending[sid]
        # W30：柜台退避期内（且未被撤单）不轮询、不重报，等到窗口到期再复查
        if (not info.get("cancel_requested")) and now < float(info.get("next_try_ts", 0) or 0):
            continue
        action = info["action"]
        code = info["code"]
        vol = info.get("vol", 0)
        cur_vol = info.get("cur_vol", vol)
        filled_so_far = info.get("filled_so_far", 0)

        # 撤单确认态：只确认终态（已成→FILLED / 已撤→CANCELED / 废单→REJECTED / 超时强制），不走重试/超时路径
        if info.get("cancel_requested"):
            _handle_cancel_confirm(C, date, sid, info, now)
            continue

        oid, matched = _lookup_order(C, code, cur_vol, action, sid=sid, active_only=False)
        if matched is None:
            elapsed = now - info.get("time", now)
            if elapsed > PENDING_TIMEOUT:
                _handle_timeout_retry(C, date, sid, info, now)
            else:
                print("[P16G2I][PENDING-NO-ORDER] %s %s elapsed=%.0fs" % (sid, code, elapsed))
            continue

        deal_vol = _extract_deal_volume(matched, fallback_vol=cur_vol)
        status = int(getattr(matched, "m_nOrderStatus", 0) or 0)
        sysid = str(getattr(matched, "m_strSysid", "") or getattr(matched, "m_strOrderSysID", "") or info.get("sysid", ""))
        if sysid:
            info["sysid"] = sysid
        # 回填 order_id：首次反查（_execute_order 内）可能因缓存延迟未抓到，状态机内持续补齐，
        # 否则撤单/超时重报拿不到真实委托号（2026-09-01 P0：撤单空ID→真单变孤儿）
        # 同时累计进 order_ids（多轮委托全部留痕，供真实成交均价查询覆盖所有轮次成交）
        oid_bk = _extract_order_id(matched)
        if oid_bk:
            _acc_order_id(info, oid_bk)
            if not info.get("order_id"):
                info["order_id"] = oid_bk
        total_deal = filled_so_far + deal_vol

        # 1a) 成交量硬事实优先：已成交 >= 目标量 → FILLED
        if total_deal >= vol:
            print("[P16G2I][FILLED] %s %s deal=%d" % (sid, code, total_deal))
            _write_fill(C, date, sid, info, code, action, total_deal, "FILLED",
                        sysid, info.get("risk_reason", "deal confirmed"), matched=matched)
            _risk_settle(info, "FILLED", total_deal)
            _g_pending.pop(sid, None)
            _g_today_fill_count += 1
            continue
        # 1b) 废单(57终态) → 计retry重报剩余量
        # 2026-09-02 P0 修复：55=部成(活跃态，原单仍在成交)，不是废单！误当废单直接重报剩余量
        # 且不撤原单 → 原单继续成交 + 重报单也成交 = 双倍建仓（9/2 实锤 600262 3000→6400）。
        # 55 走 1d/1a 等原单自然成交满；只有 status=57(真废单终态) 才重报。
        if status == 57:
            print("[P16G2I][REJECTED] %s %s status=57废单 deal=%d" % (sid, code, deal_vol))
            _note_order_error(matched)
            _handle_rejected_retry(C, date, sid, info, now, deal_vol)
            continue
        # 1c) 撤类终态(53,54) → CANCELED 收尾（vol=total_deal，防漏计最后成交）
        if status in CANCEL_STATUS:
            print("[P16G2I][CANCELED-FROM-QMT] %s %s status=%d deal=%d" % (sid, code, status, total_deal))
            _write_fill(C, date, sid, info, code, action, total_deal, "CANCELED",
                        sysid,
                        info.get("risk_reason", "canceled by QMT, status=%d" % status),
                        matched=matched)
            _risk_settle(info, "CLOSED", total_deal)
            _g_pending.pop(sid, None)
            continue
        # 1d) 有成交未满 → PARTIAL_FILLED 进度回写（filled_so_far不变，deal_vol是累计值）
        # 注意：部成也必须走超时判断（否则停滞单永不撤/永不重报，挂到日终被 NEW-DAY 清掉）
        if deal_vol > 0:
            print("[P16G2I][PARTIAL] %s %s deal=%d/%d" % (sid, code, total_deal, vol))
            _write_fill(C, date, sid, info, code, action, total_deal, "PARTIAL_FILLED",
                        sysid, info.get("risk_reason", "partial deal, waiting more"),
                        matched=matched)
            # 部成后若停滞超过 PENDING_TIMEOUT，同样走超时撤剩余/重报
            elapsed = now - info.get("time", now)
            if elapsed > PENDING_TIMEOUT:
                _handle_timeout_retry(C, date, sid, info, now)
            continue

        # 2) 超时判断（有活跃单但无成交）
        elapsed = now - info.get("time", now)
        if elapsed > PENDING_TIMEOUT:
            _handle_timeout_retry(C, date, sid, info, now)
            continue
        print("[P16G2I][PENDING-STATUS] %s %s status=%d deal=%d" % (sid, code, status, deal_vol))


# ============================================================
# 内置实时风控（自 qmt_monitor.py 迁移：止损/止盈/追盈，纯行情驱动）
# ============================================================
def _write_peak():
    """持久化追盈历史最高价（跨日延续，重启不丢）。"""
    try:
        data = {"account_id": ACCOUNT_ID, "updated_at": _now_str(),
                "peaks": {c: round(float(v.get("peak", 0.0) or 0.0), 4) for c, v in _g_positions.items()}}
        _atomic_write_json(_peak_path(), data)
    except Exception:
        pass


def _reload_positions_cfg(date):
    """孤儿持仓自校准（T-20260908，防部署时序缺陷）：
    成本表 positions_cfg_<date>.json 若晚于策略 init 生成，孤儿持仓 cost=0 会被 _check_risk_signals 跳过、
    风控静默失效（peak.json=0.0 即症状）。存在孤儿时重读当日成本表填充 cost/peak。
    节流：距上次读取 <30 秒不重复读文件。"""
    global _g_last_cfg_load
    has_orphan = False
    for info in _g_positions.values():
        if info.get("cost", 0) <= 0:
            has_orphan = True
            break
    if not has_orphan:
        return
    now = time.time()
    if now - _g_last_cfg_load < 30:
        return
    _g_last_cfg_load = now
    cfg = _load_positions_cfg(date)
    if not cfg:
        return
    for p in cfg.get("positions", []):
        try:
            bcode = str(p.get("code", "") or "")
            cost = float(p.get("cost", 0) or 0)
            if not bcode or cost <= 0:
                continue
            qcode = _to_qmt_code(bcode) or bcode
            info = _g_positions.get(qcode)
            if info is not None and info.get("cost", 0) <= 0:
                info["cost"] = cost
                if not info.get("vol"):
                    info["vol"] = int(p.get("vol", 0) or 0)
                if not info.get("peak", 0) or info.get("peak", 0) <= 0:
                    info["peak"] = cost
                print("[P16G2I][CFG-RELOAD] %s 孤儿校准 cost=%.4f vol=%d" % (qcode, cost, info.get("vol", 0)))
        except Exception:
            pass


def _check_risk_signals(C, date):
    """内置实时风控（自闭环版）：白名单∩账户position纳管（成本锚=position.m_dOpenPrice，逐tick自愈）
    → get_full_tick → 三规则判断 → 触发即卖出走pending。
    白名单外持仓绝不纳管绝不触碰（资金红线）；持仓消失自动出管。"""
    global _g_today_risk_count, _g_counter_ready, _g_counter_probe_ts
    # 1) 账户持仓纳管（白名单过滤：白名单外持仓绝不触碰——资金分配红线）
    f_get = globals().get("get_trade_detail_data")
    if f_get is None:
        f_get = getattr(C, "get_trade_detail_data", None)
    if f_get is None:
        return
    # 1.0) 柜台就绪门控（W30）：-61/120141 后暂停评估，按 30s 节流轻量探测，绝不连打废单。
    if not _g_counter_ready:
        _pnow = time.time()
        if _pnow - _g_counter_probe_ts < COUNTER_PROBE_INTERVAL:
            return
        _g_counter_probe_ts = _pnow
        if _probe_counter_ready(C):
            _g_counter_ready = True
            print("[P16G2I][COUNTER-READY] 柜台交易已就绪，恢复风控评估")
        else:
            print("[P16G2I][RISK-DEFER] 柜台未就绪，风控评估延后（%ds 后重探）" % int(COUNTER_PROBE_INTERVAL))
            return
    try:
        positions = f_get(ACCOUNT_ID, "stock", "position")
        acct_pos = {}
        if positions:
            for p in positions:
                code = str(getattr(p, "m_strInstrumentID", "") or getattr(p, "m_strSecurityCode", "") or "")
                if not code:
                    continue
                if "." not in code:
                    if code.startswith("6") or code.startswith("688"):
                        code = "%s.SH" % code
                    else:
                        code = "%s.SZ" % code
                if code not in _g_whitelist:
                    continue
                vol = int(getattr(p, "m_nVolume", 0) or 0)
                can_use = int(getattr(p, "m_nCanUseVolume", 0) or 0)
                if vol <= 0:
                    continue
                cost = 0.0
                for attr in ("m_dOpenPrice", "m_dCostPrice", "m_dPrice"):
                    v = float(getattr(p, attr, 0) or 0)
                    if v > 0:
                        cost = v
                        break
                acct_pos[code] = {"vol": vol, "can_use": can_use, "cost": cost}
        for code, info in acct_pos.items():
            if code in _g_positions:
                _g_positions[code]["vol"] = info["vol"]
                _g_positions[code]["can_use"] = info["can_use"]
                # 成本锚自愈：position 成本价逐tick刷新（外部换仓/成本变化自动跟进；取不到不覆盖）
                if info["cost"] > 0:
                    _g_positions[code]["cost"] = info["cost"]
            else:
                # 白名单内新持仓（外部换仓买入等）：入账；峰值=快照或成本底，运行中 tick high 重锚
                # ★ 2026-12-15（T-20261215-00X）：快照 buy_date 必须匹配当前持仓期才启用
                #   （换仓重建/重新买入 = 新 buy_date，旧持仓期高点不污染新持仓期，防隔代峰值）。
                peak0 = info["cost"] if info["cost"] > 0 else 0.0
                peak0 = _peak_restore_for(code, peak0)
                _g_positions[code] = {"cost": info["cost"], "vol": info["vol"],
                                      "can_use": info["can_use"], "peak": peak0}
                print("[P16G2I][POS-NEW] %s 入账 cost=%.4f vol=%d can_use=%d peak=%.4f（白名单内新持仓）" % (
                    code, info["cost"], info["vol"], info["can_use"], peak0))
        for code in list(_g_positions.keys()):
            if code not in acct_pos:
                _g_positions.pop(code, None)
                _g_risk_sold.discard(code)
    except Exception as e:
        print("[P16G2I][RISK-POS-ERR] %s" % e)
        return
    if not _g_positions:
        return
    # 2) 逐持仓评估（三规则照搬 qmt_monitor.evaluate）
    codes = list(_g_positions.keys())
    try:
        ticks = C.get_full_tick(codes)
    except Exception:
        ticks = {}
    if not ticks:
        return
    now = time.time()
    # W30：risk_sold 改为终态才写，退避/待成交期间靠 pending 栅栏防同票重复下单。
    _pend_codes = set()
    for _pi in _g_pending.values():
        if _pi.get("is_risk"):
            _pend_codes.add(_pi.get("code", ""))
    for code, info in _g_positions.items():
        if code in _g_risk_sold or code in _pend_codes:
            continue
        cost = info.get("cost", 0.0)
        if cost <= 0:
            continue
        tick = ticks.get(code)
        if not tick:
            continue
        last = float(tick.get("lastPrice", 0) or 0)
        if last <= 0:
            continue
        can_use = info.get("can_use", info.get("vol", 0))
        if can_use <= 0:
            # T+1 卫生（T-20260907-002）：当日买入(T+1锁)不评估卖出信号、不并入峰值（避免买入日高点污染追盈峰值）
            continue
        high = max(float(tick.get("high", last) or last), last, info.get("peak", cost))
        info["peak"] = high
        action = "HOLD"
        note = ""
        stop_line = cost * (1 - STOP_LOSS_PCT)
        tp_line = cost * (1 + TAKE_PROFIT_PCT)
        if last <= stop_line:
            action, note = "SELL_STOP", "现价%.2f 跌破止损位%.2f" % (last, stop_line)
        elif last >= tp_line:
            action, note = "SELL_TAKE_PROFIT", "现价%.2f 达止盈位%.2f" % (last, tp_line)
        elif info["peak"] >= cost * (1 + TRAIL_ACTIVATE_PCT):
            # 追盈激活阈值 + 保本底线（T-20260907-002）：峰值≥成本×(1+8%)才追踪；线=max(成本,peak×0.92)
            trail_line = max(cost, info["peak"] * (1 - TRAILING_PCT))
            if last <= trail_line:
                action, note = "SELL_TRAILING", "从高点%.2f 回撤%.0f%% 触发追盈(线%.2f)" % (
                    info["peak"], TRAILING_PCT * 100, trail_line)
        if action == "HOLD":
            continue
        # 触发 → passorder 卖出（W30：受理 ret=0 不等于成交，risk_sold 改由 pending 终态结算）
        _n_try = _risk_attempt_count(code, action)
        if _n_try >= RISK_MAX_ATTEMPTS:
            print("[P16G2I][RISK-ATTEMPT-CAP] %s %s 当日已尝试%d次，停止重打" % (
                action, code, _n_try))
            continue
        sid_pre = "P16_%s_RSK%04d" % (date, _g_today_risk_count + 1)
        _risk_attempt_inc(code, action)
        ret = _do_passorder(C, "SELL", code, can_use, last)
        if ret is None or ret != 0:
            print("[P16G2I][RISK-FAIL] %s %s %s 卖%d股 ret=%s 未记 risk_sold（下轮重试） | %s" % (
                action, sid_pre, code, can_use, ret, note))
            continue
        _g_counter_ready = True   # 受理成功 = 柜台可交易（-61 后自动解除门控）
        _g_today_risk_count += 1
        sid = "P16_%s_RSK%04d" % (date, _g_today_risk_count)
        print("[P16G2I][RISK] %s %s %s 卖%d股 ret=%s | %s" % (action, sid, code, can_use, ret, note))
        _g_pending[sid] = {
            "code": code,
            "bridge_code": _to_bridge_code(code),
            "action": "SELL",
            "vol": can_use,
            "cur_vol": can_use,
            "filled_so_far": 0,
            "price": last,
            # 滑点/跳空基线（T-20261002）：trigger_price=触发时现价（滑点基准，市价单委托价=触发价，
            # 用委托价会把真实跳空亏损算成 0 滑点从而掩盖问题）；cost_price=含费成本（跳空基准）。
            # 注意：止损/止盈/追盈三种触发都要留 cost_price，否则跳空幅度无法计算。
            "trigger_price": last,
            "cost_price": cost,
            "last_price": last,
            "time": now,
            "retry": 0,
            "order_id": "",
            "order_ids": [],
            "sysid": "",
            "status": "PENDING",
            "is_risk": True,
            "next_try_ts": 0,
            "window_end": RISK_WINDOW_END_HM,
            "risk_reason": action,
        }
        # 立即回写一条 RISK 触发记录，外部可实时感知（后续 FILLED/CANCELED 覆盖同 sid）
        _add_or_update_fill(date, {
            "strategy_order_id": sid,
            "code": _to_bridge_code(code),
            "action": "SELL",
            "vol": can_use,
            "price": last,
            "status": "RISK_%s" % action,
            "sysid": "",
            "reason": note,
            "ts": _now_str(),
        })


# ============================================================
# 持仓/资产快照
# ============================================================
def _refresh_positions(C, date):
    """导出持仓快照（全局函数优先、小写'stock'；m_strInstrumentID纯数字按首位补交易所后缀）。"""
    f_get = globals().get("get_trade_detail_data")
    if f_get is None:
        f_get = getattr(C, "get_trade_detail_data", None)
    if f_get is None:
        return
    try:
        positions = f_get(ACCOUNT_ID, "stock", "position")
        if positions is None:
            # 查询异常（None）：保留旧快照
            return
        result = []
        if not positions:
            # 查询成功但空持仓：写入空快照（防清仓后外部读到旧持仓）
            data = {
                "account_id": ACCOUNT_ID,
                "date": date,
                "positions": [],
                "updated_at": _now_str(),
            }
            _atomic_write_json(os.path.join(STATE_DIR, "positions_%s.json" % date), data)
            return
        for p in positions:
            code = str(getattr(p, "m_strInstrumentID", "") or getattr(p, "m_strSecurityCode", "") or "")
            if not code:
                continue
            if "." not in code:
                if code.startswith("6") or code.startswith("688"):
                    code = "%s.SH" % code
                else:
                    code = "%s.SZ" % code
            vol = int(getattr(p, "m_nVolume", 0) or 0)
            can_use = int(getattr(p, "m_nCanUseVolume", 0) or 0)
            avg_price = float(getattr(p, "m_dOpenPrice", 0) or 0)
            market_value = float(getattr(p, "m_dInstrumentValue", 0) or 0)
            result.append({
                "code": code,
                "volume": vol,
                "can_use_volume": can_use,
                "avg_price": avg_price,
                "market_value": market_value,
            })
        data = {
            "account_id": ACCOUNT_ID,
            "date": date,
            "updated_at": _now_str(),
            "positions": result,
        }
        _atomic_write_json(_positions_path(date), data)
    except Exception as e:
        print("[P16G2I][POSITIONS-ERR] %s" % e)


def _refresh_asset(C, date):
    """导出资产快照（全局函数优先、小写'stock'）。"""
    f_get = globals().get("get_trade_detail_data")
    if f_get is None:
        f_get = getattr(C, "get_trade_detail_data", None)
    if f_get is None:
        return
    try:
        accts = f_get(ACCOUNT_ID, "stock", "account")
        if not accts:
            return
        a = accts[0] if isinstance(accts, list) else accts
        total_asset = float(getattr(a, "m_dBalance", 0) or 0)
        cash_available = float(getattr(a, "m_dAvailable", 0) or 0)
        market_value = float(getattr(a, "m_dInstrumentValue", 0) or 0)
        data = {
            "account_id": ACCOUNT_ID,
            "date": date,
            "updated_at": _now_str(),
            "total_asset": total_asset,
            "cash_available": cash_available,
            "market_value": market_value,
        }
        _atomic_write_json(_asset_path(date), data)
    except Exception as e:
        print("[P16G2I][ASSET-ERR] %s" % e)


# ============================================================
# 心跳
# ============================================================
def _write_heartbeat(date, cmd_seq):
    """[自闭环] print 心跳（节流60秒，方案 §3.4：沙箱外旁路 grep [HEART] 检测超时告警）。
    替代原 heart json + peak json 文件写；pending 快照不再持久化（重启由当日 order 反查重建）。"""
    global _g_last_heart_ts
    now = time.time()
    if now - _g_last_heart_ts < 60:
        return
    _g_last_heart_ts = now
    print("[P16G2I][HEART] %s date=%s pending=%d positions=%d risk_sold=%d risk_count=%d fills=%d slippage=%d passive=%s signal=%s whitelist=%d" % (
        _now_str(), date, len(_g_pending), len(_g_positions), len(_g_risk_sold),
        _g_today_risk_count, _g_today_fill_count, _g_slippage_alert_count, _g_passive,
        "on" if SIGNAL_ENABLED else "off", len(_g_whitelist)))
    _print_holdings()


def _print_holdings():
    """[自闭环] 持仓代码明细（旁路 grep [HOLD] 即得完整持仓，无需读盘）。
    格式：code=vol@cost，按 code 排序保证稳定输出；空仓打印 n=0 -。"""
    parts = []
    for code in sorted(_g_positions.keys()):
        info = _g_positions.get(code) or {}
        try:
            parts.append("%s=%d@%.3f" % (code, int(info.get("vol", 0) or 0),
                                         float(info.get("cost", 0) or 0)))
        except Exception:
            parts.append("%s=?" % code)
    print("[P16G2I][HOLD] %s n=%d %s" % (
        _now_str(), len(_g_positions), " ".join(parts) if parts else "-"))


# ============================================================
# 读取指令文件
# ============================================================
def _archive_cmd_if_same(path, date, seq, prefix):
    """重读cmd文件，seq仍一致才归档。防归档掉外部新写入的更高seq。"""
    try:
        data = _read_json(path)
        if data is None:
            return
        cur_seq = int(data.get("seq", 0) or 0)
        if cur_seq != seq:
            print("[P16G2I][ARCHIVE-SKIP] %s seq变化 %d->%d，不归档" % (prefix, seq, cur_seq))
            return
        _archive_cmd(path, date, seq, prefix)
    except Exception:
        pass


def _process_orders_cmd(C, date):
    """读取并处理orders指令文件。返回已处理的seq(用于归档)。
    先持久化seq到heart再执行（宁可丢单不可重复：防下单后写heart前崩溃→重启重复下单）。"""
    global _g_last_cmd_seq
    path = _orders_cmd_path(date)
    if not os.path.exists(path):
        return 0
    data = _read_json(path)
    if data is None:
        # 文件存在但读取失败：10-14 丢单即此路径（静默吞异常无法定位）
        print("[P16G2I][CMD-READ-FAIL] %s exists but read failed" % path)
        _write_cmd_alert(date, "orders", path)
        return 0

    # 账号防呆
    file_acct = str(data.get("account_id", "") or "")
    if file_acct != ACCOUNT_ID:
        print("[P16G2I][ACCT-MISMATCH] orders文件account=%s != 期望%s，跳过" % (file_acct, ACCOUNT_ID))
        return 0

    seq = int(data.get("seq", 0) or 0)
    if seq <= _g_last_cmd_seq:
        return 0

    print("[P16G2I][CMD] 读取orders seq=%d (上次=%d)" % (seq, _g_last_cmd_seq))
    _g_last_cmd_seq = seq
    _write_heartbeat(date, seq)
    orders = data.get("orders", [])
    for o in orders:
        try:
            _execute_order(C, o, date)
        except Exception:
            print("[P16G2I][ORDER-ERR] %s" % traceback.format_exc())

    _archive_cmd_if_same(path, date, seq, "orders")
    return seq


def _process_cancel_cmd(C, date):
    """读取并处理cancel指令文件。返回已处理的seq(用于归档)。"""
    global _g_last_cmd_seq
    path = _cancel_cmd_path(date)
    if not os.path.exists(path):
        return 0
    data = _read_json(path)
    if data is None:
        # 文件存在但读取失败：10-14 丢单即此路径（静默吞异常无法定位）
        print("[P16G2I][CMD-READ-FAIL] %s exists but read failed" % path)
        _write_cmd_alert(date, "cancel", path)
        return 0

    file_acct = str(data.get("account_id", "") or "")
    if file_acct != ACCOUNT_ID:
        print("[P16G2I][ACCT-MISMATCH] cancel文件account=%s != 期望%s，跳过" % (file_acct, ACCOUNT_ID))
        return 0

    seq = int(data.get("seq", 0) or 0)
    if seq <= _g_last_cmd_seq:
        return 0

    print("[P16G2I][CMD] 读取cancel seq=%d (上次=%d)" % (seq, _g_last_cmd_seq))
    _g_last_cmd_seq = seq
    _write_heartbeat(date, seq)
    cancels = data.get("cancels", [])
    cancel_data = {"cancels": cancels}
    try:
        _process_cancels(C, cancel_data, date)
    except Exception:
        print("[P16G2I][CANCEL-ERR] %s" % traceback.format_exc())

    _archive_cmd_if_same(path, date, seq, "cancel")
    return seq


# ============================================================
# QMT 生命周期
# ============================================================
def _io_preflight():
    """预检（自闭环接口探针版，2026-10-16）：原「peak/orders 文件可读」探针随文件链路废止。
    实际探针在 _rebuild_state 内（需 C 实例）：position 接口返回 list + G2_CODES 白名单非空。
    任一失败 → 转被动防盲跑（恢复=重启QMT客户端确认登录后重载）。保留本函数供诊断调用。"""
    return True


def _to_qmt_code_any(c):
    """代码归一化：6开头→.SH，否则→.SZ（已有后缀原样）。"""
    if not c:
        return ""
    c = str(c)
    if "." in c:
        return c
    if c.startswith("6") or c.startswith("688"):
        return "%s.SH" % c
    return "%s.SZ" % c


def _rebuild_state(C):
    """init 状态重建四步（任一步异常由 init 捕获转被动，绝不「活跃+状态缺失」盲跑）：
    1) 预检：position 接口可调用且返回 list；
    2) 白名单归一化（G2_CODES；空 = 完全被动）；「白名单 ∩ 账户position」= 纳管集
       （成本锚=m_dOpenPrice 多字段兜底；白名单外持仓绝不触碰——资金红线）；
    3) L3 PEAK_SNAPSHOT 初始化各票追盈峰值（只升不降 + stale 检测 T-20260928-002）；
    4) 当日 order 表反查 remark=ORDER_REMARK → 重建 risk_sold 去重 + RSK 序号水位（防重启重复卖出）。"""
    global _g_passive, _g_risk_sold, _g_today_risk_count, _g_whitelist, _g_peak_snap
    global _g_counter_ready, _g_risk_attempts, _g_day_fill_count
    _g_counter_ready = True
    _g_day_fill_count = 0
    f_get = globals().get("get_trade_detail_data")
    if f_get is None:
        f_get = getattr(C, "get_trade_detail_data", None)
    if f_get is None:
        raise RuntimeError("无 get_trade_detail_data 接口")
    # 1) 预检：position 接口可调用且返回 list
    positions = f_get(ACCOUNT_ID, "stock", "position")
    if positions is None or not isinstance(positions, list):
        raise RuntimeError("position 探针失败（接口不可用或返回非 list）: %r" % type(positions))
    # 2) 白名单归一化；白名单为空 = 部署未填 = 完全被动（不评估不下单）
    _g_whitelist = set()
    for c in G2_CODES:
        qc = _to_qmt_code_any(c)
        if qc:
            _g_whitelist.add(qc)
        else:
            print("[P16G2I][WARN] 白名单代码无法归一化，已忽略: %r" % (c,))
    # 信号内产版：L3 hold_dates 持票并入白名单（重启后风控必须纳管信号持仓）
    for c in list(_g_hold_dates.keys()):
        qc = _to_qmt_code_any(c)
        if qc:
            _g_whitelist.add(qc)
    # ★ 2026-10-23（T-20261023-002）：外部下单票自动并入白名单。
    # 拍板 F 后买入由外部 rebalance_g2.py 完成（remark=p16_g2_new），内置白名单
    # 恒量 G2_CODES 不可能预知新票 → 必须扫当日 order 反推，否则新仓零风控覆盖。
    # 官方口径（§06）：用订单备注 + 交易日期建立归属与幂等，而非硬编码。
    _ext_added = []
    try:
        _day_orders = f_get(ACCOUNT_ID, "stock", "order")
        for o in (_day_orders or []):
            try:
                _rk = str(getattr(o, "m_strRemark", "") or "")
                if EXTERNAL_REMARK_BUY not in _rk:
                    continue
                _oc = str(getattr(o, "m_strInstrumentID", "") or "")
                if not _oc:
                    continue
                _oc = _to_qmt_code_any(_oc)
                if _oc and _oc not in _g_whitelist:
                    _g_whitelist.add(_oc)
                    _ext_added.append(_oc)
            except Exception:
                continue
    except Exception as _e:
        print("[P16G2I][WARN] 外部委托白名单反推失败（可能零风控覆盖，需人工核对）: %r" % (_e,))
    if _ext_added:
        print("[P16G2I][INIT] 外部委托(remark=%s)反推并入白名单 %d 只: %s" % (
            EXTERNAL_REMARK_BUY, len(_ext_added), ",".join(sorted(_ext_added))))
    # 信号内产版：本策略自己下的单也并入白名单（remark=ORDER_REMARK）。
    # 2026-11-25 恢复信号执行后，冷启动空账本必须先靠当日委托反推，否则当日新买零风控覆盖。
    try:
        _own_orders = f_get(ACCOUNT_ID, "stock", "order")
        for o in (_own_orders or []):
            try:
                _rk = str(getattr(o, "m_strRemark", "") or "")
                if ORDER_REMARK not in _rk:
                    continue
                _oc = _to_qmt_code_any(str(getattr(o, "m_strInstrumentID", "") or ""))
                if _oc and _oc not in _g_whitelist:
                    _g_whitelist.add(_oc)
                    _ext_added.append(_oc)
            except Exception:
                continue
    except Exception as _e:
        print("[P16G2I][WARN] 本策略委托白名单反推失败（可能零风控覆盖，需人工核对）: %r" % (_e,))
    if not _g_whitelist:
        if SIGNAL_ENABLED:
            # 2026-11-25：信号版空账本冷启动 = 正常起点（首次建仓前无持票），不转被动。
            # 风控端自有空集守卫（_check_risk_signals 无持仓直接返回），信号段可正常建仓。
            # ★ 注意不能 return：第 3/4 步（追盈峰值恢复 + 当日 risk_sold 去重）必须照跑，
            #   否则盘中重启会丢去重水位 → 同一票当日可能被重复卖出。
            print("[P16G2I][INIT] 白名单为空（信号版冷启动）：风控暂空转，信号段将按计划建仓")
        else:
            _g_passive = True
            print("[P16G2I][WARN] G2_CODES 白名单为空且 L3 账本无持票，完全被动模式（不评估不下单）")
            return
    else:
        print("[P16G2I][INIT] 白名单合并 G2_CODES+L3 hold_dates = %d 只" % len(_g_whitelist))
    # 纳管集 = 白名单 ∩ 账户 position（白名单外绝不纳管）
    managed = 0
    for p in positions:
        code = str(getattr(p, "m_strInstrumentID", "") or getattr(p, "m_strSecurityCode", "") or "")
        if not code:
            continue
        code = _to_qmt_code_any(code)
        if code not in _g_whitelist:
            continue
        vol = int(getattr(p, "m_nVolume", 0) or 0)
        can_use = int(getattr(p, "m_nCanUseVolume", 0) or 0)
        if vol <= 0:
            continue
        cost = 0.0
        for attr in ("m_dOpenPrice", "m_dCostPrice", "m_dPrice"):
            v = float(getattr(p, attr, 0) or 0)
            if v > 0:
                cost = v
                break
        _g_positions[code] = {"cost": cost, "vol": vol, "can_use": can_use, "peak": cost}
        managed += 1
        if cost <= 0:
            print("[P16G2I][WARN] %s 成本字段缺失(m_dOpenPrice<=0)，该票风控暂跳过待逐tick自愈" % code)
    if managed <= 0:
        print("[P16G2I][WARN] 白名单(%d只) ∩ 账户position 交集为空，进入只监控模式"
              "（白名单内持仓出现即自动纳管）" % len(_g_whitelist))
    else:
        print("[P16G2I][INIT] 白名单∩position 纳管 %d/%d 只" % (managed, len(_g_whitelist)))
    # 3) 追盈峰值跨日恢复（2026-12-16 合并两版实现）：
    #    a. 权威路径 = hub /peak/g2sbx 按 buy_date 匹配恢复 + 失败节流重试（origin 8f1476d）；
    #    b. hub 不可达时回退本地 asof 复核快照（当日→上一交易日）+ 静态 PEAK_SNAPSHOT（本地 W30）。
    #    buy_date 匹配才是「隔代峰值」的判据；asof 只作为无 buy_date 时的兜底新鲜度代理。
    #    T-20260928-002：峰值只用于追盈 trailing，绝不用于止损跨日追认。
    try:
        _peak_load_once(_g_today)
    except Exception as _e:
        print("[P16G2I][PEAK-LOAD-EXC] init 峰值恢复异常（不转被动，handlebar 重试）: %s" % (_e,))
    if not _g_peak_loaded:
        _hub_peaks = _peak_fetch(_g_today)
        if _hub_peaks:
            _n_peak = 0
            for qc, pv in _hub_peaks.items():
                if pv > float(_g_peak_snap.get(qc, 0) or 0):
                    _g_peak_snap[qc] = pv
                _cur_bd = str(_g_hold_dates.get(qc) or "")
                _snap_bd = str(_g_peak_buy_dates.get(qc) or "")
                if _snap_bd and _cur_bd and _snap_bd != _cur_bd:
                    continue   # 隔代峰值：只留在池里，不动当前持仓期锚点
                if qc in _g_positions and pv > float(_g_positions[qc].get("peak", 0.0) or 0.0):
                    _g_positions[qc]["peak"] = pv
                _n_peak += 1
            print("[P16G2I][INIT] PEAK 跨日恢复 %d 只（asof 已复核，只升不降，仅追盈 trailing）" % _n_peak)
        else:
            _pk_stale = False
            try:
                if PEAK_SNAPSHOT_DATE:
                    _snap_dt = datetime.strptime(str(PEAK_SNAPSHOT_DATE), "%Y%m%d")
                    _age_h = (datetime.now() - _snap_dt).total_seconds() / 3600.0
                    if _age_h > PEAK_STALE_HOURS:
                        _pk_stale = True
                        print("[P16G2I][INIT] PEAK_SNAPSHOT STALE %.1fh ago (>%gh), skip restore "
                              "to avoid retroactive trailing (T-20260928-002)" % (_age_h, PEAK_STALE_HOURS))
            except Exception:
                _pk_stale = True
            if not _pk_stale:
                for sc, sp in PEAK_SNAPSHOT.items():
                    qc = _to_qmt_code_any(sc)
                    if not qc:
                        continue
                    try:
                        pv = float(sp or 0.0)
                    except Exception:
                        continue
                    _g_peak_snap[qc] = pv
                    if qc in _g_positions and pv > float(_g_positions[qc].get("peak", 0.0) or 0.0):
                        _g_positions[qc]["peak"] = pv
    # 4) 当日 order 反查 remark=ALL_REMARKS → 仅已成/部成重建 risk_sold；全部委托计入尝试数
    orders = f_get(ACCOUNT_ID, "stock", "order")
    risk_orders = 0
    if orders:
        for o in orders:
            try:
                remark = str(getattr(o, "m_strRemark", "") or "")
                if not any(rk in remark for rk in ALL_REMARKS):
                    continue
                ocode = str(getattr(o, "m_strInstrumentID", "") or "")
                if not ocode:
                    continue
                ocode = _to_qmt_code_any(ocode)
                risk_orders += 1
                _ak = "%s|*" % ocode
                _g_risk_attempts[_ak] = int(_g_risk_attempts.get(_ak, 0) or 0) + 1
                # W30：受理/废单不得写 risk_sold；只有实际成交（部成/全成）才算已卖。
                odeal = int(getattr(o, "m_nDealVolume", 0) or 0)
                ost = int(getattr(o, "m_nOrderStatus", 0) or 0)
                if odeal > 0 or ost == 56:
                    _g_risk_sold.add(ocode)
            except Exception:
                continue
    if risk_orders > 0:
        _g_today_risk_count = risk_orders
        print("[P16G2I][INIT] 当日order反查 risk_sold=%d只 RSK水位=%d attempts=%d" % (
            len(_g_risk_sold), _g_today_risk_count, len(_g_risk_attempts)))


def init(C):
    """策略初始化（自闭环信号内产版）：预检 + 四步重建（position→白名单→峰值快照→当日order反查）
    + L3 信号账本载入（hold_dates/ENS互斥/资金池/快照新鲜度）。
    任一步异常 → 被动模式（不评估不下单，绝不「活跃+状态缺失」盲跑，2026-10-14 形态禁令）。"""
    global _g_last_cmd_seq, _g_today, _g_risk_sold, _g_today_risk_count, _g_slippage_alert_count, _g_passive
    global _g_hold_dates, _g_oppo_blocked, _g_signal_capital, _g_trade_dates
    try:
        C.set_account(ACCOUNT_ID)
    except Exception:
        pass
    _g_today = _today_str()
    # L3 信号账本（快照内嵌；account_id 戳校验在构建期生成时已完成 T-20260823-004）
    try:
        if str(ACCOUNT_STAMP) != ACCOUNT_ID:
            raise RuntimeError("快照账号戳 %s != 策略 %s" % (ACCOUNT_STAMP, ACCOUNT_ID))
        _g_hold_dates = dict(HOLD_DATES)
        _g_oppo_blocked = set(str(x) for x in OPPONENT_HOLDS)
        _g_signal_capital = float(CAPITAL_SNAP)
        # 快照新鲜度（对齐 T-20260928-002 语义：>14 自然日告警，但不阻断信号——
        # 估值特征陈旧化由误差量化结论接受，仓位保护不受影响）
        _snap_age_d = -1
        try:
            from datetime import datetime as _dtm
            _sd = _dtm.strptime(str(SNAPSHOT_DATE), "%Y%m%d")
            _snap_age_d = (_dtm.now() - _sd).days
        except Exception:
            _snap_age_d = -1
        print("[P16G2I][INIT] L3快照 date=%s age=%dd hold_dates=%d ens=%d capital=%.0f" % (
            SNAPSHOT_DATE, _snap_age_d, len(_g_hold_dates), len(_g_oppo_blocked), _g_signal_capital))
        if _snap_age_d >= 0 and _snap_age_d > 14:
            print("[P16G2I][INIT][WARN] 静态快照已 %d 天未刷新(>14)，估值特征陈旧——"
                  "请重新构建（gen_g2_signal_snapshots.py + build_p16_g2_selfcontained.py）后粘贴" % _snap_age_d)
    except Exception:
        _g_passive = True
        print("[P16G2I][INIT-SNAP-ERR] L3 信号账本载入失败，转被动: %s" % traceback.format_exc())
    # 近期交易日历（持有期计数）：取快照宇宙任一票近 400 根日线索引（一次）
    if _g_trade_dates is None:
        try:
            _any = next(iter(_snap_load().keys()))
            _d = C.get_market_data_ex(stock_code=[_any], period="1d", count=400,
                                       dividend_type="none")
            _df = (_d or {}).get(_any)
            if _df is not None and len(_df) > 10:
                _g_trade_dates = [str(x).replace("-", "")[:8] for x in _df.index]
        except Exception as e:
            print("[P16G2I][INIT][WARN] 交易日历取数失败(%s)，持有期回退自然日/4" % e)
    try:
        _rebuild_state(C)
    except Exception:
        _g_passive = True
        print("[P16G2I][INIT-REBUILD-ERR] 状态重建异常，转被动模式（不评估不下单），"
              "疑似沙箱/接口异常，请重启客户端并确认交易账号登录成功后重载策略: %s" % traceback.format_exc())
    print("[P16G2I][BUILD] BUILD_TAG=%s account=%s mode=自闭环信号内产(零文件) bridge=%s" % (
        BUILD_TAG, ACCOUNT_ID, BRIDGE_DIR))
    print("INIT BUILD_TAG=%s" % BUILD_TAG)
    # ★ 2026-11-10（T-20261110-001）口径自述行：产品名叫 selfcontained 不等于「信号+风控都在内置跑」。
    #   SIGNAL_ENABLED=False 时买卖信号不在内置产生；被动或无纳管持仓时内置风控也不评估。
    #   旁路报告/人工核对一律以本行 + HEART 的 signal= 字段为准，不得凭产品名推断口径。
    #   注意：上一行 mode= 字面量被 gen_ens_bridge_src.py 的同步清单钉住，不可改（改了 ENS 生成器会中止）。
    #   ★ 整段 try/except：这是纯诊断输出，绝不能成为 init 的承重点。SNAPSHOT_DATE 是 vendor
    #   注入常量，裸源码（单测 exec 不注入 vendor）下未定义；若让 NameError 冒出去，
    #   init 直接崩 = 策略根本不跑，比 passive 更糟（2026-11-10 T20 回归实测抓到）。
    try:
        _risk_eval = (not _g_passive) and len(_g_positions) > 0
        try:
            _snap_date_str = str(SNAPSHOT_DATE)
        except Exception:
            _snap_date_str = "未注入"
        print("[P16G2I][CALIBER] signal=%s risk_eval=%s passive=%s managed=%d whitelist=%d snapshot=%s capital=%.0f account=%s" % (
            "on" if SIGNAL_ENABLED else "off", "on" if _risk_eval else "off",
            _g_passive, len(_g_positions), len(_g_whitelist),
            _snap_date_str, _g_signal_capital, ACCOUNT_ID))
        # ★ 2026-11-27 池自证：把「这份产物领的是哪个池、多少钱」打进日志，
        #   排障不必再翻分配表猜（2026-11-26 只买 17,584 元的根因就是池被硬编码成 2 万）。
        try:
            _pool_str = str(CAPITAL_POOL)
        except Exception:
            _pool_str = "未注入"
        print("[P16G2I][POOL] key=%s capital=%.0f snap=%.0f account=%s" % (
            _pool_str, _g_signal_capital, float(CAPITAL_SNAP), ACCOUNT_ID))
        if not SIGNAL_ENABLED:
            print("[P16G2I][CALIBER][WARN] 内置信号未启用(SIGNAL_ENABLED=False)：本产物只做执行/风控壳，"
                  "买卖信号由外部管道产生，「全内置信号版」口径不成立（2026-10-22 拍板 F，"
                  "开启需先解决 F2/F5/F6 数据面并另行拍板）")
        if not _risk_eval:
            print("[P16G2I][CALIBER][WARN] 内置风控本轮不评估（passive=%s 纳管持仓=%d）："
                  "白名单为空或状态重建失败时 handlebar 在风控段之前就返回，"
                  "positions=0 只说明「本策略无纳管持仓」，绝不等于「账户空仓」" % (
                      _g_passive, len(_g_positions)))
    except Exception:
        print("[P16G2I][CALIBER-ERR] 口径自述行打印失败（不影响运行态）: %s" % traceback.format_exc())
    print("[P16G2I][INIT] date=%s passive=%s last_seq=%d pending=%d positions=%d risk_sold=%d whitelist=%d" % (
        _g_today, _g_passive, _g_last_cmd_seq, len(_g_pending), len(_g_positions), len(_g_risk_sold), len(_g_whitelist)))


# ============================================================
# [信号内产版 s4-5d] 信号引擎（QMT 内部产生，零文件零网络）
#   取数(get_market_data_ex front_ratio) -> 21 特征 -> B21 模型打分 ->
#   简化红线(prob>=0.60) -> TOP_N 动态等权 diff -> 既有订单执行链。
#   对齐外部 rebalance_g2.build_plan 语义（先卖后买 / 到期卖出 / 等权平衡）。
# ============================================================
def _snap_load():
    """构建快照字典（一次）：解 SNAP_BLOB -> 填 _g_snap / _g_st_codes。
    布局见 _g2_signal_snapshots.SNAP_BLOB（构建期生成）：
      keys(9B/票) + pe/pb/dv/adj(int32 定点) + ind(int16) + ST尾块(int32 n + n*9B)"""
    global _g_snap, _g_st_codes
    if _g_snap is not None:
        return _g_snap
    if np is None or pd is None:
        raise RuntimeError("numpy/pandas 不可用")
    import base64 as _b64
    import lzma as _lzma
    n = int(SNAP_N)
    raw = _lzma.decompress(_b64.b64decode("".join(SNAP_BLOB)))
    keys = [raw[i * CODE_LEN:(i + 1) * CODE_LEN].decode("ascii") for i in range(n)]
    off = n * CODE_LEN
    pe = np.frombuffer(raw[off:off + 4 * n], dtype=np.int32); off += 4 * n
    pb = np.frombuffer(raw[off:off + 4 * n], dtype=np.int32); off += 4 * n
    dv = np.frombuffer(raw[off:off + 4 * n], dtype=np.int32); off += 4 * n
    adj = np.frombuffer(raw[off:off + 4 * n], dtype=np.int32); off += 4 * n
    ind = np.frombuffer(raw[off:off + 2 * n], dtype=np.int16); off += 2 * n
    n_st = int(np.frombuffer(raw[off:off + 4], dtype=np.int32)[0]); off += 4
    _st = set()
    for i in range(n_st):
        _st.add(raw[off:off + CODE_LEN].decode("ascii")); off += CODE_LEN
    _g_st_codes = _st
    snap = {}
    for i in range(n):
        snap[keys[i]] = {
            "pe": (np.nan if int(pe[i]) == PE_NAN_Q else float(pe[i]) / PE_SCALE),
            "pb": (np.nan if int(pb[i]) == PB_NAN_Q else float(pb[i]) / PB_SCALE),
            "dv": (np.nan if int(dv[i]) == DV_NAN_Q else float(dv[i]) / DV_SCALE),
            "adj": float(adj[i]) / ADJ_SCALE,
            "ind": int(ind[i]),
        }
    _g_snap = snap
    return snap


def _snap_universe():
    """快照宇宙 code 集合（= 训练过滤帧，横截面特征参与行集）。"""
    return set(_snap_load().keys())


def _build_float_share_map(C):
    """float_share 快照 {code: 万股}（必修③：FloatVolume 单位=股 -> ÷1e4）。
    每次信号前构建（每日一次），逐票取最新流通股本；取不到的票记 0（NaN 处理）。"""
    global _g_fs_map
    fs = {}
    bad = 0
    for code in _snap_load().keys():
        try:
            d = C.get_instrument_detail(code)
            v = float((d or {}).get("FloatVolume", 0) or 0)
        except Exception:
            v = 0.0
        if v <= 0:
            bad += 1
            fs[code] = float("nan")   # 缺股本 -> NaN（circ_mv/换手全 NaN，模型按缺失走，非 0）
        else:
            fs[code] = v / 10000.0
    _g_fs_map = fs
    print("[P16G2I][SIG-FS] float_share 快照构建 %d 只（缺 %d）" % (len(fs), bad))
    return fs


class _SignalTimeout(Exception):
    """信号阶段超时/超预算（item 59 返工）：fail-safe 中止，禁止半截订单。"""

    def __init__(self, stage, reason, elapsed=0.0, remaining=0,
                 processed=None, total=None):
        Exception.__init__(self, "%s: %s" % (stage, reason))
        self.stage = stage
        self.reason = reason
        self.elapsed = elapsed
        self.remaining = remaining
        self.processed = processed
        self.total = total


def _signal_now_sec(C):
    """当前行情时间折算为当日秒数；QMT 行情时间优先，兜底本机时间，失败返回 None。"""
    try:
        qtime = C.get_current_time()
    except Exception:
        qtime = None
    if qtime is None:
        try:
            qtime = time.localtime()
        except Exception:
            return None
    try:
        if isinstance(qtime, str):
            return (int(qtime[0:2]) * 3600 + int(qtime[3:5]) * 60
                    + int(qtime[6:8] or 0))
        return (int(getattr(qtime, "tm_hour", 0) or 0) * 3600
                + int(getattr(qtime, "tm_min", 0) or 0) * 60
                + int(getattr(qtime, "tm_sec", 0) or 0))
    except Exception:
        return None


def _signal_deadline_sec():
    hm = SIGNAL_DEADLINE_HM
    return int(hm[0:2]) * 3600 + int(hm[3:5]) * 60


def _signal_overdue(C):
    """当前时间是否已过信号截止（秒级精度，严格 > SIGNAL_DEADLINE_HM）。

    ★ 2026-12-16（item 59 返工）：SIGNAL_DEADLINE_HM 以前只写进 handlebar 起跑闸门，
      信号计算阶段不生效；09:50 起跑后同步取数卡死，SIG-EXPIRED 的 elif 分支永远
      回不到，风控/心跳整段陪葬。现在阶段边界与每批之间都查截止。
    """
    now = _signal_now_sec(C)
    if now is None:
        return False
    return now > _signal_deadline_sec()


def _signal_stop_reason(C, t0):
    """整轮信号是否该中止：返回 (reason, elapsed)。reason=None 表示仍可继续。

    双闸：① QMT 行情时间已过 09:58 截止；② 本轮已用 >= SIGNAL_TOTAL_BUDGET_SEC。
    只在「批之间 / 阶段边界」调用——在飞的 get_market_data_ex 是 C++ 同步调用，不可中断。
    """
    elapsed = time.time() - t0
    if _signal_overdue(C):
        return "deadline", elapsed
    if elapsed >= SIGNAL_TOTAL_BUDGET_SEC:
        return "budget", elapsed
    return None, elapsed


def _signal_call_guard(C, stage, t0, remaining=0):
    """单次 QMT 行情调用之前留足最坏 ack 预算；不足即抛 _SignalTimeout。"""
    reason, elapsed = _signal_stop_reason(C, t0)
    if reason:
        raise _SignalTimeout(stage, reason, elapsed=elapsed, remaining=remaining)
    if _signal_safe_call_count(C, elapsed) < 1:
        raise _SignalTimeout(stage, "headroom", elapsed=elapsed, remaining=remaining)


def _signal_safe_call_count(C, elapsed):
    """本轮还能安全发起的最坏 10s/只行情调用数（总预算 420s 与 09:58 截止双约束）。

    get_market_data_ex 不可中断：发起一批最坏就要等 len(batch) × 10s。所以每批
    只数 = min(SIGNAL_BATCH, 剩余只数, 本函数返回值)；剩余预算或距 09:58 的余量
    不足 1 只的最坏调用时返回 0，调用方必须中止而不是再发起新批。
    QMT 行情时间读不到时只按总预算约束（无法计算距截止的秒数）。
    """
    room = SIGNAL_TOTAL_BUDGET_SEC - elapsed - SIGNAL_CALL_MARGIN_SEC
    now = _signal_now_sec(C)
    if now is not None:
        room = min(room, _signal_deadline_sec() - now - SIGNAL_CALL_MARGIN_SEC)
    if room <= 0:
        return 0
    return int(room // SIGNAL_ACK_TIMEOUT_SEC)


def _signal_abort(stage, reason, elapsed, remaining=0, processed=None, total=None):
    """信号超时/超预算中止（fail-safe）：标记当日完成，不提交任何订单、不做账本上报。

    中止后 _run_signal 立即返回，handlebar 恢复后续语句，下一轮（含当轮后续句柄）
    风控段继续评估。日志固定带 stage / 已用 / 剩余未算，取数中止额外写明已处理前 N 只。
    """
    global _g_signal_done, _g_signal_stage
    _g_signal_done = True
    _g_signal_stage = "aborted"
    if reason == "deadline":
        why = "已过信号截止(%s)" % SIGNAL_DEADLINE_HM
    elif reason == "budget":
        why = "超整轮总预算(%ds)" % int(SIGNAL_TOTAL_BUDGET_SEC)
    elif reason == "headroom":
        why = "剩余预算/距%s截止的时间不足以容纳下一次最坏行情调用(%.0fs/只)" % (
            SIGNAL_DEADLINE_HM, SIGNAL_ACK_TIMEOUT_SEC)
    elif reason == "slow":
        why = "单批耗时≥%.1fs，疑似撞墙/慢拒，停止继续取数" % SIGNAL_BATCH_SLOW_SEC
    else:
        why = str(reason or "")
    msg = ("[P16G2I][SIG-ABORT] stage=%s 已用 %.1fs 剩余 %d只未算 原因=%s" % (
        stage, elapsed, int(remaining or 0), why))
    if processed is not None and total is not None:
        msg += " 本轮只处理了前 %d/%d 只（降级放弃剩余票）" % (processed, total)
    msg += "；当日信号放弃：不提交任何半截订单、不做账本上报（风控段继续运行）"
    print(msg)


def _fetch_bars(C, codes, t0=None):
    """QMT 日线取数 -> bars dict {code: DataFrame(index=YYYYMMDD,
    columns=[close(adj_close), volume, amount, adj_factor, unadj_close])}。
    ★ 复权口径（探针 2026-10-17 实证）：front_ratio close × 快照 adj_latest
      与训练面板 hfq(close*adj_factor) 相对误差 max=3.6e-16（60 日全对齐）。
    ★ 单位：xtdata amount=元、volume=手（增量库实测与 astock vol 同）。
      astock amount 口径=千元 -> 传 amount_yuan=True 在 build_raw_columns ÷1000。
    ★ 2026-12-16（item 59 返工）：每批之前查「整轮总预算 + 09:58 截止」，超时抛
      _SignalTimeout 由 _run_signal 打 SIG-ABORT（不提交半截订单、不做账本上报）；
      每批必打一行 batch/耗时/ok/fail/剩余预算，替代原先每 5 批才一行的进度日志。
    """
    bars = {}
    codes = list(codes)
    if t0 is None:
        t0 = time.time()
    total = len(codes)
    i = 0
    batch_no = 0
    while i < total:
        reason, elapsed = _signal_stop_reason(C, t0)
        if reason:
            raise _SignalTimeout("fetch", reason, elapsed=elapsed,
                                 remaining=total - i, processed=i, total=total)
        safe_n = min(SIGNAL_BATCH, total - i, _signal_safe_call_count(C, elapsed))
        if safe_n <= 0:
            raise _SignalTimeout("fetch", "headroom", elapsed=elapsed,
                                 remaining=total - i, processed=i, total=total)
        batch_no += 1
        batch = codes[i:i + safe_n]
        bt0 = time.time()
        batch_ok = 0
        d = None
        # ★ 签名（QMT xtdata get_market_data_ex）: (field_list, stock_list, period, ...)
        #   field_list 在前！位置传参会错位 -> 必须用 stock_code= 关键字（2026-10-17 核对
        #   xtdata.py:392 签名 + qmt_builder.py:229 现役调用范式）。
        try:
            d = C.get_market_data_ex(stock_code=batch, period="1d",
                                      count=SIGNAL_MIN_BARS,
                                      dividend_type="front_ratio")
        except Exception:
            # 旧签名兜底（fields 第一参变体，ATR/黄氏529 部署为该形态）
            try:
                d = C.get_market_data_ex([], batch, period="1d",
                                         count=SIGNAL_MIN_BARS,
                                         dividend_type="front_ratio")
            except Exception as e:
                print("[P16G2I][SIG-MD-ERR] batch=%d %s" % (i, e))
                d = None
        if d:
            for code, df in d.items():
                if code not in batch:
                    continue
                try:
                    if df is None or len(df) < SIGNAL_MIN_BARS:
                        continue
                    idx = df.index
                    dates = [str(x).replace("-", "")[:8] for x in idx]
                    snap = _snap_load().get(code)
                    if not snap:
                        continue
                    adj_latest = snap["adj"]
                    px = df["close"].astype(float)
                    bars[code] = pd.DataFrame({
                        "close": px.values,                      # qfq*adj_latest = 训练 hfq
                        "adj_close": px.values,                  # 同上（模块 docstring 路径1）
                        "unadj": px.values / adj_latest if adj_latest else px.values,
                        "volume": df["volume"].astype(float).values,
                        "amount": df["amount"].astype(float).values,
                        "adj_factor": [adj_latest] * len(px),
                    }, index=pd.Index(dates, name="trade_date"))
                    batch_ok += 1
                except Exception:
                    continue
        batch_elapsed = time.time() - bt0
        budget_left = SIGNAL_TOTAL_BUDGET_SEC - (time.time() - t0)
        print("[P16G2I][SIG-MD] batch=%d 本批=%d只 耗时=%.1fs ok=%d fail=%d 剩余预算=%.1fs 进度=%d/%d" % (
            batch_no, len(batch), batch_elapsed, batch_ok,
            len(batch) - batch_ok, budget_left, i + len(batch), total))
        i += len(batch)
        if batch_elapsed >= SIGNAL_BATCH_SLOW_SEC and i < total:
            raise _SignalTimeout("fetch", "slow", elapsed=time.time() - t0,
                                 remaining=total - i, processed=i, total=total)
    print("[P16G2I][SIG-MD] 取数完成 ok=%d/%d" % (len(bars), total))
    return bars


def _compute_scores(C, trade_date, t0=None):
    """21 特征 + B21 打分，返回按 prob 降序的 [(code, prob), ...]（过滤帧行集）。
    bars 缓存到 _g_signal_bars（plan 阶段低开量比校验用）。"""
    global _g_signal_prob, _g_signal_bars
    snap = _snap_load()
    codes = sorted(snap.keys())
    fs = _g_fs_map if _g_fs_map is not None else _build_float_share_map(C)
    bars = _fetch_bars(C, codes, t0)
    _g_signal_bars = bars
    # 行业 map：IND_POOL + IND_ID 序号 -> {code: 行业名}
    ind_map = {}
    for i, code in enumerate(codes):
        idx = snap[code]["ind"]
        if idx >= 0 and idx < len(IND_POOL):
            ind_map[code] = IND_POOL[idx]
    # snap_map（估值，模块内 assemble 覆盖 pe/pb/dv）
    snap_map = dict((c, {"pe_ttm": v["pe"], "pb": v["pb"], "dv_ttm": v["dv"]})
                    for c, v in snap.items())
    # 白名单/ST（filter_universe）：enabled=过滤帧宇宙（H1 同口径）；ST 快照剔当日新 ST
    # ★ target_date 传 None（取全序列算滚动窗口）后自行取最新日：
    #   09:50 盘中当日 bar 可能尚未生成，写死 trade_date==today 会筛空 -> 信号失败；
    #   取 max(trade_date) 自适应（若当日 bar 已生成即为今日，否则 T-1）。
    st_codes = _g_st_codes or (_snap_load(), _g_st_codes)[1]
    out = build_from_qmt(
        bars, fs, ind_map, snap_map,
        target_codes=None, target_date=None,
        amount_yuan=True, volume_is_lot=True,
        enabled_codes=codes, st_codes=st_codes, align_universe=True)
    if out is None or len(out) == 0:
        raise RuntimeError("特征构建为空（行集过滤/取数失败）")
    out = out[out["trade_date"] == out["trade_date"].max()]
    if len(out) == 0:
        raise RuntimeError("最新交易日无行（取数日对齐失败）")
    X = out[[c for c in FEATURE_ORDER]].astype("float32").values
    prob = predict_proba(X)
    prob = [float(x) for x in prob]
    pairs = sorted(zip(out["ts_code"].values.tolist(), prob),
                   key=lambda t: t[1], reverse=True)
    _g_signal_prob = dict(pairs[:SIGNAL_SELECT_TOP * 4])
    top = pairs[:SIGNAL_SELECT_TOP]
    n_pass = len([p for p in top if p[1] >= SIGNAL_REDLINE_PROB])
    print("[P16G2I][SIG-SCORE] rows=%d 红线(>=%.2f)过 %d/%d 首 %.4f 末 %.4f" % (
        len(out), SIGNAL_REDLINE_PROB, n_pass, len(top),
        top[0][1] if top else 0.0, top[-1][1] if top else 0.0))
    return pairs


def _count_hold_days(since, today):
    """since(YYYYMMDD) 到 today 的交易日数（行情日历近似；无日历回退自然日/4）。
    对齐 rebalance_g2._count_trade_days（start 含、end 不含）。"""
    try:
        dates = _g_trade_dates or []
        if len(dates) > 10:
            a = b = None
            for d in dates:
                if a is None and d >= since:
                    a = d
                if d < today:
                    b = d
                elif d >= today:
                    break
            if a is not None:
                i0 = dates.index(a)
                i1 = len(dates)
                for j in range(i0, len(dates)):
                    if dates[j] >= today:
                        i1 = j
                        break
                return max(0, i1 - i0)
        import datetime as _dt
        d0 = _dt.datetime.strptime(str(since), "%Y%m%d").date()
        d1 = _dt.datetime.strptime(str(today), "%Y%m%d").date()
        return max(0, int((d1 - d0).days / 4))
    except Exception:
        return 0


def _g2_tier(C, t0=None):
    """大盘门控 T 档（复刻 rebalance_g2._calc_tier；数据源换 QMT 内部行情）。
    T=0 停买 / T=1 半仓 / T=2 满仓；取不到 fail-safe T=1 半仓。"""
    tier_err = "行情不足"
    for _sym in SIGNAL_HS300_SYMS:
        if t0 is not None:
            _signal_call_guard(C, "plan", t0, remaining=1)
        try:
            d = C.get_market_data_ex(stock_code=[_sym], period="1d",
                                     count=2, dividend_type="none")
            df = (d or {}).get(_sym)
            if df is None or len(df) < 2:
                raise RuntimeError("%s 行情不足" % _sym)
            last = float(df["close"].iloc[-1])
            prev = float(df["close"].iloc[-2])
            if prev <= 0:
                raise RuntimeError("%s 昨收非正" % _sym)
            pct = (last / prev - 1.0) * 100.0
            break
        except _SignalTimeout:
            raise
        except Exception as e:
            tier_err = str(e)
            pct = None
    if pct is None:
        print("[P16G2I][SIG-TIER] 沪深300 取数失败(%s)，fail-safe T=1 半仓" % tier_err)
        return 1, None
    if pct <= SIGNAL_TIER_STOP_PCT:
        return 0, pct
    if pct < SIGNAL_TIER_HALF_PCT:
        return 1, pct
    return 2, pct


def _plan_signal(C, date, pairs, t0=None):
    """换仓计划：订单序列由 p16_planning.plan_orders 产出（与回测 build_plan 同源），
    本函数只负责取账户/行情、门控与日志。返回 (orders, summary)。"""
    global _g_signal_capital
    snap = _snap_load()
    # 资金池 = L3 快照 + 当日 position 推算更新（持仓市值 + 期初快照基数口径见 §5.4）
    capital = _g_signal_capital or CAPITAL_SNAP
    # 账户 position（资金池/持仓真相）
    f_get = globals().get("get_trade_detail_data")
    if f_get is None:
        f_get = getattr(C, "get_trade_detail_data", None)
    if f_get is None:
        raise RuntimeError("无 get_trade_detail_data")
    positions = f_get(ACCOUNT_ID, "stock", "position") or []
    acct = {}
    for p in positions:
        code = str(getattr(p, "m_strInstrumentID", "") or "")
        if not code:
            continue
        if "." not in code:
            code = "%s.SH" % code if code.startswith("6") else "%s.SZ" % code
        vol = int(getattr(p, "m_nVolume", 0) or 0)
        can_use = int(getattr(p, "m_nCanUseVolume", 0) or 0)
        if vol <= 0:
            continue
        cost = 0.0
        for attr in ("m_dOpenPrice", "m_dCostPrice", "m_dPrice"):
            v = float(getattr(p, attr, 0) or 0)
            if v > 0:
                cost = v
                break
        acct[code] = {"vol": vol, "can_use": can_use, "cost": cost}
    # 价格源：tick 现价（兜底快照估值用 bars 近似价）
    ticks = {}
    try:
        ticks = C.get_full_tick(list(acct.keys())) or {}
    except Exception:
        ticks = {}

    def _price(code):
        t = ticks.get(code) or {}
        try:
            return float(t.get("lastPrice", 0) or 0)
        except Exception:
            return 0.0

    def _bar_px(code):
        """当日日线收盘（QMT 内部行情）；取不到返回 0。"""
        cached = (_g_signal_bars or {}).get(code)
        if cached is not None and len(cached):
            try:
                return float(cached["close"].iloc[-1])
            except Exception:
                pass
        if t0 is not None:
            _signal_call_guard(C, "plan", t0, remaining=1)
        try:
            d = C.get_market_data_ex(stock_code=[code], period="1d", count=1,
                                     dividend_type="front_ratio")
            df = (d or {}).get(code)
            return float(df["close"].iloc[-1]) if df is not None and len(df) else 0.0
        except _SignalTimeout:
            raise
        except Exception:
            return 0.0

    def _st_guard(code):
        """ST 风险警示：快照 ST 名单优先，其次 QMT 实时证券简称。"""
        try:
            if code in _g_st_codes:
                return True, None
            nm = C.get_stock_name(code) if hasattr(C, "get_stock_name") else ""
            if nm and "ST" in str(nm).upper():
                return True, None
        except Exception:
            pass
        return False, None

    def _vet_buy(code, px):
        """低开校验（复刻 position_filter.gap_guard，数据源=QMT tick）：
        open_pct<=-5% 跳过；-5%~-3% 需量比>=2.0 放行；缺数据 fail-open 放行。"""
        try:
            t = ticks.get(code) or {}
            _op = float(t.get("open", 0) or 0)
            _pre = float(t.get("lastClose", 0) or 0)
            if _op > 0 and _pre > 0:
                _opct = (_op / _pre - 1.0) * 100.0
                if _opct <= -5.0:
                    print("[P16G2I][SIG-BUY-SKIP] %s 极端低开%.1f%%" % (code, _opct))
                    return True, None
                if _opct <= -3.0:
                    _v0 = float(t.get("volume", 0) or 0)
                    _b = (_g_signal_bars or {}).get(code)
                    _avg5 = float(_b["volume"].tail(5).mean()) if _b is not None else 0.0
                    _vr = (_v0 / _avg5) if (_avg5 > 0 and _v0 > 0) else None
                    if not (_vr is not None and _vr >= 2.0):
                        print("[P16G2I][SIG-BUY-SKIP] %s 低开%.1f%%且量比不足跳过" % (code, _opct))
                        return True, None
        except Exception:
            pass
        return False, None

    hd = dict(_g_hold_dates)
    # 非本策略持票绝不碰（资金红线）：账本只取 持仓 ∩ hold_dates
    ledger = {c: acct[c] for c in acct if c in hd}
    g = {"tier": 2, "cand": 0}

    def _gate(kept, n_slots):
        tier, pct = _g2_tier(C, t0) if t0 is not None else _g2_tier(C)
        deploy = 0.0 if tier == 0 else (SIGNAL_HALF_DEPLOY_PCT if tier == 1 else SIGNAL_DEPLOY_PCT)
        g["tier"] = tier
        print("[P16G2I][SIG-TIER] hs300=%s tier=%d deploy=%.2f" % (
            ("%.2f%%" % pct) if pct is not None else "N/A", tier, deploy))
        return (tier != 0 and deploy > 0), deploy, n_slots

    def _candidates(kept, sold):
        # ★ 2026-11-25：acct 里**不在 hd 账本**的持仓（历史灰度残留）绝不能当新仓再买一份——
        #   它既不会被超配减仓（超配只看 kept），也不会随到期卖出，会凭空把仓位翻倍。
        orphan = set(acct.keys()) - set(hd.keys())
        if orphan:
            print("[P16G2I][SIG-ORPHAN] 账户有 %d 只非本策略持仓（不在 hold_dates），买入候选跳过: %s"
                  % (len(orphan), ",".join(sorted(orphan))))
        out = [p for p in pairs
               if p[1] >= SIGNAL_REDLINE_PROB
               and p[0] not in kept and p[0] not in sold
               and p[0] not in _g_oppo_blocked
               and p[0] not in orphan
               and p[0] in snap]
        g["cand"] = len(out[:SIGNAL_SELECT_TOP])
        return out[:SIGNAL_SELECT_TOP]

    def _topup_px(code):
        # 取价只用于「金额 -> 整手股数」换算：优先下单时刻 tick 最新价，缺失才退当日日线收盘。
        px = _price(code)
        return px if px > 0 else _bar_px(code)

    # ★ 2026-11-27 一次性补仓（诚哥拍板）：仅 ONE_SHOT_TOPUP_DATE~DEADLINE 窗口内生效，
    #   空串=关闭；窗口外一律不补，避免把一次性行为变成长期低吸（T-20261127-002）。
    _topup_on = bool(
        ONE_SHOT_TOPUP_DATE
        and str(ONE_SHOT_TOPUP_DATE) <= str(date)
        and str(date) <= str(ONE_SHOT_TOPUP_DEADLINE or "99991231"))

    res = plan_orders(
        date, ledger, hd,
        {"top_n": SIGNAL_TOP_N, "hold_days": SIGNAL_HOLD_DAYS, "min_vol": SIGNAL_MIN_VOL,
         "capital": capital, "deploy_pct": 0.0},
        {"st_guard": _st_guard,
         "sellable": lambda c: acct[c]["can_use"] or acct[c]["vol"],
         "price_hold": _price,
         "hold_days": lambda since: (_count_hold_days(since, date), True),
         "candidates": _candidates,
         "fetch_price": lambda c: (_bar_px(c) or _price(c)),
         "vet_buy": _vet_buy,
         "sellable_ow": lambda c: acct[c]["can_use"] or 0,
         "topup_price": _topup_px,
         "log": print},
        {"record_skips": False, "record_buys": False, "guard_nonpos_price": True,
         "missing_hold_date": "skip", "kept_from": "hold_dates",
         "lot_stage": "inline", "slot_mode": "success", "ow_boundary": "min",
         "record_ow_skip": False, "topup": _topup_on, "seq_base": _g_signal_seq,
         "slots_required": False, "gate_closed": "stop", "gate": _gate,
         "st_locked_reason": "", "locked_reason": "", "missing_reason": "",
         "st_reason": "ST强制卖出",
         "expiry_reason": "g2持有到期(满%d日)",
         "ow_reason": "动态等权超配减仓(目标%.0f)",
         "buy_reason": lambda b, i, tv: "g2内产信号 prob=%.4f" % b["meta"],
         "topup_reason": lambda b, tv: "一次性补仓至等权目标%.0f" % tv,
         "price_fail_log": lambda c: print("[P16G2I][SIG-BUY-SKIP] %s 取价失败" % c),
         "small_log": lambda c, px: print("[P16G2I][SIG-BUY-SKIP] %s 资金不足一手 @%.2f" % (c, px)),
         "topup_skip_price": lambda c: print("[P16G2I][TOPUP-SKIP] %s 取价失败" % c),
         "topup_skip_done": lambda c, cur, tgt: print(
             "[P16G2I][TOPUP-SKIP] %s 已达标 cur=%d tgt=%d" % (c, cur, tgt)),
         "topup_log": lambda d, n, tv, amt, cap, dep: print(
             "[P16G2I][TOPUP] date=%s 一次性补仓 %d 只 目标%.2f/只 预计金额%.0f 池=%.0f deploy=%.2f"
             % (d, n, tv, amt, cap, dep))})
    if res["stopped"]:
        return res["orders"], {"tier": g["tier"], "buys": 0, "sells": len(res["orders"])}
    return res["orders"], {"tier": g["tier"],
                           "buys": len([o for o in res["orders"] if o["action"] == "BUY"]),
                           "sells": len(res["orders"]),
                           "target_value": round(res["target_value"], 2),
                           "cand": g["cand"], "kept": len(res["kept"])}


def _rebuild_signal_watermark(C, date):
    """同日重启防重复：当日 order 反查 remark=ORDER_REMARK，
    按 sid(P16_<date>_<seq>) 重建 _g_signal_seq 水位与 _g_signal_bought。"""
    global _g_signal_seq, _g_signal_bought
    f_get = globals().get("get_trade_detail_data")
    if f_get is None:
        f_get = getattr(C, "get_trade_detail_data", None)
    if f_get is None:
        return
    try:
        orders = f_get(ACCOUNT_ID, "stock", "order") or []
    except Exception:
        return
    max_seq = 0
    for o in orders:
        try:
            uid = str(getattr(o, "m_strUserOrderId", "") or "")
            if not uid.startswith("P16_%s_" % date):
                continue
            tail = uid.split("_")[-1]
            max_seq = max(max_seq, int(tail) if tail.isdigit() else 0)
            ocode = str(getattr(o, "m_strInstrumentID", "") or "")
            if "." not in ocode:
                ocode = "%s.SH" % ocode if ocode.startswith("6") else "%s.SZ" % ocode
            opt = str(getattr(o, "m_strOptName", "") or "")
            if "买入" in opt:
                _g_signal_bought.add(ocode)
        except Exception:
            continue
    _g_signal_seq = max(_g_signal_seq, max_seq)
    if max_seq:
        print("[P16G2I][SIG-WATERMARK] 同日重启重建 signal_seq=%d bought=%d" % (
            max_seq, len(_g_signal_bought)))


def _run_signal(C, date):
    """信号入口（时间闸门内调用一次/日）。失败转被动并大声打印。

    ★ 2026-12-16（item 59 返工）双闸超时中止：每批之间（_fetch_bars）与阶段边界
      （start/rebuild/scores/plan）都查「整轮总预算 420s + 09:58 截止」。超时即 SIG-ABORT：
      当日信号放弃、不提交任何半截订单、不做账本上报；_run_signal 返回后 handlebar
      后续语句继续（风控段已在信号段之前先跑过一次，下一轮照常继续）。
    """
    global _g_signal_done, _g_signal_stage, _g_signal_seq, _g_hold_dates, _g_signal_capital, _g_whitelist
    if _g_signal_done:
        return
    if _g_passive:
        print("[P16G2I][SIG-SKIP] 被动模式，信号不执行")
        _g_signal_done = True
        return
    t0 = time.time()
    _g_signal_stage = "start"
    print("[P16G2I][SIG-START] date=%s snap=%s n=%d" % (
        date, SNAPSHOT_DATE, SNAP_N))

    def _stage_guard(stage, remaining=0, processed=None, total=None):
        reason, elapsed = _signal_stop_reason(C, t0)
        if reason:
            raise _SignalTimeout(stage, reason, elapsed=elapsed,
                                 remaining=remaining, processed=processed, total=total)

    try:
        _stage_guard("start", remaining=SNAP_N, processed=0, total=SNAP_N)
        _rebuild_signal_watermark(C, date)
        _stage_guard("rebuild", remaining=SNAP_N, processed=0, total=SNAP_N)
        _g_signal_stage = "scores"
        pairs = _compute_scores(C, date, t0)
        _stage_guard("scores")
        _g_signal_stage = "plan"
        orders, meta = _plan_signal(C, date, pairs, t0)
        _stage_guard("plan")
        _g_signal_stage = "execute"
        print("[P16G2I][SIG-PLAN] %s orders=%d" % (meta, len(orders)))
        for o in orders:
            if o["action"] == "BUY" and o["code"] in _g_signal_bought:
                print("[P16G2I][SIG-SKIP-DUP] %s 当日已买，跳过" % o["code"])
                continue
            sid = o.get("strategy_order_id", "")
            _execute_order(C, o, date)
            ok = sid in _g_pending or sid == ""
            if o["action"] == "BUY":
                if ok:
                    # 仅下单入 pending 才记账（防失败单污染已买集合/持有日）
                    _g_signal_bought.add(o["code"])
                    _g_hold_dates.setdefault(o["code"], date)
                    # 2026-11-25：当日新买必须立即入白名单，否则风控段看不到它
                    # （_check_risk_signals 只评估 白名单 ∩ 账户position）→ 当天零止损覆盖。
                    _g_whitelist.add(o["code"])
                    print("[P16G2I][SIG-WHITELIST] %s 已入风控白名单" % o["code"])
            else:
                # 到期/ST 全额卖出清持有日；等权超配减仓为部分卖（仍持有），不清
                if "超配减仓" not in o.get("reason", ""):
                    _g_hold_dates.pop(o["code"], None)
            _g_signal_seq += 1
        _g_signal_stage = "done"
        _g_signal_done = True
        print("[P16G2I][SIG-DONE] %d 单 耗时 %.1fs" % (len(orders), time.time() - t0))
        # 2026-11-25：信号日结束后上报**权威账本**（整档覆盖 hub 侧建仓日）。
        # 只靠成交回报回补的话账本只增不删，到期卖出后旧票次日仍算 kept → 仓位少配。
        try:
            _sync_ledger_report(date)
        except Exception:
            print("[P16G2I][LEDGER-SYNC-ERR] %s" % traceback.format_exc())
    except _SignalTimeout as e:
        _signal_abort(e.stage, e.reason, e.elapsed, remaining=e.remaining,
                      processed=e.processed, total=e.total)
    except Exception:
        _g_signal_done = True   # 失败也标完成（防同日反复重试放大风险）
        print("[P16G2I][SIG-ERR] 信号失败(阶段=%s)，当日信号终止（持仓风控不受影响）: %s" % (
            _g_signal_stage, traceback.format_exc()))


def _late_bind_whitelist(C):
    """被动模式下延迟绑定白名单（T-20261023-002）。

    场景：策略 09:00 init 时账户空仓、当日无委托 → 白名单空 → 进被动；
          09:50 外部 rebalance_g2.py 用 remark=p16_g2_new 买入 →
          若不做延迟绑定，内置风控永远 passive，新仓零止损覆盖（P0 同型）。

    做法（官方 §06「订单备注 + 交易日建立归属」）：每 30s 扫一次当日 order，
    凡 remark 命中 EXTERNAL_REMARK_BUY 的票并入白名单；一旦非空则重建持仓并解除被动。

    返回 True = 已成功绑定并解除被动（调用方应继续走正常 handlebar 流程）。
    """
    global _g_passive, _g_last_bind_try, _g_whitelist
    import time as _t
    now = _t.time()
    if now - _g_last_bind_try < 30.0:
        return False
    _g_last_bind_try = now
    f_get = globals().get("get_trade_detail_data")
    if f_get is None:
        f_get = getattr(C, "get_trade_detail_data", None)
    if f_get is None:
        return False
    added = []
    try:
        for o in (f_get(ACCOUNT_ID, "stock", "order") or []):
            try:
                if EXTERNAL_REMARK_BUY not in str(getattr(o, "m_strRemark", "") or ""):
                    continue
                c = _to_qmt_code_any(str(getattr(o, "m_strInstrumentID", "") or ""))
                if c and c not in _g_whitelist:
                    _g_whitelist.add(c)
                    added.append(c)
            except Exception:
                continue
    except Exception:
        return False
    if not added:
        return False
    print("[P16G2I][LATE-BIND] 被动模式下捕获外部买入 %d 只并入白名单: %s"
          % (len(added), ",".join(sorted(added))))
    # 重建持仓纳管集（复用 init 口径：白名单 ∩ 账户 position）
    managed = 0
    try:
        for p in (f_get(ACCOUNT_ID, "stock", "position") or []):
            code = _to_qmt_code_any(str(getattr(p, "m_strInstrumentID", "") or ""))
            if not code or code not in _g_whitelist:
                continue
            vol = int(getattr(p, "m_nVolume", 0) or 0)
            if vol <= 0:
                continue
            cost = 0.0
            for attr in ("m_dOpenPrice", "m_dCostPrice", "m_dPrice"):
                v = float(getattr(p, attr, 0) or 0)
                if v > 0:
                    cost = v
                    break
            _g_positions[code] = {"cost": cost, "vol": vol,
                                  "can_use": int(getattr(p, "m_nCanUseVolume", 0) or 0),
                                  "peak": cost}
            managed += 1
    except Exception as e:
        print("[P16G2I][LATE-BIND] 持仓重建异常，保持被动: %r" % (e,))
        return False
    if managed <= 0:
        print("[P16G2I][LATE-BIND] 白名单已扩充但账户暂无对应持仓（T+1 未成交），继续等待")
        return False
    _g_passive = False
    print("[P16G2I][LATE-BIND] 解除被动，纳管 %d 只: %s"
          % (managed, ",".join(sorted(_g_positions.keys()))))
    return True


def handlebar(C):
    """每分钟触发：pending→回报重试→风控→信号闸门→峰值→心跳。

    ★ 2026-12-16（item 59 返工）：_check_risk_signals 必须排在 _run_signal 之前
      （AGENTS §8 卖出风控优先级高于买入优化）。信号段在 handlebar 内同步执行，
      取数撞墙时无法中断在飞调用；只有把风控前移，才能保证每个 handlebar tick
      至少先评估一次止损/止盈/追盈，不被信号计算饿死。
    """
    global _g_last_cmd_seq, _g_today, _g_last_position_refresh, _g_last_asset_refresh, _g_slippage_alert_count
    global _g_counter_ready, _g_counter_probe_ts, _g_peak_posted_date, _g_peak_fail_noted
    global _g_day_fill_count, _g_today_fill_count
    # ★ 信号闸门段对 _g_signal_* 有赋值 -> 必须显式声明 global，
    #   否则 Python 判其为局部变量，读取处抛 UnboundLocalError（冒烟实测）。
    global _g_signal_done, _g_signal_stage, _g_signal_prob, _g_signal_bought, _g_signal_seq

    # 被动模式守卫（T-20261015-004）：IO 预检失败后不读指令/不下单/只写心跳，防沙箱下盲跑
    # ★ 2026-10-23（T-20261023-002）：被动模式下每 30s 尝试延迟绑定（外部买入票自动纳管）。
    #   绑定成功则解除被动、继续走正常风控流程；仍失败则只写心跳退出。
    if _g_passive:
        if _late_bind_whitelist(C):
            pass   # 已解除被动，继续往下执行
        else:
            try:
                _write_heartbeat(_g_today, _g_last_cmd_seq)
            except Exception:
                pass
            return

    # 日期切换重置
    today = _today_str()
    if today != _g_today:
        if _g_slippage_alert_count:
            print("[P16G2I][SLIPPAGE-DAY-SUMMARY] 前一交易日不利滑点/跳空超限 %d 次" % _g_slippage_alert_count)
        _g_today = today
        _g_last_cmd_seq = 0
        _g_last_position_refresh = 0.0
        _g_last_asset_refresh = 0.0
        _g_pending.clear()
        _g_risk_sold.clear()
        _g_slippage_alert_count = 0   # 告警计数按交易日重置（否则跨日累加，日终无法归因到具体某天）
        _g_signal_done = False        # 信号每日一次（新交易日重置）
        _g_signal_stage = ""
        _g_signal_prob.clear()
        _g_signal_bought.clear()      # 当日已买集合按日清零（防陈旧误跳过）
        _g_risk_attempts.clear()      # W30：风控尝试计数按交易日重置
        _g_counter_ready = True       # 柜台就绪状态按交易日重置
        _g_counter_probe_ts = 0.0
        _g_day_fill_count = 0     # W34
        _g_today_fill_count = 0
        _g_peak_posted_date = ""      # 当日峰值上报去重标志复位
        _g_peak_fail_noted.clear()    # 告警去重集合按日复位（_g_peak_pending 刻意不清：跨日保留做 T+1 补报）
        print("[P16G2I][NEW-DAY] date=%s pending清空 risk_sold清空 slippage_alert清零 signal复位" % today)

    # 交易时段判断：09:30-11:30 或 13:00-15:00
    try:
        qtime = C.get_current_time()
    except Exception:
        qtime = time.strftime("%H:%M:%S")
    hour_min = qtime[:5]
    in_session = ("09:30" <= hour_min <= "11:30") or ("13:00" <= hour_min <= "15:00")

    # ★ 2026-12-15（T-20261215-00X）：追盈峰值跨日恢复（hub 启动竞态修复）。
    #   放在非交易时段早退**之前**：hub 晚于客户端启动/网络抖动时节流重试，
    #   不阻塞、不转被动；恢复前峰值从当日 high/last 重锚（安全降级）。
    try:
        _peak_load_once(today)
    except Exception:
        print("[P16G2I][HANDLEBAR-ERR-PEAK-LOAD] %s" % traceback.format_exc())

    if not in_session:
        # 2026-09-01 教训：此分支必须 try/except 兜底——心跳写失败若不捕获会崩溃整个策略
        try:
            _write_heartbeat(_g_today, _g_last_cmd_seq)
        except Exception:
            print("[P16G2I][HANDLEBAR-ERR-HEART] %s" % traceback.format_exc())
        return

    # 1) pending 状态机（风控卖出委托的成交跟踪/超时重试/撤单重下）
    #    ★ 前移到信号段之前：信号取数卡死时 pending 跟踪/撤单重挂也不能被饿死。
    try:
        _check_pending_orders(C, _g_today)
    except Exception:
        print("[P16G2I][HANDLEBAR-ERR-PENDING] %s" % traceback.format_exc())

    # 1.5) 成交回报重试（hub 不可达时的补发，2026-11-25）
    try:
        _retry_reports()
    except Exception:
        print("[P16G2I][HANDLEBAR-ERR-REPORT] %s" % traceback.format_exc())

    # 2) 内置实时风控（止损/止盈/追盈，纯行情驱动）
    #    ★ 必须排在信号段之前（AGENTS §8「卖出风控优先级高于买入优化」）。信号内产
    #      是同步阻塞调用，排在风控之前会让取数卡顿直接停摆止损/止盈/追盈。
    try:
        _check_risk_signals(C, _g_today)
    except Exception:
        print("[P16G2I][HANDLEBAR-ERR-RISK] %s" % traceback.format_exc())

    # 3) 信号闸门（s4-5d 信号内产版）：09:50 触发一次（对齐原 G2 换仓时点），
    #    09:58 后未跑则当日放弃（防盘中误触发）。信号段自身 try/except 全隔离。
    # ★ 2026-10-22 拍板 F：SIGNAL_ENABLED=False → 整段跳过，信号由外部 Python 算 F1~F6
    # ★ 2026-12-16（item 59 返工）：内部超时/超预算由 _run_signal 自己打 SIG-ABORT 并
    #   返回（不抛异常），控制权回来后继续执行峰值保存/上报与心跳。
    if SIGNAL_ENABLED and (not _g_signal_done) and _g_signal_stage == "":
        if hour_min >= SIGNAL_HM and hour_min <= SIGNAL_DEADLINE_HM:
            try:
                _run_signal(C, _g_today)
            except Exception:
                print("[P16G2I][HANDLEBAR-ERR-SIG] %s" % traceback.format_exc())
                _g_signal_done = True
        elif hour_min > SIGNAL_DEADLINE_HM:
            _g_signal_done = True   # 过点放弃（当日不追补）
            print("[P16G2I][SIG-EXPIRED] 过信号时点(%s)且未执行，当日放弃" % SIGNAL_DEADLINE_HM)

    # 4) 追盈峰值上报（两版合并）：
    #    a. 盘中节流增量上报（origin 8f1476d，PEAK_SAVE_SEC=60s）——崩溃/重启也不丢盘中高点；
    #    b. 14:57 后收盘定版上报（本地 W30，同日去重 + 失败入 pending 做 T+1 补报）。
    #    两者都走 hub 幂等合并（只升不降），重复上报不会改写峰值。
    try:
        _peak_save_once(_g_today)
    except Exception:
        print("[P16G2I][HANDLEBAR-ERR-PEAK-SAVE] %s" % traceback.format_exc())
    if hour_min >= PEAK_POST_HM:
        try:
            _peak_report(_g_today)
        except Exception:
            print("[P16G2I][HANDLEBAR-ERR-PEAK] %s" % traceback.format_exc())

    # 5) print 心跳（含持仓/资产快照的 print 留痕；原文件快照链路已废止）
    try:
        _write_heartbeat(_g_today, _g_last_cmd_seq)
    except Exception:
        print("[P16G2I][HANDLEBAR-ERR-HEART] %s" % traceback.format_exc())


def exit(C):
    """日终摘要。"""
    pending_count = len(_g_pending)
    print("[P16G2I][EXIT] date=%s 委托=%d 成交=%d 放弃=%d 最终pending=%d" % (
        _g_today, _g_today_order_count, _g_today_fill_count,
        _g_today_abandon_count, pending_count))
    try:
        _peak_report(_g_today)
    except Exception:
        pass
    # 写心跳
    try:
        _write_heartbeat(_g_today, _g_last_cmd_seq)
    except Exception:
        pass
