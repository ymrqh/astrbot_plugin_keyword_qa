import asyncio
import json
import os
import re
from datetime import datetime, timedelta, timezone
from random import randint
from pathlib import Path

from astrbot.api.event import filter, AstrMessageEvent
from astrbot.api.star import Context, Star


# ============================================================
# 关键词自动问答插件
# 插件版本：v1.2.0
# 适用：AstrBot v4.3.5
# ============================================================


# 第一次安装时，在这里填写初始插件管理员的用户ID
# 例如：
# INITIAL_ADMINS = {"123456789"}
#
# 注意：这里填写 AstrBot 实际获取到的 sender_id
INITIAL_ADMINS = set()


ANSWER_COST = 15  # 余额以 0.1 狗币为单位保存
SIGN_IN_TZ = timezone(timedelta(hours=8))


class Main(Star):

    def __init__(self, context: Context):
        super().__init__(context)

        # ====================================================
        # 数据目录
        # ====================================================

        self.data_dir = Path(__file__).resolve().parent / "data"
        self.data_dir.mkdir(parents=True, exist_ok=True)

        self.replies_file = self.data_dir / "replies.json"
        self.admins_file = self.data_dir / "admins.json"
        self.groups_file = self.data_dir / "groups.json"

        # 数据操作锁
        self.lock = asyncio.Lock()

        # 数据
        self.replies = {}
        self.admins = set()
        self.enabled_groups = set()

        # 初始化数据
        self.load_data()
        self.wallets_file = self.data_dir / "dogcoins.json"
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

    async def handle_wallet_command(self, message: str, user_id: str) -> str:
        async with self.lock:
            if message == "狗币余额":
                balance = self.get_wallet(user_id)["balance"]
                return f"当前余额：{self.format_coins(balance)} 狗币。"

            if message == "签到":
                today = datetime.now(SIGN_IN_TZ).date().isoformat()
                wallet = self.get_wallet(user_id)
                if wallet["signed_on"] == today:
                    return "你今天已经签到过了。"
                reward = randint(1, 5)
                balance = wallet["balance"] + reward * 10
                self.save_wallet(user_id, {"balance": balance, "signed_on": today})
                return f"签到成功，获得 {reward} 狗币。余额：{self.format_coins(balance)} 狗币。"

            if not self.is_plugin_admin(user_id):
                return "权限不足，你不是本插件的管理员。"

            match = re.fullmatch(
                r"(添加狗币|扣除狗币)#\s*([A-Za-z0-9_-]{1,128})\s*#\s*([0-9]{1,12})(?:\.([0-9]))?",
                message,
            )
            if not match:
                return "格式：添加狗币#用户ID#数量 或 扣除狗币#用户ID#数量。数量最多一位小数。"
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

        # ----------------------------------------------------
        # 初始化管理员数据库
        #
        # 只有首次创建时才导入 INITIAL_ADMINS。
        # 后续以 admins.json 为准，避免删除管理员后
        # 重启又自动恢复。
        # ----------------------------------------------------

        if not self.admins_file.exists():

            initial_admins = {
                str(x).strip()
                for x in INITIAL_ADMINS
                if str(x).strip()
                and str(x) != "在这里填写你的QQ号"
            }

            self.save_json(
                self.admins_file,
                sorted(initial_admins)
            )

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

    def is_plugin_admin(self, user_id: str) -> bool:

        return str(user_id).strip() in self.admins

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

        if message in {"签到", "狗币余额"} or message.startswith(("添加狗币#", "扣除狗币#")):
            event.stop_event()
            yield event.plain_result(await self.handle_wallet_command(message, user_id))
            return

        # ====================================================
        # 一、添加插件管理员
        #
        # 指令：添加管理#ID
        # 权限：仅插件管理员
        # ====================================================

        if message.startswith("添加管理#"):

            event.stop_event()

            if not self.is_plugin_admin(user_id):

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

            if not self.is_plugin_admin(user_id):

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

                # 不允许删除最后一名管理员
                if len(self.admins) <= 1:

                    yield event.plain_result(
                        "无法删除最后一位插件管理员。"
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

            if not self.is_plugin_admin(user_id):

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

            if not self.is_plugin_admin(user_id):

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
        # 权限：插件管理员 + 当前群已开启
        # ====================================================

        if message.startswith("添加#"):

            event.stop_event()

            if not self.is_plugin_admin(user_id):

                yield event.plain_result(
                    "权限不足，你不是本插件的管理员，"
                    "无法添加或修改回答。"
                )

                return

            if not group_id:

                yield event.plain_result(
                    "关键词只能在群聊中添加。"
                )

                return

            if not self.is_group_enabled(group_id):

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

        if group_id:
            return

        answer = self.replies.get(message)
        if answer is None:
            return

        event.stop_event()
        result = event.plain_result(answer)
        async with self.lock:
            if not self.is_plugin_admin(user_id):
                wallet = self.get_wallet(user_id)
                balance = wallet["balance"]
                if balance < ANSWER_COST:
                    result = event.plain_result("余额不足 1.5 狗币。发送「签到」可领取狗币。")
                else:
                    self.save_wallet(user_id, {**wallet, "balance": balance - ANSWER_COST})

        yield result

    # ========================================================
    # 插件停止
    # ========================================================

    async def terminate(self):

        print("[关键词问答] 插件已停止")
