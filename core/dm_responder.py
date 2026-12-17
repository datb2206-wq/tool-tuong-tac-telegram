"""Tự trả lời tin nhắn riêng (DM): người lạ nhắn tới tài khoản → gửi mẫu tin cài sẵn.

Client chạy với receive_updates=False nên module này KHÔNG nghe sự kiện realtime mà định kỳ đọc
danh sách hội thoại (get_dialogs) của từng tài khoản đã bật, tìm hội thoại riêng có tin CHƯA ĐỌC
mà tin cuối là của người kia, rồi trả lời bằng mẫu tin (chọn ngẫu nhiên, hỗ trợ spintax và
{name}/{username}). Mỗi người chỉ được trả lời 1 lần trong DM_COOLDOWN_HOURS để không spam.
Lỗi Telegram đi qua Circuit Breaker (PeerFlood/FloodWait → tự ngắt tài khoản).
"""
from __future__ import annotations

import asyncio
import logging
import random
from datetime import datetime, timedelta, timezone
from typing import Any

from telethon import errors, types

from core.account_manager import AccountError, AccountManager
from core.events import hub, log_activity
from core.safety import CircuitBreaker, account_ready
from core.ai_engine import AIError
from core.lang_detect import detect_lang, split_lang_templates
from core.scheduler import spin, split_templates
from database import TIME_FMT, Database, now_str, today_str

logger = logging.getLogger("crm.dm")

NETWORK_ERRORS: tuple[type[BaseException], ...] = (ConnectionError, OSError, asyncio.TimeoutError)
SERVICE_USER_IDS = {777000, 42777}  # thông báo hệ thống Telegram
MAX_REPLIES_PER_ROUND = 5
# Người nhận chặn / không cho nhắn: ghi nhận để không thử lại liên tục, không phải lỗi tài khoản.
RECIPIENT_ERRORS: tuple[type[BaseException], ...] = tuple(
    e for e in (getattr(errors, n, None) for n in (
        "UserIsBlockedError", "UserPrivacyRestrictedError", "InputUserDeactivatedError",
        "UserDeactivatedError", "PeerIdInvalidError", "ChatWriteForbiddenError",
        "PrivacyPremiumRequiredError",
    )) if e is not None
)


def render_dm(template: str, user: Any) -> str:
    name = (getattr(user, "first_name", None) or "").strip() or "bạn"
    username = getattr(user, "username", None) or ""
    text = spin(template)
    return text.replace("{name}", name).replace("{username}", ("@" + username) if username else name)


class DMResponder:
    def __init__(self, db: Database, accounts: AccountManager, breaker: CircuitBreaker,
                 working_hours_ok: Any, ai: Any = None) -> None:
        self.db = db
        self.accounts = accounts
        self.breaker = breaker
        self.working_hours_ok = working_hours_ok
        self.ai = ai
        self._stop = asyncio.Event()
        self._wake = asyncio.Event()
        self._task: asyncio.Task | None = None
        self._next_poll: dict[int, float] = {}

    async def start(self) -> None:
        self._stop.clear()
        if self._task is None or self._task.done():
            self._task = asyncio.create_task(self._loop(), name="dm-loop")

    async def stop(self) -> None:
        self._stop.set()
        self._wake.set()
        if self._task:
            self._task.cancel()
            await asyncio.gather(self._task, return_exceptions=True)
            self._task = None

    def wake(self) -> None:
        self._next_poll.clear()
        self._wake.set()

    async def _loop(self) -> None:
        loop = asyncio.get_running_loop()
        while not self._stop.is_set():
            try:
                if await self.db.get_bool("DM_AUTOREPLY_ENABLED") and (
                        not await self.db.get_bool("DM_RESPECT_HOURS") or await self.working_hours_ok()):
                    interval = max(30, await self.db.get_int("DM_POLL_SECONDS", 120))
                    rows = await self.db.fetchall(
                        "SELECT id FROM accounts WHERE enabled=1 AND status='LIVE' AND dm_autoreply=1 "
                        "AND (paused_until IS NULL OR paused_until < ?) ORDER BY id", (now_str(),))
                    for r in rows:
                        if self._stop.is_set():
                            break
                        acc_id = int(r["id"])
                        if self._next_poll.get(acc_id, 0) > loop.time():
                            continue
                        self._next_poll[acc_id] = loop.time() + interval * random.uniform(0.8, 1.3)
                        try:
                            await self.poll_account(acc_id)
                        except asyncio.CancelledError:
                            raise
                        except Exception:  # noqa: BLE001
                            logger.exception("Lỗi tự trả lời DM tài khoản %s", acc_id)
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001
                logger.exception("Lỗi vòng tự trả lời DM")
            try:
                await asyncio.wait_for(self._wake.wait(), timeout=15)
            except asyncio.TimeoutError:
                pass
            self._wake.clear()

    async def _replied_recently(self, account_id: int, user_id: int, hours: int) -> bool:
        since = (datetime.now() - timedelta(hours=max(1, hours))).strftime(TIME_FMT)
        return bool(await self.db.fetchval(
            "SELECT 1 FROM dm_replies WHERE account_id=? AND user_id=? AND created_at >= ? LIMIT 1",
            (account_id, user_id, since)))

    async def _record(self, account_id: int, user: Any, incoming: str, reply: str, status: str,
                      error: str | None = None, lang: str = "", mode: str = "") -> None:
        name = " ".join(filter(None, [getattr(user, "first_name", None), getattr(user, "last_name", None)]))
        await self.db.insert(
            "INSERT INTO dm_replies(account_id, user_id, user_name, username, incoming_text, reply_text, status, error, "
            "lang, mode, created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
            (account_id, int(user.id), name[:120], getattr(user, "username", None), (incoming or "")[:1000],
             reply[:4000], status, error, lang or None, mode or None, now_str()))
        await hub.broadcast("dm", {"account_id": account_id})

    async def compose(self, blocks: dict[str, list[str]], user: Any, incoming: str,
                      ai_translate: bool) -> tuple[str, str, str]:
        """Chọn & soạn câu trả lời theo ngôn ngữ người nhắn → (nội dung, mã ngôn ngữ, cách chọn).

        1) Có mẫu riêng cho ngôn ngữ nhận diện được → dùng mẫu đó.
        2) Không có → lấy mẫu mặc định; nếu bật AI dịch thì Gemini dịch sang ngôn ngữ người nhắn
           (nếu Gemini nhận ra ngôn ngữ có mẫu riêng thì dùng luôn mẫu đó thay vì dịch).
        3) AI lỗi / tin chỉ có ảnh, sticker → gửi mẫu mặc định.
        """
        lang = detect_lang(incoming)
        if lang and lang in blocks and lang != "":
            return render_dm(random.choice(blocks[lang]), user)[:4000], lang, "template"
        default = blocks.get("") or blocks.get("vi") or next(iter(blocks.values()))
        text = render_dm(random.choice(default), user)[:4000]
        # Ngôn ngữ của chính mẫu mặc định: người nhắn cùng tiếng → dùng luôn, không cần AI.
        default_lang = detect_lang(" ".join(default))
        if lang and lang == default_lang:
            return text, lang, "template"
        if ai_translate and incoming.strip():
            try:
                ai_lang, translated = await self.ai.translate_reply(text, incoming)
                if ai_lang in blocks and ai_lang != "":
                    return render_dm(random.choice(blocks[ai_lang]), user)[:4000], ai_lang, "template"
                if ai_lang == default_lang:
                    return text, ai_lang, "template"
                return translated[:4000], (ai_lang if ai_lang != "und" else lang), "ai"
            except AIError as exc:
                logger.info("DM: AI dịch lỗi, dùng mẫu mặc định: %s", exc)
                return text, lang, "default (AI lỗi)"
        return text, lang, "default"

    async def poll_account(self, account_id: int) -> int:
        """Một lượt kiểm tra hộp thư của tài khoản. Trả về số tin đã trả lời."""
        account = await self.db.get_account(account_id)
        ok, _ = account_ready(account)
        if not ok or not account.get("dm_autoreply"):
            return 0
        # Kịch bản riêng của tài khoản (nếu có) được ưu tiên hơn mẫu chung.
        raw = (account.get("dm_templates") or "").strip() or await self.db.get_setting("DM_TEMPLATES")
        use_lang = await self.db.get_bool("DM_LANG_TEMPLATES")
        blocks = split_lang_templates(raw) if use_lang else {"": (raw or "").strip()}
        blocks = {k: split_templates(v) for k, v in blocks.items()}
        blocks = {k: v for k, v in blocks.items() if v}
        if not blocks:
            return 0
        ai_translate = bool(self.ai) and await self.db.get_bool("DM_AI_TRANSLATE")
        daily = await self.db.get_int("DM_DAILY_LIMIT", 50)
        sent_today = int(await self.db.fetchval(
            "SELECT COUNT(*) FROM dm_replies WHERE account_id=? AND status='SENT' AND substr(created_at,1,10)=?",
            (account_id, today_str()), 0))
        if daily and sent_today >= daily:
            return 0
        cooldown = await self.db.get_int("DM_COOLDOWN_HOURS", 24)
        max_age = await self.db.get_int("DM_MAX_AGE_HOURS", 12)
        only_strangers = await self.db.get_bool("DM_ONLY_STRANGERS")
        mark_read = await self.db.get_bool("DM_MARK_READ")
        cutoff = datetime.now(timezone.utc) - timedelta(hours=max(1, max_age))

        replied = 0
        try:
            async with self.accounts.lock(account_id):
                client = await self.accounts.get_client(account_id, retry=False)
                dialogs = await client.get_dialogs(limit=40)
                for d in dialogs:
                    if replied >= MAX_REPLIES_PER_ROUND or (daily and sent_today + replied >= daily):
                        break
                    user = d.entity
                    msg = d.message
                    if not isinstance(user, types.User) or not d.unread_count or msg is None or msg.out:
                        continue
                    if user.bot or user.is_self or user.deleted or user.id in SERVICE_USER_IDS:
                        continue
                    if only_strangers and (user.contact or user.mutual_contact):
                        continue
                    if msg.date and msg.date < cutoff:
                        continue
                    if await self._replied_recently(account_id, user.id, cooldown):
                        continue
                    incoming = msg.message or "[media]"
                    text, lang, mode = await self.compose(blocks, user, msg.message or "", ai_translate)
                    try:
                        await asyncio.sleep(random.uniform(2, 5))  # "đọc tin" trước khi trả lời
                        if mark_read:
                            await client.send_read_acknowledge(user, max_id=msg.id)
                        async with client.action(user, "typing"):
                            await asyncio.sleep(min(8.0, max(2.0, len(text) / 18)) + random.uniform(0, 1.5))
                        await client.send_message(user, text, link_preview=False, parse_mode=None)
                    except RECIPIENT_ERRORS as exc:
                        await self._record(account_id, user, incoming, text, "FAILED", type(exc).__name__, lang, mode)
                        continue
                    await self._record(account_id, user, incoming, text, "SENT", None, lang, mode)
                    await log_activity(self.db, "DM_REPLY", account_id=account_id, status="SENT",
                                       original_message=incoming[:500], reply_text=text,
                                       detail=f"Tự trả lời tin nhắn riêng từ {user.first_name or ''} (id {user.id})")
                    replied += 1
                    await asyncio.sleep(random.uniform(8, 20))  # giãn cách giữa các người nhận
        except errors.RPCError as exc:
            await self.breaker.handle(exc, account_id=account_id, context="Tự trả lời tin nhắn riêng")
        except AccountError as exc:
            logger.info("DM: bỏ qua tài khoản %s: %s", account_id, exc)
        except NETWORK_ERRORS as exc:
            logger.info("DM: mất kết nối tài khoản %s: %r", account_id, exc)
        if replied:
            await hub.broadcast("account", {"id": account_id})
        return replied
