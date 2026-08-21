"""AstrBot 群管理插件合集。

集成 6 个群管功能：
1. 手动禁言/踢人/解禁/撤消息
2. 随机禁言（sm / smplus）
3. 静默成员检查（check）
4. 加群审核（OneBot V11 事件）
5. 新人禁言（入群事件）
6. 撤回统计（撤回事件）

配置统一通过 AstrBot 配置面板（_conf_schema.json）管理，无需手动编辑 JSON。
"""
from __future__ import annotations

import asyncio
import random
import time
from typing import Any, Optional

from astrbot.api import logger
from astrbot.api.event import AstrMessageEvent, filter
from astrbot.api.star import Context, Star, register
from astrbot.core.star.filter.command import GreedyStr
from astrbot.api.message_components import Plain, At, Reply, Node, Nodes

from . import utils


@register("astrbot_group_manager", "nonebot 迁移", "群管插件合集", "1.0.0")
class GroupManager(Star):
    def __init__(self, context: Context, config: dict | None = None):
        super().__init__(context)
        self.config = config or {}
        self._recall_task: Optional[asyncio.Task] = None
        self._cached_bot: Any = None

    def _msg(self, key: str, default: str, group_id: str = "") -> str:
        """读取自定义提示文案，未配置时返回默认文案。

        传入 group_id 时优先读取该群配置里的文案；未配置则返回 default。
        """
        if group_id:
            val = utils.group_param(self.config, group_id, f"messages.{key}", None)
            if val:
                return str(val)
        return default

    def _capture_bot(self, event: AstrMessageEvent):
        """缓存事件携带的 bot。"""
        bot = getattr(event, "bot", None)
        if bot is not None:
            self._cached_bot = bot
        return bot

    # ------------------------------------------------------------------
    # 生命周期
    # ------------------------------------------------------------------
    async def initialize(self):
        # 检测配置中重复的群号并告警
        dups = utils.find_duplicate_groups(self.config)
        if dups:
            logger.warning(
                "群配置中存在重复的群号：%s，后匹配到的群配置会被前面的覆盖，请检查配置。",
                ", ".join(dups),
            )
        logger.info("群管插件已启动")

    # ------------------------------------------------------------------
    # 1. 手动禁言 / 踢人 / 解禁 / 撤回
    # ------------------------------------------------------------------
    @filter.command("ban", alias={"禁言"}, desc="手动禁言指定用户")
    async def cmd_ban(self, event: AstrMessageEvent, target: str = "", duration: str = "10"):
        self._capture_bot(event)
        gid = utils.get_group_id_str(event)
        if not gid:
            yield event.plain_result(self._msg("group_only", "请在群聊中使用此命令。"))
            return
        if not utils.feature_enabled(self.config, gid, "ban_enabled"):
            return
        if not utils.check_permission(self.config, event, gid):
            yield event.plain_result(self._msg("no_permission", "你没有权限使用此命令。", gid))
            return

        at_qq = utils.extract_at_qq(event)
        if not at_qq and target:
            at_qq = utils.extract_at_qq(target) or target.strip()
        if not at_qq or at_qq == "all":
            yield event.plain_result(self._msg("ban_need_at", "请 @ 要禁言的用户。", gid))
            return

        sec = utils.parse_duration_unit(duration)
        if sec is None:
            yield event.plain_result(self._msg("ban_duration_error", "时长格式错误，例如：/ban @用户 10m", gid))
            return

        await utils.call_onebot(
            event, "set_group_ban",
            group_id=int(gid), user_id=int(at_qq), duration=sec,
        )
        nickname = await self._fetch_nickname(event, int(gid), int(at_qq))
        utils.record_ban(gid, at_qq, sec, nickname)
        text = self._msg("ban_success", "已禁言 {user} {sec} 秒。", gid)
        yield event.plain_result(text.replace("{user}", at_qq).replace("{sec}", str(sec)))

    @filter.command("kick", alias={"踢"}, desc="踢出指定用户")
    async def cmd_kick(self, event: AstrMessageEvent, target: str = ""):
        self._capture_bot(event)
        gid = utils.get_group_id_str(event)
        if not gid:
            yield event.plain_result(self._msg("group_only", "请在群聊中使用此命令。"))
            return
        if not utils.feature_enabled(self.config, gid, "ban_enabled"):
            return
        if not utils.check_permission(self.config, event, gid):
            yield event.plain_result(self._msg("no_permission", "你没有权限使用此命令。", gid))
            return

        at_qq = utils.extract_at_qq(event) or utils.extract_at_qq(target) or target.strip()
        if not at_qq or at_qq == "all":
            yield event.plain_result(self._msg("kick_need_at", "请 @ 要踢出的用户。", gid))
            return

        await utils.call_onebot(
            event, "set_group_kick",
            group_id=int(gid), user_id=int(at_qq), reject_add_request=False,
        )
        yield event.plain_result(self._msg("kick_success", "已踢出 {user}。", gid).replace("{user}", at_qq))

    @filter.command("unban", alias={"解禁"}, desc="解除指定用户禁言")
    async def cmd_unban(self, event: AstrMessageEvent, target: str = ""):
        self._capture_bot(event)
        gid = utils.get_group_id_str(event)
        if not gid:
            yield event.plain_result(self._msg("group_only", "请在群聊中使用此命令。"))
            return
        if not utils.feature_enabled(self.config, gid, "ban_enabled"):
            return
        if not utils.check_permission(self.config, event, gid):
            yield event.plain_result(self._msg("no_permission", "你没有权限使用此命令。", gid))
            return

        at_qq = utils.extract_at_qq(event) or utils.extract_at_qq(target) or target.strip()
        if not at_qq or at_qq == "all":
            yield event.plain_result(self._msg("unban_need_at", "请 @ 要解禁的用户。", gid))
            return

        await utils.call_onebot(
            event, "set_group_ban",
            group_id=int(gid), user_id=int(at_qq), duration=0,
        )
        utils.clear_ban(gid, at_qq)
        yield event.plain_result(self._msg("unban_success", "已解除 {user} 的禁言。", gid).replace("{user}", at_qq))

    @filter.command("撤回消息", alias={"撤消息"}, desc="撤回被回复的消息")
    async def cmd_recall_msg(self, event: AstrMessageEvent):
        self._capture_bot(event)
        gid = utils.get_group_id_str(event)
        if not gid:
            yield event.plain_result(self._msg("group_only", "请在群聊中使用此命令。"))
            return
        if not utils.feature_enabled(self.config, gid, "ban_enabled"):
            return
        if not utils.check_permission(self.config, event, gid):
            yield event.plain_result(self._msg("no_permission", "你没有权限使用此命令。", gid))
            return

        # 获取回复的消息 id
        reply_id = None
        for comp in event.get_messages():
            if isinstance(comp, Reply):
                reply_id = comp.id
                break
        if not reply_id:
            yield event.plain_result(self._msg("recall_need_reply", "请回复一条消息来撤回。", gid))
            return

        await utils.call_onebot(event, "delete_msg", message_id=int(reply_id))
        yield event.plain_result(self._msg("recall_success", "已撤回该消息。", gid))

    # ------------------------------------------------------------------
    # 2. 随机禁言
    # ------------------------------------------------------------------
    # 无前缀触发：消息纯文本有且仅有 "sm" / "smplus" 时触发。
    # 普通成员 -> 禁言自己；管理员 -> "sm @xxx" / "smplus @xxx" 禁言被 @ 的人。
    # @ 属于消息组件，不进入 message_str，故 "sm @xxx" 的纯文本仍精确等于 "sm"。
    @filter.event_message_type(filter.EventMessageType.GROUP_MESSAGE)
    async def on_random_ban(self, event: AstrMessageEvent):
        text = (getattr(event, "message_str", "") or "").strip()
        if text not in ("sm", "smplus"):
            return

        self._capture_bot(event)
        gid = utils.get_group_id_str(event)
        if not gid:
            return
        if not utils.feature_enabled(self.config, gid, "random_ban_enabled"):
            return

        is_admin = utils.check_permission(self.config, event, gid)
        at_qq = utils.extract_at_qq(event)
        if is_admin:
            # 管理员：必须 @ 目标，否则不处理
            if not at_qq or at_qq == "all":
                yield event.plain_result(self._msg("random_need_at", "请 @ 要随机禁言的用户。", gid))
                return
        else:
            # 普通成员：禁言自己，忽略任何 @
            at_qq = utils.get_sender_id_str(event)

        if text == "sm":
            lo = int(utils.group_param(self.config, gid, "random_ban.sm_min", 1))
            hi = int(utils.group_param(self.config, gid, "random_ban.sm_max", 3600))
            success = utils.group_param(self.config, gid, "random_ban.sm_success_text", "随机禁言 {user} {sec} 秒。")
        else:
            lo = int(utils.group_param(self.config, gid, "random_ban.smplus_min", 1))
            hi = int(utils.group_param(self.config, gid, "random_ban.smplus_max", 28800))
            success = utils.group_param(self.config, gid, "random_ban.smplus_success_text", "随机禁言 {user} {sec} 秒。")

        sec = random.randint(lo, hi)
        await utils.call_onebot(
            event, "set_group_ban",
            group_id=int(gid), user_id=int(at_qq), duration=sec,
        )
        nickname = await self._fetch_nickname(event, int(gid), int(at_qq))
        utils.record_ban(gid, at_qq, sec, nickname)
        yield event.plain_result(str(success).replace("{user}", at_qq).replace("{sec}", str(sec)))

    # ------------------------------------------------------------------
    # 2.1 禁言状态查询
    # ------------------------------------------------------------------
    async def _fetch_nickname(self, event: AstrMessageEvent, group_id: int, user_id: int) -> str:
        """获取成员昵称（群名片优先，其次昵称），失败返回空串。"""
        try:
            info = await utils.call_onebot(event, "get_group_member_info", group_id=group_id, user_id=user_id)
            if isinstance(info, dict):
                return str(info.get("card") or info.get("nickname") or "")
        except Exception:
            pass
        return ""

    @filter.command("banlist", alias={"禁言列表", "禁言状态"}, desc="查看当前正在禁言中的成员")
    async def cmd_ban_list(self, event: AstrMessageEvent):
        self._capture_bot(event)
        gid = utils.get_group_id_str(event)
        if not gid:
            yield event.plain_result(self._msg("group_only", "请在群聊中使用此命令。"))
            return
        # 只要启用了任一禁言相关功能即可查看禁言列表
        any_ban = (
            utils.feature_enabled(self.config, gid, "ban_enabled")
            or utils.feature_enabled(self.config, gid, "random_ban_enabled")
            or utils.feature_enabled(self.config, gid, "newban_enabled")
        )
        if not any_ban:
            return
        if not utils.check_permission(self.config, event, gid):
            yield event.plain_result(self._msg("no_permission", "你没有权限使用此命令。", gid))
            return

        active = utils.get_active_bans(gid)
        if not active:
            yield event.plain_result(self._msg("ban_list_none", "当前没有正在禁言中的成员。", gid))
            return

        lines = ["当前禁言中的成员："]
        for i, b in enumerate(active, 1):
            uid = b["user_id"]
            nickname = b["nickname"]
            if not nickname:
                nickname = await self._fetch_nickname(event, int(gid), int(uid)) or ""
            name_part = f"{nickname}（{uid}）" if nickname else f"QQ：{uid}"
            start_str = time.strftime("%Y-%m-%d %H:%M", time.localtime(b["start"]))
            end_str = time.strftime("%Y-%m-%d %H:%M", time.localtime(b["end"]))
            dur_str = self._fmt_duration(b["duration"])
            lines.append(
                f"{i}\n{name_part}\n禁言时间：{start_str} ~ {end_str}\n禁言时长：{dur_str}"
            )
        yield event.plain_result("\n\n".join(lines))

    @staticmethod
    def _fmt_duration(sec: int) -> str:
        """把秒数格式化为易读时长，如 1小时30分、2天3小时、45秒。"""
        sec = int(sec)
        d, rem = divmod(sec, 86400)
        h, rem = divmod(rem, 3600)
        m, s = divmod(rem, 60)
        parts = []
        if d:
            parts.append(f"{d}天")
        if h:
            parts.append(f"{h}小时")
        if m:
            parts.append(f"{m}分")
        if s or not parts:
            parts.append(f"{s}秒")
        return "".join(parts)

    # ------------------------------------------------------------------
    # 3. 静默成员检查
    # ------------------------------------------------------------------
    @filter.command("check", desc="检查静默成员，加 kick 参数可踢出")
    async def cmd_check(self, event: AstrMessageEvent, arg1: str = "", arg2: str = ""):
        self._capture_bot(event)
        gid = utils.get_group_id_str(event)
        action = arg1.strip()
        if not gid:
            # 私聊触发：第一个参数必须是群号，仅全局管理员可用
            if not action.isdigit():
                yield event.plain_result(self._msg("private_need_group", "请在私聊中携带目标群号。"))
                return
            gid = action
            action = arg2.strip()
            if not utils.is_global_admin(self.config, utils.get_sender_id_str(event)):
                yield event.plain_result(self._msg("no_permission", "你没有权限使用此命令。", gid))
                return
            if not utils.feature_enabled(self.config, gid, "check_silent_enabled"):
                yield event.plain_result(self._msg("group_disabled", "该群未启用此功能。", gid))
                return
        else:
            if not utils.feature_enabled(self.config, gid, "check_silent_enabled"):
                return
            if not utils.check_permission(self.config, event, gid):
                yield event.plain_result(self._msg("no_permission", "你没有权限使用此命令。", gid))
                return

        days = int(utils.group_param(self.config, gid, "check_silent.silent_days", 3))
        unknown_policy = utils.group_param(self.config, gid, "check_silent.unknown_join_policy", "视为符合")
        skip_spoken = bool(utils.group_param(self.config, gid, "check_silent.skip_spoken", True))

        # 获取群成员列表
        members = await utils.call_onebot(event, "get_group_member_list", group_id=int(gid))
        if members is None or not isinstance(members, list):
            yield event.plain_result(self._msg("check_fetch_failed", "获取群成员列表失败。", gid))
            return

        threshold = time.time() - days * 86400
        silent = []
        for m in members:
            last = m.get("last_sent_time", 0)
            spoken = bool(last)  # last_sent_time 有值表示发言过
            if spoken and int(last) >= threshold:
                # 发言过且在阈值内，正常活跃
                continue
            if skip_spoken and spoken:
                # 发言过但超时：按配置跳过（不视为静默/不踢出）
                continue
            silent.append(m)

        if action.lower() == "kick":
            notify = bool(utils.group_param(self.config, gid, "check_silent.notify_before_kick", False))
            notify_text = utils.group_param(
                self.config, gid, "check_silent.kick_notify_text", "你因长期未发言已被移出群聊。"
            )
            for m in silent:
                uid = m.get("user_id")
                if notify and uid:
                    text = notify_text.replace("{group}", gid)
                    await utils.call_onebot(
                        event, "send_private_msg",
                        user_id=int(uid),
                        message=[{"type": "text", "data": {"text": text}}],
                    )
                    await asyncio.sleep(0.5)
                await utils.call_onebot(
                    event, "set_group_kick",
                    group_id=int(gid), user_id=int(uid), reject_add_request=False,
                )
            text = self._msg("check_kicked", "已移出 {count} 名静默成员。", gid)
            yield event.plain_result(text.replace("{count}", str(len(silent))))
        else:
            if not silent:
                yield event.plain_result(self._msg("check_none", "没有静默成员。", gid))
                return
            names = [m.get("card") or m.get("nickname") or str(m.get("user_id")) for m in silent]
            sent = await self._send_check_list(event, int(gid), silent, names)
            if sent:
                text = self._msg("check_list_sent", "已发送 {count} 名静默成员名单。", gid)
                yield event.plain_result(text.replace("{count}", str(len(silent))))
            else:
                text = self._msg("check_result", "静默成员（{count} 人）：\n{names}", gid)
                yield event.plain_result(text.replace("{count}", str(len(silent))).replace("{names}", "\n".join(names)))

    async def _send_check_list(self, event: AstrMessageEvent, group_id: int, silent: list, names: list) -> bool:
        """发送静默成员名单到指定群。

        优先使用合并转发（send_forward_msg，每个成员一条 node）；
        平台不支持时回退为分条普通文本（每 10 个一组）。
        返回 True 表示名单已成功发送到群。
        """
        nodes = []
        for m in silent:
            uid = m.get("user_id")
            name = m.get("card") or m.get("nickname") or str(uid)
            nodes.append({
                "type": "node",
                "data": {
                    "user_id": uid,
                    "nickname": name,
                    "content": [{"type": "text", "data": {"text": f"QQ：{uid}"}}],
                },
            })
        ok = await utils.call_onebot(event, "send_forward_msg", group_id=group_id, messages=nodes)
        if ok is not None:
            return True
        logger.warning("send_forward_msg 发送失败（平台可能不支持合并转发），回退为分条文本发送")
        chunk = 10
        sent_any = False
        for i in range(0, len(names), chunk):
            part = names[i:i + chunk]
            text = self._msg("check_result", "静默成员（{count} 人）：\n{names}", str(group_id))
            text = text.replace("{count}", str(len(silent))).replace("{names}", "\n".join(part))
            r = await utils.call_onebot(
                event, "send_group_msg",
                group_id=group_id,
                message=[{"type": "text", "data": {"text": text}}],
            )
            if r is not None:
                sent_any = True
        return sent_any

    # ------------------------------------------------------------------
    # 4. 加群审核（OneBot V11 request 事件）
    # ------------------------------------------------------------------
    @filter.event_message_type(filter.EventMessageType.ALL)
    async def on_join_request(self, event: AstrMessageEvent):
        self._capture_bot(event)
        raw = utils.get_raw(event)
        if not raw:
            return
        if raw.get("post_type") != "request" or raw.get("request_type") != "group":
            return
        if raw.get("sub_type") != "add":
            return

        group_id = str(raw.get("group_id", ""))
        if not utils.feature_enabled(self.config, group_id, "join_verify_enabled"):
            return

        flag = raw.get("flag", "")
        user_id = raw.get("user_id", "")
        comment = raw.get("comment", "")

        # 语义判定：根据答案关键词（不再使用 jieba 分词）
        agree = utils.group_param(self.config, group_id, "join_verify.agree_words", [])
        refuse = utils.group_param(self.config, group_id, "join_verify.refuse_words", [])

        approved = self._judge_answer(comment, agree, refuse)
        await utils.call_onebot(
            event, "set_group_add_request",
            flag=flag, sub_type="add", approve=approved, reason="",
        )

    def _judge_answer(self, answer: str, agree: list, refuse: list) -> bool:
        """根据答案关键词判断是否同意。"""
        a = answer.strip().lower()
        has_refuse = any(w in a for w in refuse) if refuse else False
        if has_refuse:
            return False
        has_agree = any(w in a for w in agree) if agree else True
        return has_agree

    # ------------------------------------------------------------------
    # 5. 新人禁言（OneBot V11 notice 事件）
    # ------------------------------------------------------------------
    @filter.event_message_type(filter.EventMessageType.ALL)
    async def on_member_decrease(self, event: AstrMessageEvent):
        """监听退群事件，记录退群时间及退群前禁言时长（按群隔离，用于重进重禁）。

        独立于新人禁言，仅由 rejoin_ban_enabled 开关控制。
        """
        self._capture_bot(event)
        raw = utils.get_raw(event)
        if not raw:
            return
        if raw.get("post_type") != "notice" or raw.get("notice_type") != "group_decrease":
            return

        group_id = str(raw.get("group_id", ""))
        # 独立开关，不受新人禁言影响
        if not utils.feature_enabled(self.config, group_id, "rejoin_ban_enabled"):
            return

        # 仅记录主动退群（leave），被踢（kick）不记录
        if raw.get("sub_type") != "leave":
            return

        user_id = str(raw.get("user_id", ""))
        if user_id:
            # 记录退群前该用户当前的禁言时长（若有），供重进时恢复
            last_duration = utils.get_ban_duration(group_id, user_id)
            utils.record_leave(group_id, user_id, last_duration)

    @filter.event_message_type(filter.EventMessageType.ALL)
    async def on_member_increase(self, event: AstrMessageEvent):
        self._capture_bot(event)
        raw = utils.get_raw(event)
        if not raw:
            return
        if raw.get("post_type") != "notice" or raw.get("notice_type") != "group_increase":
            return

        group_id = str(raw.get("group_id", ""))
        user_id = raw.get("user_id", "")

        # ---- 重新入群重禁检测（独立于新人禁言） ----
        rejoin_enabled = utils.feature_enabled(self.config, group_id, "rejoin_ban_enabled")
        rejoin_duration = -1
        if rejoin_enabled:
            keep_days = int(utils.group_param(self.config, group_id, "rejoin_ban.keep_days", 7))
            rejoin_duration = utils.pop_leave(group_id, str(user_id), keep_days)

        if rejoin_duration >= 0:
            # 是保留期内重新进群：按退群前禁言时长禁言，无记录则用默认时长
            if rejoin_duration > 0:
                mute_sec = rejoin_duration
            else:
                mute_sec = int(utils.group_param(self.config, group_id, "rejoin_ban.default_mute_sec", 180))
            await utils.call_onebot(
                event, "set_group_ban",
                group_id=int(group_id), user_id=int(user_id), duration=mute_sec,
            )
            nickname = await self._fetch_nickname(event, int(group_id), int(user_id))
            utils.record_ban(group_id, str(user_id), mute_sec, nickname)
            warn = utils.group_param(self.config, group_id, "rejoin_ban.rejoin_text", "检测到重复加群，已重新禁言。")
            await utils.call_onebot(
                event, "send_group_msg",
                group_id=int(group_id),
                message=[{"type": "text", "data": {"text": warn}}],
            )
            return

        # ---- 普通新人禁言（原逻辑） ----
        if not utils.feature_enabled(self.config, group_id, "newban_enabled"):
            return

        mute_sec = int(utils.group_param(self.config, group_id, "newban.mute_sec", 180))
        await utils.call_onebot(
            event, "set_group_ban",
            group_id=int(group_id), user_id=int(user_id), duration=mute_sec,
        )
        nickname = await self._fetch_nickname(event, int(group_id), int(user_id))
        utils.record_ban(group_id, str(user_id), mute_sec, nickname)
        welcome = utils.group_param(self.config, group_id, "newban.welcome_text", "欢迎新人，请先阅读群规。")
        await utils.call_onebot(
            event, "send_group_msg",
            group_id=int(group_id),
            message=[{"type": "text", "data": {"text": welcome}}],
        )

    # ------------------------------------------------------------------
    # 6. 撤回统计（OneBot V11 notice 事件）
    # ------------------------------------------------------------------
    @filter.event_message_type(filter.EventMessageType.ALL)
    async def on_group_recall(self, event: AstrMessageEvent):
        self._capture_bot(event)
        raw = utils.get_raw(event)
        if not raw:
            return
        if raw.get("post_type") != "notice" or raw.get("notice_type") != "group_recall":
            return

        group_id = str(raw.get("group_id", ""))
        if not utils.feature_enabled(self.config, group_id, "recall_enabled"):
            return

        user_id = str(raw.get("user_id", ""))
        stats = utils.load_json("recall_stats.json", {})
        stats.setdefault(group_id, {})
        stats[group_id].setdefault(user_id, 0)
        stats[group_id][user_id] += 1
        count = stats[group_id][user_id]
        utils.save_json("recall_stats.json", stats)

        thresholds = utils.group_param(self.config, group_id, "recall_stats.remind_thresholds", [3, 5])
        if not isinstance(thresholds, list):
            thresholds = []
        if count in thresholds or (count > max(thresholds, default=0)):
            text = utils.group_param(self.config, group_id, "recall_stats.remind_text", "{name} 已撤回 {count} 次消息")
            text = text.replace("{name}", str(user_id)).replace("{count}", str(count))
            await utils.call_onebot(
                event, "send_group_msg",
                group_id=int(group_id),
                message=[{"type": "text", "data": {"text": text}}],
            )

    @filter.command("recall", desc="查看撤回统计")
    async def cmd_recall(self, event: AstrMessageEvent, arg1: str = ""):
        self._capture_bot(event)
        gid = utils.get_group_id_str(event)
        if not gid:
            # 私聊触发：第一个参数必须是群号，仅全局管理员可用
            if not arg1.strip().isdigit():
                yield event.plain_result(self._msg("private_need_group", "请在私聊中携带目标群号。"))
                return
            gid = arg1.strip()
            if not utils.is_global_admin(self.config, utils.get_sender_id_str(event)):
                yield event.plain_result(self._msg("no_permission", "你没有权限使用此命令。", gid))
                return
            if not utils.feature_enabled(self.config, gid, "recall_enabled"):
                yield event.plain_result(self._msg("group_disabled", "该群未启用此功能。", gid))
                return
        elif not utils.feature_enabled(self.config, gid, "recall_enabled"):
            return
        stats = utils.load_json("recall_stats.json", {})
        group_stats = stats.get(gid, {})
        if not group_stats:
            yield event.plain_result(self._msg("recall_none", "本群暂无撤回记录。", gid))
            return
        lines = [f"{uid}: {c} 次" for uid, c in sorted(group_stats.items(), key=lambda x: -x[1])]
        yield event.plain_result("撤回统计：\n" + "\n".join(lines))

