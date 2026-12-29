# 入口层测试：先注入最小 astrbot 替身，再导入 main，覆盖命令分支与 Web API 校验。
# 替身只实现被调用的接口；AstrBot 真实接口变化时这里需要同步。
import logging
import sys
import tempfile
import types
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import AsyncMock, patch

from astrbot_plugin_openai_status.data import history_store, subscription_store
from astrbot_plugin_openai_status.entity.models import Snapshot, StatusEvent


class FakeFilter:
    """替代 filter，command 装饰器原样返回函数。"""

    def command(self, *_args, **_kwargs):
        def decorator(func):
            return func

        return decorator


class FakeEvent:
    """替代 AstrMessageEvent，只提供命令处理用到的字段。"""

    def __init__(self, message_str: str, session: str) -> None:
        self.message_str = message_str
        self.unified_msg_origin = session
        self.stopped = False

    def plain_result(self, text: str) -> str:
        return text

    def stop_event(self) -> None:
        self.stopped = True


class FakeContext:
    """替代 Context，只记录注册的路由。"""

    def __init__(self) -> None:
        self.routes: list[tuple[str, object, list[str], str]] = []
        self.aliases: list[types.SimpleNamespace] = []

    def register_web_api(self, route, handler, methods, desc) -> None:
        self.routes.append((route, handler, methods, desc))

    def get_db(self):
        return self

    async def get_umo_aliases(self, sessions: list[str]):
        """按 UMO 列表返回测试预置的别名记录。"""
        return [alias for alias in self.aliases if alias.umo in sessions]


class FakeStar:
    """替代 Star，提供 context 与 logger。"""

    def __init__(self, context, config=None) -> None:
        self.context = context
        self.logger = logging.getLogger("test-plugin")


class FakeConfig(dict):
    """替代 AstrBotConfig，保存时合并并记录调用。"""

    def __init__(self, values=None) -> None:
        super().__init__(values or {})
        self.saved: list[dict] = []

    def save_config(self, replace_config=None) -> None:
        if replace_config:
            self.update(replace_config)
        self.saved.append(dict(self))


class FakeQuery:
    """替代 request.query，支持 type=int 的取值。"""

    def __init__(self) -> None:
        self.params: dict[str, str] = {}

    def get(self, name, default=None, type=None):
        value = self.params.get(name, default)
        if type is None or value is default:
            return value
        try:
            return type(value)
        except (TypeError, ValueError):
            return default


class FakeRequest:
    """替代 request 代理，用例直接改 payload 与 query。"""

    def __init__(self) -> None:
        self.payload: dict = {}
        self.query = FakeQuery()

    async def json(self, default=None):
        return self.payload


class FakeMessageChain:
    """替代 MessageChain，只保存正文。"""

    def message(self, text: str) -> "FakeMessageChain":
        self.text = text
        return self


class FakeMessageSession:
    """替代 MessageSession，只校验三段与消息类型。"""

    @staticmethod
    def from_str(value: str) -> "FakeMessageSession":
        parts = value.split(":", 2)
        if len(parts) != 3 or not all(parts):
            raise ValueError("bad session")
        if parts[1] not in ("GroupMessage", "FriendMessage"):
            raise ValueError("bad type")
        return FakeMessageSession()


def _install_astrbot_fakes() -> None:
    """把 astrbot 的最小模块树塞进 sys.modules，供 main 导入。"""
    astrbot = types.ModuleType("astrbot")
    api = types.ModuleType("astrbot.api")
    api.logger = logging.getLogger("astrbot")
    event = types.ModuleType("astrbot.api.event")
    event.AstrMessageEvent = FakeEvent
    event.MessageChain = FakeMessageChain
    event.filter = FakeFilter()
    star = types.ModuleType("astrbot.api.star")
    star.Context = FakeContext
    star.Star = FakeStar
    web = types.ModuleType("astrbot.api.web")
    web.request = FakeRequest()

    def json_response(data=None, **kwargs):
        return {"data": data, "status_code": kwargs.get("status_code", 200)}

    def error_response(message, status_code=400, data=None, **kwargs):
        return {
            "status": "error",
            "message": message,
            "data": data,
            "status_code": status_code,
        }

    web.json_response = json_response
    web.error_response = error_response

    core = types.ModuleType("astrbot.core")
    platform = types.ModuleType("astrbot.core.platform")
    message_session = types.ModuleType("astrbot.core.platform.message_session")
    message_session.MessageSession = FakeMessageSession

    astrbot.api = api
    api.event = event
    api.star = star
    api.web = web
    astrbot.core = core
    core.platform = platform
    platform.message_session = message_session
    sys.modules.update(
        {
            "astrbot": astrbot,
            "astrbot.api": api,
            "astrbot.api.event": event,
            "astrbot.api.star": star,
            "astrbot.api.web": web,
            "astrbot.core": core,
            "astrbot.core.platform": platform,
            "astrbot.core.platform.message_session": message_session,
        }
    )


_install_astrbot_fakes()

from astrbot_plugin_openai_status import main as main_module  # noqa: E402


DEFAULT_CONFIG = {
    "enabled": False,
    "poll_interval_seconds": 60,
    "notify_enabled": True,
    "history_retention_days": 30,
    "display_timezone": "Asia/Shanghai",
}


class PluginTestCase(unittest.IsolatedAsyncioTestCase):
    """共用临时库、假配置与假请求。"""

    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        self.db_path = Path(self.temp_dir.name) / "test.db"
        self.context = FakeContext()
        self.config = FakeConfig(DEFAULT_CONFIG)
        self.path_patch = patch.object(main_module, "get_db_path", return_value=self.db_path)
        self.path_patch.start()
        self.plugin = main_module.Plugin(self.context, self.config)
        self.web = sys.modules["astrbot.api.web"]
        self.web.request.payload = {}
        self.web.request.query.params = {}

    def tearDown(self) -> None:
        self.path_patch.stop()
        self.plugin.conn.close()
        self.temp_dir.cleanup()

    def set_enabled(self, enabled: bool, notify: bool = True) -> None:
        """改监控总开关，模拟页面保存后的内存配置。"""
        self.plugin.monitor.config = replace(
            self.plugin.monitor.config, enabled=enabled, notify_enabled=notify
        )


class RouteTest(PluginTestCase):
    """构造时可以注册全部路由。"""

    def test_registers_eight_routes(self):
        """8 条 Web API 全部登记，路径都带插件名前缀。"""
        self.assertEqual(len(self.context.routes), 8)
        for route, _, _, _ in self.context.routes:
            self.assertTrue(route.startswith("/astrbot_plugin_openai_status/"))


class SettingsTest(PluginTestCase):
    """读写配置的校验与热更新。"""

    async def test_invalid_timezone_returns_400(self):
        """IANA 名称非法时整单 400，配置不变。"""
        self.web.request.payload = {"display_timezone": "UTC+8"}
        result = await self.plugin.page_save_settings()
        self.assertEqual(result["status_code"], 400)
        self.assertEqual(self.plugin.monitor.config.display_timezone, "Asia/Shanghai")

    async def test_valid_settings_saved_and_applied(self):
        """合法值写入配置、替换内存配置并重启轮询。"""
        self.web.request.payload = {
            "enabled": False,
            "poll_interval_seconds": 120,
            "notify_enabled": False,
            "history_retention_days": 7,
            "display_timezone": "UTC",
        }
        result = await self.plugin.page_save_settings()
        self.assertEqual(result["status_code"], 200)
        self.assertEqual(self.plugin.monitor.config.poll_interval_seconds, 120)
        self.assertEqual(self.plugin.monitor.config.display_timezone, "UTC")
        self.assertTrue(self.config.saved)

    async def test_status_hides_snapshot_when_disabled(self):
        """总开关关闭时状态接口不返回旧快照。"""
        self.set_enabled(False)
        result = await self.plugin.page_get_status()
        self.assertEqual(result["data"], {"enabled": False, "snapshot": None})

    async def test_status_includes_components_and_message(self):
        """状态接口把组件名与最新进展一起返回给页面。"""
        self.set_enabled(True)
        self.plugin.monitor._snapshot = Snapshot(
            status="abnormal",
            events=[
                StatusEvent(
                    change_id="01ABC",
                    change_type="incident",
                    title="事件",
                    status="investigating",
                    link="https://status.openai.com/incidents/01ABC",
                    components=["Chat Completions"],
                    message="We are investigating.",
                )
            ],
            fetched_at="2026-10-21T00:00:00Z",
        )
        result = await self.plugin.page_get_status()
        event = result["data"]["snapshot"]["events"][0]
        self.assertEqual(event["components"], ["Chat Completions"])
        self.assertEqual(event["message"], "We are investigating.")
        self.assertEqual(event["change_id"], "01ABC")


class SubscriptionApiTest(PluginTestCase):
    """页面新增、编辑、删除订阅。"""

    async def test_create_rejects_bad_session(self):
        """不是完整 AstrBot 会话 ID 时返回 400。"""
        self.web.request.payload = {"session": "abc"}
        result = await self.plugin.page_create_subscription()
        self.assertEqual(result["status_code"], 400)

    async def test_create_rejects_duplicate(self):
        """同一会话重复新增返回 400。"""
        subscription_store.create(self.plugin.conn, "aiocqhttp:GroupMessage:1", "", True)
        self.web.request.payload = {"session": "aiocqhttp:GroupMessage:1"}
        result = await self.plugin.page_create_subscription()
        self.assertEqual(result["status_code"], 400)

    async def test_create_accepts_any_platform_and_private_session(self):
        """页面可保存非 OneBot 私聊会话，平台 ID 中的冒号原样保留。"""
        session = "feishu:tenant:FriendMessage:ou_123"
        self.web.request.payload = {"session": session, "note": "私聊", "enabled": False}
        result = await self.plugin.page_create_subscription()
        self.assertEqual(result["status_code"], 200)
        stored = subscription_store.get_by_session(self.plugin.conn, session)
        self.assertIsNotNone(stored)
        self.assertEqual(stored.note, "私聊")

    async def test_list_returns_full_session_id(self):
        """列表同时返回名称与完整会话 ID，名称优先使用手动别名。"""
        session = "lark:FriendMessage:ou_123"
        subscription_store.create(self.plugin.conn, session, "私聊", True)
        self.context.aliases = [
            types.SimpleNamespace(
                umo=session,
                user_alias="管理员别名",
                auto_name="平台自动名称",
            )
        ]
        result = await self.plugin.page_list_subscriptions()
        item = result["data"]["subscriptions"][0]
        self.assertEqual(item["session"], session)
        self.assertEqual(item["display_name"], "管理员别名")

    async def test_list_falls_back_to_auto_name_then_session_id(self):
        """没有手动别名时用自动名称，两者都没有才回退会话 ID。"""
        named = "napcat:GroupMessage:1"
        unnamed = "lark:FriendMessage:2"
        subscription_store.create(self.plugin.conn, named, "", True)
        subscription_store.create(self.plugin.conn, unnamed, "", True)
        self.context.aliases = [
            types.SimpleNamespace(umo=named, user_alias="", auto_name="测试群")
        ]
        result = await self.plugin.page_list_subscriptions()
        items = {item["session"]: item for item in result["data"]["subscriptions"]}
        self.assertEqual(items[named]["display_name"], "测试群")
        self.assertEqual(items[unnamed]["display_name"], unnamed)

    async def test_list_falls_back_when_alias_lookup_fails(self):
        """别名读取失败时仍返回订阅，并用完整会话 ID 作为展示名。"""
        session = "lark:FriendMessage:ou_fail"
        subscription_store.create(self.plugin.conn, session, "", True)
        self.context.get_umo_aliases = AsyncMock(side_effect=RuntimeError("db down"))
        result = await self.plugin.page_list_subscriptions()
        item = result["data"]["subscriptions"][0]
        self.assertEqual(item["display_name"], session)

    async def test_edit_preserves_other_platform_and_rejects_conflict(self):
        """同号群分开保存，改址冲突返回 400，删除与开关只影响目标行。"""
        left = "snowluma:GroupMessage:123"
        right = "second:GroupMessage:123"
        for session in (left, right):
            self.web.request.payload = {"session": session}
            result = await self.plugin.page_create_subscription()
            self.assertEqual(result["status_code"], 200)
        self.web.request.payload = {"session": left}
        result = await self.plugin.page_update_subscription("2")
        self.assertEqual(result["status_code"], 400)
        self.web.request.payload = {"enabled": False}
        result = await self.plugin.page_update_subscription("2")
        self.assertEqual(result["status_code"], 200)
        self.assertFalse(subscription_store.get_by_session(self.plugin.conn, right).enabled)
        self.assertTrue(subscription_store.get_by_session(self.plugin.conn, left).enabled)
        await self.plugin.page_delete_subscription("2")
        self.assertIsNone(subscription_store.get_by_session(self.plugin.conn, right))

    async def test_update_missing_returns_404(self):
        """编辑不存在的订阅返回 404。"""
        self.web.request.payload = {"note": "x"}
        result = await self.plugin.page_update_subscription("99")
        self.assertEqual(result["status_code"], 404)

    async def test_delete_missing_returns_404(self):
        """删除不存在的订阅返回 404。"""
        result = await self.plugin.page_delete_subscription("99")
        self.assertEqual(result["status_code"], 404)


class CommandTest(PluginTestCase):
    """oaistatus 命令分支。"""

    async def collect(
        self,
        sub: str,
        message: str = "oaistatus 帮助",
        session: str = "aiocqhttp:GroupMessage:1",
    ) -> list[str]:
        """跑一次命令，收集所有回复文本。"""
        event = FakeEvent(message, session)
        return [item async for item in self.plugin.oaistatus(event, sub)]

    async def test_command_stops_llm(self):
        """命令处理完调用 stop_event，阻止继续进入 LLM。"""
        event = FakeEvent("oaistatus 帮助", "aiocqhttp:GroupMessage:1")
        _ = [item async for item in self.plugin.oaistatus(event, "帮助")]
        self.assertTrue(event.stopped)

    async def test_help_uses_actual_command_name(self):
        """指令被改名后，帮助使用实际 token。"""
        messages = await self.collect("帮助", "oaihelp 帮助")
        self.assertIn("oaihelp", messages[0])
        self.assertNotIn("oaistatus", messages[0])

    async def test_status_when_monitor_disabled(self):
        """监控关闭时查状态回“监控已关闭”。"""
        self.set_enabled(False)
        messages = await self.collect("", "oaistatus")
        self.assertEqual(messages, ["监控已关闭。"])

    async def test_on_when_global_disabled_only_writes_subscription(self):
        """全局关闭时开启只写订阅，不查询也不推送。"""
        self.set_enabled(False)
        messages = await self.collect("开", "oaistatus 开")
        self.assertEqual(messages, ["已开启，全局通知关闭，暂不推送。"])
        stored = subscription_store.get_by_session(
            self.plugin.conn, "aiocqhttp:GroupMessage:1"
        )
        self.assertIsNotNone(stored)
        self.assertEqual(stored.note, "")

    async def test_on_success_has_no_extra_reply(self):
        """开启成功时确认消息就是回复，命令不再多发一条。"""
        self.set_enabled(True)
        self.plugin.monitor.push_summary = AsyncMock(return_value=True)
        messages = await self.collect("开", "oaistatus 开")
        self.assertEqual(messages, [])

    async def test_on_query_failure_replies(self):
        """主动查询失败时回“已开启，但暂时取不到状态”。"""
        self.set_enabled(True)
        self.plugin.monitor.push_summary = AsyncMock(return_value=False)
        messages = await self.collect("开", "oaistatus 开")
        self.assertEqual(messages, ["已开启，但暂时取不到状态。"])

    async def test_private_chat_can_subscribe(self):
        """非 OneBot 私聊也能用完整会话 ID 订阅与关闭。"""
        session = "work:tenant:FriendMessage:ou_1"
        self.set_enabled(False)
        messages = await self.collect("开", "oaistatus 开", session)
        self.assertEqual(messages, ["已开启，全局通知关闭，暂不推送。"])
        stored = subscription_store.get_by_session(
            self.plugin.conn, session
        )
        self.assertIsNotNone(stored)
        messages = await self.collect("关", "oaistatus 关", session)
        self.assertEqual(messages, ["已关闭本会话通知。"])

    async def test_off_without_subscription(self):
        """从没订阅过时关闭回“本会话还没有订阅”。"""
        messages = await self.collect("关", "oaistatus 关")
        self.assertEqual(messages, ["本会话还没有订阅。"])


class ChangesApiTest(PluginTestCase):
    """变更记录分页参数保护。"""

    async def test_clamps_page_and_size(self):
        """页码与页大小小于 1 时回到默认值。"""
        event = StatusEvent(
            change_id="01ABC",
            change_type="incident",
            title="事件",
            status="investigating",
            link="https://status.openai.com/incidents/01ABC",
            components=[],
            message="",
        )
        history_store.record_change(self.plugin.conn, event, "2026-10-21T00:00:00Z")
        self.web.request.query.params = {"page": "0", "size": "0"}
        result = await self.plugin.page_list_changes()
        self.assertEqual(result["data"]["page"], 1)
        self.assertEqual(result["data"]["size"], 20)
        self.assertEqual(result["data"]["total"], 1)


if __name__ == "__main__":
    unittest.main()
