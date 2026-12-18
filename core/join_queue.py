"""Auto-Join nhóm theo hàng đợi, XOAY VÒNG giữa các tài khoản (round-robin).

- Danh sách nhóm (link công khai / @username / link mời t.me/+... hoặc joinchat/) × các tài khoản đã chọn.
- Chế độ "all": mọi tài khoản đều join mọi nhóm (Acc1→G1, nghỉ, Acc2→G1, nghỉ, ... rồi sang G2).
  Chế độ "split": mỗi nhóm chỉ 1 tài khoản join, chia lần lượt (G1→Acc1, G2→Acc2, ...).
- Giữa 2 lượt join THẬT nghỉ ngẫu nhiên min–max giây (tối thiểu JOIN_DELAY_FLOOR); "đã tham gia sẵn" / link lỗi
  chỉ nghỉ vài giây. Mỗi tài khoản tối đa `per_account_daily` lượt join/ngày.
- FloodWait → tạm gác riêng tài khoản đó e.seconds giây (Circuit Breaker cũng tạm dừng TK và báo admin),
  hàng đợi vẫn chạy tiếp với các tài khoản khác. PeerFlood / bị đóng băng / phiên chết → bỏ tài khoản khỏi hàng đợi.
- Tiến độ + log đẩy realtime qua WebSocket (sự kiện "join_queue"), có thể đọc lại bằng GET /api/join-queue.
"""
from __future__ import annotations

import asyncio
import logging
import random
import time
from datetime import datetime
from typing import Any

from telethon import errors, functions, types, utils

from core.account_manager import AccountError, AccountManager
from core.events import hub, log_activity
from core.group_manager import GroupError, GroupManager, parse_chat_ref
from core.safety import CircuitBreaker, account_ready, is_paused
from core.tg_send import describe_exc, rpc_code
from database import FOREVER, TIME_FMT, Database, today_str

logger = logging.getLogger("crm.join")

JOIN_DELAY_FLOOR = 30          # giây: nghỉ tối thiểu giữa 2 lượt join thật
QUICK_GAP = (2.0, 5.0)         # giây: sau "đã tham gia sẵn" / link lỗi
MAX_LOG = 400

# Kết quả 1 lượt join
JOINED, ALREADY, REQUESTED, INVALID, FAILED, SKIPPED = "JOINED", "ALREADY", "REQUESTED", "INVALID", "FAILED", "SKIPPED"
STATUS_VI = {
    JOINED: "Thành công", ALREADY: "Đã tham gia sẵn", REQUESTED: "Đã gửi yêu cầu, chờ admin duyệt",
    INVALID: "Link lỗi / không tồn tại", FAILED: "Lỗi", SKIPPED: "Bỏ qua",
}
# Lỗi làm tài khoản không dùng được nữa trong hàng đợi này
DROP_ACCOUNT_KINDS = {"PEER_FLOOD", "SESSION_DEAD", "FROZEN", "BANNED_IN_CHANNEL"}


class JoinQueue:
    def __init__(self, db: Database, accounts: AccountManager, groups: GroupManager, breaker: CircuitBreaker) -> None:
        self.db = db
        self.accounts = accounts
        self.groups = groups
        self.breaker = breaker
        self._task: asyncio.Task | None = None
        self._paused = asyncio.Event()
        self._paused.set()  # set = đang chạy (không tạm dừng)
        self.state: dict[str, Any] = self._empty()

    @staticmethod
    def _empty() -> dict[str, Any]:
        return {"status": "idle", "total": 0, "done": 0, "items": [], "log": [], "current": "", "settings": {},
                "started_at": None, "finished_at": None, "counts": {}, "next_at": None}

    # ------------------------------------------------------------ điều khiển
    @property
    def running(self) -> bool:
        return self._task is not None and not self._task.done()

    async def start(self, refs: list[str], account_ids: list[int], *, min_delay: int, max_delay: int,
                    mode: str = "all", per_account_daily: int = 20, add_to_groups: bool = False,
                    tag: str | None = None) -> dict[str, Any]:
        if self.running:
            raise ValueError("Hàng đợi Auto-Join đang chạy — bấm Dừng trước khi bắt đầu danh sách mới")
        refs = list(dict.fromkeys(r.strip() for r in refs if r and r.strip()))
        account_ids = list(dict.fromkeys(int(a) for a in account_ids))
        if not refs:
            raise ValueError("Chưa nhập nhóm nào")
        if not account_ids:
            raise ValueError("Chưa chọn tài khoản nào")
        min_delay = max(JOIN_DELAY_FLOOR, int(min_delay or 0))
        max_delay = max(min_delay, int(max_delay or 0))
        mode = "split" if mode == "split" else "all"
        items: list[dict[str, Any]] = []
        for gi, ref in enumerate(refs):
            accs = account_ids if mode == "all" else [account_ids[gi % len(account_ids)]]
            # Chế độ "all": xoay điểm bắt đầu để không phải lúc nào Acc1 cũng join trước.
            if mode == "all":
                k = gi % len(accs)
                accs = accs[k:] + accs[:k]
            for acc in accs:
                items.append({"ref": ref, "account_id": acc, "status": "PENDING", "note": "", "at": None})
        self.state = self._empty()
        self.state.update({
            "status": "running", "total": len(items), "items": items, "started_at": _now(),
            "settings": {"min_delay": min_delay, "max_delay": max_delay, "mode": mode, "accounts": account_ids,
                         "per_account_daily": max(0, int(per_account_daily or 0)), "add_to_groups": bool(add_to_groups),
                         "tag": (tag or "").strip() or None, "groups": len(refs)},
        })
        self._paused.set()
        self._log(f"Bắt đầu: {len(refs)} nhóm × {len(account_ids)} tài khoản → {len(items)} lượt "
                  f"({'mỗi TK join mọi nhóm' if mode == 'all' else 'chia đều, mỗi nhóm 1 TK'}), "
                  f"nghỉ {min_delay}–{max_delay}s giữa các lượt")
        await log_activity(self.db, "AUTO_JOIN", status="STARTED",
                           detail=f"Auto-Join: {len(refs)} nhóm, {len(account_ids)} tài khoản, {len(items)} lượt")
        self._task = asyncio.create_task(self._run(), name="auto-join")
        await self._push()
        return self.snapshot()

    async def pause(self) -> dict[str, Any]:
        if self.running and self.state["status"] == "running":
            self._paused.clear()
            self.state["status"] = "paused"
            self._log("Tạm dừng (lượt đang chạy dở sẽ xong rồi mới dừng)")
            await self._push()
        return self.snapshot()

    async def resume(self) -> dict[str, Any]:
        if self.running and self.state["status"] == "paused":
            self.state["status"] = "running"
            self._paused.set()
            self._log("Tiếp tục")
            await self._push()
        return self.snapshot()

    async def stop(self) -> dict[str, Any]:
        if self.running:
            self._task.cancel()
            await asyncio.gather(self._task, return_exceptions=True)
        self._task = None
        self._paused.set()
        if self.state["status"] in ("running", "paused"):
            for it in self.state["items"]:
                if it["status"] == "PENDING":
                    it["status"], it["note"] = SKIPPED, "Đã dừng hàng đợi"
            self.state["status"] = "stopped"
            self.state["finished_at"] = _now()
            self.state["current"] = ""
            self.state["next_at"] = None
            self._log("Đã dừng hàng đợi")
            await log_activity(self.db, "AUTO_JOIN", status="STOPPED", detail=self._summary())
            await self._push()
        return self.snapshot()

    def snapshot(self) -> dict[str, Any]:
        s = self.state
        counts: dict[str, int] = {}
        for it in s["items"]:
            counts[it["status"]] = counts.get(it["status"], 0) + 1
        s["counts"] = counts
        s["done"] = sum(v for k, v in counts.items() if k != "PENDING")
        return {k: v for k, v in s.items()}

    # ------------------------------------------------------------ vòng chạy
    async def _run(self) -> None:
        cooldown: dict[int, float] = {}   # account_id -> time.monotonic() được chạy lại
        dropped: dict[int, str] = {}      # account_id -> lý do bỏ khỏi hàng đợi
        s = self.state
        try:
            while True:
                await self._paused.wait()
                pending = [it for it in s["items"] if it["status"] == "PENDING"]
                if not pending:
                    break
                item, wait_for = await self._pick(pending, cooldown, dropped)
                if item is None:
                    if wait_for is None:
                        break  # không còn tài khoản nào dùng được
                    s["current"] = f"Mọi tài khoản đang bị Telegram bắt chờ (FloodWait) → chờ ~{int(wait_for)}s"
                    s["next_at"] = _later(wait_for)
                    await self._push()
                    await asyncio.sleep(min(wait_for, 60))
                    continue
                acc = item["account_id"]
                s["current"] = f"Acc {self._acc_label(acc)} đang join {item['ref']}"
                s["next_at"] = None
                await self._push()
                outcome, note, real_call = await self._join_one(item, cooldown, dropped)
                if outcome == "PENDING":  # FloodWait: lượt được trả lại hàng đợi, chuyển sang tài khoản khác
                    item["note"] = note
                    await self._push()
                    await asyncio.sleep(random.uniform(*QUICK_GAP))
                    continue
                item.update(status=outcome, note=note, at=_now())
                self._log(f"{s['done'] + 1}/{s['total']} · Acc {self._acc_label(acc)} → {item['ref']}: "
                          f"{STATUS_VI.get(outcome, outcome)}{(' — ' + note) if note else ''}",
                          level="INFO" if outcome in (JOINED, ALREADY, REQUESTED) else "WARNING")
                await log_activity(self.db, "AUTO_JOIN", level="INFO" if outcome in (JOINED, ALREADY, REQUESTED) else "WARNING",
                                   account_id=acc, status=outcome, detail=f"{item['ref']}: {STATUS_VI.get(outcome, outcome)}"
                                   + (f" — {note}" if note else ""))
                self.snapshot()
                if not any(it["status"] == "PENDING" for it in s["items"]):
                    break
                gap = (random.uniform(s["settings"]["min_delay"], s["settings"]["max_delay"]) if real_call
                       else random.uniform(*QUICK_GAP))
                s["current"] = f"Nghỉ {int(gap)}s trước lượt tiếp theo"
                s["next_at"] = _later(gap)
                await self._push()
                await asyncio.sleep(gap)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001
            logger.exception("Hàng đợi Auto-Join lỗi")
            self._log(f"Hàng đợi dừng vì lỗi bất ngờ: {describe_exc(exc)}", level="ERROR")
            s["status"] = "error"
        for it in s["items"]:
            if it["status"] == "PENDING":
                why = dropped.get(it["account_id"]) or "Không còn tài khoản dùng được"
                it["status"], it["note"] = SKIPPED, why
        if s["status"] != "error":
            s["status"] = "finished"
        s["finished_at"] = _now()
        s["current"] = ""
        s["next_at"] = None
        self.snapshot()
        self._log("Hoàn tất: " + self._summary())
        await log_activity(self.db, "AUTO_JOIN", status="FINISHED", detail="Auto-Join hoàn tất: " + self._summary())
        await self._push()

    async def _pick(self, pending: list[dict[str, Any]], cooldown: dict[int, float],
                    dropped: dict[int, str]) -> tuple[dict[str, Any] | None, float | None]:
        """Lượt kế tiếp theo thứ tự, bỏ qua tài khoản đang chờ FloodWait / bị loại / hết lượt hôm nay."""
        now = time.monotonic()
        soonest: float | None = None
        limit = self.state["settings"]["per_account_daily"]
        checked: dict[int, bool] = {}
        for it in pending:
            acc = it["account_id"]
            if acc in dropped:
                it["status"], it["note"] = SKIPPED, dropped[acc]
                continue
            until = cooldown.get(acc, 0)
            if until > now:
                soonest = until - now if soonest is None else min(soonest, until - now)
                continue
            if acc not in checked:
                account = await self.db.get_account(acc)
                ok, why = account_ready(account)
                if not ok and account and account.get("enabled") and account.get("status") == "LIVE"                         and is_paused(account.get("paused_until")) and account.get("paused_until") != FOREVER:
                    # Tạm dừng ngắn (VD FloodWait) → chờ tới khi hết, không loại tài khoản.
                    try:
                        left = (datetime.strptime(account["paused_until"], TIME_FMT) - datetime.now()).total_seconds()
                    except ValueError:
                        left = 60.0
                    cooldown[acc] = now + max(5.0, left)
                    soonest = cooldown[acc] - now if soonest is None else min(soonest, cooldown[acc] - now)
                    continue
                if not ok:
                    dropped[acc] = f"Tài khoản không sẵn sàng: {why}"
                    self._log(f"Bỏ tài khoản {self._acc_label(acc)} khỏi hàng đợi — {dropped[acc]}", level="WARNING")
                    it["status"], it["note"] = SKIPPED, dropped[acc]
                    continue
                if limit and await self._joined_today(acc) >= limit:
                    dropped[acc] = f"Đã đủ {limit} lượt join hôm nay"
                    self._log(f"Tài khoản {self._acc_label(acc)}: {dropped[acc]} → bỏ qua phần còn lại", level="WARNING")
                    it["status"], it["note"] = SKIPPED, dropped[acc]
                    continue
                checked[acc] = True
            return it, None
        return None, soonest

    async def _joined_today(self, account_id: int) -> int:
        return int(await self.db.fetchval(
            "SELECT COUNT(*) FROM activity_logs WHERE event='AUTO_JOIN' AND status IN ('JOINED','REQUESTED') "
            "AND account_id=? AND substr(created_at,1,10)=?", (account_id, today_str()), 0))

    async def _join_one(self, item: dict[str, Any], cooldown: dict[int, float],
                        dropped: dict[int, str]) -> tuple[str, str, bool]:
        """Trả về (kết quả, ghi chú, có gọi API join thật hay không)."""
        acc, ref = item["account_id"], item["ref"]
        try:
            kind, value = parse_chat_ref(ref)
        except GroupError as exc:
            return INVALID, str(exc), False
        entity = None
        real_call = False
        try:
            async with self.accounts.lock(acc):
                client = await self.accounts.get_client(acc, retry=True)
                if kind == "invite":
                    try:
                        invite = await client(functions.messages.CheckChatInviteRequest(hash=str(value)))
                    except (errors.InviteHashExpiredError, errors.InviteHashInvalidError):
                        return INVALID, "Link mời đã hết hạn hoặc không hợp lệ", False
                    if isinstance(invite, types.ChatInviteAlready):
                        entity = invite.chat
                        outcome = ALREADY
                    else:
                        real_call = True
                        try:
                            updates = await client(functions.messages.ImportChatInviteRequest(hash=str(value)))
                            entity = (getattr(updates, "chats", None) or [None])[0]
                            outcome = JOINED
                        except errors.UserAlreadyParticipantError:
                            outcome, real_call = ALREADY, False
                else:
                    try:
                        entity = await client.get_entity(value)
                    except (ValueError, errors.UsernameNotOccupiedError, errors.UsernameInvalidError):
                        return INVALID, "Không tìm thấy nhóm (sai username / nhóm không tồn tại)", False
                    if isinstance(entity, types.User):
                        return INVALID, "Đây là người dùng, không phải nhóm", False
                    if isinstance(entity, types.Chat):
                        outcome = ALREADY if not (entity.left or entity.deactivated) else INVALID
                        if outcome == INVALID:
                            return INVALID, "Nhóm thường không join được bằng username — dùng link mời", False
                    elif isinstance(entity, types.Channel) and not entity.left:
                        outcome = ALREADY
                    else:
                        real_call = True
                        try:
                            updates = await client(functions.channels.JoinChannelRequest(entity))
                            for chat in getattr(updates, "chats", []) or []:
                                if chat.id == entity.id:
                                    entity = chat
                            outcome = JOINED
                        except errors.UserAlreadyParticipantError:
                            outcome, real_call = ALREADY, False
        except errors.InviteRequestSentError:
            return REQUESTED, "Nhóm cần admin duyệt; đã gửi yêu cầu tham gia", True
        except (errors.ChannelPrivateError, errors.InviteHashExpiredError, errors.InviteHashInvalidError,
                errors.ChannelInvalidError) as exc:
            return INVALID, f"Nhóm riêng tư / link không còn hiệu lực ({rpc_code(exc)})", real_call
        except errors.ChannelsTooMuchError:
            dropped[acc] = "Tài khoản đã tham gia tối đa số nhóm Telegram cho phép (CHANNELS_TOO_MUCH)"
            return FAILED, dropped[acc], True
        except errors.FloodWaitError as exc:
            buffer = await self.db.get_int("FLOOD_BUFFER_SECONDS", 30)
            cooldown[acc] = time.monotonic() + int(exc.seconds) + buffer + 5
            await self.breaker.handle(exc, account_id=acc, context=f"Auto-Join {ref}")
            item_note = f"FloodWait: Telegram bắt chờ {exc.seconds}s → tạm gác tài khoản này, các TK khác chạy tiếp"
            # Lượt này chưa làm → trả lại hàng đợi để thử lại sau khi hết chờ.
            self._requeue(item)
            self._log(f"Acc {self._acc_label(acc)} → {ref}: {item_note}", level="WARNING")
            return "PENDING", item_note, False
        except errors.RPCError as exc:
            kind_err = await self.breaker.handle(exc, account_id=acc, context=f"Auto-Join {ref}")
            if kind_err in DROP_ACCOUNT_KINDS:
                dropped[acc] = f"Telegram báo {rpc_code(exc)} → bỏ tài khoản khỏi hàng đợi"
            return FAILED, describe_exc(exc), real_call
        except AccountError as exc:
            dropped[acc] = f"Không kết nối được tài khoản: {exc}"
            return FAILED, dropped[acc], False
        except (ConnectionError, OSError, asyncio.TimeoutError) as exc:
            return FAILED, f"Mất kết nối: {describe_exc(exc)}", real_call

        note = ""
        if entity is not None and self.state["settings"].get("add_to_groups") and outcome in (JOINED, ALREADY):
            note = await self._add_group(ref, acc, entity)
        return outcome, note, real_call

    def _requeue(self, item: dict[str, Any]) -> None:
        """Đưa lượt bị FloodWait xuống cuối hàng đợi (vẫn PENDING)."""
        items = self.state["items"]
        try:
            items.remove(item)
        except ValueError:
            return
        items.append(item)

    async def _add_group(self, ref: str, account_id: int, entity: Any) -> str:
        """Tuỳ chọn: thêm nhóm vào danh sách quản lý (nếu chưa có) với tài khoản vừa join làm phụ trách."""
        try:
            tg_chat_id = utils.get_peer_id(entity)
        except Exception:  # noqa: BLE001
            return ""
        if await self.db.fetchval("SELECT id FROM groups WHERE tg_chat_id=?", (tg_chat_id,)):
            return "nhóm đã có trong danh sách"
        try:
            await self.groups.add_group(ref, account_id, self.state["settings"].get("tag"), join=False)
            await hub.broadcast("group", {})
            return "đã thêm vào danh sách nhóm"
        except (GroupError, AccountError) as exc:
            return f"không thêm được vào danh sách: {exc}"

    # ------------------------------------------------------------ tiện ích
    def _acc_label(self, account_id: int) -> str:
        return f"#{account_id}"

    def _summary(self) -> str:
        c = self.snapshot()["counts"]
        return ", ".join(f"{STATUS_VI.get(k, k)}: {v}" for k, v in c.items()) or "không có lượt nào"

    def _log(self, text: str, level: str = "INFO") -> None:
        line = {"t": datetime.now().strftime("%H:%M:%S"), "level": level, "text": text}
        self.state["log"].append(line)
        del self.state["log"][:-MAX_LOG]
        logger.log(getattr(logging, level, logging.INFO), "[Auto-Join] %s", text)

    async def _push(self) -> None:
        await hub.broadcast("join_queue", self.snapshot())


def _now() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def _later(seconds: float) -> str:
    return datetime.fromtimestamp(time.time() + seconds).strftime("%H:%M:%S")
