"""Bảo trì tự động: sao lưu định kỳ + xoay vòng, dọn dữ liệu cũ, tự mở lại tài khoản hết hạn ngắt,
giám sát & kết nối lại client rớt mạng, đồng bộ quyền nhóm định kỳ và báo cáo tổng kết cuối ngày."""
from __future__ import annotations

import asyncio
import html
import logging
import re
import uuid
import zipfile
from datetime import datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Any

from core.account_manager import AccountManager
from core.events import hub, log_activity
from core.group_manager import GroupError, GroupManager
from core.safety import AdminNotifier
from database import (
    BACKUPS_DIR,
    SESSIONS_DIR,
    TIME_FMT,
    UPLOADS_DIR,
    Database,
    now_str,
    parse_time,
    today_str,
)

if TYPE_CHECKING:
    from core.worker import Worker

logger = logging.getLogger("crm.maintenance")

BACKUP_NAME_RE = re.compile(r"^backup_\d{8}_\d{4}(?:_\d{2})?\.zip$")
TICK_SECONDS = 60
CLEANUP_EVERY = timedelta(hours=1)
PERM_SYNC_PER_TICK = 3


def _zip_backup(target: Path, db_snapshot: Path) -> int:
    """Nén snapshot DB + sessions + uploads vào file zip (chạy trong thread). Trả về số session."""
    sessions = 0
    tmp = target.with_suffix(".zip.part")
    with zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.write(db_snapshot, "crm.db")
        for sess in sorted(SESSIONS_DIR.glob("*.session")):
            try:
                zf.write(sess, f"sessions/{sess.name}")
                sessions += 1
            except OSError:
                logger.warning("Bỏ qua session đang bị khoá: %s", sess.name)
        if UPLOADS_DIR.exists():
            for f in sorted(UPLOADS_DIR.rglob("*")):
                if f.is_file():
                    zf.write(f, f"uploads/{f.relative_to(UPLOADS_DIR).as_posix()}")
    tmp.replace(target)
    return sessions


class Maintenance:
    def __init__(
        self,
        db: Database,
        accounts: AccountManager,
        groups: GroupManager,
        notifier: AdminNotifier,
        worker: "Worker",
    ) -> None:
        self.db = db
        self.accounts = accounts
        self.groups = groups
        self.notifier = notifier
        self.worker = worker
        self._stop = asyncio.Event()
        self._loop_task: asyncio.Task | None = None
        self._tasks: set[asyncio.Task] = set()
        self._backup_lock = asyncio.Lock()
        self._last_cleanup: datetime | None = None
        self._perm_attempts: dict[int, datetime] = {}
        self._report_retry_at: datetime | None = None

    # ----------------------------------------------------------- lifecycle
    async def start(self) -> None:
        self._stop.clear()
        self._loop_task = asyncio.create_task(self._loop(), name="maintenance-loop")

    async def stop(self) -> None:
        self._stop.set()
        tasks = [t for t in [self._loop_task, *self._tasks] if t is not None]
        for t in tasks:
            t.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        self._loop_task = None
        self._tasks.clear()

    def _spawn(self, coro: Any, name: str) -> None:
        task = asyncio.create_task(coro, name=name)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def _loop(self) -> None:
        await self._sleep(20)  # để hệ thống khởi động xong
        while not self._stop.is_set():
            for step in (self._recover_paused_accounts, self._watch_connections, self._cleanup,
                         self._auto_backup, self._sync_permissions, self._daily_report):
                if self._stop.is_set():
                    break
                try:
                    await step()
                except asyncio.CancelledError:
                    raise
                except Exception:  # noqa: BLE001
                    logger.exception("Lỗi tác vụ bảo trì %s", step.__name__)
            await self._sleep(TICK_SECONDS)

    async def _sleep(self, seconds: float) -> None:
        try:
            await asyncio.wait_for(self._stop.wait(), timeout=seconds)
        except asyncio.TimeoutError:
            pass

    # ------------------------------------------------ tài khoản & kết nối
    async def _recover_paused_accounts(self) -> None:
        """Tài khoản bị tự ngắt (PAUSED) đã hết hạn → trả về LIVE và kiểm tra lại kết nối."""
        rows = await self.db.fetchall(
            "SELECT id FROM accounts WHERE status='PAUSED' AND enabled=1 "
            "AND (paused_until IS NULL OR paused_until <= ?)", (now_str(),))
        for r in rows:
            await self.db.update_fields("accounts", r["id"], {
                "status": "LIVE", "paused_until": None, "pause_reason": None})
            await log_activity(self.db, "ACCOUNT_RESUMED", account_id=r["id"], status="LIVE",
                               detail="Hết thời gian tự ngắt → tự động chạy lại (đang kiểm tra Live/Die)")
            await hub.broadcast("account", {"id": r["id"]})
            self._spawn(self.accounts.check_live(r["id"]), name=f"recheck-{r['id']}")
        if rows:
            self.worker.wake()

    async def _watch_connections(self) -> None:
        """Client đã từng kết nối nhưng bị rớt → kết nối lại nền theo backoff lùi dần."""
        for acc_id in self.accounts.dropped_accounts():
            await log_activity(self.db, "RECONNECT", level="WARNING", account_id=acc_id, status="LOST",
                               detail="Phát hiện client mất kết nối → bắt đầu kết nối lại")
            self._spawn(self.accounts.reconnect(acc_id), name=f"reconnect-{acc_id}")

    # ---------------------------------------------------------- dọn dẹp
    async def _cleanup(self, force: bool = False) -> dict[str, int]:
        now = datetime.now()
        if not force and self._last_cleanup and now - self._last_cleanup < CLEANUP_EVERY:
            return {}
        self._last_cleanup = now
        result = {"drafts": 0, "logs": 0}
        draft_days = await self.db.get_int("DRAFT_PURGE_DAYS", 30)
        if draft_days > 0:
            cutoff = (now - timedelta(days=draft_days)).strftime(TIME_FMT)
            result["drafts"] = await self.db.update(
                "DELETE FROM draft_replies WHERE status IN ('EXPIRED','REJECTED','FAILED') AND created_at < ?",
                (cutoff,))
        log_days = await self.db.get_int("LOG_RETENTION_DAYS", 60)
        if log_days > 0:
            cutoff = (now - timedelta(days=log_days)).strftime(TIME_FMT)
            result["logs"] = await self.db.update("DELETE FROM activity_logs WHERE created_at < ?", (cutoff,))
        if result["drafts"] or result["logs"]:
            await log_activity(self.db, "CLEANUP", status="DONE",
                               detail=f"Xoá {result['drafts']} bản nháp cũ (>{draft_days} ngày), "
                                      f"{result['logs']} dòng nhật ký (>{log_days} ngày)")
        return result

    # ----------------------------------------------------------- sao lưu
    async def _auto_backup(self) -> None:
        if not await self.db.get_bool("AUTO_BACKUP_ENABLED", True):
            return
        hours = max(1, await self.db.get_int("AUTO_BACKUP_HOURS", 24))
        last = parse_time(await self.db.get_setting("LAST_AUTO_BACKUP_AT"))
        if last and datetime.now() - last < timedelta(hours=hours):
            return
        await self.run_backup(source="auto")

    def list_backups(self) -> list[dict[str, Any]]:
        if not BACKUPS_DIR.exists():
            return []
        items = []
        for f in BACKUPS_DIR.glob("backup_*.zip"):
            if BACKUP_NAME_RE.match(f.name):
                st = f.stat()
                items.append({"name": f.name, "size": st.st_size,
                              "created_at": datetime.fromtimestamp(st.st_mtime).strftime(TIME_FMT)})
        return sorted(items, key=lambda x: x["name"], reverse=True)

    def backup_path(self, name: str) -> Path | None:
        if not BACKUP_NAME_RE.match(name):
            return None
        path = BACKUPS_DIR / name
        return path if path.is_file() else None

    async def run_backup(self, source: str = "manual") -> dict[str, Any]:
        """Snapshot DB (VACUUM INTO, an toàn khi đang chạy) + sessions + uploads → backups/backup_YYYYMMDD_HHMM.zip."""
        async with self._backup_lock:
            BACKUPS_DIR.mkdir(parents=True, exist_ok=True)
            stamp = datetime.now()
            target = BACKUPS_DIR / f"backup_{stamp:%Y%m%d_%H%M}.zip"
            if target.exists():
                target = BACKUPS_DIR / f"backup_{stamp:%Y%m%d_%H%M_%S}.zip"
            snapshot = BACKUPS_DIR / f".snapshot_{uuid.uuid4().hex}.db"
            try:
                await self.db.execute("VACUUM INTO ?", (str(snapshot),))
                sessions = await asyncio.to_thread(_zip_backup, target, snapshot)
            except Exception as exc:
                await log_activity(self.db, "BACKUP", level="ERROR", status="FAILED",
                                   detail=f"Sao lưu ({source}) thất bại: {exc!r}"[:300])
                if source == "auto":
                    # Hẹn thử lại sau ~1 giờ thay vì mỗi phút.
                    hours = max(1, await self.db.get_int("AUTO_BACKUP_HOURS", 24))
                    retry_base = datetime.now() - timedelta(hours=hours) + timedelta(hours=1)
                    await self.db.set_settings({"LAST_AUTO_BACKUP_AT": retry_base.strftime(TIME_FMT)})
                raise
            finally:
                snapshot.unlink(missing_ok=True)
            if source == "auto":
                await self.db.set_settings({"LAST_AUTO_BACKUP_AT": now_str()})
            removed = self._rotate(max(1, await self.db.get_int("BACKUP_KEEP", 5)))
            size = target.stat().st_size
            await log_activity(
                self.db, "BACKUP", status="DONE",
                detail=f"[{'tự động' if source == 'auto' else 'thủ công'}] {target.name} "
                       f"({size / 1024:.0f} KB, {sessions} session)"
                       + (f"; xoá {len(removed)} bản cũ" if removed else ""),
            )
            await hub.broadcast("backup", {"name": target.name})
            return {"name": target.name, "size": size, "sessions": sessions, "removed": removed}

    def _rotate(self, keep: int) -> list[str]:
        """Chỉ giữ `keep` bản sao lưu mới nhất."""
        files = sorted((f for f in BACKUPS_DIR.glob("backup_*.zip") if BACKUP_NAME_RE.match(f.name)),
                       key=lambda f: f.name, reverse=True)
        removed = []
        for old in files[keep:]:
            try:
                old.unlink()
                removed.append(old.name)
            except OSError:
                logger.warning("Không xoá được bản sao lưu cũ %s", old.name)
        for part in BACKUPS_DIR.glob("*.part"):
            part.unlink(missing_ok=True)
        return removed

    # ------------------------------------------------ đồng bộ quyền nhóm
    async def _sync_permissions(self) -> None:
        """Định kỳ đọc lại quyền của các nhóm chưa được kiểm tra gần đây (kể cả nhóm đang bị khoá,
        để tự mở lại khi admin nhóm mở quyền). Nhóm đang xử lý trong worker được bỏ qua."""
        minutes = await self.db.get_int("PERMISSION_SYNC_MINUTES", 60)
        if minutes <= 0 or not await self.db.get_bool("WORKER_ENABLED") or not await self.worker.working_hours_ok():
            return
        now = datetime.now()
        cutoff = (now - timedelta(minutes=minutes)).strftime(TIME_FMT)
        rows = await self.db.fetchall(
            """
            SELECT g.id FROM groups g JOIN accounts a ON a.id = g.account_id
            WHERE g.enabled = 1 AND (g.last_inspected_at IS NULL OR g.last_inspected_at < ?)
              AND a.enabled = 1 AND a.status = 'LIVE' AND (a.paused_until IS NULL OR a.paused_until < ?)
            ORDER BY COALESCE(g.last_inspected_at, '') ASC LIMIT 20
            """, (cutoff, now_str()))
        done = 0
        for r in rows:
            gid = r["id"]
            last_try = self._perm_attempts.get(gid)
            if gid in self.worker.inflight or (last_try and now - last_try < timedelta(minutes=minutes)):
                continue
            self._perm_attempts[gid] = now
            try:
                await self.groups.inspect_group(gid, source="định kỳ")
            except GroupError as exc:
                logger.info("Đồng bộ quyền nhóm %s lỗi: %s", gid, exc)
            done += 1
            if done >= PERM_SYNC_PER_TICK or self._stop.is_set():
                break
            await self._sleep(5)

    # ------------------------------------------------ báo cáo cuối ngày
    async def _daily_report(self) -> None:
        if not await self.db.get_bool("DAILY_REPORT_ENABLED"):
            return
        m = re.match(r"^\s*(\d{1,2})(?::(\d{1,2}))?\s*$", await self.db.get_setting("DAILY_REPORT_TIME", "23:00"))
        hour, minute = (int(m.group(1)) % 24, int(m.group(2) or 0) % 60) if m else (23, 0)
        now = datetime.now()
        if (now.hour, now.minute) < (hour, minute):
            return
        if await self.db.get_setting("LAST_DAILY_REPORT_DATE") == today_str():
            return
        if self._report_retry_at and now < self._report_retry_at:
            return
        if await self.send_daily_report():
            await self.db.set_settings({"LAST_DAILY_REPORT_DATE": today_str()})
            self._report_retry_at = None
        else:
            self._report_retry_at = now + timedelta(minutes=10)

    async def build_daily_report(self, day: str | None = None) -> str:
        day = day or today_str()
        now = now_str()
        q = self.db.fetchval
        acc_active = await q(
            "SELECT COUNT(*) FROM accounts WHERE enabled=1 AND status='LIVE' "
            "AND (paused_until IS NULL OR paused_until <= ?)", (now,), 0)
        acc_paused = await q(
            "SELECT COUNT(*) FROM accounts WHERE status!='DIE' AND (status='PAUSED' OR paused_until > ?)", (now,), 0)
        acc_die = await q("SELECT COUNT(*) FROM accounts WHERE status='DIE'", (), 0)
        acc_total = await q("SELECT COUNT(*) FROM accounts", (), 0)

        def logs_count(where: str, params: tuple = ()) -> Any:
            return q(f"SELECT COUNT(*) FROM activity_logs WHERE substr(created_at,1,10)=? AND {where}",
                     (day, *params), 0)

        groups_scanned = await q(
            "SELECT COUNT(DISTINCT group_id) FROM activity_logs WHERE substr(created_at,1,10)=? "
            "AND event='ANALYZE' AND group_id IS NOT NULL", (day,), 0)
        analyses = await logs_count("event='ANALYZE' AND status NOT IN ('WAIT_MORE','HAS_PENDING')")
        skips = await logs_count("event='ANALYZE' AND status='SKIP'")
        drafts = await logs_count("event='ANALYZE' AND status IN ('DRAFT_PENDING','AUTO_APPROVED')")
        sent = await q("SELECT COUNT(*) FROM draft_replies WHERE status='SENT' AND substr(sent_at,1,10)=?", (day,), 0)
        send_failed = await logs_count("event='SEND' AND status='FAILED'")
        reactions = await logs_count("event='REACTION' AND status='SENT'")
        pending = await q("SELECT COUNT(*) FROM draft_replies WHERE status='PENDING'", (), 0)
        issues = await self.db.fetchall(
            "SELECT event, status, level, COUNT(*) AS c, MAX(created_at) AS last_at, "
            "(SELECT detail FROM activity_logs l2 WHERE l2.event=l.event AND COALESCE(l2.status,'')=COALESCE(l.status,'') "
            " AND substr(l2.created_at,1,10)=? AND l2.level IN ('WARNING','ERROR') ORDER BY l2.id DESC LIMIT 1) AS detail "
            "FROM activity_logs l WHERE substr(created_at,1,10)=? AND level IN ('WARNING','ERROR') "
            "GROUP BY event, status, level ORDER BY (level='ERROR') DESC, c DESC LIMIT 10",
            (day, day))

        lines = [
            f"📊 <b>Báo cáo tổng kết ngày {datetime.strptime(day, '%Y-%m-%d'):%d/%m/%Y}</b>",
            "",
            f"👤 <b>Tài khoản:</b> {acc_active} hoạt động · {acc_paused} tạm dừng · {acc_die} Die (tổng {acc_total})",
            f"👥 <b>Nhóm đã quét:</b> {groups_scanned} nhóm ({analyses} lượt phân tích)",
            f"✅ <b>Phản hồi đã gửi:</b> {sent}" + (f" · ❌ gửi lỗi: {send_failed}" if send_failed else ""),
            f"⏭ <b>Bỏ qua (SKIP):</b> {skips} · 📝 bản nháp tạo mới: {drafts} · ⏳ đang chờ duyệt: {pending}",
            f"👍 <b>Reaction tương tác:</b> {reactions}",
        ]
        if issues:
            lines += ["", "⚠️ <b>Cảnh báo/lỗi trong ngày:</b>"]
            for it in issues:
                icon = "🔴" if it["level"] == "ERROR" else "🟠"
                detail = html.escape(str(it.get("detail") or "")[:120])
                lines.append(f"{icon} {html.escape(it['event'])}/{html.escape(it['status'] or '-')} ×{it['c']}"
                             + (f" — <i>{detail}</i>" if detail else ""))
        else:
            lines += ["", "🟢 Không có cảnh báo/lỗi nào trong ngày."]
        return "\n".join(lines)

    async def send_daily_report(self) -> bool:
        text = await self.build_daily_report()
        ok = bool(await self.notifier.send(text))
        await log_activity(self.db, "DAILY_REPORT", level="INFO" if ok else "WARNING",
                           status="SENT" if ok else "FAILED",
                           detail="Đã gửi báo cáo cuối ngày qua Bot quản trị" if ok
                           else "Không gửi được báo cáo (kiểm tra ADMIN_BOT_TOKEN/ADMIN_CHAT_ID)")
        return ok

    # ----------------------------------------------------------- tiện ích
    async def run_cleanup_now(self) -> dict[str, int]:
        await self.worker._expire_drafts()  # noqa: SLF001 — hết hạn bản nháp chờ duyệt quá DRAFT_EXPIRE_HOURS
        return await self._cleanup(force=True)
