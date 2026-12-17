"""Gửi tin Telegram "giống người thật": văn bản thuần, gõ phím tự nhiên, đúng chủ đề (topic).

- parse_mode=None: Telethon mặc định parse Markdown → chuỗi như `__`, `**`, `[..](..)`, username có dấu `_`
  có thể bị biến dạng. Gửi văn bản thuần để Telegram tự nhận diện #hashtag, @mention, link y như app chính chủ.
- Trạng thái "đang nhập..." hiện đúng trong chủ đề (top_msg_id) thay vì ở General.
"""
from __future__ import annotations

import asyncio
import random
from typing import Any

from telethon import TelegramClient, errors, functions, types

# Lỗi Telegram cho biết chủ đề không đăng được (đóng / bị xoá / sai id).
TOPIC_CLOSED_CODES = {"TOPIC_CLOSED"}
TOPIC_GONE_CODES = {"TOPIC_DELETED", "TOPIC_ID_INVALID"}


def rpc_code(exc: BaseException) -> str:
    """Mã lỗi Telegram dạng TOPIC_CLOSED, CHAT_WRITE_FORBIDDEN..."""
    return str(getattr(exc, "message", "") or type(exc).__name__).upper()


def typing_seconds(text: str, t_min: float, t_max: float) -> float:
    """Thời gian "gõ phím" tỉ lệ với độ dài tin (mặc định 3–8 giây) + chút ngẫu nhiên."""
    t_min = max(1.0, t_min)
    t_max = max(t_min, t_max)
    return min(t_max, max(t_min, len(text or "") / 18)) + random.uniform(0, 1.5)


async def typing_pause(client: TelegramClient, entity: Any, seconds: float, topic_id: int | None = None) -> None:
    """Hiện "đang nhập..." trong `seconds` giây (đúng chủ đề nếu có) rồi mới gửi."""
    if not topic_id or topic_id == 1:
        async with client.action(entity, "typing"):
            await asyncio.sleep(seconds)
        return
    peer = await client.get_input_entity(entity)
    loop = asyncio.get_running_loop()
    end = loop.time() + seconds
    while True:
        try:
            await client(functions.messages.SetTypingRequest(
                peer=peer, action=types.SendMessageTypingAction(), top_msg_id=topic_id))
        except errors.RPCError:
            pass  # typing chỉ là hiệu ứng, lỗi thì bỏ qua
        left = end - loop.time()
        if left <= 0:
            break
        await asyncio.sleep(min(4.5, left))  # Telegram tự tắt typing sau ~5 giây → nhắc lại
    try:
        await client(functions.messages.SetTypingRequest(
            peer=peer, action=types.SendMessageCancelAction(), top_msg_id=topic_id))
    except errors.RPCError:
        pass


async def send_text(client: TelegramClient, entity: Any, text: str, *, reply_to: int | None = None) -> Any:
    """Gửi văn bản thuần, tắt xem trước link (link, @bot không bung khung preview)."""
    return await client.send_message(entity, text, reply_to=reply_to, link_preview=False, parse_mode=None)


def topic_reply_to(topic_id: Any) -> int | None:
    """id chủ đề → giá trị reply_to khi gửi (General / không có chủ đề = None)."""
    try:
        tid = int(topic_id or 0)
    except (TypeError, ValueError):
        return None
    return tid if tid > 1 else None
