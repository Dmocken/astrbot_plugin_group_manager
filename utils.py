"""群管插件公共工具：权限校验、OneBot 事件解析、数据持久化。"""
from __future__ import annotations

import json
import os
import re
import time
from typing import Any, Optional

from astrbot.api import logger
from astrbot.api.event import AstrMessageEvent
from astrbot.api.message_components import At


# ---------------------------------------------------------------------------
# 配置访问
# ---------------------------------------------------------------------------
def _get(config: Any, path: str, default: Any = None) -> Any:
    """按点号路径从嵌套 dict/对象中取值，容错处理。"""
    if config is None:
        return default
    cur = config
    for key in path.split("."):
        if isinstance(cur, dict):
            if key not in cur:
                return default
            cur = cur[key]
        else:
            # AstrBotConfig 对象，优先属性访问，其次 dict 兼容
            if not hasattr(cur, key):
                return default
            cur = getattr(cur, key)
    return cur


def get_groups(config: Any) -> list:
    """获取群配置列表。"""
    groups = _get(config, "groups", [])
    return groups if isinstance(groups, list) else []


def get_group_ids(g: Any) -> list:
    """提取群配置条目中的群号列表（兼容字符串 / 列表 / 逗号分隔字符串）。"""
    gid = g.get("group_id") if isinstance(g, dict) else getattr(g, "group_id", None)
    if gid is None:
        return []
    if isinstance(gid, list):
        return [str(x).strip() for x in gid if str(x).strip()]
    if isinstance(gid, str):
        return [p.strip() for p in gid.split(",") if p.strip()]
    return [str(gid).strip()] if str(gid).strip() else []


def get_group_config(config: Any, group_id: str) -> Optional[dict]:
    """根据群号查找群配置，返回 dict（兼容对象/字典）。

    group_id 支持单个群号，也支持群配置条目里填写多个群号（list 或逗号分隔）。
    """
    target = str(group_id)
    for g in get_groups(config):
        if target in get_group_ids(g):
            return g
    return None


def find_duplicate_groups(config: Any) -> list:
    """检测群配置中是否有重复的群号。

    返回重复的群号列表（去重后），无重复返回空列表。
    """
    seen: dict = {}
    for g in get_groups(config):
        for gid in get_group_ids(g):
            seen.setdefault(gid, 0)
            seen[gid] += 1
    return [gid for gid, cnt in seen.items() if cnt > 1]


def feature_enabled(config: Any, group_id: str, feature: str) -> bool:
    """判断某群某功能是否启用。"""
    g = get_group_config(config, group_id)
    if g is None:
        return False
    if isinstance(g, dict):
        return bool(g.get(feature, False))
    return bool(getattr(g, feature, False))


def _dict_get(g: Any, key: str, default: Any = None) -> Any:
    """从群配置条目（dict 或对象）读取指定字段，缺失返回 default。"""
    if isinstance(g, dict):
        return g.get(key, default)
    return getattr(g, key, default)


def group_param(config: Any, group_id: str, param_path: str, default: Any = None) -> Any:
    """读取某群的功能参数（仅群内配置，无全局回退）。

    param_path 形如 "random_ban.sm_min"、"messages.ban_success"。
    群配置条目内没有该值时返回 default。
    """
    g = get_group_config(config, group_id)
    if g is None:
        return default
    head, _, tail = param_path.partition(".")
    sub = _dict_get(g, head, None)
    if sub is None:
        return default
    if not tail:
        return sub
    val = _get(sub, tail, None)
    return default if val is None else val


def get_admins(config: Any) -> set:
    """全局管理员 QQ 集合。"""
    admins = _get(config, "admins", [])
    if isinstance(admins, dict):
        admins = []
    return {str(x) for x in admins} if isinstance(admins, list) else set()


# ---------------------------------------------------------------------------
# OneBot 事件解析
# ---------------------------------------------------------------------------
def get_raw(event: AstrMessageEvent) -> Optional[dict]:
    """获取 OneBot 原始事件字典。"""
    mo = getattr(event, "message_obj", None)
    raw = getattr(mo, "raw_message", None)
    if isinstance(raw, dict):
        return raw
    return None


def get_sender_role(event: AstrMessageEvent) -> str:
    """获取发送者群内角色：owner / admin / member / unknown。"""
    raw = get_raw(event)
    if raw:
        sender = raw.get("sender", {})
        if isinstance(sender, dict):
            return str(sender.get("role", "unknown"))
    return "unknown"


def get_group_id_str(event: AstrMessageEvent) -> str:
    """获取群号字符串。"""
    gid = event.get_group_id()
    return str(gid) if gid else ""


def get_sender_id_str(event: AstrMessageEvent) -> str:
    """获取发送者 QQ 字符串。"""
    return str(event.get_sender_id())


def is_group_admin(event: AstrMessageEvent) -> bool:
    """是否群主/管理员。"""
    return get_sender_role(event) in ("owner", "admin")


def is_global_admin(config: Any, user_id: str) -> bool:
    """是否全局管理员。"""
    return str(user_id) in get_admins(config)


def is_allowed_user(config: Any, group_id: str, user_id: str) -> bool:
    """是否在该群白名单。白名单为逗号分隔字符串或列表。"""
    g = get_group_config(config, group_id)
    if g is None:
        return False
    users = g.get("allowed_users", "") if isinstance(g, dict) else getattr(g, "allowed_users", "")
    if isinstance(users, list):
        return str(user_id) in {str(x) for x in users}
    if isinstance(users, str):
        parts = {p.strip() for p in users.split(",") if p.strip()}
        return str(user_id) in parts
    return False


def allow_group_admin(config: Any, group_id: str) -> bool:
    """该群是否允许群主/管理员操作。"""
    g = get_group_config(config, group_id)
    if g is None:
        return False
    if isinstance(g, dict):
        return bool(g.get("allow_group_admin", False))
    return bool(getattr(g, "allow_group_admin", False))


def check_permission(config: Any, event: AstrMessageEvent, group_id: str) -> bool:
    """统一权限校验：全局管理员 > 群主/管理员(若允许) > 白名单。"""
    user_id = get_sender_id_str(event)
    if is_global_admin(config, user_id):
        return True
    if allow_group_admin(config, group_id) and is_group_admin(event):
        return True
    if is_allowed_user(config, group_id, user_id):
        return True
    return False


# ---------------------------------------------------------------------------
# OneBot API 调用封装
# ---------------------------------------------------------------------------
async def call_onebot(event: AstrMessageEvent, action: str, **params) -> Any:
    """调用底层 OneBot API。"""
    bot = getattr(event, "bot", None)
    if bot is None or not hasattr(bot, "call_action"):
        logger.error(f"无法调用 OneBot API：{action}，bot 对象不可用")
        return None
    try:
        return await bot.call_action(action, **params)
    except Exception as e:
        logger.error(f"OneBot API 调用失败 {action}: {e}")
        return None


# ---------------------------------------------------------------------------
# 解析消息中的 At / 回复 / 参数
# ---------------------------------------------------------------------------
AT_PATTERN = re.compile(r"\[CQ:at,qq=(\d+|all)")


def extract_at_qq(event_or_message: Any) -> Optional[str]:
    """从消息中提取第一个被 @ 的 QQ。

    优先从消息组件（At）中提取（最可靠）；兼容 OneBot CQ 码、
    AstrBot 渲染格式（[At:QQ]、@昵称(QQ)）等字符串形式。
    支持传入 AstrMessageEvent 或纯消息字符串。
    """
    # 1. 优先从消息组件中提取
    if hasattr(event_or_message, "get_messages"):
        try:
            for comp in event_or_message.get_messages():
                if isinstance(comp, At):
                    qq = getattr(comp, "qq", None)
                    if qq is not None:
                        return str(qq)
        except Exception:
            pass
        message_str = getattr(event_or_message, "message_str", "") or ""
    else:
        message_str = event_or_message or ""

    # 2. 字符串正则兜底：CQ 码 / [At:QQ] / @昵称(QQ)
    for pattern in (
        r"\[CQ:at,qq=(\d+|all)",
        r"\[At:(\d+)\]",
        r"@[^\s(（]*[\(（](\d+)[\)）]",
    ):
        m = re.search(pattern, message_str)
        if m:
            return m.group(1)
    return None


def parse_duration_unit(text: str) -> Optional[int]:
    """解析禁言时长参数，如 '10'、'10m'、'1h'、'2d' -> 秒。"""
    text = text.strip().lower()
    m = re.match(r"^(\d+)\s*(s|m|h|d)?$", text)
    if not m:
        return None
    val = int(m.group(1))
    unit = m.group(2) or "m"
    factor = {"s": 1, "m": 60, "h": 3600, "d": 86400}[unit]
    return val * factor


# ---------------------------------------------------------------------------
# 数据持久化（黑历史、撤回统计等运行数据，不进入配置 UI）
# ---------------------------------------------------------------------------
def _data_dir() -> str:
    # 与插件同目录下的 data 目录
    base = os.path.dirname(os.path.abspath(__file__))
    d = os.path.join(base, "data")
    os.makedirs(d, exist_ok=True)
    return d


def load_json(name: str, default: Any) -> Any:
    path = os.path.join(_data_dir(), name)
    if not os.path.exists(path):
        return default
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return default


def save_json(name: str, data: Any) -> None:
    path = os.path.join(_data_dir(), name)
    try:
        with open(path, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
    except Exception as e:
        logger.error(f"保存数据失败 {name}: {e}")


# ---------------------------------------------------------------------------
# 禁言状态持久化（记录当前正在禁言中的成员及起止时间）
# 数据结构：{ group_id: { user_id: {"start": ts, "end": ts, "duration": sec, "nickname": str} } }
# ---------------------------------------------------------------------------
_BAN_STATE_FILE = "ban_state.json"


def load_ban_state() -> dict:
    """读取禁言状态（dict）。"""
    data = load_json(_BAN_STATE_FILE, {})
    return data if isinstance(data, dict) else {}


def save_ban_state(data: dict) -> None:
    """保存禁言状态。"""
    save_json(_BAN_STATE_FILE, data)


def record_ban(group_id: str, user_id: str, duration_sec: int, nickname: str = "") -> None:
    """记录一次禁言：开始时间=now，结束时间=now+duration。

    duration_sec <= 0 视为解禁，直接删除该成员记录。
    """
    data = load_ban_state()
    gid = str(group_id)
    uid = str(user_id)
    if duration_sec <= 0:
        # 解禁
        grp = data.get(gid)
        if grp and uid in grp:
            del grp[uid]
            if not grp:
                data.pop(gid, None)
        save_ban_state(data)
        return
    now = time.time()
    data.setdefault(gid, {})
    # 保留已有昵称（若本次未提供）
    old = data[gid].get(uid, {})
    data[gid][uid] = {
        "start": now,
        "end": now + duration_sec,
        "duration": duration_sec,
        "nickname": nickname or old.get("nickname", ""),
    }
    save_ban_state(data)


def clear_ban(group_id: str, user_id: str) -> None:
    """解除某成员的禁言记录。"""
    record_ban(group_id, user_id, 0)


def get_ban_duration(group_id: str, user_id: str) -> int:
    """读取某群某用户当前禁言记录的时长（秒），无记录返回 0。"""
    data = load_ban_state()
    grp = data.get(str(group_id), {})
    info = grp.get(str(user_id))
    if isinstance(info, dict):
        return int(info.get("duration", 0) or 0)
    return 0


# ---------------------------------------------------------------------------
# 退群记录持久化（用户退群时间 + 退群前禁言时长，按群隔离）
# 数据结构：{ group_id: { user_id: {"ts": leave_ts, "last_duration": sec} } }
# ---------------------------------------------------------------------------
_LEAVE_FILE = "leave_record.json"


def load_leave_records() -> dict:
    """读取退群记录（dict）。"""
    data = load_json(_LEAVE_FILE, {})
    return data if isinstance(data, dict) else {}


def save_leave_records(data: dict) -> None:
    """保存退群记录。"""
    save_json(_LEAVE_FILE, data)


def record_leave(group_id: str, user_id: str, last_duration: int = 0) -> None:
    """记录一次退群（时间戳 + 退群前禁言总时长）。

    last_duration：该用户上次被禁言的总时长（秒），用于重新进群时恢复。
    """
    data = load_leave_records()
    gid = str(group_id)
    uid = str(user_id)
    data.setdefault(gid, {})
    data[gid][uid] = {
        "ts": time.time(),
        "last_duration": int(last_duration or 0),
    }
    save_leave_records(data)


def pop_leave(group_id: str, user_id: str, keep_days: int) -> int:
    """检查某群某用户是否在保留期内退过群。

    若存在且未过期，删除记录并返回其退群前禁言总时长（秒）；
    若已过期，删除记录并返回 -1；若不存在返回 -1。
    """
    data = load_leave_records()
    gid = str(group_id)
    uid = str(user_id)
    grp = data.get(gid)
    if not grp or uid not in grp:
        return -1
    info = grp[uid]
    if isinstance(info, dict):
        ts = info.get("ts", 0)
        last_duration = int(info.get("last_duration", 0))
    else:
        # 兼容旧格式：直接存时间戳
        ts = info
        last_duration = 0
    now = time.time()
    # 无论是否过期都删除该条记录
    del grp[uid]
    if not grp:
        data.pop(gid, None)
    save_leave_records(data)
    if (now - ts) <= keep_days * 86400:
        return last_duration
    return -1


def get_active_bans(group_id: str) -> list:
    """获取某群当前仍在禁言中的成员列表（已过滤过期记录）。

    返回 [{user_id, start, end, duration, nickname}]，按 end 升序。
    """
    data = load_ban_state()
    grp = data.get(str(group_id), {})
    now = time.time()
    active = []
    changed = False
    for uid, info in grp.items():
        if not isinstance(info, dict):
            continue
        if info.get("end", 0) > now:
            active.append({
                "user_id": uid,
                "start": info.get("start", 0),
                "end": info.get("end", 0),
                "duration": info.get("duration", 0),
                "nickname": info.get("nickname", ""),
            })
        else:
            changed = True  # 已过期，待清理
    if changed:
        # 清理已过期记录后写回
        new_grp = {u: i for u, i in grp.items() if isinstance(i, dict) and i.get("end", 0) > now}
        if new_grp:
            data[str(group_id)] = new_grp
        else:
            data.pop(str(group_id), None)
        save_ban_state(data)
    active.sort(key=lambda x: x["end"])
    return active
