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
from database import TIME_FMT, Database, now_str, shift_str, today_str

logger = logging.getLogger("crm.scheduler")

GAP_FLOOR = 15  # giây: giãn cách tối thiểu giữa 2 nhóm trong 1 vòng
NETWORK_ERRORS: tuple[type[BaseException], ...] = (ConnectionError, OSError, asyncio.TimeoutError)

# Mã lỗi Telegram hay gặp khi đăng nhóm → giải thích ngắn + cách xử lý (hiện ở cột Trạng thái).
TG_HINTS = {
    "TOPIC_CLOSED": "chủ đề này đang đóng, nhóm chỉ cho đăng ở chủ đề khác → thêm lại nhóm bằng link chủ đề cần đăng",
    "TOPIC_DELETED": "chủ đề đã bị xoá → thêm lại nhóm bằng link chủ đề mới",
    "CHAT_GUEST_SEND_FORBIDDEN": "tài khoản chưa tham gia nhóm → vào nhóm bằng tài khoản này rồi bấm 🔄",
    "CHAT_WRITE_FORBIDDEN": "tài khoản không có quyền gửi tin trong nhóm/chủ đề này",
    "CHAT_SEND_PLAIN_FORBIDDEN": "nhóm không cho gửi tin chữ",
    "CHAT_RESTRICTED": "nhóm đang hạn chế gửi tin",
    "USER_BANNED_IN_CHANNEL": "tài khoản bị cấm gửi tin (bị nhóm hoặc Telegram hạn chế)",
    "CHANNEL_PRIVATE": "tài khoản không còn trong nhóm (bị kick hoặc nhóm riêng tư)",
    "CHAT_ADMIN_REQUIRED": "chỉ admin được đăng ở đây",
    "PEER_ID_INVALID": "tài khoản chưa tham gia nhóm → vào nhóm bằng tài khoản này rồi bấm 🔄",
}


def tg_error_text(exc: Exception, group: dict[str, Any] | None = None) -> str:
    code = str(getattr(exc, "message", "") or type(exc).__name__).upper()
    hint = TG_HINTS.get(code, "")
    if not hint and "TOPIC" in code:
        hint = "lỗi chủ đề → thêm lại nhóm bằng link chủ đề cần đăng (VD t.me/tennhom/123)"
    if group is not None and not group.get("topic_id") and group.get("topic_title") == "General" and "TOPIC" not in code:
        hint = (hint + "; " if hint else "") + "nhóm có nhiều Chủ đề mà đang đăng vào General → thêm lại nhóm bằng link chủ đề cần đăng"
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
            "SELECT post_id, group_id, last_index, next_run_at FROM scheduled_targets "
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

    # ------------------------------------------------------------ một lượt
    async def _process(self, row: dict[str, Any], post: dict[str, Any]) -> str:
        """Gửi 1 nhóm. Trả về: sent | skip (bỏ qua nhóm này trong vòng) | wait (thử lại nhóm này sau) | hours."""
        templates = split_templates(post["templates"])
        group = await self.db.get_group(row["group_id"])
        ok, why = group_ready(group)
        if not ok:
            await self._set(row, now_str(), f"Bỏ qua: {why}")
            return "skip"
        # Lịch chọn tài khoản riêng → gửi bằng đúng tài khoản đó; ngược lại dùng tài khoản phụ trách của nhóm.
        sender_id = post.get("account_id") or group.get("account_id")
        account = await self.db.get_account(sender_id) if sender_id else None
        ok, why = account_ready(account)
        if not ok:
            await self._set(row, now_str(), "Bỏ qua: " + (why if account else "Nhóm chưa gán tài khoản phụ trách"))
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

        # Chọn mẫu ngẫu nhiên, tránh lặp lại đúng mẫu vừa gửi ở nhóm này.
        choices = list(range(len(templates)))
        if len(choices) > 1 and row.get("last_index") in choices:
            choices.remove(row["last_index"])
        idx = random.choice(choices)
        text = spin(templates[idx])[:4000]

        account_id, group_id = int(account["id"]), int(group["id"])
        try:
            async with self.accounts.lock(account_id):
                client = await self.accounts.get_client(account_id, retry=True)
                entity = await self.groups.resolve_entity(client, group)
                t_min = max(1.0, await self.db.get_float("TYPING_MIN_SECONDS", 3))
                t_max = max(t_min, await self.db.get_float("TYPING_MAX_SECONDS", 8))
                async with client.action(entity, "typing"):
                    await asyncio.sleep(min(t_max, max(t_min, len(text) / 18)) + random.uniform(0, 1.5))
                # Nhóm có Chủ đề: đăng đúng vào chủ đề đã chọn (reply_to = id chủ đề).
                topic_id = int(group["topic_id"]) if group.get("topic_id") else None
                sent = await client.send_message(entity, text, reply_to=topic_id, link_preview=False)
        except errors.RPCError as exc:
            kind = await self.breaker.handle(exc, account_id=account_id, group_id=group_id,
                                             context=f"Lịch gửi «{post['name']}»")
            await log_activity(self.db, "SCHEDULED", level="WARNING", account_id=account_id, group_id=group_id,
                               status="FAILED", reply_text=text, detail=f"Lịch «{post['name']}»: {kind} — {exc}"[:300])
            await self._set(row, now_str(), f"Lỗi Telegram {tg_error_text(exc, group)} (bỏ qua vòng này)")
            return "skip"
        except (AccountError, GroupError) as exc:
            await self._set(row, now_str(), f"Bỏ qua: {exc}")
            return "skip"
        except NETWORK_ERRORS as exc:
            # Không chắc tin đã tới hay chưa → đẩy lùi cả chu kỳ để tránh gửi trùng liên tục.
            await log_activity(self.db, "SCHEDULED", level="WARNING", account_id=account_id, group_id=group_id,
                               status="FAILED", detail=f"Lịch «{post['name']}»: mất kết nối ({type(exc).__name__})")
            await self._set(row, now_str(), "Mất kết nối khi gửi: bỏ qua vòng này")
            return "skip"

        await self.db.insert(
            "INSERT INTO scheduled_sends(post_id, group_id, account_id, message_id, text, sent_at) VALUES (?,?,?,?,?,?)",
            (post["id"], group_id, account_id, sent.id, text, now_str()))
        await log_activity(self.db, "SCHEDULED", account_id=account_id, group_id=group_id, status="SENT",
                           reply_text=text, detail=f"Lịch gửi «{post['name']}» → message_id {sent.id}")
        await self._set(row, now_str(), f"Đã gửi lúc {datetime.now().strftime('%H:%M')}", last_index=idx)
        await hub.broadcast("group", {"id": group_id})
        await hub.broadcast("account", {"id": account_id})
        return "sent"
