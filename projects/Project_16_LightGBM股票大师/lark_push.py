# coding: utf-8
"""飞书推送统一出口（Project_16 全部自动化任务共用）。

为什么要有这个模块（2026-09-28 审计结论）
--------------------------------------------
仓库里原本有 4 份各自实现的推送代码：qmt_bridge_client / qmt_bridge_client_ens /
qmt_monitor / qmt_card，各写一份 subprocess.run，导致同一个"消息发不全"问题
要在 4 个地方分别修、且修完还会漂移。本模块把发送语义收敛到唯一实现：

1. CLI 路径自动探测：调度提示词里曾硬编码 lark/1.0.4/bin/lark-cli.exe，
   而插件实际版本是 1.0.5 —— 路径不存在时模型只能"记录失败"，
   用户收到的是"任务跑了但没消息"。这里改为按候选列表探测，取第一个存在的。
2. 长文本分片：Windows 命令行有 32767 字符上限，整段报告塞进 --text 会被
   静默截断。切分必须可逆（"".join(chunks) == text），否则丢字。
3. 严格成功判定：只看 returncode==0 会把业务失败当成功（旧 qmt_monitor 就是
   这么写的）。统一要求 returncode==0 且 stdout 含 "ok": true。
4. 重试与失败可见：单片失败重试；任一片最终失败整体返回 False，并写
   data/schedules/feishu_push_fail_<date>.json，供事后审计。

安全性：本模块只做"发消息"，不下单、不改仓、不改数据文件。

2026-11-09（T-20261109-002）：入口接入 `push_policy.decide()` 统一策略层
（A 静默 / B 当日限频+状态变化 / C 白名单）。判定失败一律 fail-open。
"""
import glob
import hashlib
import json
import os
import re
import subprocess
import sys
import time
import uuid
from datetime import datetime, timezone
from urllib.parse import unquote, urlsplit

for _stream in ("stdout", "stderr"):
    try:
        getattr(sys, _stream).reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

# ============================================================
# CLI 路径探测
# ============================================================
_LARK_CLI_CANDIDATES = [
    r"C:\Users\Administrator\bin\lark-cli.exe",
    r"C:\Users\Administrator\.trae-cn\plugins\trae-remote-official\lark\1.0.5\bin\lark-cli.exe",
    r"C:\Users\Administrator\.trae-cn\plugins\trae-remote-official\lark\1.0.4\bin\lark-cli.exe",
]
_LARK_GLOB = r"C:\Users\Administrator\.trae-cn\plugins\trae-remote-official\lark\*\bin\lark-cli.exe"

_cli_cache = {}
_DEFAULT_SUBPROCESS_RUN = subprocess.run


def resolve_cli():
    """返回可用的 lark-cli 路径；找不到返回 ""。

    顺序：显式环境变量 LARK_CLI → 固定候选 → 通配 glob（覆盖未来版本升级）。
    缓存结果避免每条消息都做文件系统探测。
    """
    if "path" in _cli_cache:
        return _cli_cache["path"]
    path = ""
    env_cli = (os.environ.get("LARK_CLI") or "").strip()
    if env_cli and os.path.exists(env_cli):
        path = env_cli
    if not path:
        for c in _LARK_CLI_CANDIDATES:
            if os.path.exists(c):
                path = c
                break
    if not path:
        hits = sorted(glob.glob(_LARK_GLOB), reverse=True)
        if hits:
            path = hits[0]
    _cli_cache["path"] = path
    return path


def describe_cli():
    """自检用：返回 (路径, 是否存在, 候选来源说明)。"""
    env_cli = (os.environ.get("LARK_CLI") or "").strip()
    return resolve_cli(), bool(resolve_cli()), ("env:LARK_CLI" if env_cli else "probe")


# ============================================================
# 环境构造
# ============================================================
def build_env(as_ident="bot"):
    """构造 lark-cli 子进程环境。

    as_ident="user"：保留宿主注入的凭据。
    as_ident="bot" ：清理外部凭据与 Agent 上下文信号 + 关闭 strict-mode，
                     让 lark-cli 回退到 ~/.lark-cli/config.json 的 bot 凭据。
    按前缀整体清扫 OPENCLAW*/HERMES* —— 原逐项清单漏过 OPENCLAW_CLI，
    该变量在 Windows 计划任务 S4U 会话下为 "1"，曾导致全部推送
    返回 config/not_configured（T-20260923-004）。
    """
    env = dict(os.environ)
    if as_ident == "bot":
        env.pop("LARKSUITE_CLI_APP_ID", None)
        env.pop("LARKSUITE_CLI_USER_ACCESS_TOKEN", None)
        env["LARKSUITE_CLI_STRICT_MODE"] = "off"
        for _k in list(env.keys()):
            _u = _k.upper()
            if _u.startswith("OPENCLAW") or _u.startswith("HERMES") or _u == "LARK_CHANNEL":
                env.pop(_k, None)
    env["LARKSUITE_CLI_NO_UPDATE_NOTIFIER"] = "1"
    env["LARKSUITE_CLI_NO_SKILLS_NOTIFIER"] = "1"
    return env


def apply_src_tag(text):
    """来源标记（LARK_SRC_TAG 未设置时为 no-op，不改动文本）。"""
    tag = (os.environ.get("LARK_SRC_TAG") or "").strip()
    if tag and not text.startswith(tag):
        return tag + " " + text
    return text


# ============================================================
# 推送策略闸门（T-20261109-002）
# ============================================================
def _card_title(card):
    try:
        return (((card or {}).get("header") or {}).get("title") or {}).get("content") or ""
    except Exception:
        return ""


def _policy_gate(kind, title, body):
    """返回 (allow, decision)。**任何异常都 fail-open 放行**（宁可多推不吞真告警）。

    策略模块与配置都在仓库内；不可用时（例如被裁剪的运行环境）保持改造前行为。
    """
    try:
        try:
            import push_policy as _pp
        except ImportError:
            _here = os.path.dirname(os.path.abspath(__file__))
            if _here not in sys.path:
                sys.path.insert(0, _here)
            import push_policy as _pp
        d = _pp.decide(kind, title, body)
        return bool(d.get("allow", True)), d
    except Exception as e:
        print("[推送策略] 判定异常，fail-open 放行: %r" % (e,))
        return True, {"action": "fail_open"}


def _first_nonempty_line(text):
    for ln in (text or "").splitlines():
        s = ln.strip().lstrip("\ufeff").strip()
        if s:
            return s[:200]
    return ""


def _skip_log(kind, subject, decision):
    print("[推送策略] 静默 %s（%s/%s）: %s" % (
        kind, decision.get("action", ""), decision.get("rule", ""), (subject or "")[:90]))


# ============================================================
# 分片
# ============================================================
def chunk_text(text, limit):
    """按行切分长文本，每片不超过 limit 字符。

    硬约束: "".join(chunk_text(text, limit)) == text
    推送文本必须与抽取器 stdout 逐字一致，多一个或少一个字符都会让"消息完整性"
    无法事后校验，所以切分必须可逆。
    实现要点:
    - 用 find 切出"行内容 + 紧跟其后的换行符"，换行归属于本行，拼接可完整还原;
    - 末行若本来没有换行不会被凭空补上（早期 split("\\n") + "\\n" 会多出尾换行）;
    - 单行超长（无换行的长串）按字符硬切，避免死循环;
    - 空白分片也不丢弃，否则同样破坏可逆性。
    """
    if not text or not text.strip():
        return [text]
    if limit <= 0:
        return [text]
    pieces, i, n = [], 0, len(text)
    while i < n:
        j = text.find("\n", i)
        if j < 0:
            pieces.append(text[i:])
            break
        pieces.append(text[i:j + 1])
        i = j + 1
    chunks, cur, size = [], [], 0
    for p in pieces:
        if len(p) > limit:
            if cur:
                chunks.append("".join(cur))
                cur, size = [], 0
            while len(p) > limit:
                chunks.append(p[:limit])
                p = p[limit:]
            if p:
                cur, size = [p], len(p)
            continue
        if cur and size + len(p) > limit:
            chunks.append("".join(cur))
            cur, size = [p], len(p)
        else:
            cur.append(p)
            size += len(p)
    if cur:
        chunks.append("".join(cur))
    return chunks


def resolve_chunk_limit(chunk_limit=None, default=3500):
    """分片阈值：显式参数 > env LARK_CHUNK_LIMIT > default；传 0 关闭分片。"""
    if chunk_limit is None:
        try:
            chunk_limit = int(os.environ.get("LARK_CHUNK_LIMIT") or default)
        except ValueError:
            chunk_limit = default
    return chunk_limit


# ============================================================
# 失败兜底（失败必须可被发现）
# ============================================================
def _proj_dir():
    return os.path.dirname(os.path.abspath(__file__))


def record_failure(kind, title, reason, extra=None):
    """推送最终失败时写本地文件，确保"任务跑了但用户没收到消息"可事后审计。"""
    try:
        d = os.path.join(_proj_dir(), "data", "schedules")
        os.makedirs(d, exist_ok=True)
        path = os.path.join(d, "feishu_push_fail_%s.json" % time.strftime("%Y%m%d"))
        try:
            with open(path, encoding="utf-8") as f:
                data = json.load(f)
        except Exception:
            data = []
        if not isinstance(data, list):
            data = []
        rec = {"ts": time.strftime("%Y-%m-%d %H:%M:%S"), "kind": kind,
               "title": title, "reason": reason}
        if extra:
            rec["extra"] = extra
        data.append(rec)
        with open(path, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
        print("[推送] 失败已记入本地兜底: %s" % path)
    except Exception as e:
        print("[推送] !! 兜底文件写入失败: %r" % (e,))


# ============================================================
# 失败现场只读取证
# ============================================================
_DIAGNOSTICS_SCHEMA = "lark_push.diagnostics.v1"
_WATCHED_ENV_PREFIXES = ("LARK", "FEISHU", "OPENCLAW", "HERMES")
_WATCHED_ENV_NAMES = (
    "HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "NO_PROXY",
    "LARK_CLI", "LARK_CHANNEL", "LARK_PUSH_CHAT_ID", "LARK_CHUNK_LIMIT",
    "LARK_SRC_TAG", "FEISHU_OPEN_ID",
    "LARKSUITE_CLI_CONFIG_DIR", "LARKSUITE_CLI_APP_ID",
    "LARKSUITE_CLI_APP_SECRET", "LARKSUITE_CLI_BRAND",
    "LARKSUITE_CLI_PROFILE", "LARKSUITE_CLI_DEFAULT_AS",
    "LARKSUITE_CLI_TENANT_ACCESS_TOKEN",
    "LARKSUITE_CLI_TENANT_ACCESS_TOKEN_SOURCE",
    "LARKSUITE_CLI_USER_ACCESS_TOKEN", "LARKSUITE_CLI_STRICT_MODE",
    "LARKSUITE_CLI_AUTH_PROXY", "LARKSUITE_CLI_PROXY_ADDRESS",
    "LARKSUITE_CLI_PROXY_ENABLE", "LARKSUITE_CLI_CA_PATH",
    "LARKSUITE_CLI_LOG_DIR", "LARKSUITE_CLI_NO_UPDATE_NOTIFIER",
    "LARKSUITE_CLI_NO_SKILLS_NOTIFIER",
    "OPENCLAW_CLI", "HERMES_HOME", "HERMES_GIT_BASH_PATH",
)
_PROXY_ENV_NAMES = {"HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "NO_PROXY"}
_SENSITIVE_ENV_HINTS = (
    "SECRET", "TOKEN", "PASSWORD", "PASSWD", "PRIVATE_KEY", "API_KEY",
    "ACCESS_KEY", "AUTHORIZATION", "CREDENTIAL", "COOKIE",
)
_SENSITIVE_ENV_NON_SECRET_SUFFIXES = (
    "_SOURCE", "_ENABLE", "_PATH", "_DIR", "_MODE", "_BRAND", "_PROFILE",
    "_DEFAULT_AS", "_STATUS", "_TYPE", "_NAME",
)
_SENSITIVE_CONFIG_KEYS = (
    "appsecret", "clientsecret", "secret", "accesstoken",
    "tenantaccesstoken", "refreshtoken", "useraccesstoken",
    "authorization", "password", "passwd", "apikey", "privatekey",
)
_SECRET_FIELD_PATTERN = (
    r"(?:app[_-]?secret|appSecret|client[_-]?secret|clientSecret|"
    r"access[_-]?token|accessToken|tenant[_-]?access[_-]?token|"
    r"tenantAccessToken|refresh[_-]?token|refreshToken|"
    r"user[_-]?access[_-]?token|userAccessToken|authorization|"
    r"token|password|passwd|secret|api[_-]?key|private[_-]?key)"
)
_SECRET_FIELD_QUOTED_RE = re.compile(
    r'(?i)(["\']?' + _SECRET_FIELD_PATTERN +
    r'["\']?\s*[:=]\s*)([\'"])(.*?)(\2)')
_SECRET_FIELD_BARE_RE = re.compile(
    r'(?i)(["\']?' + _SECRET_FIELD_PATTERN +
    r'["\']?\s*[:=]\s*)(?![\'"]|\[REDACTED\])([^\'"\s,}\\\r\n\[{]+)')
_BEARER_RE = re.compile(r"(?i)\bBearer\s+[A-Za-z0-9._~+/=-]+")
_BASIC_AUTH_RE = re.compile(r"(?i)\bBasic\s+[A-Za-z0-9+/=]{8,}")
_AUTH_HEADER_RE = re.compile(
    r"(?im)^([ \t]*(?:proxy[ \t_-]*)?authorization[ \t]*[:=][ \t]*)(.+?)[ \t]*$")
_COOKIE_HEADER_RE = re.compile(
    r"(?im)^([ \t]*(?:set[ \t_-]*)?cookie[ \t]*[:=][ \t]*)(.+?)[ \t]*$")
_HTTP_STATUS_TEXT_RE = re.compile(
    r"(?i)\b(?:http(?:[ _-]+status(?:[ _-]+code)?)?|status[ _-]+code)"
    r"\s*[:=]\s*[\"']?([1-5]\d{2})\b")
_REQUEST_ID_TEXT_RE = re.compile(
    r"(?i)\b(?:x-request-id|request[ _-]?id|x-tt-logid|log[ _-]?id)"
    r"\s*[:=]\s*[\"']?([A-Za-z0-9][A-Za-z0-9._:/-]{3,255})")
_CODE_TEXT_RE = re.compile(
    r'(?i)["\']?(?:code|error_code|errorCode)["\']?\s*[:=]\s*'
    r'["\']?([A-Za-z0-9._:-]{1,64})')
_ERROR_TEXT_RE = re.compile(
    r'(?i)["\']?(?:error|error_type|errorType|subtype|category)["\']?'
    r'\s*[:=]\s*["\']?([A-Za-z0-9._:/-]{1,128})')


def _utc_now():
    return datetime.now(timezone.utc).isoformat(
        timespec="milliseconds").replace("+00:00", "Z")


def _elapsed_ms(start_ns):
    return round((time.monotonic_ns() - start_ns) / 1000000.0, 3)


def _is_watched_env_name(name):
    upper = (name or "").upper()
    return upper in _PROXY_ENV_NAMES or upper.startswith(_WATCHED_ENV_PREFIXES)


def _environment_presence(names):
    names = sorted(set(names or []))
    watched = set(_WATCHED_ENV_NAMES)
    for name in names:
        upper = name.upper()
        if upper in watched or upper.startswith(_WATCHED_ENV_PREFIXES):
            watched.add(upper)
    present_names = sorted(name for name in names if _is_watched_env_name(name))
    return {
        "present_names": present_names,
        "watched_presence": {
            name: any(name.upper() == got.upper() for got in present_names)
            for name in sorted(watched)
        },
    }


def _registry_environment_presence(winreg_module=None):
    """只返回用户级/机器级环境变量名，不把注册表值带出本函数。"""
    if winreg_module is None:
        if os.name != "nt":
            return {"available": False, "reason": "non-windows", "hives": {}}
        try:
            import winreg as winreg_module
        except Exception as exc:
            return {
                "available": False, "reason": "winreg-unavailable",
                "error_type": type(exc).__name__, "hives": {},
            }
    targets = (
        ("user", winreg_module.HKEY_CURRENT_USER, "Environment"),
        ("machine", winreg_module.HKEY_LOCAL_MACHINE,
         r"SYSTEM\CurrentControlSet\Control\Session Manager\Environment"),
    )
    hives = {}
    any_available = False
    for label, root, key_path in targets:
        names = []
        try:
            with winreg_module.OpenKey(
                    root, key_path, 0, winreg_module.KEY_READ) as key:
                index = 0
                while True:
                    try:
                        name, _value, _kind = winreg_module.EnumValue(key, index)
                    except OSError:
                        break
                    del _value, _kind
                    index += 1
                    if name:
                        names.append(name)
            hives[label] = dict(
                {"available": True}, **_environment_presence(names))
            any_available = True
        except Exception as exc:
            hives[label] = {
                "available": False, "error_type": type(exc).__name__,
                "present_names": [], "watched_presence": {},
            }
    return {"available": any_available, "hives": hives}


def _environment_snapshot(cli_env):
    """环境变量只记名称/存在性；任何值都不得进入返回值。"""
    return {
        "captured_at": _utc_now(),
        "host_process": _environment_presence(list(os.environ.keys())),
        "cli_env": _environment_presence(list((cli_env or {}).keys())),
        "registry": _registry_environment_presence(),
    }


def _is_sensitive_env_name(name):
    upper = (name or "").upper()
    if upper.endswith(_SENSITIVE_ENV_NON_SECRET_SUFFIXES):
        return False
    return any(hint in upper for hint in _SENSITIVE_ENV_HINTS)


def _proxy_credential_secrets(name, value):
    upper = (name or "").upper()
    if upper not in _PROXY_ENV_NAMES and not upper.endswith("_PROXY"):
        return set()
    text = value if isinstance(value, str) else ""
    if "://" not in text:
        return set()
    try:
        parsed = urlsplit(text)
    except Exception:
        return set()
    username = unquote(parsed.username or "")
    password = unquote(parsed.password or "")
    if not username and not password:
        return set()
    found = {text}
    authority = text.split("://", 1)[1].split("/", 1)[0]
    if "@" in authority:
        found.add(authority.rsplit("@", 1)[0])
    for part in (username, password):
        if part:
            found.add(part)
    return found


def _remember_secret_values(target, env):
    for name, value in (env or {}).items():
        if not isinstance(value, str) or not value:
            continue
        if _is_sensitive_env_name(name):
            target.add(value)
        else:
            target.update(_proxy_credential_secrets(name, value))
    return target


def _is_sensitive_config_key(key):
    normalized = re.sub(r"[^A-Za-z0-9]", "", str(key or "").lower())
    return (normalized in _SENSITIVE_CONFIG_KEYS
            or normalized.endswith(("secret", "token", "password", "passwd")))


def _redact_output(text, secret_values):
    original = "" if text is None else str(text)
    redacted = original
    for value in sorted(
            (value for value in secret_values if isinstance(value, str) and value),
            key=len, reverse=True):
        redacted = redacted.replace(value, "[REDACTED]")
    redacted = _BEARER_RE.sub("Bearer [REDACTED]", redacted)
    redacted = _BASIC_AUTH_RE.sub("Basic [REDACTED]", redacted)
    redacted = _AUTH_HEADER_RE.sub(
        lambda match: match.group(1) + "[REDACTED]", redacted)
    redacted = _COOKIE_HEADER_RE.sub(
        lambda match: match.group(1) + "[REDACTED]", redacted)
    redacted = _SECRET_FIELD_QUOTED_RE.sub(
        lambda match: match.group(1) + match.group(2) + "[REDACTED]" + match.group(4),
        redacted)
    redacted = _SECRET_FIELD_BARE_RE.sub(
        lambda match: match.group(1) + "[REDACTED]", redacted)
    return redacted, redacted != original


def _parse_json_documents(text):
    if not isinstance(text, str) or not text.strip():
        return []
    stripped = text.strip()
    candidates = [stripped]
    left, right = stripped.find("{"), stripped.rfind("}")
    if left >= 0 and right > left and not (left == 0 and right == len(stripped) - 1):
        candidates.append(stripped[left:right + 1])
    for line in stripped.splitlines()[:100]:
        line = line.strip()
        if line.startswith("{") and line.endswith("}") and line not in candidates:
            candidates.append(line)
    documents = []
    for candidate in candidates:
        try:
            value = json.loads(candidate)
        except Exception:
            continue
        if isinstance(value, (dict, list)):
            documents.append(value)
    return documents


def _walk_json(documents):
    count = 0
    for document in documents:
        stack = [("", "", document)]
        while stack and count < 10000:
            parent, key, value = stack.pop()
            count += 1
            yield parent, key, value
            if isinstance(value, dict):
                for child_key, child_value in reversed(list(value.items())):
                    stack.append((
                        re.sub(r"[^a-z0-9]", "", str(key).lower()),
                        re.sub(r"[^a-z0-9]", "", str(child_key).lower()),
                        child_value,
                    ))
            elif isinstance(value, list):
                for child_value in reversed(value):
                    stack.append((key, "", child_value))


def _http_status_value(value):
    if isinstance(value, bool):
        return None
    try:
        number = int(value)
    except (TypeError, ValueError):
        return None
    return number if 100 <= number <= 599 else None


def _transport_metadata(stdout, stderr, secret_values):
    result = {
        "oauth_http_status": None,
        "request_id": None,
        "trace_id": None,
        "error_code": None,
        "error_type": None,
        "error_category": None,
        "error_subtype": None,
    }
    documents = _parse_json_documents(stdout) + _parse_json_documents(stderr)
    for parent, key, value in _walk_json(documents):
        if not key or isinstance(value, (dict, list)):
            continue
        if key in ("httpstatus", "httpstatuscode", "status", "statuscode"):
            status = _http_status_value(value)
            if status is not None and result["oauth_http_status"] is None:
                result["oauth_http_status"] = status
        elif key in ("requestid", "xrequestid", "xttlogid", "logid"):
            if result["request_id"] is None:
                result["request_id"] = value
        elif key in ("traceid", "xtracetraceid"):
            if result["trace_id"] is None:
                result["trace_id"] = value
        elif key in ("code", "errorcode") and result["error_code"] is None:
            result["error_code"] = value
        elif key in ("subtype", "errorsubtype") and result["error_subtype"] is None:
            result["error_subtype"] = value
        elif key == "category" and result["error_category"] is None:
            result["error_category"] = value
        elif ((key in ("error", "errortype") or (parent == "error" and key == "type"))
              and not isinstance(value, (dict, list))
              and result["error_type"] is None):
            result["error_type"] = value

    combined = "\n".join(part for part in (stdout or "", stderr or "") if part)
    if result["oauth_http_status"] is None:
        match = _HTTP_STATUS_TEXT_RE.search(combined)
        if match:
            result["oauth_http_status"] = int(match.group(1))
    if result["request_id"] is None:
        match = _REQUEST_ID_TEXT_RE.search(combined)
        if match:
            result["request_id"] = match.group(1)
    if result["error_code"] is None:
        match = _CODE_TEXT_RE.search(combined)
        if match:
            result["error_code"] = match.group(1)
    if result["error_type"] is None:
        match = _ERROR_TEXT_RE.search(combined)
        if match:
            result["error_type"] = match.group(1)

    for key, value in list(result.items()):
        if value is None:
            continue
        if isinstance(value, str):
            redacted, _changed = _redact_output(value, secret_values)
            result[key] = redacted[:256]
        else:
            result[key] = value
    return result


def _resolve_config_dir(cli_env):
    raw = (cli_env or {}).get("LARKSUITE_CLI_CONFIG_DIR") or ""
    if raw.strip():
        path = os.path.expandvars(os.path.expanduser(raw.strip()))
        return os.path.abspath(path), "env:LARKSUITE_CLI_CONFIG_DIR"
    return os.path.abspath(os.path.join(os.path.expanduser("~"), ".lark-cli")), "default"


def _collect_strings(value):
    found = []
    stack = [value]
    while stack and len(found) < 200:
        current = stack.pop()
        if isinstance(current, str):
            if current:
                found.append(current)
        elif isinstance(current, dict):
            stack.extend(current.values())
        elif isinstance(current, list):
            stack.extend(current)
    return found


def _config_metadata_and_secrets(config_dir):
    metadata = {
        "file_present": False,
        "file_name": "config.json",
        "app_count": 0,
        "configured_app_ids": [],
        "configured_brands": [],
    }
    secrets = set()
    path = os.path.join(config_dir, "config.json")
    if not os.path.isfile(path):
        return metadata, secrets
    metadata["file_present"] = True
    try:
        with open(path, encoding="utf-8") as handle:
            data = json.load(handle)
    except Exception as exc:
        metadata["error_type"] = type(exc).__name__
        return metadata, secrets

    stack = [(False, data)]
    while stack and len(secrets) < 200:
        sensitive_parent, node = stack.pop()
        if isinstance(node, dict):
            for key, value in node.items():
                sensitive = sensitive_parent or _is_sensitive_config_key(key)
                if sensitive:
                    secrets.update(_collect_strings(value))
                else:
                    stack.append((False, value))
        elif isinstance(node, list):
            stack.extend((sensitive_parent, item) for item in node)
        elif sensitive_parent and isinstance(node, str) and node:
            secrets.add(node)

    apps = data.get("apps") if isinstance(data, dict) else None
    if not isinstance(apps, list):
        apps = []
    metadata["app_count"] = len(apps)
    app_ids, brands = [], []
    for app in apps[:50]:
        if not isinstance(app, dict):
            continue
        app_id = app.get("appId") or app.get("app_id")
        brand = app.get("brand")
        if isinstance(app_id, str) and app_id and app_id not in app_ids:
            app_ids.append(app_id[:200])
        if isinstance(brand, str) and brand and brand not in brands:
            brands.append(brand[:100])
    metadata["configured_app_ids"] = app_ids
    metadata["configured_brands"] = brands
    return metadata, secrets


def _windows_process_created_at(pid):
    try:
        import ctypes
        from ctypes import wintypes

        class FILETIME(ctypes.Structure):
            _fields_ = [
                ("dwLowDateTime", wintypes.DWORD),
                ("dwHighDateTime", wintypes.DWORD),
            ]

        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.OpenProcess.argtypes = [
            wintypes.DWORD, wintypes.BOOL, wintypes.DWORD,
        ]
        kernel32.OpenProcess.restype = wintypes.HANDLE
        kernel32.GetProcessTimes.argtypes = [
            wintypes.HANDLE, ctypes.POINTER(FILETIME), ctypes.POINTER(FILETIME),
            ctypes.POINTER(FILETIME), ctypes.POINTER(FILETIME),
        ]
        kernel32.GetProcessTimes.restype = wintypes.BOOL
        kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
        kernel32.CloseHandle.restype = wintypes.BOOL
        handle = kernel32.OpenProcess(0x1000, False, int(pid))
        if not handle:
            return None
        try:
            creation = FILETIME()
            exit_time = FILETIME()
            kernel_time = FILETIME()
            user_time = FILETIME()
            ok = kernel32.GetProcessTimes(
                handle, ctypes.byref(creation), ctypes.byref(exit_time),
                ctypes.byref(kernel_time), ctypes.byref(user_time))
            if not ok:
                return None
            ticks = (creation.dwHighDateTime << 32) | creation.dwLowDateTime
            if not ticks:
                return None
            unix_seconds = (ticks - 116444736000000000) / 10000000.0
            return datetime.fromtimestamp(
                unix_seconds, tz=timezone.utc).isoformat(
                    timespec="milliseconds").replace("+00:00", "Z")
        finally:
            kernel32.CloseHandle(handle)
    except Exception:
        return None


def _procfs_process_created_at(pid):
    try:
        with open("/proc/%d/stat" % int(pid), encoding="utf-8") as handle:
            stat = handle.read()
        fields = stat.rsplit(")", 1)[1].split()
        start_ticks = int(fields[19])
        boot_time = None
        with open("/proc/stat", encoding="utf-8") as handle:
            for line in handle:
                if line.startswith("btime "):
                    boot_time = int(line.split()[1])
                    break
        if boot_time is None:
            return None
        hz = float(os.sysconf("SC_CLK_TCK"))
        return datetime.fromtimestamp(
            boot_time + start_ticks / hz, tz=timezone.utc).isoformat(
                timespec="milliseconds").replace("+00:00", "Z")
    except Exception:
        return None


def _process_identity(pid):
    try:
        pid = int(pid)
    except (TypeError, ValueError):
        pid = None
    if not pid or pid <= 0:
        return {
            "pid": None, "created_at": None,
            "created_at_source": "unavailable",
        }
    if os.name == "nt":
        created, source = _windows_process_created_at(pid), "windows:GetProcessTimes"
    else:
        created, source = _procfs_process_created_at(pid), "procfs"
    if created is None:
        source = "unavailable"
    return {"pid": pid, "created_at": created, "created_at_source": source}


def _normalize_process_info(info):
    info = info if isinstance(info, dict) else {}
    if not info.get("pid"):
        return {
            "pid": None,
            "created_at": info.get("created_at"),
            "created_at_source": info.get("created_at_source") or "unavailable",
        }
    derived = _process_identity(info.get("pid"))
    return {
        "pid": derived.get("pid"),
        "created_at": info.get("created_at") or derived.get("created_at"),
        "created_at_source": (
            info.get("created_at_source") or derived.get("created_at_source")
            or "unavailable"),
    }


def _sanitize_diagnostic_tree(value, secret_values):
    if isinstance(value, str):
        redacted, _changed = _redact_output(value, secret_values)
        return redacted
    if isinstance(value, list):
        return [_sanitize_diagnostic_tree(item, secret_values) for item in value]
    if isinstance(value, dict):
        return {
            key: _sanitize_diagnostic_tree(item, secret_values)
            for key, item in value.items()
        }
    return value


def _run_cli_command(argv, env, timeout):
    """执行一次发送；返回 (CompletedProcess, 子进程身份)。"""
    if subprocess.run is not _DEFAULT_SUBPROCESS_RUN:
        # 兼容既有测试/宿主对 subprocess.run 的桩，避免桩失效后误发真实消息。
        result = subprocess.run(
            argv, capture_output=True, text=True, encoding="utf-8",
            timeout=timeout, env=env)
        return result, {
            "pid": None, "created_at": None,
            "created_at_source": "unavailable:subprocess-run-patched",
        }

    process = subprocess.Popen(
        argv, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
        encoding="utf-8", env=env)
    child = _process_identity(process.pid)
    try:
        stdout, stderr = process.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        try:
            process.kill()
        except Exception:
            pass
        try:
            stdout, stderr = process.communicate()
        except Exception:
            stdout, stderr = None, None
        timeout_error = subprocess.TimeoutExpired(
            argv, timeout, output=stdout, stderr=stderr)
        timeout_error.child_process = child
        raise timeout_error from None
    except Exception as exc:
        try:
            process.kill()
            process.communicate()
        except Exception:
            pass
        try:
            exc.child_process = child
        except Exception:
            pass
        raise
    return subprocess.CompletedProcess(
        process.args, process.returncode, stdout, stderr), child


def _run_diagnostic_command(argv, env, timeout=5):
    return subprocess.run(
        argv, capture_output=True, text=True, encoding="utf-8",
        errors="replace", timeout=timeout, env=env)


def _safe_diag_scalar(value, secret_values, limit=200):
    if value is None or isinstance(value, (dict, list)):
        return None
    if isinstance(value, bool):
        return value
    text, _changed = _redact_output(str(value), secret_values)
    text = text.strip()
    return text[:limit] if text else None


def _version_from_output(text, secret_values):
    cleaned, _changed = _redact_output(text or "", secret_values)
    match = re.search(r"\b\d+\.\d+\.\d+(?:[-+][A-Za-z0-9._-]+)?\b", cleaned)
    if match:
        return match.group(0)
    first = next((line.strip() for line in cleaned.splitlines() if line.strip()), "")
    return first[:120] or None


_KV_LINE_RE = re.compile(
    r"^\s*([A-Za-z][A-Za-z0-9_.-]*)\s*[:=]\s*(.*?)\s*$")
_WHOAMI_FIELD_MAP = {
    "appid": "app_id",
    "brand": "brand",
    "profile": "profile",
    "profilesource": "profile_source",
    "identity": "identity",
    "identitysource": "identity_source",
    "defaultas": "default_as",
    "available": "available",
    "tokenstatus": "token_status",
    "credentialsource": "credential_source",
    "tokensource": "token_source",
}
_AUTH_FIELD_MAP = {
    "status": "status",
    "available": "available",
    "verified": "verified",
    "source": "source",
    "identitysource": "identitySource",
    "credentialsource": "credentialSource",
    "tokensource": "tokenSource",
    "tokenstatus": "tokenStatus",
    "appid": "appId",
    "profile": "profile",
}


def _normalize_field_key(key):
    return re.sub(r"[^a-z0-9]", "", str(key or "").lower())


def _iter_json_scalars(value):
    stack = [value]
    seen = 0
    while stack and seen < 2000:
        node = stack.pop()
        seen += 1
        if isinstance(node, dict):
            for key, child in reversed(list(node.items())):
                if isinstance(child, (dict, list)):
                    stack.append(child)
                else:
                    yield key, child
        elif isinstance(node, list):
            stack.extend(reversed(node))
        else:
            yield "", node


def _structured_fields(text):
    docs = _parse_json_documents(text)
    if docs:
        fields = []
        for doc in docs:
            fields.extend(_iter_json_scalars(doc))
        return fields
    fields = []
    for line in (text or "").splitlines():
        match = _KV_LINE_RE.match(line)
        if match:
            fields.append((
                match.group(1),
                match.group(2).strip().strip("\"'"),
            ))
    return fields


def _safe_whoami_fields(text, secret_values):
    fields = {}
    for key, value in _structured_fields(text):
        target = _WHOAMI_FIELD_MAP.get(_normalize_field_key(key))
        if not target or target in fields:
            continue
        scalar = _safe_diag_scalar(value, secret_values)
        if scalar is not None:
            fields[target] = scalar
    return fields


def _find_auth_status_node(data, as_ident):
    if isinstance(data, dict):
        identities = data.get("identities")
        if isinstance(identities, dict):
            for key, value in identities.items():
                if (str(key).lower() == str(as_ident).lower()
                        and isinstance(value, dict)):
                    return value
        elif isinstance(identities, list):
            for item in identities:
                if not isinstance(item, dict):
                    continue
                identity = (item.get("identity") or item.get("as")
                            or item.get("type"))
                if str(identity or "").lower() == str(as_ident).lower():
                    return item
        return data
    return None


def _safe_auth_status(text, as_ident, secret_values):
    docs = _parse_json_documents(text)
    fields = {}
    if docs:
        status = _find_auth_status_node(docs[0], as_ident)
        if not isinstance(status, dict):
            return fields
        for key, value in status.items():
            target = _AUTH_FIELD_MAP.get(_normalize_field_key(key))
            if not target or target in fields:
                continue
            scalar = _safe_diag_scalar(value, secret_values)
            if scalar is not None:
                fields[target] = scalar
        return fields
    for key, value in _structured_fields(text):
        target = _AUTH_FIELD_MAP.get(_normalize_field_key(key))
        if not target or target in fields:
            continue
        scalar = _safe_diag_scalar(value, secret_values)
        if scalar is not None:
            fields[target] = scalar
    return fields


def _collect_cli_diagnostics(cli, cli_env, as_ident, config_dir, config_source,
                             config_metadata, secret_values):
    path = os.path.abspath(cli) if cli else ""
    result = {
        "path": path,
        "exists": bool(path and os.path.isfile(path)),
        "version": None,
        "sha256": None,
        "config_dir": config_dir,
        "config_dir_source": config_source,
        "app_id": None,
        "brand": None,
        "profile": None,
        "profile_source": None,
        "identity": None,
        "identity_source": None,
        "default_as": None,
        "available": None,
        "token_status": None,
        "credential_source": None,
        "credential_source_basis": None,
        "auth": {},
        "config_file": config_metadata,
        "read_only_probes": [],
    }
    if result["exists"]:
        try:
            digest = hashlib.sha256()
            with open(path, "rb") as handle:
                for block in iter(lambda: handle.read(1024 * 1024), b""):
                    digest.update(block)
            result["sha256"] = digest.hexdigest()
        except Exception as exc:
            result["sha256_error_type"] = type(exc).__name__

        probes = (
            ("version", ["--version"]),
            ("whoami", ["whoami", "--as", as_ident]),
            ("auth_status", ["auth", "status", "--json", "--verify"]),
        )
        for name, args in probes:
            probe = {"name": name, "returncode": None, "error_type": None}
            try:
                completed = _run_diagnostic_command([path] + args, cli_env, timeout=5)
                output = completed.stdout or ""
                error_output = completed.stderr or ""
                combined = "\n".join(
                    part for part in (output, error_output) if part)
                probe["returncode"] = completed.returncode
                if name == "version":
                    if completed.returncode == 0:
                        result["version"] = _version_from_output(
                            combined, secret_values)
                elif name == "whoami":
                    result.update(_safe_whoami_fields(
                        output or error_output, secret_values))
                else:
                    result["auth"] = _safe_auth_status(
                        output or error_output, as_ident, secret_values)
                if completed.returncode != 0:
                    meta = _transport_metadata(output, error_output, secret_values)
                    probe["request_id"] = meta.get("request_id")
                    probe["error_type"] = meta.get("error_type")
            except Exception as exc:
                probe["error_type"] = type(exc).__name__
            result["read_only_probes"].append(probe)

    configured_ids = config_metadata.get("configured_app_ids") or []
    configured_brands = config_metadata.get("configured_brands") or []
    if not result["app_id"] and len(configured_ids) == 1:
        result["app_id"] = configured_ids[0]
    if not result["brand"] and len(configured_brands) == 1:
        result["brand"] = configured_brands[0]

    env_source = None
    tenant_token = str(cli_env.get("LARKSUITE_CLI_TENANT_ACCESS_TOKEN") or "")
    tenant_source = str(
        cli_env.get("LARKSUITE_CLI_TENANT_ACCESS_TOKEN_SOURCE") or "")
    app_id_env = str(cli_env.get("LARKSUITE_CLI_APP_ID") or "")
    app_secret_env = str(cli_env.get("LARKSUITE_CLI_APP_SECRET") or "")
    if tenant_token.strip():
        env_source = "env:LARKSUITE_CLI_TENANT_ACCESS_TOKEN"
    elif tenant_source.strip():
        env_source = "env:LARKSUITE_CLI_TENANT_ACCESS_TOKEN_SOURCE"
    elif app_id_env.strip() or app_secret_env.strip():
        env_source = "env:app_credentials"
    explicit = result.get("credential_source") or result["auth"].get(
        "credentialSource") or result["auth"].get("tokenSource")
    if explicit:
        result["credential_source"] = _safe_diag_scalar(explicit, secret_values)
        result["credential_source_basis"] = "cli-reported"
    elif env_source:
        result["credential_source"] = env_source
        result["credential_source_basis"] = "environment-presence"
    elif result.get("profile") or result.get("app_id"):
        result["credential_source"] = "lark-cli-profile"
        result["credential_source_basis"] = "cli-resolution"
    elif config_metadata.get("file_present"):
        result["credential_source"] = "config-file"
        result["credential_source_basis"] = "config-file-presence"
    else:
        result["credential_source"] = "unknown"
        result["credential_source_basis"] = "none"
    return result


class _PushDiagnostics(object):
    """在一次推送调用内收集内存取证，仅最终失败时由调用方落盘。"""

    def __init__(self, kind, as_ident, cli_env):
        self.kind = kind
        self.as_ident = as_ident
        self.invocation_id = uuid.uuid4().hex
        self.started_at = _utc_now()
        self._start_ns = time.monotonic_ns()
        self._current_process = _process_identity(os.getpid())
        self._parent_process = _process_identity(os.getppid())
        self._config_dir, self._config_dir_source = _resolve_config_dir(cli_env)
        self._cli_env = dict(cli_env or {})
        self._config_metadata = None
        self._config_secrets = set()
        self._environment_before = _environment_snapshot(cli_env)
        self._secrets = set()
        _remember_secret_values(self._secrets, os.environ)
        _remember_secret_values(self._secrets, cli_env)
        self._attempts = []

    def _load_config_secrets(self):
        if self._config_metadata is None:
            self._config_metadata, secrets = _config_metadata_and_secrets(
                self._config_dir)
            self._config_secrets = set(secrets)
        return self._config_metadata, self._config_secrets

    def redact_text(self, text):
        self._cli_env = dict(self._cli_env or {})
        secret_values = set(self._secrets)
        _remember_secret_values(secret_values, os.environ)
        _remember_secret_values(secret_values, self._cli_env)
        _config_metadata, config_secrets = self._load_config_secrets()
        secret_values.update(config_secrets)
        redacted, _changed = _redact_output(text, secret_values)
        return redacted

    def start_attempt(self, cli_env, chunk_index=None, chunk_total=None,
                      retry_index=0):
        self._cli_env = dict(cli_env or {})
        _remember_secret_values(self._secrets, os.environ)
        _remember_secret_values(self._secrets, cli_env)
        environment_before = _environment_snapshot(cli_env)
        return {
            "environment_before": environment_before,
            "started_at": _utc_now(),
            "start_ns": time.monotonic_ns(),
            "chunk_index": chunk_index,
            "chunk_total": chunk_total,
            "retry_index": retry_index,
        }

    def finish_attempt(self, context, cli_env, result=None, exception=None,
                       child_process=None):
        finished_at = _utc_now()
        duration_ms = _elapsed_ms(context["start_ns"])
        environment_after = _environment_snapshot(cli_env)
        self._cli_env = dict(cli_env or {})
        _remember_secret_values(self._secrets, os.environ)
        _remember_secret_values(self._secrets, cli_env)
        raw_stdout, raw_stderr, returncode = "", "", None
        exception_type, raw_exception = None, None
        if result is not None:
            raw_stdout = "" if result.stdout is None else str(result.stdout)
            raw_stderr = "" if result.stderr is None else str(result.stderr)
            returncode = result.returncode
        if exception is not None:
            exception_type = type(exception).__name__
            raw_exception = str(exception)
            partial_stdout = (
                getattr(exception, "output", None)
                or getattr(exception, "stdout", None) or "")
            partial_stderr = getattr(exception, "stderr", None) or ""
            raw_stdout = (partial_stdout.decode("utf-8", "replace")
                          if isinstance(partial_stdout, bytes) else str(partial_stdout))
            raw_stderr = (partial_stderr.decode("utf-8", "replace")
                          if isinstance(partial_stderr, bytes) else str(partial_stderr))
            if child_process is None:
                child_process = getattr(exception, "child_process", None)
        success = (
            result is not None and result.returncode == 0
            and '"ok": true' in raw_stdout)
        self._attempts.append({
            "attempt": len(self._attempts) + 1,
            "started_at": context["started_at"],
            "finished_at": finished_at,
            "duration_ms": duration_ms,
            "chunk_index": context["chunk_index"],
            "chunk_total": context["chunk_total"],
            "retry_index": context["retry_index"],
            "returncode": returncode,
            "success": success,
            "process": _normalize_process_info(child_process),
            "environment_before": context["environment_before"],
            "environment_after": environment_after,
            "_raw_stdout": raw_stdout,
            "_raw_stderr": raw_stderr,
            "_exception_type": exception_type,
            "_raw_exception": raw_exception,
        })

    def _serialize_attempt(self, item, secret_values):
        stdout, stdout_redacted = _redact_output(item["_raw_stdout"], secret_values)
        stderr, stderr_redacted = _redact_output(item["_raw_stderr"], secret_values)
        metadata = _transport_metadata(item["_raw_stdout"], item["_raw_stderr"],
                                       secret_values)
        record = {
            key: value for key, value in item.items() if not key.startswith("_")
        }
        record.update({
            "stdout": stdout,
            "stderr": stderr,
            "stdout_chars": len(item["_raw_stdout"]),
            "stderr_chars": len(item["_raw_stderr"]),
            "output_redacted": bool(stdout_redacted or stderr_redacted),
        })
        record.update(metadata)
        if item.get("_exception_type"):
            exception_message, changed = _redact_output(
                item.get("_raw_exception") or "", secret_values)
            record["exception"] = {
                "type": item["_exception_type"],
                "message": exception_message,
            }
            record["output_redacted"] = bool(record["output_redacted"] or changed)
        else:
            record["exception"] = None
        return record

    def finalize(self, cli, cli_env):
        finished_at = _utc_now()
        cli_env = cli_env or {}
        environment_after = _environment_snapshot(cli_env)
        secret_values = set(self._secrets)
        _remember_secret_values(secret_values, os.environ)
        _remember_secret_values(secret_values, cli_env)
        config_metadata, config_secrets = self._load_config_secrets()
        secret_values.update(config_secrets)
        cli_record = _collect_cli_diagnostics(
            cli, cli_env, self.as_ident, self._config_dir,
            self._config_dir_source, config_metadata, secret_values)
        attempts = [
            self._serialize_attempt(item, secret_values)
            for item in self._attempts
        ]
        children = [{
            "attempt": item["attempt"],
            "chunk_index": item.get("chunk_index"),
            "retry_index": item.get("retry_index"),
            "process": item["process"],
        } for item in attempts]
        record = {
            "schema": _DIAGNOSTICS_SCHEMA,
            "kind": self.kind,
            "as_ident": self.as_ident,
            "started_at": self.started_at,
            "finished_at": finished_at,
            "duration_ms": _elapsed_ms(self._start_ns),
            "run_instance": {
                "invocation_id": self.invocation_id,
                "pid": self._current_process.get("pid"),
                "process_created_at": self._current_process.get("created_at"),
                "started_at": self.started_at,
                "finished_at": finished_at,
            },
            "process_timeline": {
                "current": self._current_process,
                "parent": self._parent_process,
                "children": children,
            },
            "environment": {
                "before": self._environment_before,
                "after": environment_after,
            },
            "cli": cli_record,
            "attempts": attempts,
        }
        return _sanitize_diagnostic_tree(record, secret_values)


def _safe_finalize_diagnostics(diagnostics, cli, cli_env):
    try:
        return diagnostics.finalize(cli, cli_env)
    except Exception as exc:
        return {
            "schema": _DIAGNOSTICS_SCHEMA,
            "collection_error_type": type(exc).__name__,
        }


def _logged_cli_attempt(diagnostics, argv, cli_env, timeout,
                        chunk_index=None, chunk_total=None, retry_index=0):
    context = diagnostics.start_attempt(
        cli_env, chunk_index=chunk_index, chunk_total=chunk_total,
        retry_index=retry_index)
    try:
        result, child_process = _run_cli_command(argv, cli_env, timeout)
    except Exception as exc:
        diagnostics.finish_attempt(
            context, cli_env, exception=exc)
        return None, "异常: %s" % diagnostics.redact_text(str(exc)), False
    diagnostics.finish_attempt(
        context, cli_env, result=result, child_process=child_process)
    stdout = result.stdout or ""
    detail = diagnostics.redact_text(
        result.stdout or result.stderr or "").strip()[:160]
    ok = result.returncode == 0 and '"ok": true' in stdout
    if not ok and result.returncode != 0:
        detail = "rc=%d %s" % (result.returncode, detail)
    return result, detail, ok


# ============================================================
# 文本发送
# ============================================================
def _resolve_target(target=None, uid=None, chat_id=None):
    """解析推送目标并校验"实际值"非空，返回 (target, err)。

    为什么不只查参数名：
    ["--chat-id", ""] 里含 "--chat-id" 这个参数名，若只查名字就会通过，
    空 ID 被送进 lark-cli 才报错，真实原因（未配置目标）被 CLI 报文掩盖。
    调用方（qmt_monitor / qmt_card）恰好会构造出这种空值 target。
    """
    if target:
        # 调用方显式传了 target：仍要验证其值，否则空 ID 会被漏放行
        vals = {}
        tl = list(target)
        for i, t in enumerate(tl):
            if t in ("--chat-id", "--user-id") and i + 1 < len(tl):
                vals[t] = (tl[i + 1] or "").strip()
        for flag in ("--chat-id", "--user-id"):
            if vals.get(flag):
                return [flag, vals[flag]], ""
        return [], "target 中 chat_id/user_id 均为空"

    uid = uid or os.environ.get("FEISHU_OPEN_ID", "")
    chat_id = chat_id if chat_id is not None else os.environ.get("LARK_PUSH_CHAT_ID", "")
    if chat_id:
        return ["--chat-id", chat_id], ""
    if uid:
        return ["--user-id", uid], ""
    return [], "no target (neither chat_id nor user_id)"


def send_text(text, target=None, as_ident="bot", uid=None, chat_id=None,
              chunk_limit=None, retries=1, title="文本消息", policy_checked=False):
    """发送文本消息，返回 True/False（必须严格判定，调用方据此决定任务成败）。

    成功判定：returncode == 0 且 stdout 含 '"ok": true'。
    仅看退出码不够 —— lark-cli 在业务失败时可能仍以 0 退出。

    2026-11-09：入口先过 push_policy。被策略静默时返回 True（视为已处理），
    不写失败兜底、不触发调用方的"推送失败"告警或重试 —— 静默不是失败。
    """
    if not policy_checked:
        _allow, _d = _policy_gate("text", "", text)
        if not _allow:
            _skip_log("text", _first_nonempty_line(text), _d)
            return True
    cli = resolve_cli()
    cli_env = build_env(as_ident)
    diagnostics = _PushDiagnostics("text", as_ident, cli_env)
    if not cli:
        print("[推送] !! 未找到 lark-cli，跳过（不是静默丢弃：调用方会收到 False）")
        record_failure("text", title, "lark-cli not found", {
            "diagnostics": _safe_finalize_diagnostics(
                diagnostics, cli, cli_env),
        })
        return False
    target, terr = _resolve_target(target, uid, chat_id)
    if terr:
        record_failure("text", title, terr, {
            "diagnostics": _safe_finalize_diagnostics(
                diagnostics, cli, cli_env),
        })
        print("[推送] !! 未配置推送目标，跳过：%s" % terr)
        return False

    text = apply_src_tag(text)
    limit = resolve_chunk_limit(chunk_limit)
    # 片头【第 i/n 部分】与正文共用预算，否则实际发给 CLI 的文本会超出 limit
    head_budget = 24 if limit > 120 else 0
    body_limit = limit - head_budget
    parts = chunk_text(text, body_limit) if limit and len(text) > limit else [text]

    def _send(t, chunk_index=1, chunk_total=1):
        detail = ""
        for k in range(max(1, retries + 1)):
            argv = (
                [cli, "im", "+messages-send"] + list(target) +
                ["--msg-type", "text", "--text", t, "--as", as_ident])
            _result, detail, ok = _logged_cli_attempt(
                diagnostics, argv, cli_env, 15,
                chunk_index=chunk_index, chunk_total=chunk_total,
                retry_index=k)
            if ok:
                return True, detail
            if k < max(0, retries):
                time.sleep(1.5)
        return False, detail

    if len(parts) == 1:
        ok, detail = _send(parts[0])
        print("[推送] 文本%s(%d字): %s" % ("成功" if ok else "失败", len(text), detail))
        if not ok:
            record_failure("text", title, detail, {
                "chars": len(text),
                "diagnostics": _safe_finalize_diagnostics(
                    diagnostics, cli, cli_env),
            })
        return ok

    total = len(parts)
    results = []
    for i, part in enumerate(parts, 1):
        ok, detail = _send(
            "【第 %d/%d 部分】\n%s" % (i, total, part),
            chunk_index=i, chunk_total=total)
        results.append(ok)
        print("[推送] 第%d/%d片%s: %s" % (i, total, "成功" if ok else "失败", detail))
    all_ok = all(results)
    if not all_ok:
        bad = ",".join(str(i + 1) for i, x in enumerate(results) if not x)
        print("[推送] !! 分片投递不完整，失败片: %s（共%d片），消息可能残缺" % (bad, total))
        record_failure("text", title, "partial chunk failure",
                       {"failed_chunks": bad, "total_chunks": total,
                        "chars": len(text),
                        "diagnostics": _safe_finalize_diagnostics(
                            diagnostics, cli, cli_env)})
    return all_ok


# ============================================================
# 卡片发送
# ============================================================
CARD_CONTENT_LIMIT = 28000  # 飞书 interactive content 实际上限，留余量


def send_card(card, target=None, as_ident="bot", uid=None, chat_id=None,
              retries=1, title="卡片消息"):
    """发送 Card 2.0 交互卡片，返回 True/False。

    与文本出口的关键差异：卡片是一个不可分割的 JSON 载荷，**不能分片**
    （切成两半的 JSON 飞书会直接拒收）。所以这里的"完整性"保护是：
    超限时降级为纯文本分片发送，而不是截断 payload 或静默丢弃。

    2026-11-09：入口先过 push_policy（subject = header.title.content 已含 [QD] 标记，
    body = 卡片全文扁平文本，供 C-真P0 白名单按正文匹配）。降级文本不再二次判定。
    """
    _ctitle = _card_title(card)
    _cbody = _ctitle + "\n" + _flatten_card_text(card)
    _allow, _d = _policy_gate("card", _ctitle, _cbody)
    if not _allow:
        _skip_log("card", _ctitle, _d)
        return True
    cli = resolve_cli()
    cli_env = build_env(as_ident)
    diagnostics = _PushDiagnostics("card", as_ident, cli_env)
    if not cli:
        print("[推送] !! 未找到 lark-cli，跳过卡片")
        record_failure("card", title, "lark-cli not found", {
            "diagnostics": _safe_finalize_diagnostics(
                diagnostics, cli, cli_env),
        })
        return False
    target, terr = _resolve_target(target, uid, chat_id)
    if terr:
        record_failure("card", title, terr, {
            "diagnostics": _safe_finalize_diagnostics(
                diagnostics, cli, cli_env),
        })
        print("[推送] !! 未配置推送目标，跳过卡片：%s" % terr)
        return False

    payload = json.dumps(card, ensure_ascii=False)
    if len(payload) > CARD_CONTENT_LIMIT:
        # 降级：把卡片里的 markdown 文本抽出来走文本分片通道，保证内容不丢
        flat = _flatten_card_text(card)
        print("[推送] !! 卡片 payload %d 字符超上限，降级为文本分片（内容不截断）"
              % len(payload))
        return send_text(flat, target=target, as_ident=as_ident, retries=retries,
                         title=title + "(降级文本)", policy_checked=True)

    detail = ""
    for k in range(max(1, retries + 1)):
        argv = (
            [cli, "im", "+messages-send"] + list(target) +
            ["--msg-type", "interactive", "--content", payload,
             "--as", as_ident])
        _result, detail, ok = _logged_cli_attempt(
            diagnostics, argv, cli_env, 20, retry_index=k)
        if ok:
            print("[推送] 卡片成功(%d字符): %s" % (len(payload), detail))
            return True
        if k < max(0, retries):
            time.sleep(1.5)
    print("[推送] !! 卡片失败: %s" % detail)
    record_failure("card", title, detail, {
        "payload_chars": len(payload),
        "diagnostics": _safe_finalize_diagnostics(
            diagnostics, cli, cli_env),
    })
    return False


def _flatten_card_text(card):
    """把卡片里的 markdown / plain_text 文本按顺序抽出，拼成可分片的纯文本。"""
    out = []

    def _walk(node):
        if isinstance(node, dict):
            tag = node.get("tag")
            content = node.get("content")
            if tag in ("markdown", "plain_text", "lark_md") and isinstance(content, str):
                if content.strip():
                    out.append(content)
                return
            for v in node.values():
                _walk(v)
        elif isinstance(node, list):
            for v in node:
                _walk(v)
        elif isinstance(node, str):
            if node.strip():
                out.append(node)

    _walk(card)
    return "\n".join(out)


# ============================================================
# CLI（供 PowerShell 包装脚本与调度提示词直接调用）
# ============================================================
def main():
    import argparse

    ap = argparse.ArgumentParser(description="Project_16 飞书统一推送出口")
    ap.add_argument("--text", default=None, help="直接给出文本")
    ap.add_argument("--file", default=None, help="从 UTF-8 文件读文本（长消息首选，避免命令行长度限制）")
    ap.add_argument("--card-file", default=None, help="从 UTF-8 JSON 文件读卡片并发送")
    ap.add_argument("--title", default="自动化推送", help="失败兜底记录的标题")
    ap.add_argument("--as", dest="as_ident", default="bot", choices=["bot", "user"])
    ap.add_argument("--chat-id", default=None, help="群发目标；缺省用 env LARK_PUSH_CHAT_ID")
    ap.add_argument("--user-id", default=None, help="私聊目标；缺省用 env FEISHU_OPEN_ID")
    ap.add_argument("--chunk-limit", type=int, default=None, help="分片阈值，0 关闭分片")
    ap.add_argument("--retries", type=int, default=1)
    ap.add_argument("--check", action="store_true", help="只自检 CLI 路径，不发送")
    args = ap.parse_args()

    if args.check:
        path, ok, src = describe_cli()
        print("[自检] lark-cli: %s (来源=%s) 存在=%s" % (path or "(未找到)", src, ok))
        return 0 if ok else 4

    if not (args.text or args.file or args.card_file):
        print("[推送] !! 未指定 --text / --file / --card-file")
        return 3

    target = []
    chat_id = args.chat_id if args.chat_id is not None else (os.environ.get("LARK_PUSH_CHAT_ID") or "")
    uid = args.user_id if args.user_id is not None else (os.environ.get("FEISHU_OPEN_ID") or "")
    if chat_id:
        target = ["--chat-id", chat_id]
    elif uid:
        target = ["--user-id", uid]

    try:
        if args.card_file:
            with open(args.card_file, encoding="utf-8") as f:
                card = json.load(f)
            ok = send_card(card, target=target, as_ident=args.as_ident,
                           retries=args.retries, title=args.title)
        else:
            if args.file:
                with open(args.file, encoding="utf-8") as f:
                    body = f.read()
            else:
                body = args.text
            if not body.strip():
                print("[推送] !! 正文为空，拒绝发送空消息")
                record_failure("text", args.title, "empty body")
                return 3
            ok = send_text(body, target=target, as_ident=args.as_ident,
                           chunk_limit=args.chunk_limit, retries=args.retries,
                           title=args.title)
    except Exception as e:
        print("[推送] !! 异常: %r" % (e,))
        record_failure("text", args.title, "exception: %r" % (e,))
        return 3
    return 0 if ok else 3


if __name__ == "__main__":
    sys.exit(main())
