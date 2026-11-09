# coding: utf-8
"""飞书推送统一策略层（T-20261109-002）：静默 / 当日限频 / 状态变化才推 / 白名单放行。

背景（2026-11-09 盘点）：飞书会话近 9 天 276 条，交易日日均 ~35 条。`lark_push.py`
是唯一汇聚点，但模块头明确写着「无内建去重（由调用方保证）」，而 30+ 调用方里只有
`qmt_nightly_retry.ps1` 有完整护栏 ⇒ 「成功/跳过/无问题」类消息与同一事件的多入口
重复推送长期刷屏，真 P0 告警被淹没（见 `results/飞书推送清单_20261109.md`）。

设计原则（按重要性排序）：
  1. **fail-open**：配置缺失/损坏、状态目录不可写、锁拿不到、任何未预期异常，
     一律放行。宁可多推一条，绝不因为策略 bug 吞掉真告警。
  2. **allow 优先**：C 组白名单 + 真 P0 关键词先判，命中立即放行，
     后续任何 mute / 限频规则都不得拦它。
  3. **静默视为成功**：被拦的消息不调 lark-cli、不写 `feishu_push_fail_*`，
     `send_text/send_card` 返回 True，避免调用方重试或再推一条"推送失败"告警。
  4. **可回滚**：env `LARK_PUSH_POLICY=off` 全放行 / `=dry` 只判定不静默；
     或落 `data/schedules/push_policy_off` 停机开关文件。
  5. **可审计**：每条被拦消息写 `push_policy_skipped_<date>.jsonl`，便于复核削减量。
  6. **残锁自动失效**：并发写状态用 `os.mkdir` 原子锁，60 秒龄期自动接管，
     拿不到锁直接放行（不阻塞、不吞消息）。

规则优先级：allow > mute(带 unless 例外) > change_only > daily_limit > default allow。
配置：`D:/QuantLab/config/feishu_push_policy.json`（入库，人工可评审）。

Python 3.6 兼容：不用 f-string / 海象 / 新式类型注解（本模块可能被 QMT 侧 import）。
"""
import hashlib
import io
import json
import os
import re
import sys
import time

_HERE = os.path.dirname(os.path.abspath(__file__))
_ROOT = os.path.dirname(os.path.dirname(_HERE))          # D:/QuantLab
DEFAULT_CONFIG = os.path.join(_ROOT, "config", "feishu_push_policy.json")
DEFAULT_STATE_DIR = os.path.join(_HERE, "data", "schedules")
OFF_FILE = "push_policy_off"
LOCK_DIR = "push_policy.lock"
LOCK_STALE_SEC = 60
GENERIC_TITLES = {"", "文本消息", "卡片消息", "自动化推送", "G2 通知", "卡片", "通知"}


def _first_line(text):
    for ln in (text or "").splitlines():
        s = ln.strip().lstrip("\ufeff").strip()
        if s:
            return s[:200]
    return ""


def subject_of(title, body, kind):
    """取判定用标题。

    - text：用**正文首行**。send_text 的 title 参数只是失败兜底标签（如 "G2 通知"），
      P22 的 CLI --title 也是标签，不能拿它判规则；真正的消息标题在正文第一行。
    - card：用 header.title（qmt_card.apply_src_tag 已打过 [QD] 源标记）。
    """
    first = _first_line(body)
    if kind == "text":
        return first or (title or "").strip()[:200]
    t = (title or "").strip()
    if t in GENERIC_TITLES:
        t = first
    return t


def _normalize(body):
    """change_only 用的内容指纹：只剥离每次都变的时间戳/日期，保留告警条数与文件日期
    （「WARN 3 项」→「WARN 6 项」、候选文件换日都算状态变化，必须能推出来）。"""
    s = body or ""
    s = re.sub(r"\d{4}-\d{2}-\d{2}[ T]\d{2}:\d{2}:\d{2}", " ", s)
    s = re.sub(r"\d{4}-\d{2}-\d{2}", " ", s)
    s = re.sub(r"\d{2}:\d{2}:\d{2}", " ", s)
    s = re.sub(r"\s+", " ", s).strip()
    return hashlib.sha1(s.encode("utf-8", "replace")).hexdigest()[:16]


def _match(rule, subject, body):
    try:
        rx = re.compile(rule.get("pattern") or "(?!x)x")
    except Exception:
        return False
    scope = rule.get("scope") or "subject"
    hay = subject if scope == "subject" else (subject + "\n" + (body or ""))
    return bool(rx.search(hay))


def _load_config(path):
    with io.open(path, "r", encoding="utf-8") as f:
        cfg = json.load(f)
    if not isinstance(cfg, dict):
        raise ValueError("config root is not dict")
    return cfg


def _state_path(state_dir, now):
    return os.path.join(state_dir, "push_policy_state_%s.json" % time.strftime("%Y%m%d", now))


def _hash_path(state_dir):
    """change_only 的内容指纹**跨天持久化**：同一条陈旧 WARN 不该因为换了日期
    就每天重推一次（B 组「状态变化才推」的原意）。当日计数仍按天重置。"""
    return os.path.join(state_dir, "push_policy_hashes.json")


def _audit_path(state_dir, now):
    return os.path.join(state_dir, "push_policy_skipped_%s.jsonl" % time.strftime("%Y%m%d", now))


def _acquire_lock(state_dir):
    """原子锁：写锁的人自己也查锁；残锁超过 60 秒自动接管。返回 (ok, release_fn)。"""
    p = os.path.join(state_dir, LOCK_DIR)
    for _ in range(20):
        try:
            os.mkdir(p)
            return True, lambda: _safe_rmdir(p)
        except OSError:
            try:
                if time.time() - os.stat(p).st_mtime > LOCK_STALE_SEC:
                    _safe_rmdir(p)
                    continue
            except OSError:
                continue
            time.sleep(0.05)
    return False, lambda: None


def _safe_rmdir(p):
    try:
        os.rmdir(p)
    except OSError:
        pass


def _read_state(path):
    try:
        with io.open(path, "r", encoding="utf-8") as f:
            d = json.load(f)
        if isinstance(d, dict):
            d.setdefault("counters", {})
            d.setdefault("hashes", {})
            return d
    except Exception:
        pass
    return {"counters": {}, "hashes": {}}


def _write_state(path, state, state_dir):
    if not os.path.isdir(state_dir):
        os.makedirs(state_dir)
    tmp = path + ".tmp.%d" % os.getpid()
    with io.open(tmp, "w", encoding="utf-8") as f:
        f.write(json.dumps(state, ensure_ascii=False))
        f.flush()
    os.replace(tmp, path)


def _audit(state_dir, now, subject, action, rule_id, kind):
    """被拦消息留痕（best-effort，失败绝不影响判定）。"""
    try:
        if not os.path.isdir(state_dir):
            os.makedirs(state_dir)
        rec = {"ts": time.strftime("%Y-%m-%d %H:%M:%S", now), "kind": kind,
               "action": action, "rule": rule_id, "subject": (subject or "")[:200]}
        with io.open(_audit_path(state_dir, now), "a", encoding="utf-8") as f:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")
    except Exception:
        pass


def _result(allow, action, rule_id="", reason=""):
    return {"allow": bool(allow), "action": action, "rule": rule_id, "reason": reason}


def decide(kind, title, body, config_path=None, state_dir=None, now=None, env=None):
    """判定一条消息是否允许推送。返回 dict：allow / action / rule / reason。

    kind: "text" | "card"；title: 卡片 header 标题或空；body: 全文纯文本。
    config_path / state_dir / now / env 供离线回归注入，生产路径下全部走默认值。
    本函数**永不抛异常**：任何错误都 fail-open 放行。
    """
    env = env if env is not None else os.environ
    now = now or time.localtime()
    state_dir = state_dir or DEFAULT_STATE_DIR
    cfg_path = config_path or DEFAULT_CONFIG
    subject = subject_of(title, body, kind)
    body = body or ""

    # ---- 停机开关 / 回滚（放最前，优先级高于配置本身）----
    mode = (env.get("LARK_PUSH_POLICY") or "").strip().lower()
    if mode == "off" or os.path.exists(os.path.join(state_dir, OFF_FILE)):
        return _result(True, "off", reason="kill switch / policy off")
    dry = (mode == "dry")

    # 状态目录（含锁目录的父）必须先存在，否则拿锁会 20 次空转然后 fail-open，
    # 表现为「策略从未生效但不报错」——这是最危险的静默失效形态。
    try:
        if not os.path.isdir(state_dir):
            os.makedirs(state_dir)
    except Exception as e:
        return _result(True, "fail_open", reason="state dir unusable: %r" % (e,))

    try:
        cfg = _load_config(cfg_path)
    except Exception as e:
        return _result(True, "fail_open", reason="config unreadable: %r" % (e,))
    if not cfg.get("enabled", True):
        return _result(True, "off", reason="config disabled")

    # ---- 1) allow：白名单 + 真 P0，命中立即放行 ----
    for r in cfg.get("allow") or []:
        if _match(r, subject, body):
            return _result(True, "allow", r.get("id", ""), "whitelist")

    # ---- 2~4 需要读写当日状态，先拿锁；拿不到就 fail-open ----
    locked, release = _acquire_lock(state_dir)
    if not locked:
        return _result(True, "fail_open", reason="state lock busy")
    try:
        spath = _state_path(state_dir, now)
        state = _read_state(spath)
        counters = state["counters"]
        # 指纹跨天：单独文件，避免「每天首条必推」
        hashes = _read_state(_hash_path(state_dir))["hashes"]

        # ---- 2) mute：A 组静默（unless 关键词命中则本条不静默）----
        for r in cfg.get("mute") or []:
            if not _match(r, subject, body):
                continue
            unless = r.get("unless") or []
            hay = subject + "\n" + body
            if any(str(k) in hay for k in unless):
                continue
            if dry:
                return _result(True, "dry_would_mute", r.get("id", ""), "dry mode")
            _audit(state_dir, now, subject, "mute", r.get("id", ""), kind)
            return _result(False, "mute", r.get("id", ""), "muted by policy")

        # ---- 3) change_only：B 组，内容指纹未变则静默 ----
        # 命中即返回：放行时**不再**继续跑 daily_limit，否则「状态变了终于允许推」
        # 会被随后的限频规则吞掉，形成永远推不出来的死角。
        for r in cfg.get("change_only") or []:
            if not _match(r, subject, body):
                continue
            rid = r.get("id", "")
            # V13/G2 数据健康共用一条规则，但指纹必须按主体分开，
            # 否则 V13 推完 G2 会被误判「未变化」而静默。
            key = rid
            if r.get("key_by_subject"):
                head = re.sub(r"[\d\[\]（）()·\s]", "", subject)[:24]
                key = rid + "|" + head
            fp = _normalize(body)
            if hashes.get(key) == fp:
                if dry:
                    return _result(True, "dry_would_skip", rid, "dry mode")
                _audit(state_dir, now, subject, "change_only_skip", rid, kind)
                return _result(False, "change_only_skip", rid, "unchanged since last push")
            hashes[key] = fp
            _write_state(_hash_path(state_dir), {"counters": {}, "hashes": hashes}, state_dir)
            return _result(True, "change_only_pass", rid, "state changed")

        # ---- 4) daily_limit：B 组，同一规则当日第 N+1 条起静默 ----
        for r in cfg.get("daily_limit") or []:
            if not _match(r, subject, body):
                continue
            rid = r.get("id", "")
            lim = int(r.get("limit") or 1)
            used = int(counters.get(rid) or 0)
            if used >= lim:
                if dry:
                    return _result(True, "dry_would_skip", rid, "dry mode")
                _audit(state_dir, now, subject, "daily_limit_skip", rid, kind)
                return _result(False, "daily_limit_skip", rid,
                               "daily limit %d reached" % lim)
            counters[rid] = used + 1
            _write_state(spath, state, state_dir)
            return _result(True, "daily_limit_pass", rid, "%d/%d" % (used + 1, lim))
    except Exception as e:
        return _result(True, "fail_open", reason="policy error: %r" % (e,))
    finally:
        release()

    action = cfg.get("default") or "allow"
    return _result(action != "mute", "default", reason="no rule matched")


def summarize(state_dir=None, now=None):
    """给人工复核用：返回当日被拦条数按规则分组的统计。"""
    state_dir = state_dir or DEFAULT_STATE_DIR
    now = now or time.localtime()
    p = _audit_path(state_dir, now)
    out = {}
    try:
        with io.open(p, "r", encoding="utf-8") as f:
            for ln in f:
                try:
                    d = json.loads(ln)
                    k = "%s/%s" % (d.get("action"), d.get("rule"))
                    out[k] = out.get(k, 0) + 1
                except Exception:
                    pass
    except Exception:
        pass
    return out


def _main():
    import argparse
    ap = argparse.ArgumentParser(description="飞书推送策略自检（只读，不发送）")
    ap.add_argument("--title", default="")
    ap.add_argument("--body", default="")
    ap.add_argument("--file", default=None, help="从 UTF-8 文件读正文")
    ap.add_argument("--kind", choices=["text", "card"], default="text")
    ap.add_argument("--dry", action="store_true", help="等同 env LARK_PUSH_POLICY=dry")
    ap.add_argument("--stats", action="store_true", help="打印当日被拦统计并退出")
    a = ap.parse_args()
    if a.stats:
        print(json.dumps(summarize(), ensure_ascii=False, indent=2))
        return 0
    body = a.body
    if a.file:
        body = io.open(a.file, "r", encoding="utf-8").read()
    env = dict(os.environ)
    if a.dry:
        env["LARK_PUSH_POLICY"] = "dry"
    d = decide(a.kind, a.title, body, env=env)
    print(json.dumps(d, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(_main())
