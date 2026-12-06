import asyncio
import json
import os
import re
from datetime import datetime, timedelta, timezone
from random import choice, randint
from pathlib import Path

from astrbot.api.event import filter, AstrMessageEvent
from astrbot.api.message_components import At, Plain
from astrbot.api.star import Context, Star

try:
    from astrbot.api.util import get_astrbot_data_path
except ImportError:
    from astrbot.core.utils.astrbot_path import get_astrbot_data_path


# ============================================================
# 关键词自动问答插件
# 插件版本：v1.3.1
# 适用：AstrBot v4.3.5
# ============================================================


ANSWER_COST = 25  # 余额以 0.1 狗币为单位保存
SIGN_IN_TZ = timezone(timedelta(hours=8))
SIGN_IN_QUOTES = (
    "今天也给自己留一点休息的时间。",
    "走得慢一点，也是在向前走。",
    "每天做成一件小事，就值得高兴。",
    "愿你今天遇到一件意料之外的好事。",
)


class Main(Star):

    def __init__(self, context: Context):
        super().__init__(context)

        # ====================================================
        # 数据目录
        # ====================================================

        legacy_dir = Path(__file__).resolve().parent / "data"
        self.data_dir = Path(get_astrbot_data_path()) / "plugin_data" / "astrbot_plugin_keyword_qa"
        self.data_dir.mkdir(parents=True, exist_ok=True)

        self.replies_file = self.data_dir / "replies.json"
        self.admins_file = self.data_dir / "admins.json"
        self.groups_file = self.data_dir / "groups.json"
        self.wallets_file = self.data_dir / "dogcoins.json"

        for destination in (self.replies_file, self.admins_file, self.groups_file, self.wallets_file):
            source = legacy_dir / destination.name
            if not destination.exists() and source.is_file():
                self.save_json(destination, json.loads(source.read_text(encoding="utf-8-sig")))

        # 数据操作锁
        self.lock = asyncio.Lock()

        # 数据
        self.replies = {}
        self.admins = set()
        self.enabled_groups = set()

        # 初始化数据
        self.load_data()
        self.wallets = (
            json.loads(self.wallets_file.read_text(encoding="utf-8"))
            if self.wallets_file.exists()
            else {}
        )

    @staticmethod
    def format_coins(units: int) -> str:
        whole, fraction = divmod(units, 10)
        return f"{whole}.{fraction}" if fraction else str(whole)

    def get_wallet(self, user_id: str):
        return self.wallets.get(user_id, {"balance": 0, "signed_on": ""})

    def save_wallet(self, user_id: str, wallet):
        wallets = {**self.wallets, user_id: wallet}
        self.save_json(self.wallets_file, wallets)
        self.wallets = wallets

    @staticmethod
    def resolve_credit_target(message: str, event: AstrMessageEvent) -> str:
        parts = []
        has_mention = False
        for component in event.get_messages():
            if isinstance(component, Plain):
                parts.append(component.text)
            elif isinstance(component, At):
                target = str(component.qq)
                if target == str(event.get_self_id()) and not "".join(parts).strip():
                    continue
                has_mention = True
                if not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", target) or target == "all":
                    return ""
                parts.append(f" {target} ")
            else:
                parts.append("!")
        return "".join(parts).strip() if has_mention else message

    async def handle_wallet_command(self, message: str, event: AstrMessageEvent) -> str:
        user_id = str(event.get_sender_id()).strip()
        async with self.lock:
            if message == "狗币余额":
                balance = self.get_wallet(user_id)["balance"]
                return f"当前余额：{self.format_coins(balance)} 狗币。"

            if message == "签到":
                today = datetime.now(SIGN_IN_TZ).date()
                wallet = self.get_wallet(user_id)
                signed_on = wallet["signed_on"]
                if signed_on == today.isoformat():
                    return "你今天已经签到过了。"

                yesterday = (today - timedelta(days=1)).isoformat()
                streak = wallet.get("streak", 1) + 1 if signed_on == yesterday else 1
                reward = randint(1, 5)
                balance = wallet["balance"] + reward * 10
                self.save_wallet(user_id, {
                    "balance": balance,
                    "signed_on": today.isoformat(),
                    "streak": streak,
                })
                nickname = event.get_sender_name() or user_id
                return (
                    f"昵称：{nickname}\n"
                    f"连续签到天数：{streak} 天\n"
                    f"今日获得狗币：{reward}\n"
                    f"狗币余额：{self.format_coins(balance)}\n"
                    f"tis：{choice(SIGN_IN_QUOTES)}"
                )

            if not self.is_plugin_admin(event):
                return "权限不足，你不是本插件的管理员。"

            if message.startswith("添加狗币#"):
                message = self.resolve_credit_target(message, event)

            match = re.fullmatch(
                r"(添加狗币|扣除狗币)#\s*([A-Za-z0-9_-]{1,128})\s*#\s*([0-9]{1,12})(?:\.([0-9]))?",
                message,
            )
            if not match:
                return "格式：添加狗币#用户ID#数量、添加狗币#@用户#数量，或扣除狗币#用户ID#数量。数量最多一位小数。"
            action, target_id, whole, fraction = match.groups()
            amount = int(whole) * 10 + int(fraction or 0)
            if amount == 0:
                return "数量必须大于 0。"
            wallet = self.get_wallet(target_id)
            balance = wallet["balance"] + (amount if action == "添加狗币" else -amount)
            if balance < 0:
                return "目标用户狗币余额不足，扣除失败。"
            self.save_wallet(target_id, {**wallet, "balance": balance})
            return f"{action}成功。用户 {target_id} 的余额：{self.format_coins(balance)} 狗币。"

    # ========================================================
    # JSON 保存
    # ========================================================

    @staticmethod
    def save_json(path: Path, data):

        temp_path = path.with_suffix(".tmp")

        with open(
            temp_path,
            "w",
            encoding="utf-8"
        ) as f:

            json.dump(
                data,
                f,
                ensure_ascii=False,
                indent=4
            )

        os.replace(temp_path, path)

    # ========================================================
    # 数据加载
    # ========================================================

    def load_data(self):

        # ----------------------------------------------------
        # 初始化关键词数据库
        # ----------------------------------------------------

        if not self.replies_file.exists():
            self.save_json(self.replies_file, {})

        try:

            with open(
                self.replies_file,
                "r",
                encoding="utf-8"
            ) as f:

                data = json.load(f)

            if isinstance(data, dict):
                self.replies = {
                    str(k): str(v)
                    for k, v in data.items()
                }
            else:
                self.replies = {}

        except Exception as e:

            self.replies = {}

            print(
                f"[关键词问答] 关键词数据库读取失败：{e}"
            )

        if not self.admins_file.exists():
            self.save_json(self.admins_file, [])

        try:

            with open(
                self.admins_file,
                "r",
                encoding="utf-8"
            ) as f:

                data = json.load(f)

            if isinstance(data, list):

                self.admins = {
                    str(x).strip()
                    for x in data
                    if str(x).strip()
                    and str(x) != "在这里填写你的QQ号"
                }

            else:
                self.admins = set()

        except Exception as e:

            self.admins = set()

            print(
                f"[关键词问答] 管理员数据库读取失败：{e}"
            )

        # ----------------------------------------------------
        # 初始化群聊开关数据库
        # 默认所有群关闭
        # ----------------------------------------------------

        if not self.groups_file.exists():
            self.save_json(self.groups_file, [])

        try:

            with open(
                self.groups_file,
                "r",
                encoding="utf-8"
            ) as f:

                data = json.load(f)

            if isinstance(data, list):

                self.enabled_groups = {
                    str(x).strip()
                    for x in data
                    if str(x).strip()
                }

            else:
                self.enabled_groups = set()

        except Exception as e:

            self.enabled_groups = set()

            print(
                f"[关键词问答] 群聊状态数据库读取失败：{e}"
            )

        print("=" * 45)
        print("[关键词问答] 插件加载成功")
        print(f"[关键词问答] 关键词数量：{len(self.replies)}")
        print(f"[关键词问答] 管理员数量：{len(self.admins)}")
        print(f"[关键词问答] 已开启群聊数量：{len(self.enabled_groups)}")
        print("=" * 45)

    # ========================================================
    # 数据保存接口
    # ========================================================

    def save_replies(self):

        self.save_json(
            self.replies_file,
            self.replies
        )

    def save_admins(self):

        self.save_json(
            self.admins_file,
            sorted(self.admins)
        )

    def save_groups(self):

        self.save_json(
            self.groups_file,
            sorted(self.enabled_groups)
        )

    # ========================================================
    # 权限判断
    # ========================================================

    def is_plugin_admin(self, event: AstrMessageEvent) -> bool:

        return event.is_admin() or str(event.get_sender_id()).strip() in self.admins

    # ========================================================
    # 群聊状态判断
    # ========================================================

    def is_group_enabled(self, group_id) -> bool:

        if not group_id:
            return False

        return str(group_id) in self.enabled_groups

    # ========================================================
    # 消息监听
    # ========================================================

    @filter.event_message_type(filter.EventMessageType.ALL)
    async def on_message(self, event: AstrMessageEvent):

        message = (event.message_str or "").strip()

        if not message:
            return

        user_id = str(event.get_sender_id()).strip()

        group_id = event.get_group_id()

        if group_id:
            group_id = str(group_id).strip()

        if message == "我的ID":
            event.stop_event()
            yield event.plain_result(f"你的ID为：{user_id}")
            return

        if message in {"签到", "狗币余额"} or message.startswith(("添加狗币#", "扣除狗币#")):
            event.stop_event()
            yield event.plain_result(await self.handle_wallet_command(message, event))
            return

        # ====================================================
        # 一、添加插件管理员
        #
        # 指令：添加管理#ID
        # 权限：仅插件管理员
        # ====================================================

        if message.startswith("添加管理#"):

            event.stop_event()

            if not self.is_plugin_admin(event):

                yield event.plain_result(
                    "权限不足，你不是本插件的管理员。"
                )

                return

            target_id = message[len("添加管理#"):].strip()

            if not target_id:

                yield event.plain_result(
                    "请输入需要添加的用户ID。\n"
                    "格式：添加管理#ID"
                )

                return

            if len(target_id) > 128 or not re.fullmatch(
                r"[A-Za-z0-9_-]+",
                target_id
            ):

                yield event.plain_result(
                    "用户ID格式不正确。"
                )

                return

            async with self.lock:

                if target_id in self.admins:

                    yield event.plain_result(
                        f"用户 {target_id} 已经是插件管理员。"
                    )

                    return

                self.admins.add(target_id)

                self.save_admins()

            yield event.plain_result(
                "插件管理员添加成功！\n"
                f"管理员ID：{target_id}"
            )

            return

        # ====================================================
        # 二、删除插件管理员
        #
        # 指令：删除管理#ID
        # 权限：仅插件管理员
        # ====================================================

        if message.startswith("删除管理#"):

            event.stop_event()

            if not self.is_plugin_admin(event):

                yield event.plain_result(
                    "权限不足，你不是本插件的管理员。"
                )

                return

            target_id = message[len("删除管理#"):].strip()

            if not target_id:

                yield event.plain_result(
                    "请输入需要删除的用户ID。\n"
                    "格式：删除管理#ID"
                )

                return

            async with self.lock:

                if target_id not in self.admins:

                    yield event.plain_result(
                        f"用户 {target_id} 不是插件管理员。"
                    )

                    return

                self.admins.remove(target_id)

                self.save_admins()

            yield event.plain_result(
                "插件管理员删除成功！\n"
                f"已删除ID：{target_id}"
            )

            return

        # ====================================================
        # 三、开启当前群聊功能
        #
        # 指令：开启密码管理
        # 权限：插件管理员
        # 默认关闭
        # ====================================================

        if message == "开启密码管理":

            event.stop_event()

            if not group_id:

                yield event.plain_result(
                    "该指令只能在群聊中使用。"
                )

                return

            if not self.is_plugin_admin(event):

                yield event.plain_result(
                    "权限不足，你不是本插件的管理员。"
                )

                return

            async with self.lock:

                if group_id in self.enabled_groups:

                    yield event.plain_result(
                        "当前群聊的密码管理功能已经开启。"
                    )

                    return

                self.enabled_groups.add(group_id)

                self.save_groups()

            yield event.plain_result(
                "密码管理功能开启成功！\n"
                f"群聊ID：{group_id}\n"
                "本群现在可以录入关键词回答。"
            )

            return

        # ====================================================
        # 四、关闭当前群聊功能
        #
        # 指令：关闭密码管理
        # 权限：插件管理员
        # ====================================================

        if message == "关闭密码管理":

            event.stop_event()

            if not group_id:

                yield event.plain_result(
                    "该指令只能在群聊中使用。"
                )

                return

            if not self.is_plugin_admin(event):

                yield event.plain_result(
                    "权限不足，你不是本插件的管理员。"
                )

                return

            async with self.lock:

                if group_id not in self.enabled_groups:

                    yield event.plain_result(
                        "当前群聊的密码管理功能已经关闭。"
                    )

                    return

                self.enabled_groups.remove(group_id)

                self.save_groups()

            yield event.plain_result(
                "密码管理功能关闭成功！\n"
                f"群聊ID：{group_id}\n"
                "本群已停止录入关键词回答。"
            )

            return

        # ====================================================
        # 五、添加或修改关键词回答
        #
        # 指令：添加#关键词#回答
        # 权限：插件管理员。群聊录入需要开启当前群。
        # ====================================================

        if message.startswith("添加#"):

            event.stop_event()

            if not self.is_plugin_admin(event):

                yield event.plain_result(
                    "权限不足，你不是本插件的管理员，"
                    "无法添加或修改回答。"
                )

                return

            if group_id and not self.is_group_enabled(group_id):
                yield event.plain_result(
                    "当前群聊尚未开启密码管理功能。\n"
                    "请先发送：开启密码管理"
                )

                return

            parts = message.split("#", 2)

            if len(parts) != 3:

                yield event.plain_result(
                    "指令格式错误！\n"
                    "正确格式：添加#关键词#回答内容"
                )

                return

            keyword = parts[1].strip()
            answer = parts[2].strip()

            if not keyword:

                yield event.plain_result(
                    "关键词不能为空。"
                )

                return

            if not answer:

                yield event.plain_result(
                    "回答内容不能为空。"
                )

                return

            if len(keyword) > 100:

                yield event.plain_result(
                    "关键词不能超过100个字符。"
                )

                return

            if len(answer) > 10000:

                yield event.plain_result(
                    "回答内容不能超过10000个字符。"
                )

                return

            async with self.lock:

                is_update = keyword in self.replies

                self.replies[keyword] = answer

                self.save_replies()

            if is_update:

                yield event.plain_result(
                    "关键词回答修改成功！\n"
                    f"关键词：{keyword}"
                )

            else:

                yield event.plain_result(
                    "关键词添加成功！\n"
                    f"关键词：{keyword}"
                )

            return

        answer = self.replies.get(message)
        if answer is None:
            return

        event.stop_event()
        if group_id and not self.is_plugin_admin(event):
            yield event.plain_result(
                "暂不支持非管理员用户在群聊内获取密码，请在本机器人私信内重试"
            )
            return

        async with self.lock:
            wallet = self.get_wallet(user_id)
            balance = wallet["balance"]
            cost = 0 if self.is_plugin_admin(event) else ANSWER_COST
            if balance < cost:
                text = f"余额不足 {self.format_coins(cost)} 狗币。发送「签到」可领取狗币。"
            else:
                balance -= cost
                if cost:
                    self.save_wallet(user_id, {**wallet, "balance": balance})
                text = (
                    f"{answer}\n"
                    f"本次消耗：{self.format_coins(cost)}狗币，"
                    f"剩余狗币：{self.format_coins(balance)}"
                )

        yield event.plain_result(text)

    # ========================================================
    # 插件停止
    # ========================================================

    async def terminate(self):

        print("[关键词问答] 插件已停止")
