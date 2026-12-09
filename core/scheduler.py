"""Lịch gửi: tự gửi mẫu tin soạn sẵn vào các nhóm theo chu kỳ (không qua AI/duyệt).

Mỗi lịch (scheduled_posts) có nhiều mẫu tin và danh sách nhóm (scheduled_targets). Mỗi nhóm có
mốc gửi kế tiếp riêng → các nhóm được rải đều, không gửi dồn cùng lúc. Tin được gửi bằng tài khoản
phụ trách của nhóm, dùng chung các lớp an toàn với phần trả lời AI: giãn cách giữa các tin của tài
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

NETWORK_ERRORS: tuple[type[BaseException], ...] = (ConnectionError, OSError, asyncio.TimeoutError)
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


def _tomorrow() -> str:
    """Đầu ngày mai + lệch ngẫu nhiên 5–60 phút (giới hạn/ngày tính theo ngày dương lịch)."""
    start = (datetime.now() + timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0)
    return (start + timedelta(minutes=random.uniform(5, 60))).strftime(TIME_FMT)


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
            try:
                due = await self.db.fetchall(
                    """
                    SELECT t.post_id, t.group_id, t.last_index FROM scheduled_targets t
                    JOIN scheduled_posts p ON p.id = t.post_id
                    WHERE p.enabled = 1 AND (t.next_run_at IS NULL OR t.next_run_at <= ?)
                    ORDER BY COALESCE(t.next_run_at, '') ASC LIMIT 20
                    """,
                    (now_str(),),
                )
                for row in due:
                    if self._stop.is_set():
                        break
                    try:
                        await self._process(row)
                    except asyncio.CancelledError:
                        raise
                    except Exception as exc:  # noqa: BLE001
                        logger.exception("Lỗi lịch gửi %s/%s", row["post_id"], row["group_id"])
                        await self._set(row, _later(15, 30), f"Lỗi: {exc!r}"[:200])
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001
                logger.exception("Lỗi vòng lịch gửi")
            try:
                await asyncio.wait_for(self._wake.wait(), timeout=random.randint(20, 40))
            except asyncio.TimeoutError:
                pass
            self._wake.clear()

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
    async def _process(self, row: dict[str, Any]) -> None:
        post = await self.db.fetchone("SELECT * FROM scheduled_posts WHERE id=?", (row["post_id"],))
        if not post or not post["enabled"]:
            return
        templates = split_templates(post["templates"])
        if not templates:
            await self._set(row, _later(30, 60), "Lịch chưa có mẫu tin")
            return
        group = await self.db.get_group(row["group_id"])
        ok, why = group_ready(group)
        if not ok:
            await self._set(row, _later(10, 20), why)
            return
        account = await self.db.get_account(group["account_id"]) if group.get("account_id") else None
        ok, why = account_ready(account)
        if not ok:
            await self._set(row, _later(10, 20), why if account else "Nhóm chưa gán tài khoản phụ trách")
            return
        if post["respect_hours"] and not await self.working_hours_ok():
            await self._set(row, _later(10, 15), "Ngoài giờ hoạt động: chờ tới khung giờ")
            return

        limit = int(post["daily_limit"] or 0)
        if limit and await self._count_today(post_id=post["id"], group_id=group["id"]) >= limit:
            await self._set(row, _tomorrow(), f"Đã đủ {limit} tin hôm nay → gửi tiếp ngày mai")
            return
        acc_limit = await self.db.get_int("SCHEDULE_ACCOUNT_DAILY_LIMIT", 40)
        if acc_limit and await self._count_today(account_id=account["id"]) >= acc_limit:
            await self._set(row, _tomorrow(), f"Tài khoản đã đủ {acc_limit} tin lịch gửi hôm nay → ngày mai")
            return

        now = datetime.now()
        gap = await self.db.get_int("ACCOUNT_SEND_GAP_SECONDS", 90)
        last_any = await self.db.last_sent_at(account["id"])
        if last_any and (now - last_any).total_seconds() < gap:
            wait = gap - (now - last_any).total_seconds()
            await self._set(row, shift_str(wait + random.uniform(10, 60)), f"Giãn cách tài khoản: chờ ~{int(wait)}s")
            return
        slowmode = int(group.get("slowmode_seconds") or 0)
        if slowmode:
            last_group = await self.db.last_sent_at(account["id"], group["id"])
            if last_group and (now - last_group).total_seconds() < slowmode + 5:
                wait = slowmode + 5 - (now - last_group).total_seconds()
                await self._set(row, shift_str(wait + random.uniform(10, 60)), f"Slow Mode: chờ ~{int(wait)}s")
                return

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
                sent = await client.send_message(entity, text, link_preview=False)
        except errors.RPCError as exc:
            kind = await self.breaker.handle(exc, account_id=account_id, group_id=group_id,
                                             context=f"Lịch gửi «{post['name']}»")
            await log_activity(self.db, "SCHEDULED", level="WARNING", account_id=account_id, group_id=group_id,
                               status="FAILED", reply_text=text, detail=f"Lịch «{post['name']}»: {kind} — {exc}"[:300])
            await self._set(row, _later(15, 30), f"Lỗi {kind}: thử lại sau")
            return
        except (AccountError, GroupError) as exc:
            await self._set(row, _later(20, 40), str(exc))
            return
        except NETWORK_ERRORS as exc:
            # Không chắc tin đã tới hay chưa → đẩy lùi cả chu kỳ để tránh gửi trùng liên tục.
            await log_activity(self.db, "SCHEDULED", level="WARNING", account_id=account_id, group_id=group_id,
                               status="FAILED", detail=f"Lịch «{post['name']}»: mất kết nối ({type(exc).__name__})")
            await self._set(row, _later(post["interval_min"], post["interval_max"]), "Mất kết nối khi gửi")
            return

        await self.db.insert(
            "INSERT INTO scheduled_sends(post_id, group_id, account_id, message_id, text, sent_at) VALUES (?,?,?,?,?,?)",
            (post["id"], group_id, account_id, sent.id, text, now_str()))
        await log_activity(self.db, "SCHEDULED", account_id=account_id, group_id=group_id, status="SENT",
                           reply_text=text, detail=f"Lịch gửi «{post['name']}» → message_id {sent.id}")
        await self._set(row, _later(post["interval_min"], post["interval_max"]),
                        f"Đã gửi lúc {datetime.now().strftime('%H:%M')}", last_index=idx)
        await hub.broadcast("group", {"id": group_id})
        await hub.broadcast("account", {"id": account_id})
