# 会话解析单测：完整 AstrBot 会话 ID 可含冒号，并转成宿主消息会话对象。
import sys
import types
import unittest
from unittest.mock import patch

from astrbot_plugin_openai_status.business.session import (
    parse_session,
    resolve_display_name,
    to_message_session,
)


class ParseSessionTest(unittest.TestCase):
    """页面与命令共用的会话 ID 解析规则。"""

    def test_group_session_with_colons(self):
        """平台 ID 与会话 ID 中的冒号都要原样保留。"""
        target = parse_session("feishu:tenant:GroupMessage:oc:chat")
        self.assertEqual(target.platform_id, "feishu:tenant")
        self.assertEqual(target.message_type, "GroupMessage")
        self.assertEqual(target.session_id, "oc:chat")
        self.assertEqual(str(target), "feishu:tenant:GroupMessage:oc:chat")

    def test_private_session(self):
        """私聊会话同样可解析，不限消息类型。"""
        target = parse_session("lark:FriendMessage:ou_123")
        self.assertEqual(target.message_type, "FriendMessage")
        self.assertEqual(target.session_id, "ou_123")

    def test_rejects_missing_message_type(self):
        """缺少 AstrBot 消息类型时拒绝，避免保存无法推送的目标。"""
        with self.assertRaises(ValueError):
            parse_session("napcat:123456")

    def test_rejects_blank_fragments(self):
        """任一段为空都不是完整会话 ID。"""
        with self.assertRaises(ValueError):
            parse_session(":GroupMessage:123")
        with self.assertRaises(ValueError):
            parse_session("napcat:GroupMessage:")


class MessageSessionTest(unittest.TestCase):
    """转换结果必须让 AstrBot 能按实例 ID 找到适配器。"""

    def test_builds_host_message_session(self):
        """用解析后的三段构造 MessageSession，而不是再次拆字符串。"""

        class FakeMessageType:
            def __init__(self, value: str) -> None:
                self.value = value

        class FakeMessageSession:
            def __init__(self, platform_name, message_type, session_id) -> None:
                self.platform_name = platform_name
                self.message_type = message_type
                self.session_id = session_id

        platform = types.SimpleNamespace(
            MessageSession=FakeMessageSession, MessageType=FakeMessageType
        )
        modules = {"astrbot.api.platform": platform}
        target = parse_session("feishu:tenant:GroupMessage:oc:chat")
        with patch.dict(sys.modules, modules):
            session = to_message_session(target)
        self.assertEqual(session.platform_name, "feishu:tenant")
        self.assertEqual(session.message_type.value, "GroupMessage")
        self.assertEqual(session.session_id, "oc:chat")


class DisplayNameTest(unittest.TestCase):
    """会话展示名遵循 AstrBot 的别名优先级。"""

    def test_user_alias_wins(self):
        """手动别名优先于自动名称。"""
        self.assertEqual(
            resolve_display_name("napcat:GroupMessage:1", "管理员别名", "平台群名"),
            "管理员别名",
        )

    def test_auto_name_then_session_id(self):
        """自动名称为空时回退完整会话 ID。"""
        self.assertEqual(
            resolve_display_name("napcat:GroupMessage:1", "", "平台群名"),
            "平台群名",
        )
        self.assertEqual(
            resolve_display_name("napcat:GroupMessage:1", "", ""),
            "napcat:GroupMessage:1",
        )


if __name__ == "__main__":
    unittest.main()
