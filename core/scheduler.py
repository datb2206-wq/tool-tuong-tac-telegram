"""Lịch gửi: tự gửi mẫu tin soạn sẵn vào các nhóm theo VÒNG (không qua AI/duyệt).

Mỗi lịch (scheduled_posts) có nhiều mẫu tin và danh sách nhóm (scheduled_targets). Một vòng = gửi lần
lượt từng nhóm, giữa 2 nhóm nghỉ gap_min–gap_max giây; gửi xong cả vòng thì nghỉ interval_min–interval_max
phút rồi bắt đầu vòng mới (round_no + 1). Nhóm đã xong vòng hiện tại có done_round = round_no.
Tin được gửi bằng tài khoản phụ trách của nhóm, dùng chung các lớp an toàn với phần trả lời AI: giãn cách giữa các tin của tài
khoản, Slow Mode, giới hạn/ngày, Circuit Breaker (FloodWait/PeerFlood/bị cấm → tự ngắt).
"""
from __future__ import annotations

import asyncio
import logging
import random
import re
from datetime import datetime, timedelta
from typing import Any

from telethon import errors

from core.account_manager import AccountError, AccountManager
from core.events import hub, log_activity
from core.group_manager import GroupError, GroupManager
from core.safety import CircuitBreaker, account_ready, group_ready
import traceback

from core.tg_send import (NO_MESSAGE_CODE, NO_MESSAGE_NOTE, TOPIC_CLOSED_CODES, TOPIC_GONE_CODES, SendTrace,
                          describe_exc, message_id, rpc_code, send_text, topic_reply_to, trace_of, typing_pause,
                          typing_seconds)
from database import TIME_FMT, Database, now_str, shift_str, today_str

logger = logging.getLogger("crm.scheduler")

GAP_FLOOR = 15  # giây: giãn cách tối thiểu giữa 2 nhóm trong 1 vòng
NETWORK_ERRORS: tuple[type[BaseException], ...] = (ConnectionError, OSError, asyncio.TimeoutError)

# Mã lỗi Telegram hay gặp khi đăng nhóm → giải thích ngắn + cách xử lý (hiện ở cột Trạng thái).
TG_HINTS = {
    "TOPIC_CLOSED": "chủ đề này đang KHOÁ (chỉ admin được đăng) → đã đánh dấu 🔒; chọn chủ đề khác cho nhóm (nút 📌 ở tab Nhóm hoặc trong Lịch gửi)",
    "TOPIC_DELETED": "chủ đề đã bị xoá → bấm 📌 ở tab Nhóm, «Tải lại chủ đề» rồi chọn chủ đề khác",
    "TOPIC_ID_INVALID": "chủ đề không tồn tại → bấm 📌 ở tab Nhóm, «Tải lại chủ đề» rồi chọn lại",
    "CHAT_GUEST_SEND_FORBIDDEN": "tài khoản chưa tham gia nhóm → vào nhóm bằng tài khoản này rồi bấm 🔄",
    "CHAT_WRITE_FORBIDDEN": "tài khoản không có quyền gửi tin trong nhóm/chủ đề này",
    "CHAT_SEND_PLAIN_FORBIDDEN": "nhóm không cho gửi tin chữ",
    "CHAT_RESTRICTED": "nhóm đang hạn chế gửi tin",
    "USER_BANNED_IN_CHANNEL": "tài khoản bị cấm gửi tin (bị nhóm hoặc Telegram hạn chế)",
    "CHANNEL_PRIVATE": "tài khoản không còn trong nhóm (bị kick hoặc nhóm riêng tư)",
    "CHAT_ADMIN_REQUIRED": "chỉ admin được đăng ở đây",
    "PEER_ID_INVALID": "tài khoản chưa tham gia nhóm → vào nhóm bằng tài khoản này rồi bấm 🔄",
    "FROZEN_METHOD_INVALID": "tài khoản bị Telegram ĐÓNG BĂNG → đã dừng tài khoản; nhắn @SpamBot để xem lý do/kháng nghị",
    "FROZEN_PARTICIPANT_MISSING": "tài khoản bị Telegram ĐÓNG BĂNG → đã dừng tài khoản; nhắn @SpamBot để xem lý do/kháng nghị",
    "USER_DEACTIVATED_BAN": "tài khoản bị Telegram KHOÁ (ban) → đã dừng tài khoản",
}


def tg_error_text(exc: Exception, group: dict[str, Any] | None = None, topic_id: Any = "group") -> str:
    """Mã lỗi Telegram + giải thích. topic_id = chủ đề thực tế đã gửi ("group" = theo nhóm)."""
    code = rpc_code(exc)
    hint = TG_HINTS.get(code, "")
    if not hint and "TOPIC" in code:
        hint = "lỗi chủ đề → bấm 📌 ở tab Nhóm để chọn lại chủ đề cần đăng"
    if group is not None:
        tid = group.get("topic_id") if topic_id == "group" else topic_id
        forum = group.get("is_forum") or group.get("topic_title") == "General" or group.get("topic_id")
        if forum and not topic_reply_to(tid) and "TOPIC" not in code:
            hint = (hint + "; " if hint else "") + "nhóm có nhiều Chủ đề mà đang đăng vào General → chọn chủ đề cần đăng (nút 📌)"
    return f"{code}: {hint}" if hint else code
_SPIN = re.compile(r"\{([^{}]*\|[^{}]*)\}")
_SEP = re.compile(r"^\s*-{3,}\s*$", re.M)


def split_templates(raw: str | None) -> list[str]:
    """Tách nhiều mẫu tin ngăn cách bằng một dòng '---'."""
    return [t.strip() for t in _SEP.split(raw or "") if t.strip()]


def spin(text: str) -> str:
    """Spintax {chào|xin chào|hi} → chọn ngẫu nhiên một phương án (hỗ trợ lồng nhau)."""
    for _ in range(20):
        new = _SPIN.sub(lambda m: random.choice(m.group(1).split("|")), text)
        if new == text:
            break
        text = new
    return text


def _later(minutes_lo: float, minutes_hi: float) -> str:
    return shift_str(random.uniform(minutes_lo, max(minutes_lo, minutes_hi)) * 60)


class Scheduler:
    def __init__(self, db: Database, accounts: AccountManager, groups: GroupManager,
                 breaker: CircuitBreaker, working_hours_ok: Any) -> None:
        self.db = db
        self.ai: Any = None  # AIEngine (gán sau khi khởi tạo) — dùng cho tuỳ chọn "AI viết lại mỗi lần gửi"
        self.accounts = accounts
        self.groups = groups
        self.breaker = breaker
        self.working_hours_ok = working_hours_ok
        self._stop = asyncio.Event()
        self._wake = asyncio.Event()
        self._task: asyncio.Task | None = None

    # ----------------------------------------------------------- lifecycle
    async def start(self) -> None:
        self._stop.clear()
        if self._task is None or self._task.done():
            self._task = asyncio.create_task(self._loop(), name="schedule-loop")

    async def stop(self) -> None:
        self._stop.set()
        self._wake.set()
        if self._task:
            self._task.cancel()
            await asyncio.gather(self._task, return_exceptions=True)
            self._task = None

    def wake(self) -> None:
        self._wake.set()

    async def _loop(self) -> None:
        while not self._stop.is_set():
            sleep_for = 30.0
            try:
                posts = await self.db.fetchall(
                    "SELECT * FROM scheduled_posts WHERE enabled = 1 AND (next_at IS NULL OR next_at <= ?) ORDER BY id",
                    (now_str(),))
                for post in posts:
                    if self._stop.is_set():
                        break
                    try:
                        await self._run_post(post)
                    except asyncio.CancelledError:
                        raise
                    except Exception:  # noqa: BLE001
                        logger.exception("Lỗi lịch gửi %s", post["id"])
                        await self._post_next(post["id"], _later(5, 10))
                nxt = await self.db.fetchval(
                    "SELECT MIN(COALESCE(next_at, '')) FROM scheduled_posts WHERE enabled = 1")
                if nxt is not None:
                    try:
                        sleep_for = (datetime.strptime(nxt, TIME_FMT) - datetime.now()).total_seconds() if nxt else 0
                    except ValueError:
                        sleep_for = 30.0
                sleep_for = min(30.0, max(1.0, sleep_for))
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001
                logger.exception("Lỗi vòng lịch gửi")
            try:
                await asyncio.wait_for(self._wake.wait(), timeout=sleep_for)
            except asyncio.TimeoutError:
                pass
            self._wake.clear()

    async def _post_next(self, post_id: int, next_at: str) -> None:
        await self.db.update("UPDATE scheduled_posts SET next_at=? WHERE id=?", (next_at, post_id))

    async def _run_post(self, post: dict[str, Any]) -> None:
        """Xử lý 1 bước của lịch: gửi nhóm kế tiếp trong vòng, hoặc kết thúc vòng."""
        if not split_templates(post["templates"]):
            await self._post_next(post["id"], _later(30, 60))
            return
        rn = int(post.get("round_no") or 1)
        pending = await self.db.fetchall(
            "SELECT post_id, group_id, last_index, next_run_at, topic_id FROM scheduled_targets "
            "WHERE post_id=? AND COALESCE(done_round, 0) < ? ORDER BY group_id", (post["id"], rn))
        if not pending:
            # Xong vòng → nghỉ rồi bắt đầu vòng mới.
            nxt = _later(post["interval_min"], post["interval_max"])
            await self.db.update("UPDATE scheduled_posts SET round_no=?, next_at=? WHERE id=?", (rn + 1, nxt, post["id"]))
            await log_activity(self.db, "SCHEDULED", status="ROUND_DONE",
                               detail=f"Lịch «{post['name']}» xong vòng {rn}; vòng {rn + 1} bắt đầu lúc {nxt[11:16]}")
            await hub.broadcast("schedule", {"id": post["id"]})
            return
        now = now_str()
        due = [t for t in pending if not t["next_run_at"] or t["next_run_at"] <= now]
        if not due:
            await self._post_next(post["id"], min(t["next_run_at"] for t in pending))
            return
        row = due[0]
        try:
            outcome = await self._process(row, post)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001
            logger.exception("Lỗi lịch gửi %s/%s", row["post_id"], row["group_id"])
            await log_activity(self.db, "SCHEDULED", level="ERROR", group_id=row["group_id"], status="FAILED",
                               detail=(f"Lịch «{post['name']}»: lỗi không mong muốn — {describe_exc(exc)}. "
                                       f"{trace_of(exc)}")[:1500])
            await self._set(row, now, f"Lỗi: {exc!r}"[:200])
            outcome = "skip"
        if outcome in ("sent", "skip"):
            await self.db.update(
                "UPDATE scheduled_targets SET done_round=?, next_run_at=NULL WHERE post_id=? AND group_id=?",
                (rn, row["post_id"], row["group_id"]))
        if outcome == "sent":
            lo = max(GAP_FLOOR, int(post.get("gap_min") or 60))
            hi = max(lo, int(post.get("gap_max") or lo))
            await self._post_next(post["id"], shift_str(random.uniform(lo, hi)))
        elif outcome == "hours":
            await self._post_next(post["id"], _later(10, 15))
        else:
            await self._post_next(post["id"], shift_str(random.uniform(1, 3)))
        await hub.broadcast("schedule", {"id": post["id"]})

    async def _set(self, row: dict[str, Any], next_run_at: str, status: str, last_index: int | None = None) -> None:
        if last_index is None:
            await self.db.update(
                "UPDATE scheduled_targets SET next_run_at=?, last_status=? WHERE post_id=? AND group_id=?",
                (next_run_at, status[:200], row["post_id"], row["group_id"]))
        else:
            await self.db.update(
                "UPDATE scheduled_targets SET next_run_at=?, last_status=?, last_index=? WHERE post_id=? AND group_id=?",
                (next_run_at, status[:200], last_index, row["post_id"], row["group_id"]))
        await hub.broadcast("schedule", {"id": row["post_id"]})

    async def _count_today(self, *, post_id: int | None = None, group_id: int | None = None,
                           account_id: int | None = None) -> int:
        sql = "SELECT COUNT(*) FROM scheduled_sends WHERE substr(sent_at,1,10)=?"
        params: list[Any] = [today_str()]
        for col, val in (("post_id", post_id), ("group_id", group_id), ("account_id", account_id)):
            if val is not None:
                sql += f" AND {col}=?"
                params.append(val)
        return int(await self.db.fetchval(sql, params, 0))

    # ------------------------------------------------------------ gửi tin
    @staticmethod
    def target_topic(row: dict[str, Any], group: dict[str, Any]) -> int | None:
        """Chủ đề thực tế để đăng: chủ đề riêng của lịch cho nhóm này > chủ đề của nhóm. 1/None = General."""
        if row.get("topic_id") is not None:
            return int(row["topic_id"])
        return int(group["topic_id"]) if group.get("topic_id") else None

    async def _compose(self, post: dict[str, Any], templates: list[str], last_index: Any) -> tuple[int, str]:
        """Chọn mẫu ngẫu nhiên (không lặp mẫu vừa gửi) → spintax → (tuỳ chọn) AI viết lại cho khác đi."""
        choices = list(range(len(templates)))
        if len(choices) > 1 and last_index in choices:
            choices.remove(last_index)
        idx = random.choice(choices)
        text = spin(templates[idx])[:4000]
        if post.get("ai_rewrite") and self.ai is not None and not self.ai.quota_paused():
            try:
                text = (await self.ai.rewrite_post(text))[:4000] or text
            except Exception as exc:  # noqa: BLE001 — AI lỗi/hết lượt → gửi bản spintax gốc
                logger.info("AI viết lại lỗi, dùng mẫu gốc: %s", exc)
        return idx, text

    async def _deliver(self, account_id: int, group: dict[str, Any], text: str, topic_id: int | None,
                       trace: SendTrace | None = None) -> Any:
        """Lấy peer nhóm (cache) → "đang nhập..." (đúng chủ đề) 3–8 giây theo độ dài → gửi văn bản thuần.

        KHÔNG có bước lọc nội dung, không hỏi @SpamBot, không resolve username / tải chủ đề trước khi gửi.
        Mỗi bước được ghi vào `trace` (console + log) kèm nguyên văn lỗi Telethon nếu có.
        """
        trace = trace or SendTrace(f"acc {account_id} → nhóm {group.get('id')}", text)
        reply_to = topic_reply_to(topic_id)
        async with self.accounts.lock(account_id):
            client = await trace.run("1. kết nối tài khoản", self.accounts.get_client(account_id, retry=True))
            entity = await trace.run("2. lấy peer nhóm từ cache session", self.groups.send_peer(client, group))
            seconds = typing_seconds(text, await self.db.get_float("TYPING_MIN_SECONDS", 3),
                                     await self.db.get_float("TYPING_MAX_SECONDS", 8))
            where = f"chủ đề #{reply_to}" if reply_to else "General/nhóm thường"
            await trace.run(f"3. đang nhập {seconds:.0f}s ({where})", typing_pause(client, entity, seconds, reply_to))
            sent = await trace.run(f"4. send_message → {where}", send_text(client, entity, text, reply_to=reply_to))
            trace.sent = True
            if message_id(sent) is None:
                trace.steps.append("⚠ Telegram không trả về tin vừa gửi (send_message → None)")
            return sent

    async def _tool_block(self, row: dict[str, Any], post: dict[str, Any], group_id: int, account_id: int | None,
                          why: str) -> None:
        """Tool tự KHÔNG gửi (tài khoản/nhóm đang bị tạm dừng, tắt, mất quyền...) → ghi rõ là chặn phía tool."""
        msg = f"TOOL TỰ CHẶN — CHƯA gửi gì lên Telegram: {why}"
        await log_activity(self.db, "SCHEDULED", level="WARNING", account_id=account_id, group_id=group_id,
                           status="BLOCKED_BY_TOOL", detail=f"Lịch «{post['name']}»: {msg}"[:1000])
        await self._set(row, now_str(), f"Bỏ qua (tool chặn, chưa gửi): {why}")

    async def _on_rpc_error(self, exc: errors.RPCError, post: dict[str, Any], group: dict[str, Any],
                            account_id: int, text: str, topic_id: int | None) -> None:
        code = rpc_code(exc)
        if code in TOPIC_CLOSED_CODES | TOPIC_GONE_CODES:
            # Lỗi riêng của chủ đề: ghi nhận chủ đề khoá/mất, KHÔNG phạt tài khoản/nhóm.
            await self.groups.mark_topic(int(group["id"]), topic_id, code)
            kind = code
        else:
            kind = await self.breaker.handle(exc, account_id=account_id, group_id=int(group["id"]),
                                             context=f"Lịch gửi «{post['name']}»")
        await log_activity(self.db, "SCHEDULED", level="WARNING", account_id=account_id, group_id=int(group["id"]),
                           status="FAILED", reply_text=text,
                           detail=(f"Lịch «{post['name']}»: {kind} — {tg_error_text(exc, group, topic_id)} | "
                                   f"Lỗi gốc: {describe_exc(exc)}. {trace_of(exc)}")[:1500])

    async def test_send(self, post_id: int, group_id: int) -> dict[str, Any]:
        """Nút "Test gửi 1 tin": gửi NGAY 1 tin của lịch vào 1 nhóm/chủ đề, trả về chi tiết lỗi Telethon nếu có.
        Không tính vào vòng; vẫn ghi lịch sử gửi."""
        post = await self.db.fetchone("SELECT * FROM scheduled_posts WHERE id=?", (post_id,))
        row = await self.db.fetchone("SELECT * FROM scheduled_targets WHERE post_id=? AND group_id=?", (post_id, group_id))
        if not post or not row:
            return {"ok": False, "error": "Không tìm thấy lịch hoặc nhóm trong lịch"}
        templates = split_templates(post["templates"])
        group = await self.db.get_group(group_id)
        if not templates or not group:
            return {"ok": False, "error": "Lịch chưa có mẫu tin hoặc nhóm đã bị xoá"}
        sender_id = post.get("account_id") or group.get("account_id")
        account = await self.db.get_account(sender_id) if sender_id else None
        if not account:
            return {"ok": False, "source": "tool", "error": "Nhóm chưa gán tài khoản phụ trách"}
        if not account.get("enabled") or account.get("status") not in ("LIVE", "PAUSED"):
            ok, why = account_ready(account)
            return {"ok": False, "source": "tool", "error": f"Tool chặn, chưa gửi: {why}"}
        # Test là thao tác tay để kiểm tra → vẫn gửi thử dù tool đang tạm dừng tài khoản/nhóm, nhưng báo rõ.
        notes: list[str] = []
        ok, why = account_ready(account)
        if not ok:
            notes.append(f"Tài khoản đang bị TOOL tạm dừng ({why}) — lịch tự động sẽ bỏ qua tài khoản này")
        g_ok, g_why = group_ready(group)
        if not g_ok:
            notes.append(f"Nhóm đang bị TOOL chặn ({g_why}) — lịch tự động sẽ bỏ qua nhóm này")
        topic_id = self.target_topic(row, group)
        topic_title = await self._topic_title(group, topic_id)
        idx, text = await self._compose(post, templates, row.get("last_index"))
        account_id = int(account["id"])
        info = {"account_id": account_id, "group": group.get("title") or group.get("chat_ref"),
                "topic_id": topic_id, "topic": topic_title, "text": text, "notes": notes}
        trace = SendTrace(f"TEST lịch {post_id} · acc {account_id} → nhóm {group_id}", text)
        try:
            sent = await self._deliver(account_id, group, text, topic_id, trace)
        except asyncio.CancelledError:
            raise
        except errors.RPCError as exc:
            await self._on_rpc_error(exc, post, group, account_id, text, topic_id)
            await self._set(row, now_str(), f"Test lỗi: {tg_error_text(exc, group, topic_id)}")
            return {**info, "ok": False, "source": "telegram", "code": rpc_code(exc),
                    "error": tg_error_text(exc, group, topic_id), "raw": describe_exc(exc), "trace": trace.steps}
        except (AccountError, GroupError, *NETWORK_ERRORS) as exc:
            net = isinstance(exc, NETWORK_ERRORS)
            await log_activity(self.db, "SCHEDULED", level="WARNING", account_id=account_id, group_id=group_id,
                               status="FAILED",
                               detail=f"Test lịch «{post['name']}»: {describe_exc(exc)}. {trace_of(exc)}"[:1500])
            return {**info, "ok": False, "source": "network" if net else "tool",
                    "error": "Mất kết nối khi gửi — kiểm tra nhóm trước khi thử lại" if net else str(exc),
                    "raw": describe_exc(exc), "trace": trace.steps}
        except Exception as exc:  # noqa: BLE001 — lỗi bất ngờ: trả nguyên traceback để chẩn đoán
            tb = traceback.format_exc()
            logger.error("Test gửi lịch %s → nhóm %s lỗi bất ngờ:\n%s", post_id, group_id, tb)
            await log_activity(self.db, "SCHEDULED", level="ERROR", account_id=account_id, group_id=group_id,
                               status="FAILED", detail=(f"Test lịch «{post['name']}»: lỗi bất ngờ {describe_exc(exc)}. "
                                                        f"{trace_of(exc)}\n{tb[-1200:]}")[:2000])
            return {**info, "ok": False, "source": "tool", "error": f"Lỗi bất ngờ: {type(exc).__name__}: {exc}",
                    "raw": tb[-3000:], "trace": trace.steps}
        mid = message_id(sent)
        if mid is None:
            # Vẫn ghi vào lịch sử để tính giới hạn/ngày (tin có thể đã lên nhóm rồi bị xoá).
            await self.db.insert(
                "INSERT INTO scheduled_sends(post_id, group_id, account_id, message_id, text, sent_at) VALUES (?,?,?,?,?,?)",
                (post_id, group_id, account_id, None, text, now_str()))
            await log_activity(self.db, "SCHEDULED", level="WARNING", account_id=account_id, group_id=group_id,
                               status="UNCONFIRMED", reply_text=text,
                               detail=(f"Test lịch «{post['name']}» → {topic_title}: {NO_MESSAGE_NOTE} | "
                                       f"Các bước: {trace.text()}")[:1500])
            await self._set(row, now_str(), "⚠️ Test: Telegram không trả về tin (có thể bị xoá/lọc ngay) → kiểm tra nhóm")
            return {**info, "ok": False, "source": "telegram", "code": NO_MESSAGE_CODE, "error": NO_MESSAGE_NOTE,
                    "raw": "client.send_message(...) trả về None", "trace": trace.steps}
        if not g_ok and (not group.get("can_send_messages") or group.get("paused_until")):
            # Gửi thử thành công → quyền gửi đã ổn, gỡ trạng thái chặn cũ của nhóm.
            await self.db.update_fields("groups", group_id, {"can_send_messages": 1, "paused_until": None,
                                                              "pause_reason": None, "permission_note": None})
            notes.append("Đã gỡ trạng thái chặn cũ của nhóm vì gửi thử thành công")
            await hub.broadcast("group", {"id": group_id})
        await self.db.insert(
            "INSERT INTO scheduled_sends(post_id, group_id, account_id, message_id, text, sent_at) VALUES (?,?,?,?,?,?)",
            (post_id, group_id, account_id, mid, text, now_str()))
        await log_activity(self.db, "SCHEDULED", account_id=account_id, group_id=group_id, status="TEST_SENT",
                           reply_text=text, detail=(f"Test lịch «{post['name']}» → {topic_title} · message_id {mid} | "
                                                    f"Các bước: {trace.text()}")[:1500])
        await self._set(row, now_str(), f"Test gửi OK lúc {datetime.now().strftime('%H:%M')} → {topic_title}", last_index=idx)
        return {**info, "ok": True, "message_id": mid, "trace": trace.steps}

    async def _topic_title(self, group: dict[str, Any], topic_id: int | None) -> str:
        if not topic_reply_to(topic_id):
            return "General" if (group.get("is_forum") or group.get("topic_title")) else "nhóm (không chia chủ đề)"
        t = await self.db.fetchone("SELECT title FROM group_topics WHERE group_id=? AND topic_id=?",
                                   (group["id"], topic_id))
        return (t or {}).get("title") or (group.get("topic_title") if group.get("topic_id") == topic_id else None) or f"#{topic_id}"

    # ------------------------------------------------------------ một lượt
    async def _process(self, row: dict[str, Any], post: dict[str, Any]) -> str:
        """Gửi 1 nhóm. Trả về: sent | skip (bỏ qua nhóm này trong vòng) | wait (thử lại nhóm này sau) | hours."""
        templates = split_templates(post["templates"])
        group = await self.db.get_group(row["group_id"])
        ok, why = group_ready(group)
        if not ok:
            await self._tool_block(row, post, int(row["group_id"]), None, why)
            return "skip"
        # Lịch chọn tài khoản riêng → gửi bằng đúng tài khoản đó; ngược lại dùng tài khoản phụ trách của nhóm.
        sender_id = post.get("account_id") or group.get("account_id")
        account = await self.db.get_account(sender_id) if sender_id else None
        ok, why = account_ready(account)
        if not ok:
            await self._tool_block(row, post, int(group["id"]), sender_id,
                                   (f"tài khoản không sẵn sàng — {why}" if account else "Nhóm chưa gán tài khoản phụ trách"))
            return "skip"
        if post["respect_hours"] and not await self.working_hours_ok():
            await self._set(row, now_str(), "Ngoài giờ hoạt động: chờ tới khung giờ")
            return "hours"

        limit = int(post["daily_limit"] or 0)
        if limit and await self._count_today(post_id=post["id"], group_id=group["id"]) >= limit:
            await self._set(row, now_str(), f"Đã đủ {limit} tin hôm nay → bỏ qua, gửi tiếp ngày mai")
            return "skip"
        acc_limit = await self.db.get_int("SCHEDULE_ACCOUNT_DAILY_LIMIT", 40)
        if acc_limit and await self._count_today(account_id=account["id"]) >= acc_limit:
            await self._set(row, now_str(), f"Tài khoản đã đủ {acc_limit} tin lịch gửi hôm nay → bỏ qua")
            return "skip"

        now = datetime.now()
        # Giãn cách tài khoản: không vượt quá giãn cách giữa các nhóm mà lịch này tự đặt.
        gap = min(await self.db.get_int("ACCOUNT_SEND_GAP_SECONDS", 90), max(GAP_FLOOR, int(post.get("gap_min") or 60)))
        last_any = await self.db.last_sent_at(account["id"])
        if last_any and (now - last_any).total_seconds() < gap:
            wait = gap - (now - last_any).total_seconds()
            await self._set(row, shift_str(wait + random.uniform(2, 10)), f"Giãn cách tài khoản: chờ ~{int(wait)}s")
            return "wait"
        slowmode = int(group.get("slowmode_seconds") or 0)
        if slowmode:
            last_group = await self.db.last_sent_at(account["id"], group["id"])
            if last_group and (now - last_group).total_seconds() < slowmode + 5:
                wait = slowmode + 5 - (now - last_group).total_seconds()
                await self._set(row, shift_str(wait + random.uniform(2, 10)), f"Slow Mode: chờ ~{int(wait)}s")
                return "wait"

        idx, text = await self._compose(post, templates, row.get("last_index"))
        topic_id = self.target_topic(row, group)

        account_id, group_id = int(account["id"]), int(group["id"])
        trace = SendTrace(f"lịch {post['id']} · acc {account_id} → nhóm {group_id}", text)
        try:
            sent = await self._deliver(account_id, group, text, topic_id, trace)
        except errors.RPCError as exc:
            await self._on_rpc_error(exc, post, group, account_id, text, topic_id)
            await self._set(row, now_str(), f"Lỗi Telegram {tg_error_text(exc, group, topic_id)} (bỏ qua vòng này)")
            return "skip"
        except (AccountError, GroupError) as exc:
            await log_activity(self.db, "SCHEDULED", level="WARNING", account_id=account_id, group_id=group_id,
                               status="FAILED", detail=f"Lịch «{post['name']}»: {describe_exc(exc)}. {trace_of(exc)}"[:1500])
            await self._set(row, now_str(), f"Bỏ qua: {exc}")
            return "skip"
        except NETWORK_ERRORS as exc:
            # Không chắc tin đã tới hay chưa → đẩy lùi cả chu kỳ để tránh gửi trùng liên tục.
            await log_activity(self.db, "SCHEDULED", level="WARNING", account_id=account_id, group_id=group_id,
                               status="FAILED", detail=(f"Lịch «{post['name']}»: mất kết nối — {describe_exc(exc)}. "
                                                        f"{trace_of(exc)}")[:1500])
            await self._set(row, now_str(), "Mất kết nối khi gửi: bỏ qua vòng này")
            return "skip"

        await self.db.insert(
            "INSERT INTO scheduled_sends(post_id, group_id, account_id, message_id, text, sent_at) VALUES (?,?,?,?,?,?)",
            (post["id"], group_id, account_id, message_id(sent), text, now_str()))
        if message_id(sent) is None:
            # Không lặp lại ngay (tránh spam): coi như đã gửi lượt này nhưng cảnh báo rõ.
            await log_activity(self.db, "SCHEDULED", level="WARNING", account_id=account_id, group_id=group_id,
                               status="UNCONFIRMED", reply_text=text,
                               detail=f"Lịch gửi «{post['name']}»: {NO_MESSAGE_NOTE} | Các bước: {trace.text()}"[:1500])
            await self._set(row, now_str(), f"⚠️ {datetime.now().strftime('%H:%M')} Telegram không trả về tin "
                                            "(có thể bị bot/admin xoá ngay hoặc TK bị hạn chế) → kiểm tra nhóm", last_index=idx)
        else:
            await log_activity(self.db, "SCHEDULED", account_id=account_id, group_id=group_id, status="SENT",
                               reply_text=text, detail=(f"Lịch gửi «{post['name']}» → message_id {message_id(sent)} | "
                                                        f"Các bước: {trace.text()}")[:1500])
            await self._set(row, now_str(), f"Đã gửi lúc {datetime.now().strftime('%H:%M')}", last_index=idx)
        await hub.broadcast("group", {"id": group_id})
        await hub.broadcast("account", {"id": account_id})
        return "sent"
