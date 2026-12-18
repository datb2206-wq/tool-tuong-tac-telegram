"""Gửi tin Telegram "giống người thật": văn bản thuần, gõ phím tự nhiên, đúng chủ đề (topic).

- parse_mode=None: Telethon mặc định parse Markdown → chuỗi như `__`, `**`, `[..](..)`, username có dấu `_`
  có thể bị biến dạng. Gửi văn bản thuần để Telegram tự nhận diện #hashtag, @mention, link y như app chính chủ.
- Trạng thái "đang nhập..." hiện đúng trong chủ đề (top_msg_id) thay vì ở General.
"""
from __future__ import annotations

import asyncio
import logging
import random
import re
import time
from typing import Any, Awaitable

from telethon import TelegramClient, errors, functions, types

logger = logging.getLogger("crm.send")

# Lỗi Telegram cho biết chủ đề không đăng được (đóng / bị xoá / sai id).
TOPIC_CLOSED_CODES = {"TOPIC_CLOSED"}
TOPIC_GONE_CODES = {"TOPIC_DELETED", "TOPIC_ID_INVALID"}


try:  # lớp lỗi Telethon → mã gốc Telegram (VD ChatWriteForbiddenError → CHAT_WRITE_FORBIDDEN)
    from telethon.errors.rpcerrorlist import rpc_errors_dict as _RPC_DICT
    _CLS_CODE = {cls: code for code, cls in _RPC_DICT.items()}
except Exception:  # noqa: BLE001
    _CLS_CODE = {}


def rpc_code(exc: BaseException) -> str:
    """Mã lỗi Telegram dạng TOPIC_CLOSED, CHAT_WRITE_FORBIDDEN...

    Lưu ý: lỗi Telethon có lớp riêng chỉ giữ `message` chung của lớp cha (FORBIDDEN, BAD_REQUEST...),
    nên phải tra ngược từ lớp ra mã gốc; lỗi dạng FLOOD_WAIT_X / SLOWMODE_WAIT_X lấy từ tên lớp.
    """
    cls = type(exc)
    if cls in _CLS_CODE:
        return _CLS_CODE[cls]
    name = cls.__name__
    if isinstance(exc, errors.RPCError) and name.endswith("Error") and name not in (
            "RPCError", "BadRequestError", "ForbiddenError", "UnauthorizedError", "FloodError",
            "NotFoundError", "AuthKeyError", "ServerError", "TimedOutError", "InvalidDCError"):
        code = re.sub(r"(?<!^)(?=[A-Z])", "_", name[:-5]).upper()  # FloodWaitError → FLOOD_WAIT
        return {"SLOW_MODE_WAIT": "SLOWMODE_WAIT"}.get(code, code)
    return str(getattr(exc, "message", "") or name).upper()


NO_MESSAGE_CODE = "NO_MESSAGE_RETURNED"
NO_MESSAGE_NOTE = ("Telegram đã nhận lệnh gửi nhưng KHÔNG trả về tin vừa đăng (send_message trả về None): tin có thể "
                   "đã bị bot chống spam / admin nhóm xoá ngay, hoặc bị Telegram lọc vì tài khoản đang bị hạn chế. "
                   "Mở nhóm/chủ đề để kiểm tra tin có hiện không.")


def message_id(sent: Any) -> int | None:
    """id tin vừa gửi; None nếu Telethon không lấy được tin từ phản hồi của Telegram."""
    return getattr(sent, "id", None) if sent is not None else None


def describe_exc(exc: BaseException) -> str:
    """Nguyên văn lỗi + nguồn: Telegram API trả về (RPCError) hay lỗi phía tool/mạng."""
    if isinstance(exc, errors.RPCError):
        return f"{type(exc).__name__} [{rpc_code(exc)}] — Telegram API trả về: {exc}"
    return f"{type(exc).__name__} — lỗi phía tool/kết nối (chưa tới Telegram hoặc không rõ): {exc}"


def text_features(text: str) -> str:
    """Tóm tắt nội dung để log (tool KHÔNG lọc/chặn theo từ khoá, hashtag hay @mention)."""
    tags = re.findall(r"#\w+", text or "")
    mentions = re.findall(r"@\w{3,}", text or "")
    links = re.findall(r"(?:https?://|t\.me/)\S+", text or "", re.I)
    return (f"{len(text or '')} ký tự, #hashtag={tags or 0}, @mention={mentions or 0}, link={len(links)}, "
            "gửi văn bản thuần (parse_mode=None, link_preview=False)")


class SendTrace:
    """Ghi lại TỪNG BƯỚC của 1 lần gửi (console + gắn vào exception) để biết lỗi xảy ra ở đâu.

    Khi một bước lỗi, exception được gắn thêm `send_trace` (chuỗi các bước) và `send_step` (bước lỗi).
    `sent` = True chỉ khi send_message đã thành công.
    """

    def __init__(self, label: str, text: str = "") -> None:
        self.label = label
        self.steps: list[str] = []
        self.sent = False
        logger.info("[%s] BẮT ĐẦU gửi: %s", label, text_features(text))

    async def run(self, step: str, aw: Awaitable[Any]) -> Any:
        t0 = time.monotonic()
        try:
            result = await aw
        except asyncio.CancelledError:
            raise
        except BaseException as exc:  # noqa: BLE001 — ghi lại rồi ném tiếp nguyên trạng
            took = time.monotonic() - t0
            self.steps.append(f"{step} ✗ ({took:.1f}s) {describe_exc(exc)}")
            logger.warning("[%s] Bước «%s» LỖI sau %.1fs: %s", self.label, step, took, describe_exc(exc))
            try:
                exc.send_trace = self.text()  # type: ignore[attr-defined]
                exc.send_step = step  # type: ignore[attr-defined]
            except Exception:  # noqa: BLE001
                pass
            raise
        took = time.monotonic() - t0
        self.steps.append(f"{step} ✓ ({took:.1f}s)")
        logger.info("[%s] Bước «%s» OK (%.1fs)", self.label, step, took)
        return result

    def text(self) -> str:
        return " → ".join(self.steps) or "(chưa chạy bước nào)"


def trace_of(exc: BaseException) -> str:
    """Chuỗi các bước đã chạy trước khi lỗi (nếu có) + kết luận tin đã lên Telegram hay chưa."""
    trace = getattr(exc, "send_trace", "")
    step = getattr(exc, "send_step", "")
    if not trace:
        return ""
    verdict = ("tin CHƯA được đăng (Telegram từ chối lệnh gửi)" if "send_message" in step
               else "tin CHƯA được gửi (lỗi trước bước send_message)")
    return f"Các bước: {trace} ⇒ {verdict}"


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
    """Gửi văn bản thuần, tắt xem trước link (link, @bot không bung khung preview).

    Có thể trả về None: Telegram nhận lệnh nhưng phản hồi không chứa tin vừa gửi (xem NO_MESSAGE_NOTE).
    """
    logger.info("send_message REQUEST: text=%r | parse_mode=None | formatting_entities=None | link_preview=False | "
                "reply_to=%s", text, reply_to)
    sent = await client.send_message(entity, text, reply_to=reply_to, link_preview=False, parse_mode=None)
    if message_id(sent) is None:
        logger.warning("send_message RESPONSE: %r — %s", sent, NO_MESSAGE_NOTE)
    else:
        logger.info("send_message RESPONSE: message_id=%s | Telegram nhận diện: %s", message_id(sent), describe_entities(sent))
    return sent


def describe_entities(msg: Any) -> str:
    """Telegram đã nhận diện những gì trong tin (hashtag, @mention, link...) — để đối chiếu với bản gửi tay."""
    text = getattr(msg, "message", "") or ""
    parts = []
    for ent in getattr(msg, "entities", None) or []:
        frag = text[ent.offset: ent.offset + ent.length]  # gần đúng với ký tự ngoài BMP (emoji)
        parts.append(f"{type(ent).__name__.replace('MessageEntity', '')}({frag!r})")
    return ", ".join(parts) or "(không có entity)"


def topic_reply_to(topic_id: Any) -> int | None:
    """id chủ đề → giá trị reply_to khi gửi (General / không có chủ đề = None)."""
    try:
        tid = int(topic_id or 0)
    except (TypeError, ValueError):
        return None
    return tid if tid > 1 else None
