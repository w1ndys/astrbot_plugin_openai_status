# 业务层会话解析：解析完整 AstrBot 会话 ID，并构造宿主可识别的会话对象。
from ..entity.models import SessionTarget

# AstrBot 当前支持的消息类型；按分隔标记定位，避免平台实例和会话名中的冒号被误拆。
_MESSAGE_TYPES = ("GroupMessage", "FriendMessage", "OtherMessage")


def parse_session(value: str) -> SessionTarget:
    """把完整会话 ID 拆成平台、消息类型与会话标识；格式不符时抛 ValueError。"""
    # 只接受字符串，避免把页面里的数字错误当成合法会话
    if not isinstance(value, str) or not value:
        raise ValueError("请填写完整的会话 ID 字符串")
    origin = value.strip()
    # 空串、过长或含空白/控制字符的 ID 无法稳定传给 AstrBot
    if not origin or len(origin) > 512:
        raise ValueError("请输入完整的 AstrBot 会话 ID")
    if any(not char.isprintable() or char.isspace() for char in origin):
        raise ValueError("会话 ID 不能包含空白或控制字符")
    # 按消息类型标记拆分，平台实例和会话标识自身可以含冒号
    for message_type in _MESSAGE_TYPES:
        marker = f":{message_type}:"
        index = origin.find(marker)
        # 标记不在中间或任一侧为空，都不能形成完整会话 ID
        if index <= 0 or index + len(marker) >= len(origin):
            continue
        return SessionTarget(
            platform_id=origin[:index],
            message_type=message_type,
            session_id=origin[index + len(marker) :],
        )
    raise ValueError("会话 ID 必须包含 GroupMessage、FriendMessage 或 OtherMessage")


def resolve_display_name(
    session: str,
    user_alias: str | None = None,
    auto_name: str | None = None,
) -> str:
    """按 AstrBot 规则选择展示名；手动别名优先，最后回退到完整会话 ID。"""
    # 手动别名是管理员明确指定的名称，优先于平台自动发现的名称
    if isinstance(user_alias, str) and user_alias.strip():
        return user_alias.strip()
    # 自动名称来自收到消息时记录的群名或私聊昵称
    if isinstance(auto_name, str) and auto_name.strip():
        return auto_name.strip()
    # 没有任何别名时保留完整会话 ID，页面仍能辨认推送目标
    return session


def to_message_session(target: SessionTarget):
    """转成 AstrBot 的 MessageSession，保留平台实例与会话标识中的冒号。"""
    # 延迟导入，纯解析与单元测试不需要安装 AstrBot
    from astrbot.api.platform import MessageSession, MessageType

    return MessageSession(
        target.platform_id,
        MessageType(target.message_type),
        target.session_id,
    )
