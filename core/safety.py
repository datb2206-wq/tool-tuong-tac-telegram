"""An toàn vận hành: Circuit Breaker cho lỗi Telegram + thông báo/duyệt qua Bot quản trị."""
from __future__ import annotations

import asyncio
import html
import logging
from datetime import datetime, timedelta
from typing import Any, Awaitable, Callable

import httpx
from telethon import errors

from core.events import hub, log_activity
from database import FOREVER, TIME_FMT, Database, now_str, shift_str

logger = logging.getLogger("crm.safety")

_background: set[asyncio.Task] = set()


def _fire_and_forget(coro: Awaitable[Any]) -> None:
    task = asyncio.ensure_future(coro)
    _background.add(task)
    task.add_done_callback(_background.discard)

DEAD_SESSION_ERRORS: tuple[type[BaseException], ...] = (
    errors.AuthKeyUnregisteredError,
    errors.UserDeactivatedError,
    errors.UserDeactivatedBanError,
    errors.SessionRevokedError,
    errors.SessionExpiredError,
    errors.AuthKeyDuplicatedError,
)

# Tài khoản bị Telegram ĐÓNG BĂNG (frozen): đăng nhập vẫn được nhưng mọi thao tác gửi/tham gia bị từ chối.
FROZEN_CODES = {"FROZEN_METHOD_INVALID", "FROZEN_PARTICIPANT_MISSING"}


def is_frozen_error(exc: BaseException) -> bool:
    from core.tg_send import rpc_code  # tránh import vòng
    return isinstance(exc, errors.RPCError) and rpc_code(exc) in FROZEN_CODES


GROUP_FORBIDDEN_ERRORS: tuple[type[BaseException], ...] = (
    errors.ChatWriteForbiddenError,
    errors.ChatRestrictedError,
    errors.ChatAdminRequiredError,
    errors.ChannelPrivateError,
    errors.ChatSendPlainForbiddenError,
)


def is_paused(paused_until: str | None) -> bool:
    return bool(paused_until) and str(paused_until) > now_str()


def account_ready(account: dict[str, Any] | None) -> tuple[bool, str]:
    """Kiểm tra tài khoản có thể thao tác (đọc/gửi) hay không."""
    if not account:
        return False, "Không tìm thấy tài khoản"
    if not account.get("enabled"):
        return False, "Tài khoản đang bị tắt"
    if account.get("status") != "LIVE":
        detail = account.get("status_detail") or account.get("pause_reason")
        return False, f"Trạng thái tài khoản: {account.get('status')}" + (f" ({detail})" if detail else "")
    if is_paused(account.get("paused_until")):
        return False, f"Tạm dừng tới {account['paused_until']}: {account.get('pause_reason') or ''}"
    return True, ""


def group_ready(group: dict[str, Any] | None) -> tuple[bool, str]:
    if not group:
        return False, "Không tìm thấy nhóm"
    if not group.get("enabled"):
        return False, "Nhóm đang bị tắt"
    if not group.get("can_send_messages"):
        return False, f"Không có quyền gửi tin: {group.get('permission_note') or ''}"
    if is_paused(group.get("paused_until")):
        return False, f"Nhóm tạm dừng tới {group['paused_until']}: {group.get('pause_reason') or ''}"
    return True, ""


CallbackHandler = Callable[[str, int, str], Awaitable[str]]


class AdminNotifier:
    """Gửi cảnh báo & bản nháp tới quản trị viên qua Telegram Bot API (httpx)."""

    API = "https://api.telegram.org/bot{token}/{method}"

    def __init__(self, db: Database) -> None:
        self.db = db
        self._http: httpx.AsyncClient | None = None
        self._offset = 0
        self._token_in_use = ""

    def _client(self) -> httpx.AsyncClient:
        if self._http is None:
            self._http = httpx.AsyncClient(timeout=httpx.Timeout(45.0, connect=10.0))
        return self._http

    async def close(self) -> None:
        if self._http is not None:
            await self._http.aclose()
            self._http = None

    async def _creds(self) -> tuple[str, str]:
        token = (await self.db.get_setting("ADMIN_BOT_TOKEN")).strip()
        chat_id = (await self.db.get_setting("ADMIN_CHAT_ID")).strip()
        return token, chat_id

    async def _call(self, token: str, method: str, payload: dict[str, Any]) -> dict[str, Any] | None:
        try:
            resp = await self._client().post(self.API.format(token=token, method=method), json=payload)
            data = resp.json()
        except (httpx.HTTPError, ValueError) as exc:
            logger.warning("Bot API %s lỗi: %s", method, exc)
            return None
        if not data.get("ok"):
            logger.warning("Bot API %s trả lỗi: %s", method, data.get("description"))
            return None
        return data

    async def send(
        self, text: str, buttons: list[list[dict[str, str]]] | None = None
    ) -> int | None:
        token, chat_id = await self._creds()
        if not token or not chat_id:
            return None
        payload: dict[str, Any] = {
            "chat_id": chat_id,
            "text": text[:4000],
            "parse_mode": "HTML",
            "disable_web_page_preview": True,
        }
        if buttons:
            payload["reply_markup"] = {"inline_keyboard": buttons}
        data = await self._call(token, "sendMessage", payload)
        if data:
            return int(data["result"]["message_id"])
        return None

    async def test(self) -> tuple[bool, str]:
        token, chat_id = await self._creds()
        if not token or not chat_id:
            return False, "Chưa cấu hình ADMIN_BOT_TOKEN hoặc ADMIN_CHAT_ID"
        me = await self._call(token, "getMe", {})
        if not me:
            return False, "Token bot không hợp lệ hoặc không kết nối được Telegram Bot API"
        msg_id = await self.send("✅ <b>CRM Copilot</b>: kết nối Bot quản trị thành công.")
        if not msg_id:
            return False, "Bot hợp lệ nhưng không gửi được tin tới ADMIN_CHAT_ID (hãy /start bot trước)"
        return True, f"Đã gửi tin thử qua @{me['result'].get('username')}"

    async def poll_callbacks(self, handler: CallbackHandler, stop: asyncio.Event) -> None:
        """Long-polling getUpdates để nhận thao tác Duyệt/Bỏ qua từ nút inline."""
        while not stop.is_set():
            token, chat_id = await self._creds()
            if not token or not chat_id:
                await self._sleep(stop, 15)
                continue
            if token != self._token_in_use:
                self._token_in_use = token
                self._offset = 0
            data = await self._call(
                token,
                "getUpdates",
                {"offset": self._offset, "timeout": 25, "allowed_updates": ["callback_query"]},
            )
            if data is None:
                await self._sleep(stop, 10)
                continue
            for update in data.get("result", []):
                self._offset = max(self._offset, int(update["update_id"]) + 1)
                cq = update.get("callback_query")
                if cq:
                    await self._handle_callback(token, chat_id, cq, handler)

    async def _handle_callback(
        self, token: str, chat_id: str, cq: dict[str, Any], handler: CallbackHandler
    ) -> None:
        message = cq.get("message") or {}
        from_chat = str((message.get("chat") or {}).get("id", ""))
        from_user = str((cq.get("from") or {}).get("id", ""))
        if chat_id not in (from_chat, from_user):
            await self._call(token, "answerCallbackQuery",
                             {"callback_query_id": cq["id"], "text": "Không có quyền"})
            return
        raw = str(cq.get("data", ""))
        action, _, draft_raw = raw.partition(":")
        try:
            draft_id = int(draft_raw)
        except ValueError:
            return
        user = cq.get("from") or {}
        actor = "bot:" + (user.get("username") or str(user.get("id", "")))
        try:
            result_text = await handler(action, draft_id, actor)
        except Exception as exc:  # noqa: BLE001
            logger.exception("Lỗi xử lý callback")
            result_text = f"Lỗi: {exc}"
        await self._call(token, "answerCallbackQuery",
                         {"callback_query_id": cq["id"], "text": result_text[:190]})
        if message.get("message_id"):
            original = message.get("text") or ""
            await self._call(
                token,
                "editMessageText",
                {
                    "chat_id": message["chat"]["id"],
                    "message_id": message["message_id"],
                    "text": (html.escape(original) + f"\n\n➡️ <b>{html.escape(result_text)}</b>")[:4000],
                    "parse_mode": "HTML",
                    "disable_web_page_preview": True,
                },
            )

    @staticmethod
    async def _sleep(stop: asyncio.Event, seconds: float) -> None:
        try:
            await asyncio.wait_for(stop.wait(), timeout=seconds)
        except asyncio.TimeoutError:
            pass


class CircuitBreaker:
    """Tự động ngắt tác vụ của tài khoản/nhóm khi gặp lỗi giới hạn hoặc bị chặn."""

    def __init__(self, db: Database, notifier: AdminNotifier) -> None:
        self.db = db
        self.notifier = notifier
        self.on_account_dead: Callable[[int], Awaitable[None]] | None = None
        # Gọi khi tài khoản bị ngắt hẳn (PAUSED) → ngắt kết nối client để bảo vệ phiên.
        self.on_account_tripped: Callable[[int], Awaitable[None]] | None = None

    async def _labels(self, account_id: int | None, group_id: int | None) -> tuple[str, str]:
        acc = await self.db.get_account(account_id)
        grp = await self.db.get_group(group_id)
        acc_label = ""
        if acc:
            name = " ".join(x for x in (acc.get("first_name"), acc.get("last_name")) if x)
            acc_label = f"#{acc['id']} {name or acc.get('phone') or acc['session_name']}"
        grp_label = f"#{grp['id']} {grp.get('title') or grp['chat_ref']}" if grp else ""
        return acc_label, grp_label

    async def pause_account(self, account_id: int, until: str, reason: str, **extra: Any) -> None:
        await self.db.update_fields(
            "accounts", account_id, {"paused_until": until, "pause_reason": reason, **extra}
        )
        await hub.broadcast("account", {"id": account_id})

    async def pause_group(self, group_id: int, until: str, reason: str, **extra: Any) -> None:
        await self.db.update_fields(
            "groups", group_id, {"paused_until": until, "pause_reason": reason, **extra}
        )
        await hub.broadcast("group", {"id": group_id})

    async def recent_strikes(self, account_id: int, minutes: int) -> int:
        """Số lần FloodWait/PeerFlood của tài khoản trong `minutes` phút gần nhất (theo nhật ký)."""
        cutoff = (datetime.now() - timedelta(minutes=minutes)).strftime(TIME_FMT)
        return int(await self.db.fetchval(
            "SELECT COUNT(*) FROM activity_logs WHERE event='CIRCUIT_BREAKER' "
            "AND status IN ('FLOOD_WAIT','PEER_FLOOD') AND account_id=? AND created_at >= ?",
            (account_id, cutoff), 0))

    async def trip_account(self, account_id: int, reason: str, *, context: str = "",
                           spam_status: str | None = None) -> str:
        """Ngắt hẳn tài khoản: status=PAUSED, dừng mọi tác vụ, ngắt kết nối và báo admin.

        Tài khoản tự trở lại LIVE khi hết hạn tạm dừng (do tác vụ bảo trì xử lý) hoặc khi admin bấm "Mở lại".
        """
        hours = max(1, await self.db.get_int("RATE_LIMIT_PAUSE_HOURS", 24))
        until = shift_str(hours * 3600)
        extra: dict[str, Any] = {"status": "PAUSED", "status_detail": reason[:300]}
        if spam_status:
            extra["spam_status"] = spam_status
        await self.pause_account(account_id, until, f"Tự ngắt: {reason}"[:300], **extra)
        if self.on_account_tripped:
            try:
                await self.on_account_tripped(account_id)
            except Exception:  # noqa: BLE001
                logger.exception("Lỗi ngắt kết nối tài khoản bị tự ngắt")
        await log_activity(self.db, "ACCOUNT_TRIPPED", level="ERROR", account_id=account_id, status="PAUSED",
                           detail=f"{context + ': ' if context else ''}{reason} → tạm dừng {hours} giờ (tới {until})")
        acc_label, _ = await self._labels(account_id, None)
        _fire_and_forget(self.notifier.send(
            "🛑 <b>Tự ngắt tài khoản (PAUSED)</b>\n"
            f"<b>Tài khoản:</b> {html.escape(acc_label or str(account_id))}\n"
            f"<b>Lý do:</b> {html.escape(reason)}\n"
            f"<b>Ngữ cảnh:</b> {html.escape(context or '-')}\n"
            f"<b>Tạm dừng tới:</b> {until} ({hours} giờ)\n"
            "Mọi tác vụ đọc/gửi/reaction của tài khoản đã dừng. Kiểm tra @SpamBot rồi bấm "
            "<i>Mở lại</i> trên Dashboard nếu muốn chạy lại sớm."
        ))
        await hub.broadcast("account", {"id": account_id})
        return until

    async def resume_account(self, account_id: int) -> None:
        acc = await self.db.get_account(account_id)
        fields: dict[str, Any] = {"paused_until": None, "pause_reason": None}
        if acc and acc.get("status") == "PAUSED":
            fields["status"] = "LIVE"  # check_live ngay sau đó sẽ xác nhận lại trạng thái thật
        await self.db.update_fields("accounts", account_id, fields)
        await log_activity(self.db, "RESUME_ACCOUNT", account_id=account_id, status="RESUMED",
                           detail="Quản trị viên mở lại tài khoản")
        await hub.broadcast("account", {"id": account_id})

    async def resume_group(self, group_id: int) -> None:
        await self.db.update_fields("groups", group_id, {"paused_until": None, "pause_reason": None})
        await log_activity(self.db, "RESUME_GROUP", group_id=group_id, status="RESUMED",
                           detail="Quản trị viên mở lại nhóm")
        await hub.broadcast("group", {"id": group_id})

    async def handle(
        self,
        exc: BaseException,
        *,
        account_id: int | None = None,
        group_id: int | None = None,
        context: str = "",
    ) -> str:
        """Phân loại lỗi, tạm dừng đối tượng liên quan, ghi log và báo admin.

        Trả về mã loại lỗi: FLOOD_WAIT, SLOWMODE_WAIT, PEER_FLOOD, BANNED_IN_CHANNEL,
        WRITE_FORBIDDEN, SESSION_DEAD hoặc ERROR.
        """
        buffer = await self.db.get_int("FLOOD_BUFFER_SECONDS", 30)
        acc_label, grp_label = await self._labels(account_id, group_id)
        kind = "ERROR"
        notify = True
        trip_reason_notified = False
        message = f"{type(exc).__name__}: {exc}"

        if isinstance(exc, errors.SlowModeWaitError):
            kind = "SLOWMODE_WAIT"
            notify = False
            wait = int(exc.seconds) + 5
            if group_id:
                await self.pause_group(group_id, shift_str(wait), f"Slow mode: chờ {wait}s")
            message = f"Nhóm đang Slow Mode, tạm dừng nhóm {wait}s"
        elif isinstance(exc, errors.FloodWaitError):
            kind = "FLOOD_WAIT"
            wait = int(exc.seconds) + buffer
            message = f"FloodWait {exc.seconds}s → tạm dừng tài khoản {wait}s"
            if account_id:
                window = max(1, await self.db.get_int("RATE_LIMIT_WINDOW_MINUTES", 60))
                limit = max(1, await self.db.get_int("RATE_LIMIT_STRIKES", 3))
                strikes = await self.recent_strikes(account_id, window) + 1  # tính cả lần này
                if strikes >= limit:
                    trip_reason = f"{strikes} lần FloodWait trong {window} phút (gần nhất {exc.seconds}s)"
                    until = await self.trip_account(account_id, trip_reason, context=context)
                    message = f"FloodWait {exc.seconds}s — lần {strikes}/{limit} trong {window} phút → NGẮT tới {until}"
                    trip_reason_notified = True
                else:
                    await self.pause_account(account_id, shift_str(wait), f"FloodWait {exc.seconds}s")
                    message += f" (lần {strikes}/{limit} trong {window} phút)"
        elif is_frozen_error(exc):
            kind = "FROZEN"
            message = ("Telegram ĐÓNG BĂNG tài khoản (FROZEN) → đã dừng tài khoản và mọi lịch gửi của nó. "
                       "Vào app Telegram của tài khoản / nhắn @SpamBot để xem lý do và kháng nghị.")
            if account_id:
                await self.pause_account(account_id, FOREVER, "Telegram đóng băng tài khoản (FROZEN)",
                                         status="PAUSED", status_detail="Bị Telegram đóng băng (FROZEN)",
                                         spam_status="FROZEN")
                if self.on_account_tripped:
                    try:
                        await self.on_account_tripped(account_id)
                    except Exception:  # noqa: BLE001
                        logger.exception("Lỗi ngắt kết nối tài khoản bị đóng băng")
        elif isinstance(exc, errors.PeerFloodError):
            kind = "PEER_FLOOD"
            message = "PeerFlood: tài khoản bị Telegram giới hạn spam → ngắt tài khoản"
            if account_id:
                until = await self.trip_account(account_id, "PeerFlood (Telegram giới hạn gửi tin)",
                                                context=context, spam_status="LIMITED")
                message += f" tới {until}"
                trip_reason_notified = True
        elif isinstance(exc, errors.UserBannedInChannelError):
            kind = "BANNED_IN_CHANNEL"
            if account_id:
                await self.pause_account(account_id, shift_str(24 * 3600),
                                         "UserBannedInChannel (bị cấm gửi trong nhóm/kênh)",
                                         spam_status="LIMITED")
            message = "Tài khoản bị cấm gửi tin trong siêu nhóm/kênh, tạm dừng 24 giờ (kiểm tra @SpamBot)"
        elif isinstance(exc, GROUP_FORBIDDEN_ERRORS):
            kind = "WRITE_FORBIDDEN"
            if group_id:
                await self.pause_group(group_id, FOREVER, f"{type(exc).__name__}",
                                       can_send_messages=0,
                                       permission_note=f"Bị chặn gửi: {type(exc).__name__}")
            message = "Không có quyền gửi tin trong nhóm → đã tạm dừng nhóm (cần kiểm tra lại quyền)"
        elif isinstance(exc, DEAD_SESSION_ERRORS):
            kind = "SESSION_DEAD"
            if account_id:
                await self.pause_account(account_id, FOREVER, type(exc).__name__,
                                         status="DIE", status_detail=str(exc)[:300])
                if self.on_account_dead:
                    try:
                        await self.on_account_dead(account_id)
                    except Exception:  # noqa: BLE001
                        logger.exception("Lỗi ngắt kết nối tài khoản chết")
            message = "Phiên đăng nhập không còn hợp lệ (Die) → đã dừng tài khoản"
        else:
            notify = False

        level = "ERROR" if kind in ("SESSION_DEAD", "BANNED_IN_CHANNEL", "PEER_FLOOD", "FROZEN") else "WARNING"
        await log_activity(
            self.db,
            "CIRCUIT_BREAKER" if kind != "ERROR" else "TELEGRAM_ERROR",
            level=level,
            account_id=account_id,
            group_id=group_id,
            status=kind,
            detail=f"{context}: {message}" if context else message,
        )
        if notify and not trip_reason_notified:  # trip_account đã tự gửi cảnh báo chi tiết
            text = (
                "⚠️ <b>Circuit Breaker</b>\n"
                f"<b>Loại:</b> {html.escape(kind)}\n"
                f"<b>Tài khoản:</b> {html.escape(acc_label or '-')}\n"
                f"<b>Nhóm:</b> {html.escape(grp_label or '-')}\n"
                f"<b>Ngữ cảnh:</b> {html.escape(context or '-')}\n"
                f"<b>Chi tiết:</b> {html.escape(message)}\n"
                f"<b>Lỗi gốc:</b> <code>{html.escape(f'{type(exc).__name__}: {exc}'[:500])}</code>"
            )
            _fire_and_forget(self.notifier.send(text))
        return kind
