"""Background worker: đọc ngữ cảnh nhóm theo chu kỳ → AI → bản nháp → (duyệt) → gửi có kiểm soát."""
from __future__ import annotations

import asyncio
import html
import json
import logging
import random
from datetime import datetime, timedelta, timezone
from typing import Any

from telethon import errors, types, utils

from core.account_manager import AccountError, AccountManager
from core.ai_engine import AIDecision, AIEngine, AIError, AIQuotaError, ChatMessage, ReplyAction, parse_emojis
from core.tg_send import (NO_MESSAGE_NOTE, TOPIC_CLOSED_CODES, TOPIC_GONE_CODES, SendTrace, describe_exc,
                          message_id, rpc_code, send_text, topic_reply_to, trace_of, typing_pause, typing_seconds)
from core.events import hub, log_activity
from core.group_manager import GroupError, GroupManager, links_allowed_by_rights  # noqa: F401 (re-export)
from core.safety import AdminNotifier, CircuitBreaker, account_ready, group_ready, is_paused
from database import FOREVER, TIME_FMT, Database, now_str, shift_str, today_str

logger = logging.getLogger("crm.worker")

DRAFT_SELECT = """
SELECT d.*,
       g.title AS group_title, g.tag AS group_tag, g.username AS group_username,
       COALESCE(a.first_name || COALESCE(' ' || a.last_name, ''), a.phone, a.session_name) AS account_label
FROM draft_replies d
LEFT JOIN groups g ON g.id = d.group_id
LEFT JOIN accounts a ON a.id = d.account_id
"""

RETRYABLE_KINDS = {"FLOOD_WAIT", "SLOWMODE_WAIT"}
# Lỗi mạng tạm thời (không phải tài khoản bị khoá) → kết nối lại theo backoff, không ngắt tài khoản.
NETWORK_ERRORS: tuple[type[BaseException], ...] = (ConnectionError, OSError, asyncio.TimeoutError)


def _parse_user_blacklist(raw: str | None) -> set[str]:
    """Danh sách user bị chặn → set chữ thường (username không dấu @, hoặc id)."""
    if not raw:
        return set()
    import re
    return {p.strip().lstrip("@").lower() for p in re.split(r"[\n,;]+", raw) if p.strip()}


def resolve_link_policy(group: dict[str, Any], global_url: str | None) -> tuple[bool, str | None, str]:
    """→ (allow_links, reference_url, lý do). Cấu hình nhóm (allow_links 0/1) ghi đè quyền Telegram."""
    url = (group.get("reference_url") or "").strip() or (global_url or "").strip() or None
    override = group.get("allow_links")
    if override is not None:
        allow = bool(int(override))
        return allow, url, "cấu hình nhóm: " + ("cho phép link" if allow else "cấm link")
    allow = links_allowed_by_rights(group.get("banned_rights_json"))
    return allow, url, "quyền Telegram: " + ("cho phép embed_links" if allow else "hạn chế embed_links/chưa rõ")


def within_hours(enabled: bool, start: int, end: int, now: datetime | None = None) -> bool:
    """Kiểm tra thời điểm hiện tại có nằm trong khung giờ hoạt động không.

    start == end hoặc chưa bật → luôn True. end < start → khung giờ qua đêm.
    """
    if not enabled or start == end:
        return True
    h = (now or datetime.now()).hour
    start %= 24
    end %= 24
    if start < end:
        return start <= h < end
    return h >= start or h < end  # qua đêm, ví dụ 22h–6h


class Worker:
    def __init__(
        self,
        db: Database,
        accounts: AccountManager,
        groups: GroupManager,
        ai: AIEngine,
        breaker: CircuitBreaker,
        notifier: AdminNotifier,
    ) -> None:
        self.db = db
        self.accounts = accounts
        self.groups = groups
        self.ai = ai
        self._quota_logged: Any = None
        self.breaker = breaker
        self.notifier = notifier
        self._stop = asyncio.Event()
        self._wake_scan = asyncio.Event()
        self._wake_send = asyncio.Event()
        self._wake_health = asyncio.Event()
        self._inflight: set[int] = set()
        self._tasks: set[asyncio.Task] = set()
        self._loops: list[asyncio.Task] = []

    # ----------------------------------------------------------- lifecycle
    async def start(self) -> None:
        self._stop.clear()
        # Bản nháp kẹt ở SENDING do tắt đột ngột: không tự gửi lại để tránh gửi trùng
        await self.db.update(
            "UPDATE draft_replies SET status='FAILED', error=? WHERE status='SENDING'",
            ("Gián đoạn khi đang gửi (ứng dụng tắt). Kiểm tra nhóm trước khi gửi lại.",),
        )
        self._loops = [
            asyncio.create_task(self._scan_loop(), name="scan-loop"),
            asyncio.create_task(self._send_loop(), name="send-loop"),
            asyncio.create_task(self._health_loop(), name="health-loop"),
            asyncio.create_task(self.notifier.poll_callbacks(self.handle_admin_callback, self._stop),
                                name="admin-bot-poll"),
        ]

    async def stop(self) -> None:
        self._stop.set()
        self._wake_scan.set()
        self._wake_send.set()
        self._wake_health.set()
        for task in [*self._loops, *self._tasks]:
            task.cancel()
        await asyncio.gather(*self._loops, *self._tasks, return_exceptions=True)
        self._loops.clear()
        self._tasks.clear()

    def wake(self) -> None:
        self._wake_scan.set()
        self._wake_send.set()
        self._wake_health.set()

    async def working_hours_ok(self) -> bool:
        """True nếu đang trong khung giờ hoạt động (hoặc tính năng tắt)."""
        if not await self.db.get_bool("WORKING_HOURS_ENABLED"):
            return True
        return within_hours(True, await self.db.get_int("WORKING_START", 8),
                            await self.db.get_int("WORKING_END", 22))

    @property
    def inflight(self) -> list[int]:
        return sorted(self._inflight)

    async def _wait(self, event: asyncio.Event, timeout: float) -> None:
        try:
            await asyncio.wait_for(event.wait(), timeout=timeout)
        except asyncio.TimeoutError:
            pass
        event.clear()

    def _spawn(self, coro: Any, name: str) -> asyncio.Task:
        task = asyncio.create_task(coro, name=name)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
        return task

    # ---------------------------------------------------------- scan loop
    async def _scan_loop(self) -> None:
        while not self._stop.is_set():
            try:
                # Gemini hết hạn mức → không quét (đỡ tốn lượt đọc Telegram và tránh báo lỗi liên tục).
                if (await self.db.get_bool("WORKER_ENABLED") and await self.working_hours_ok()
                        and not self.ai.quota_paused()):
                    max_parallel = max(1, await self.db.get_int("MAX_PARALLEL_GROUPS", 3))
                    now = now_str()
                    due = await self.db.fetchall(
                        """
                        SELECT g.id FROM groups g
                        JOIN accounts a ON a.id = g.account_id
                        WHERE g.enabled = 1 AND g.can_send_messages = 1
                          AND (g.paused_until IS NULL OR g.paused_until < ?)
                          AND (g.next_check_at IS NULL OR g.next_check_at <= ?)
                          AND a.enabled = 1 AND a.status = 'LIVE' AND COALESCE(a.ai_auto, 0) = 1
                          AND (a.paused_until IS NULL OR a.paused_until < ?)
                        ORDER BY COALESCE(g.next_check_at, '') ASC
                        """,
                        (now, now, now),
                    )
                    for row in due:
                        if len(self._inflight) >= max_parallel:
                            break
                        if row["id"] not in self._inflight:
                            self._launch(row["id"], force=False)
            except Exception:  # noqa: BLE001
                logger.exception("Lỗi vòng quét nhóm")
            # Nhịp tick có jitter để không dồn các lượt kiểm tra vào cùng thời điểm.
            await self._wait(self._wake_scan, random.randint(15, 30))

    def _launch(self, group_id: int, force: bool, waiter: asyncio.Future | None = None) -> None:
        self._inflight.add(group_id)
        self._spawn(self._run_group(group_id, force, waiter), name=f"group-{group_id}")

    def run_group_now(self, group_id: int, waiter: asyncio.Future | None = None) -> bool:
        """Phân tích ngay (bấm tay). waiter nhận kết quả analyze_group khi xong."""
        if group_id in self._inflight:
            return False
        self._launch(group_id, force=True, waiter=waiter)
        return True

    async def _run_group(self, group_id: int, force: bool, waiter: asyncio.Future | None = None) -> None:
        def resolve(result: dict[str, Any]) -> None:
            if waiter is not None and not waiter.done():
                waiter.set_result(result)

        try:
            group = await self.db.get_group(group_id)
            if not group or not group.get("account_id"):
                resolve({"status": "NOT_FOUND"})
                return
            async with self.accounts.lock(int(group["account_id"])):
                resolve(await self.analyze_group(group_id, force=force))
                # Giãn cách ngẫu nhiên giữa các lần đọc nhóm của cùng một tài khoản
                await asyncio.sleep(random.uniform(5, 15))
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001
            logger.exception("Lỗi xử lý nhóm %s", group_id)
            resolve({"status": "ERROR", "reason": repr(exc)})
            await log_activity(self.db, "ANALYZE", level="ERROR", group_id=group_id, status="ERROR",
                               detail=f"Lỗi không mong muốn: {exc!r}")
            await self._schedule_next(group_id)
        finally:
            self._inflight.discard(group_id)

    async def _schedule_next(self, group_id: int) -> None:
        """Hẹn lượt quét kế tiếp cho nhóm, có jitter để tránh dồn request lên Telegram.

        Lấy chu kỳ cơ sở ngẫu nhiên trong [CHECK_INTERVAL_MIN, CHECK_INTERVAL_MAX] phút,
        rồi nhân thêm hệ số lệch ngẫu nhiên 80%–125% (random.randint) để trải đều các lượt.
        """
        lo = max(1, await self.db.get_int("CHECK_INTERVAL_MIN", 30))
        hi = max(lo, await self.db.get_int("CHECK_INTERVAL_MAX", 60))
        base_minutes = random.randint(lo, hi)
        jitter = random.randint(80, 125) / 100.0  # dao động 80%–125% chu kỳ cài đặt
        delay = max(60.0, base_minutes * 60 * jitter)
        await self.db.update_fields("groups", group_id, {"next_check_at": shift_str(delay)})
        await hub.broadcast("group", {"id": group_id})

    # ------------------------------------------------------------ analyze
    @staticmethod
    def _message_text(m: Any) -> str:
        text = (m.message or "").strip()
        if m.media and not text:
            if isinstance(m.media, types.MessageMediaPhoto):
                return "[Ảnh]"
            if isinstance(m.media, types.MessageMediaDocument):
                return "[Tệp/Video/Sticker]"
            return "[Media]"
        if m.media and text:
            return text + " [kèm media]"
        return text

    @staticmethod
    def _sender(m: Any) -> tuple[str, str | None]:
        sender = getattr(m, "sender", None)
        if sender is not None:
            return utils.get_display_name(sender) or "Ẩn danh", getattr(sender, "username", None)
        return getattr(m, "post_author", None) or "Ẩn danh", None

    async def analyze_group(self, group_id: int, force: bool = False) -> dict[str, Any]:
        group = await self.db.get_group(group_id)
        if not group:
            return {"status": "NOT_FOUND"}
        ok, reason = group_ready(group)
        if not ok:
            await self._schedule_next(group_id)
            return {"status": "GROUP_UNAVAILABLE", "reason": reason}
        account_id = int(group["account_id"])
        account = await self.db.get_account(account_id)
        ok, reason = account_ready(account)
        if not ok:
            await log_activity(self.db, "ANALYZE", level="WARNING", account_id=account_id, group_id=group_id,
                               status="ACCOUNT_UNAVAILABLE", detail=reason)
            await self._schedule_next(group_id)
            return {"status": "ACCOUNT_UNAVAILABLE", "reason": reason}

        n_messages = min(100, max(10, await self.db.get_int("CONTEXT_MESSAGES", 30)))
        min_new = max(1, await self.db.get_int("MIN_NEW_MESSAGES", 5))
        last_seen = int(group.get("last_seen_msg_id") or 0)

        try:
            client = await self.accounts.get_client(account_id, retry=True)
            # Tự động tham gia nhóm được phân công nếu tài khoản chưa là thành viên,
            # trước khi bắt đầu thu thập ngữ cảnh tin nhắn.
            entity = await self.groups.ensure_joined(client, group)
            # Đồng bộ quyền nhóm (SlowMode / send_messages / embed_links) nếu dữ liệu quyền đã cũ.
            if await self._permissions_stale(group):
                synced = await self.groups.sync_permissions(client, entity, group, source="trước lượt quét")
                group = await self.db.get_group(group_id) or group
                if not synced["can_send"]:
                    await log_activity(self.db, "ANALYZE", level="WARNING", account_id=account_id,
                                       group_id=group_id, status="GROUP_LOCKED",
                                       detail=f"Nhóm khoá gửi tin ({group.get('permission_note')}) → tạm dừng nhóm")
                    await self._schedule_next(group_id)
                    return {"status": "GROUP_LOCKED", "reason": group.get("permission_note")}
            topic_id = group.get("topic_id")
            if topic_id:
                # Nhóm có Chủ đề: chỉ đọc tin trong đúng chủ đề đã chọn.
                raw_messages = await client.get_messages(entity, limit=n_messages, reply_to=int(topic_id))
            else:
                raw_messages = await client.get_messages(entity, limit=n_messages)
            pinned_text: str | None = None
            try:
                pinned = await client.get_messages(entity, ids=types.InputMessagePinned())
                if pinned and getattr(pinned, "message", None):
                    pinned_text = pinned.message
            except errors.RPCError:
                pinned_text = None
        except errors.RPCError as exc:
            await self.breaker.handle(exc, account_id=account_id, group_id=group_id, context="Đọc ngữ cảnh nhóm")
            await self._schedule_next(group_id)
            return {"status": "TELEGRAM_ERROR", "reason": str(exc)}
        except (AccountError, GroupError) as exc:
            await log_activity(self.db, "ANALYZE", level="WARNING", account_id=account_id, group_id=group_id,
                               status="ERROR", detail=str(exc))
            await self._schedule_next(group_id)
            return {"status": "ERROR", "reason": str(exc)}
        except NETWORK_ERRORS as exc:
            await self._network_lost(account_id, group_id, "Đọc ngữ cảnh nhóm", exc)
            await self._schedule_next(group_id)
            return {"status": "NETWORK_ERROR", "reason": repr(exc)}

        blacklist = _parse_user_blacklist(await self.db.get_setting("USER_BLACKLIST"))
        messages: list[ChatMessage] = []
        for m in reversed(list(raw_messages)):
            if getattr(m, "action", None) is not None:
                continue
            text = self._message_text(m)
            if not text:
                continue
            name, username = self._sender(m)
            # Bỏ qua tin của user bị chặn (không đưa vào ngữ cảnh, không trả lời họ).
            sender = getattr(m, "sender", None)
            sender_id = getattr(sender, "id", None)
            if blacklist and not m.out and (
                (username and username.lower() in blacklist) or (sender_id and str(sender_id) in blacklist)
            ):
                continue
            reply_to = m.reply_to.reply_to_msg_id if getattr(m, "reply_to", None) else None
            local_date = m.date.astimezone().strftime("%d/%m %H:%M") if m.date else ""
            messages.append(ChatMessage(
                id=m.id, sender_name=name, sender_username=username, text=text,
                reply_to=reply_to, date=local_date, is_self=bool(m.out),
            ))

        new_messages = [m for m in messages if m.id > last_seen and not m.is_self]
        newest_id = max((m.id for m in messages), default=last_seen)
        await self.db.update_fields("groups", group_id, {"last_checked_at": now_str()})

        if len(new_messages) < min_new and not force:
            await log_activity(
                self.db, "ANALYZE", account_id=account_id, group_id=group_id, status="WAIT_MORE",
                detail=f"Mới có {len(new_messages)}/{min_new} tin mới, chưa phân tích",
            )
            await self._schedule_next(group_id)
            return {"status": "WAIT_MORE", "new_messages": len(new_messages)}

        if not new_messages:
            await self._schedule_next(group_id)
            return {"status": "NO_NEW_MESSAGES"}

        pending = await self.db.fetchval(
            "SELECT COUNT(*) FROM draft_replies WHERE group_id=? AND status IN ('PENDING','APPROVED','SENDING')",
            (group_id,), 0,
        )
        if pending:
            await log_activity(self.db, "ANALYZE", account_id=account_id, group_id=group_id, status="HAS_PENDING",
                               detail="Nhóm đã có bản nháp chờ duyệt/gửi, bỏ qua lượt này")
            await self._schedule_next(group_id)
            return {"status": "HAS_PENDING"}

        allow_links, reference_url, link_reason = resolve_link_policy(
            group, await self.db.get_setting("REFERENCE_URL"))
        engage = await self._engage_enabled(group)
        reaction_emojis = parse_emojis(await self.db.get_setting("ENGAGE_REACTION_EMOJIS")) if engage else []
        try:
            decision = await self.ai.analyze(
                group_title=group.get("title") or group["chat_ref"],
                group_tag=group.get("tag"),
                pinned_text=pinned_text,
                messages=messages,
                new_since_id=last_seen,
                override_system_prompt=(group.get("ai_system_prompt") or "").strip()
                or (account.get("ai_prompt") or "").strip() or None,
                override_whitelist=group.get("ai_whitelist"),
                override_blacklist=group.get("ai_blacklist"),
                allow_links=allow_links,
                reference_url=reference_url,
                reaction_emojis=reaction_emojis,
            )
        except AIQuotaError as exc:
            # Chỉ báo 1 lần cho mỗi đợt tạm dừng, không báo đỏ liên tục cho từng nhóm.
            if self._quota_logged != self.ai.quota_until:
                self._quota_logged = self.ai.quota_until
                await log_activity(self.db, "AI", level="WARNING", account_id=account_id, group_id=group_id,
                                   status="QUOTA", detail=str(exc))
            await self._schedule_next(group_id)
            return {"status": "AI_ERROR", "reason": str(exc)}
        except AIError as exc:
            await log_activity(self.db, "ANALYZE", level="ERROR", account_id=account_id, group_id=group_id,
                               status="AI_ERROR", detail=str(exc))
            await self._schedule_next(group_id)
            return {"status": "AI_ERROR", "reason": str(exc)}

        await self.db.update_fields("groups", group_id, {"last_seen_msg_id": newest_id})
        last_text = new_messages[-1].text if new_messages else None

        # Thả reaction tương tác (độc lập với việc có nhắn tin hay không).
        if engage and decision.reaction_emoji and decision.reaction_target_id:
            await self._engage_reaction(client, entity, group, account_id, decision, messages)

        if decision.action == ReplyAction.SKIP:
            await log_activity(self.db, "ANALYZE", account_id=account_id, group_id=group_id, status="SKIP",
                               topic=decision.topic_summary, original_message=last_text,
                               detail=f"Đã phân tích {len(messages)} tin ({len(new_messages)} mới); "
                                      f"link: {link_reason}")
            await self._schedule_next(group_id)
            return {"status": "SKIP", "topic": decision.topic_summary,
                    "messages": len(messages), "new_messages": len(new_messages)}

        target = next((m for m in messages if m.id == decision.target_message_id), None)
        auto = bool(group.get("auto_mode")) and await self.db.get_bool("AUTO_MODE_ENABLED")
        draft_id = await self._create_draft(group, account_id, decision, target, auto)
        await log_activity(
            self.db, "ANALYZE", account_id=account_id, group_id=group_id,
            status="AUTO_APPROVED" if auto else "DRAFT_PENDING",
            topic=decision.topic_summary,
            original_message=target.text if target else last_text,
            reply_text=decision.reply_text,
            detail=f"Bản nháp #{draft_id} ({decision.action.value}); link: {link_reason}",
        )
        await self._schedule_next(group_id)
        if auto:
            self._wake_send.set()
        return {"status": "DRAFT", "draft_id": draft_id, "auto": auto}

    async def _permissions_stale(self, group: dict[str, Any]) -> bool:
        minutes = await self.db.get_int("PERMISSION_SYNC_MINUTES", 60)
        if minutes <= 0:
            return False
        last = group.get("last_inspected_at")
        if not last:
            return True
        cutoff = (datetime.now() - timedelta(minutes=minutes)).strftime(TIME_FMT)
        return str(last) < cutoff

    async def _network_lost(self, account_id: int, group_id: int | None, context: str, exc: BaseException) -> None:
        """Rớt mạng giữa chừng: ghi log và kết nối lại nền theo backoff (không đổi trạng thái tài khoản)."""
        await log_activity(self.db, "RECONNECT", level="WARNING", account_id=account_id, group_id=group_id,
                           status="LOST", detail=f"{context}: mất kết nối ({type(exc).__name__}: {exc})"[:300])
        await self.accounts.disconnect(account_id)
        self._spawn(self.accounts.reconnect(account_id), name=f"reconnect-{account_id}")

    async def _engage_enabled(self, group: dict[str, Any]) -> bool:
        """Reaction tương tác: cấu hình nhóm (reactions_enabled 0/1) ghi đè cấu hình chung."""
        override = group.get("reactions_enabled")
        if override is not None:
            return bool(int(override))
        return await self.db.get_bool("ENGAGE_REACTION_ENABLED")

    async def _engage_reaction(
        self,
        client: Any,
        entity: Any,
        group: dict[str, Any],
        account_id: int,
        decision: AIDecision,
        messages: list[ChatMessage],
    ) -> None:
        """Thả reaction AI gợi ý lên tin hữu ích của thành viên khác, theo tỷ lệ ngẫu nhiên & giới hạn/ngày.

        Best-effort: lỗi reaction không bao giờ làm hỏng lượt phân tích. Riêng FloodWait được chuyển
        cho CircuitBreaker để tạm dừng tài khoản đúng quy tắc an toàn.
        """
        group_id = int(group["id"])
        target_id = int(decision.reaction_target_id or 0)
        emoji = decision.reaction_emoji or ""
        rate = min(100, max(0, await self.db.get_int("ENGAGE_REACTION_RATE", 40)))
        if random.randint(1, 100) > rate:
            return
        # Tin sẽ được QUOTE_REPLY + đánh dấu "đã xử lý" bằng reaction riêng → không thả 2 lần.
        if (decision.action == ReplyAction.QUOTE_REPLY and decision.target_message_id == target_id
                and await self.db.get_bool("REACTION_ENABLED")):
            return
        daily = await self.db.get_int("ENGAGE_REACTION_DAILY_LIMIT", 30)
        if daily > 0:
            used = int(await self.db.fetchval(
                "SELECT COUNT(*) FROM activity_logs WHERE event='REACTION' AND status='SENT' "
                "AND account_id=? AND substr(created_at,1,10)=?", (account_id, today_str()), 0))
            if used >= daily:
                return
        target = next((m for m in messages if m.id == target_id), None)
        try:
            from telethon.tl import functions
            await asyncio.sleep(random.uniform(2, 6))  # nhịp "đọc tin" tự nhiên trước khi thả
            await client(functions.messages.SendReactionRequest(
                peer=entity, msg_id=target_id, reaction=[types.ReactionEmoji(emoticon=emoji)],
            ))
        except errors.FloodWaitError as exc:
            await self.breaker.handle(exc, account_id=account_id, group_id=group_id, context="Thả reaction")
            return
        except Exception as exc:  # noqa: BLE001 — nhóm tắt reaction / emoji không được phép...
            await log_activity(self.db, "REACTION", level="INFO", account_id=account_id, group_id=group_id,
                               status="FAILED", original_message=target.text if target else None,
                               detail=f"Không thả được {emoji} lên tin #{target_id}: {type(exc).__name__}")
            return
        await log_activity(self.db, "REACTION", account_id=account_id, group_id=group_id, status="SENT",
                           topic=decision.topic_summary, original_message=target.text if target else None,
                           detail=f"Thả {emoji} lên tin #{target_id}"
                                  + (f" của {target.sender_name}" if target else ""))

    async def _create_draft(
        self,
        group: dict[str, Any],
        account_id: int,
        decision: AIDecision,
        target: ChatMessage | None,
        auto: bool,
    ) -> int:
        status = "APPROVED" if auto else "PENDING"
        draft_id = await self.db.insert(
            "INSERT INTO draft_replies(group_id, account_id, action, topic_summary, target_message_id, "
            "target_message_text, target_sender, reply_text, status, decided_by, created_at, decided_at) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                group["id"], account_id, decision.action.value, decision.topic_summary,
                decision.target_message_id, target.text if target else None,
                target.sender_name if target else None, decision.reply_text, status,
                "auto" if auto else None, now_str(), now_str() if auto else None,
            ),
        )
        draft = await self.db.fetchone(DRAFT_SELECT + " WHERE d.id=?", (draft_id,))
        await hub.broadcast("draft", draft)
        if not auto and await self.db.get_bool("ADMIN_NOTIFY_DRAFTS", True):
            text = (
                f"📝 <b>Bản nháp #{draft_id}</b> chờ duyệt\n"
                f"<b>Nhóm:</b> {html.escape(group.get('title') or group['chat_ref'])}\n"
                f"<b>Tài khoản:</b> {html.escape((draft or {}).get('account_label') or str(account_id))}\n"
                f"<b>Chủ đề:</b> {html.escape(decision.topic_summary)}\n"
                f"<b>Kiểu:</b> {decision.action.value}\n"
            )
            if target:
                text += f"<b>Tin gốc ({html.escape(target.sender_name)}):</b>\n<i>{html.escape(target.text[:800])}</i>\n"
            text += f"\n<b>Đề xuất trả lời:</b>\n{html.escape(decision.reply_text)}"
            self._spawn(
                self.notifier.send(text, buttons=[[
                    {"text": "✅ Duyệt gửi", "callback_data": f"approve:{draft_id}"},
                    {"text": "❌ Bỏ qua", "callback_data": f"reject:{draft_id}"},
                ]]),
                name=f"notify-draft-{draft_id}",
            )
        return draft_id

    # ----------------------------------------------------------- approval
    async def approve(self, draft_id: int, edited_text: str | None = None, actor: str = "web") -> dict[str, Any]:
        draft = await self.db.fetchone("SELECT * FROM draft_replies WHERE id=?", (draft_id,))
        if not draft:
            raise ValueError("Bản nháp không tồn tại")
        if draft["status"] != "PENDING":
            raise ValueError(f"Bản nháp đang ở trạng thái {draft['status']}, không thể duyệt")
        fields: dict[str, Any] = {"status": "APPROVED", "decided_at": now_str(), "decided_by": actor, "error": None}
        if edited_text is not None and edited_text.strip():
            fields["reply_text"] = edited_text.strip()
        await self.db.update_fields("draft_replies", draft_id, fields)
        await log_activity(self.db, "DRAFT_APPROVED", account_id=draft["account_id"], group_id=draft["group_id"],
                           status="APPROVED", topic=draft["topic_summary"],
                           reply_text=fields.get("reply_text", draft["reply_text"]),
                           detail=f"Bản nháp #{draft_id} được duyệt bởi {actor}")
        await self._broadcast_draft(draft_id)
        self._wake_send.set()
        return await self._draft(draft_id)

    async def reject(self, draft_id: int, actor: str = "web") -> dict[str, Any]:
        draft = await self.db.fetchone("SELECT * FROM draft_replies WHERE id=?", (draft_id,))
        if not draft:
            raise ValueError("Bản nháp không tồn tại")
        if draft["status"] not in ("PENDING", "APPROVED"):
            raise ValueError(f"Bản nháp đang ở trạng thái {draft['status']}, không thể bỏ qua")
        await self.db.update_fields("draft_replies", draft_id,
                                    {"status": "REJECTED", "decided_at": now_str(), "decided_by": actor})
        await log_activity(self.db, "DRAFT_REJECTED", account_id=draft["account_id"], group_id=draft["group_id"],
                           status="REJECTED", topic=draft["topic_summary"], reply_text=draft["reply_text"],
                           detail=f"Bản nháp #{draft_id} bị bỏ qua bởi {actor}")
        await self._broadcast_draft(draft_id)
        return await self._draft(draft_id)

    async def approve_all(self, actor: str = "web") -> int:
        rows = await self.db.fetchall("SELECT id FROM draft_replies WHERE status='PENDING' ORDER BY id")
        done = 0
        for r in rows:
            try:
                await self.approve(r["id"], actor=actor)
                done += 1
            except ValueError:
                pass
        return done

    async def reject_all(self, actor: str = "web") -> int:
        rows = await self.db.fetchall("SELECT id FROM draft_replies WHERE status='PENDING' ORDER BY id")
        done = 0
        for r in rows:
            try:
                await self.reject(r["id"], actor=actor)
                done += 1
            except ValueError:
                pass
        return done

    # ------------------------------------------------------------ health loop
    async def _health_loop(self) -> None:
        """Định kỳ tự kiểm tra Live/Die các tài khoản, kết nối lại, cảnh báo nếu có TK chết."""
        while not self._stop.is_set():
            minutes = await self.db.get_int("HEALTH_CHECK_MINUTES", 0)
            try:
                if minutes > 0:
                    rows = await self.db.fetchall(
                        "SELECT id FROM accounts WHERE enabled=1 AND status!='DIE' "
                        "AND (paused_until IS NULL OR paused_until < ?)", (now_str(),))
                    ids = [r["id"] for r in rows]
                    if ids:
                        results = await self.accounts.check_many(
                            ids, spambot=await self.db.get_bool("HEALTH_CHECK_SPAMBOT"))
                        dead = [r for r in results if r.get("status") in ("DIE", "ERROR")]
                        if dead:
                            await log_activity(self.db, "HEALTH_CHECK", level="WARNING", status="ISSUES",
                                               detail=f"Tự kiểm tra: {len(dead)}/{len(ids)} tài khoản gặp vấn đề")
                            from core.safety import _fire_and_forget
                            _fire_and_forget(self.notifier.send(
                                f"🩺 <b>Kiểm tra sức khỏe</b>: {len(dead)}/{len(ids)} tài khoản Die/lỗi. "
                                "Kiểm tra tab Tài khoản."))
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001
                logger.exception("Lỗi vòng kiểm tra sức khỏe")
            await self._wait(self._wake_health, (minutes * 60) if minutes > 0 else 300)

    async def handle_admin_callback(self, action: str, draft_id: int, actor: str) -> str:
        try:
            if action == "approve":
                await self.approve(draft_id, actor=actor)
                return f"Đã duyệt bản nháp #{draft_id}, đang xếp hàng gửi"
            if action == "reject":
                await self.reject(draft_id, actor=actor)
                return f"Đã bỏ qua bản nháp #{draft_id}"
        except ValueError as exc:
            return str(exc)
        return "Thao tác không hợp lệ"

    async def _draft(self, draft_id: int) -> dict[str, Any]:
        draft = await self.db.fetchone(DRAFT_SELECT + " WHERE d.id=?", (draft_id,))
        return draft or {}

    async def _broadcast_draft(self, draft_id: int) -> None:
        await hub.broadcast("draft", await self._draft(draft_id))

    # ----------------------------------------------------------- send loop
    async def _send_loop(self) -> None:
        while not self._stop.is_set():
            try:
                await self._expire_drafts()
                approved = await self.db.fetchall(
                    "SELECT id FROM draft_replies WHERE status='APPROVED' ORDER BY decided_at ASC LIMIT 30"
                )
                for row in approved:
                    if self._stop.is_set():
                        break
                    await self._try_send(row["id"])
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001
                logger.exception("Lỗi vòng gửi tin")
            await self._wait(self._wake_send, 10)

    async def _expire_drafts(self) -> None:
        hours = max(1, await self.db.get_int("DRAFT_EXPIRE_HOURS", 6))
        cutoff = (datetime.now() - timedelta(hours=hours)).strftime(TIME_FMT)
        expired = await self.db.fetchall(
            "SELECT id FROM draft_replies WHERE status IN ('PENDING','APPROVED') AND created_at < ?", (cutoff,)
        )
        if not expired:
            return
        await self.db.update(
            "UPDATE draft_replies SET status='EXPIRED', error=? WHERE status IN ('PENDING','APPROVED') AND created_at < ?",
            (f"Quá {hours} giờ, ngữ cảnh đã cũ", cutoff),
        )
        for row in expired:
            await self._broadcast_draft(row["id"])

    async def _fail(self, draft: dict[str, Any], reason: str, level: str = "WARNING") -> None:
        await self.db.update_fields("draft_replies", draft["id"], {"status": "FAILED", "error": reason[:500]})
        await log_activity(self.db, "SEND", level=level, account_id=draft["account_id"], group_id=draft["group_id"],
                           status="FAILED", topic=draft["topic_summary"], reply_text=draft["reply_text"],
                           original_message=draft.get("target_message_text"), detail=reason)
        await self._broadcast_draft(draft["id"])

    async def _note(self, draft: dict[str, Any], note: str) -> None:
        if draft.get("error") != note:
            await self.db.update_fields("draft_replies", draft["id"], {"error": note})
            await self._broadcast_draft(draft["id"])

    async def _mark_handled(self, client: Any, entity: Any, msg_id: int) -> None:
        """Thả reaction (mặc định 👍) lên tin gốc của khách để đánh dấu đã xử lý.

        Best-effort: mọi lỗi (nhóm tắt reaction, không có quyền, emoji không hợp lệ...)
        đều bỏ qua êm, không được làm hỏng việc gửi bản nháp đã thành công.
        """
        try:
            if not await self.db.get_bool("REACTION_ENABLED"):
                return
            emoji = (await self.db.get_setting("REACTION_EMOJI") or "👍").strip()
            if not emoji:
                return
            from telethon.tl import functions
            await client(functions.messages.SendReactionRequest(
                peer=entity, msg_id=msg_id,
                reaction=[types.ReactionEmoji(emoticon=emoji)],
            ))
        except Exception:  # noqa: BLE001 — reaction chỉ là phụ, không bao giờ làm fail việc gửi
            logger.debug("Không thả được reaction cho tin %s", msg_id, exc_info=True)

    async def _try_send(self, draft_id: int) -> str:
        draft = await self.db.fetchone("SELECT * FROM draft_replies WHERE id=?", (draft_id,))
        if not draft or draft["status"] != "APPROVED":
            return "SKIPPED"
        group = await self.db.get_group(draft["group_id"])
        account = await self.db.get_account(draft["account_id"])
        if not group:
            await self._fail(draft, "Nhóm không còn tồn tại")
            return "FAILED"
        if not account:
            await self._fail(draft, "Tài khoản không còn tồn tại")
            return "FAILED"

        if account["status"] == "DIE" or not account["enabled"] or account["paused_until"] == FOREVER:
            await self._fail(draft, f"Tài khoản không khả dụng ({account['status']})")
            return "FAILED"
        if is_paused(account.get("paused_until")):
            await self._note(draft, f"Chờ tài khoản hết tạm dừng ({account['paused_until']})")
            return "WAITING"
        if account["status"] != "LIVE":
            await self._note(draft, f"Chờ tài khoản LIVE (hiện: {account['status']})")
            return "WAITING"
        if not group["can_send_messages"] or group.get("paused_until") == FOREVER or not group["enabled"]:
            await self._fail(draft, f"Nhóm không cho phép gửi: {group.get('permission_note') or group.get('pause_reason') or 'đã tắt'}")
            return "FAILED"
        if is_paused(group.get("paused_until")):
            await self._note(draft, f"Chờ nhóm hết tạm dừng ({group['paused_until']})")
            return "WAITING"
        if not await self.working_hours_ok():
            s = await self.db.get_int("WORKING_START", 8)
            e = await self.db.get_int("WORKING_END", 22)
            await self._note(draft, f"Ngoài giờ hoạt động ({s}h–{e}h): chờ tới khung giờ để gửi")
            return "WAITING"

        acc_limit = account.get("daily_limit") or await self.db.get_int("ACCOUNT_DAILY_LIMIT", 20)
        grp_limit = group.get("daily_limit") or await self.db.get_int("GROUP_DAILY_LIMIT", 5)
        if await self.db.count_sent_today(account_id=account["id"]) >= acc_limit:
            await self._fail(draft, f"Tài khoản đã đạt giới hạn {acc_limit} tin/ngày")
            return "FAILED"
        if await self.db.count_sent_today(group_id=group["id"]) >= grp_limit:
            await self._fail(draft, f"Nhóm đã đạt giới hạn {grp_limit} tin/ngày")
            return "FAILED"

        now = datetime.now()
        gap = await self.db.get_int("ACCOUNT_SEND_GAP_SECONDS", 90)
        last_any = await self.db.last_sent_at(account["id"])
        if last_any and (now - last_any).total_seconds() < gap:
            wait = int(gap - (now - last_any).total_seconds())
            await self._note(draft, f"Giãn cách giữa các tin của tài khoản: chờ ~{wait}s")
            return "WAITING"
        slowmode = int(group.get("slowmode_seconds") or 0)
        if slowmode:
            last_group = await self.db.last_sent_at(account["id"], group["id"])
            if last_group and (now - last_group).total_seconds() < slowmode + 5:
                wait = int(slowmode + 5 - (now - last_group).total_seconds())
                await self._note(draft, f"Tuân thủ Slow Mode {slowmode}s: chờ ~{wait}s")
                return "WAITING"

        locked = await self.db.update(
            "UPDATE draft_replies SET status='SENDING', error=NULL WHERE id=? AND status='APPROVED'", (draft_id,)
        )
        if not locked:
            return "SKIPPED"
        await self._broadcast_draft(draft_id)

        account_id = int(account["id"])
        group_id = int(group["id"])
        trace = SendTrace(f"bản nháp #{draft_id} · acc {account_id} → nhóm {group_id}", draft["reply_text"])
        try:
            async with self.accounts.lock(account_id):
                client = await trace.run("1. kết nối tài khoản", self.accounts.get_client(account_id, retry=True))
                entity = await trace.run("2. lấy peer nhóm từ cache session", self.groups.send_peer(client, group))
                topic_id = topic_reply_to(group.get("topic_id"))
                seconds = typing_seconds(draft["reply_text"], await self.db.get_float("TYPING_MIN_SECONDS", 3),
                                         await self.db.get_float("TYPING_MAX_SECONDS", 8))
                where = f"chủ đề #{topic_id}" if topic_id else "General/nhóm thường"
                await trace.run(f"3. đang nhập {seconds:.0f}s ({where})",
                                typing_pause(client, entity, seconds, topic_id))  # "đang nhập..." đúng chủ đề
                reply_to = draft["target_message_id"] if draft["action"] == "QUOTE_REPLY" else topic_id
                try:
                    sent = await trace.run(f"4. send_message → {where}" + (" (trả lời tin)" if reply_to != topic_id else ""),
                                           send_text(client, entity, draft["reply_text"], reply_to=reply_to))
                except errors.RPCError as exc:
                    if reply_to and reply_to != topic_id and ("REPLY" in str(exc).upper() or "MSG_ID_INVALID" in str(exc).upper()):
                        # Tin gốc đã bị xoá → gửi thường (vẫn trong đúng chủ đề nếu có).
                        sent = await trace.run(f"4b. send_message → {where} (tin gốc đã xoá, gửi thường)",
                                               send_text(client, entity, draft["reply_text"], reply_to=topic_id))
                    else:
                        raise
                # Đánh dấu tin gốc của khách là đã được CSKH xử lý bằng một reaction.
                if draft["action"] == "QUOTE_REPLY" and draft["target_message_id"]:
                    await self._mark_handled(client, entity, int(draft["target_message_id"]))
        except errors.RPCError as exc:
            code = rpc_code(exc)
            if code in TOPIC_CLOSED_CODES | TOPIC_GONE_CODES:
                # Chủ đề bị khoá / xoá: ghi nhận để giao diện cảnh báo 🔒, không phạt tài khoản.
                await self.groups.mark_topic(group_id, group.get("topic_id"), code)
                await self._fail(draft, f"{code}: chủ đề đang khoá hoặc đã bị xoá → chọn chủ đề khác (nút 📌 ở tab Nhóm). "
                                        f"{trace_of(exc)}")
                return "FAILED"
            kind = await self.breaker.handle(exc, account_id=account_id, group_id=group_id,
                                             context=f"Gửi bản nháp #{draft_id}")
            if kind in RETRYABLE_KINDS:
                await self.db.update_fields("draft_replies", draft_id,
                                            {"status": "APPROVED", "error": f"{kind}: sẽ thử lại sau"})
                await self._broadcast_draft(draft_id)
                return "RETRY"
            await self._fail(draft, f"{describe_exc(exc)}. {trace_of(exc)}", level="ERROR")
            return "FAILED"
        except (AccountError, GroupError) as exc:
            await self._fail(draft, f"{exc} | {describe_exc(exc)}. {trace_of(exc)}")
            return "FAILED"
        except NETWORK_ERRORS as exc:
            # Không chắc tin đã tới Telegram hay chưa → không tự gửi lại để tránh trùng.
            await self._network_lost(account_id, group_id, f"Gửi bản nháp #{draft_id}", exc)
            await self._fail(draft, f"Mất kết nối khi gửi ({describe_exc(exc)}). Kiểm tra nhóm trước khi gửi lại. "
                                    f"{trace_of(exc)}")
            return "FAILED"
        except Exception as exc:  # noqa: BLE001
            logger.exception("Lỗi gửi bản nháp %s", draft_id)
            await self._fail(draft, f"Lỗi không mong muốn: {describe_exc(exc)}. {trace_of(exc)}", level="ERROR")
            return "FAILED"

        await self.db.update_fields("draft_replies", draft_id, {
            "status": "SENT", "sent_at": now_str(), "sent_message_id": message_id(sent),
            "error": None if message_id(sent) is not None else "⚠️ " + NO_MESSAGE_NOTE[:480],
        })
        await log_activity(
            self.db, "SEND", level="INFO" if message_id(sent) is not None else "WARNING", account_id=account_id,
            group_id=group_id, status="SENT" if message_id(sent) is not None else "UNCONFIRMED",
            topic=draft["topic_summary"], original_message=draft.get("target_message_text"),
            reply_text=draft["reply_text"],
            detail=(f"Đã gửi bản nháp #{draft_id} ({draft['action']}) → message_id {message_id(sent)} | Các bước: {trace.text()}"
                    + ("" if message_id(sent) is not None else f" | {NO_MESSAGE_NOTE}"))[:1500],
        )
        await self._broadcast_draft(draft_id)
        await hub.broadcast("group", {"id": group_id})
        await hub.broadcast("account", {"id": account_id})
        return "SENT"
