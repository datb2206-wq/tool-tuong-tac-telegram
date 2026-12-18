"""Quản lý tài khoản CSKH: phiên đăng nhập, proxy, kiểm tra Live/Die, @SpamBot, đồng bộ hồ sơ."""
from __future__ import annotations

import asyncio
import logging
import random
import re
import sqlite3
import time
import uuid
from collections import defaultdict
from pathlib import Path
from typing import Any

import socks
from telethon import TelegramClient, errors, functions

from core.events import hub, log_activity
from core.safety import DEAD_SESSION_ERRORS, CircuitBreaker, is_paused
from database import FOREVER, SESSIONS_DIR, Database, now_str

logger = logging.getLogger("crm.accounts")

SPAMBOT_FREE_MARKERS = (
    "good news",
    "no limits are currently applied",
    "you're free as a bird",
    "free as a bird",
    "không có giới hạn",
    "không bị giới hạn",
    "tin tốt",
)
SPAMBOT_LIMITED_MARKERS = (
    "limited",
    "restricted",
    "unfortunately",
    "bị giới hạn",
    "hạn chế",
    "rất tiếc",
)


class AccountError(Exception):
    """Lỗi nghiệp vụ liên quan tài khoản (không kết nối được, chưa đăng nhập...)."""


class _SafeDict(dict):
    def __missing__(self, key: str) -> str:
        return "{" + key + "}"


def render_template(template: str | None, values: dict[str, Any]) -> str | None:
    if template is None:
        return None
    return template.format_map(_SafeDict(values)).strip()


def build_proxy(row: dict[str, Any] | None) -> tuple | None:
    """Chuyển dòng proxy trong DB thành tuple PySocks cho Telethon."""
    if not row:
        return None
    ptype = str(row["proxy_type"]).lower()
    socks_type = {"socks5": socks.SOCKS5, "socks4": socks.SOCKS4, "http": socks.HTTP}.get(ptype)
    if socks_type is None:
        raise AccountError(f"Loại proxy không hỗ trợ: {ptype}")
    return (
        socks_type,
        row["host"],
        int(row["port"]),
        bool(row.get("rdns", 1)),
        row.get("username") or None,
        row.get("password") or None,
    )


def sanitize_name(value: str) -> str:
    cleaned = re.sub(r"[^\w\-]", "_", value, flags=re.ASCII).strip("_")
    return (cleaned or "session")[:64]


def normalize_phone(phone: str) -> str:
    raw = (phone or "").strip()
    digits = re.sub(r"\D", "", raw)
    if not raw.startswith("+"):
        if digits.startswith("00"):        # 0084... → 84...
            digits = digits[2:]
        elif digits.startswith("0"):       # số nội địa VN 09x/08x/03x... → +84
            digits = "84" + digits[1:]
    if len(digits) < 8:
        raise AccountError("Số điện thoại không hợp lệ (ghi kèm mã quốc gia, VD +84 912 345 678)")
    return "+" + digits


def validate_telethon_session(path: Path) -> None:
    """Đảm bảo file là session SQLite của Telethon (có bảng sessions + auth_key)."""
    try:
        con = sqlite3.connect(str(path))
        try:
            cols = {r[1] for r in con.execute("PRAGMA table_info(sessions)").fetchall()}
            if not {"dc_id", "server_address", "port", "auth_key"} <= cols:
                raise AccountError("File không phải session Telethon (thiếu bảng sessions/auth_key)")
            row = con.execute("SELECT auth_key FROM sessions LIMIT 1").fetchone()
            if not row or not row[0]:
                raise AccountError("Session rỗng, chưa có auth_key")
        finally:
            con.close()
    except sqlite3.DatabaseError as exc:
        raise AccountError(f"File session hỏng: {exc}") from exc


class AccountManager:
    def __init__(self, db: Database, breaker: CircuitBreaker) -> None:
        self.db = db
        self.breaker = breaker
        self.clients: dict[int, TelegramClient] = {}
        self._connect_locks: defaultdict[int, asyncio.Lock] = defaultdict(asyncio.Lock)
        self._op_locks: defaultdict[int, asyncio.Lock] = defaultdict(asyncio.Lock)
        self.pending_logins: dict[str, dict[str, Any]] = {}
        self._reconnecting: set[int] = set()

    # ------------------------------------------------------------ utilities
    def lock(self, account_id: int) -> asyncio.Lock:
        """Khoá thao tác tuần tự cho một tài khoản (đọc nhóm / gửi tin / đổi hồ sơ)."""
        return self._op_locks[account_id]

    async def resolve_api_creds(self, api_id: Any = None, api_hash: Any = None) -> tuple[int, str]:
        api_id = str(api_id or "").strip() or (await self.db.get_setting("TELEGRAM_API_ID")).strip()
        api_hash = str(api_hash or "").strip() or (await self.db.get_setting("TELEGRAM_API_HASH")).strip()
        if not api_id or not api_hash:
            raise AccountError(
                "Thiếu API ID / API Hash. Lấy tại my.telegram.org và nhập ở tab Cài đặt hoặc form."
            )
        try:
            return int(api_id), api_hash
        except ValueError as exc:
            raise AccountError("API ID phải là số") from exc

    async def _build_client(
        self, session_name: str, api_id: int, api_hash: str, proxy_id: int | None
    ) -> TelegramClient:
        proxy = build_proxy(await self.db.get_proxy(proxy_id)) if proxy_id else None
        return TelegramClient(
            str(SESSIONS_DIR / session_name),
            api_id,
            api_hash,
            proxy=proxy,
            connection_retries=2,
            retry_delay=2,
            timeout=20,
            request_retries=2,
            flood_sleep_threshold=10,
            receive_updates=False,
            device_model="CRM Support Desktop",
            system_version="Windows 10",
            app_version="1.0.0",
            lang_code="vi",
            system_lang_code="vi-VN",
        )

    async def _set_status(self, account_id: int, **fields: Any) -> None:
        fields.setdefault("last_checked", now_str())
        await self.db.update_fields("accounts", account_id, fields)
        await hub.broadcast("account", {"id": account_id})

    # ---------------------------------------------------------- connections
    async def _reconnect_delays(self) -> list[float]:
        raw = await self.db.get_setting("RECONNECT_DELAYS", "10,30,60")
        delays: list[float] = []
        for part in re.split(r"[,;\s]+", raw or ""):
            try:
                if part.strip():
                    delays.append(max(1.0, float(part)))
            except ValueError:
                continue
        return delays[:8] or [10.0, 30.0, 60.0]

    async def get_client(self, account_id: int, retry: bool = False) -> TelegramClient:
        """Trả về client đã kết nối & đã đăng nhập cho tài khoản.

        retry=True: khi lỗi mạng tạm thời (ConnectionError/TimeoutError/OSError — không phải tài khoản bị
        khoá) sẽ thử kết nối lại theo backoff lùi dần (RECONNECT_DELAYS, mặc định 10s, 30s, 60s) và ghi log.
        """
        async with self._connect_locks[account_id]:
            client = self.clients.get(account_id)
            if client is not None and client.is_connected():
                return client
            if client is not None:
                # Client cũ đã rớt kết nối: dọn dẹp trước khi tạo lại để tránh rò rỉ socket.
                self.clients.pop(account_id, None)
                await self._safe_disconnect(client)
            row = await self.db.get_account(account_id)
            if not row:
                raise AccountError(f"Không tìm thấy tài khoản #{account_id}")
            client = await self._build_client(
                row["session_name"], int(row["api_id"]), row["api_hash"], row["proxy_id"]
            )
            delays = await self._reconnect_delays() if retry else []
            attempt = 0
            while True:
                try:
                    await asyncio.wait_for(client.connect(), timeout=60)
                    if attempt:
                        await log_activity(self.db, "RECONNECT", account_id=account_id, status="OK",
                                           detail=f"Kết nối lại thành công sau {attempt} lần thử")
                    break
                except (OSError, ConnectionError, asyncio.TimeoutError) as exc:
                    await self._safe_disconnect(client)
                    if attempt >= len(delays):
                        if attempt:
                            await log_activity(self.db, "RECONNECT", level="ERROR", account_id=account_id,
                                               status="FAILED",
                                               detail=f"Bỏ cuộc sau {attempt} lần thử lại: {exc!r}"[:300])
                        raise AccountError(f"Không kết nối được Telegram (proxy/mạng): {exc!r}") from exc
                    wait = delays[attempt]
                    attempt += 1
                    await log_activity(self.db, "RECONNECT", level="WARNING", account_id=account_id,
                                       status="RETRY",
                                       detail=f"Mất kết nối ({type(exc).__name__}), thử lại lần "
                                              f"{attempt}/{len(delays)} sau {int(wait)}s")
                    await asyncio.sleep(wait)
            if not await client.is_user_authorized():
                await self._safe_disconnect(client)
                await self._set_status(
                    account_id, status="DIE", status_detail="Session không còn được ủy quyền",
                    paused_until=FOREVER, pause_reason="Session chết",
                )
                raise AccountError("Session không còn hợp lệ (Die)")
            self.clients[account_id] = client
            return client

    @staticmethod
    async def _safe_disconnect(client: TelegramClient) -> None:
        try:
            await asyncio.wait_for(client.disconnect(), timeout=10)
        except Exception:  # noqa: BLE001
            pass

    async def disconnect(self, account_id: int) -> None:
        client = self.clients.pop(account_id, None)
        if client is not None:
            await self._safe_disconnect(client)

    def dropped_accounts(self) -> list[int]:
        """Các tài khoản có client đã tạo nhưng đang rớt kết nối."""
        return [acc_id for acc_id, c in list(self.clients.items())
                if not c.is_connected() and acc_id not in self._reconnecting]

    async def reconnect(self, account_id: int) -> bool:
        """Kết nối lại một tài khoản bị rớt mạng (backoff lùi dần). True nếu thành công."""
        if account_id in self._reconnecting:
            return False
        self._reconnecting.add(account_id)
        try:
            acc = await self.db.get_account(account_id)
            if not acc or not acc.get("enabled") or acc.get("status") in ("DIE", "PAUSED"):
                await self.disconnect(account_id)
                return False
            await self.get_client(account_id, retry=True)
            return True
        except AccountError:
            return False
        finally:
            self._reconnecting.discard(account_id)

    async def disconnect_all(self) -> None:
        for account_id in list(self.clients):
            await self.disconnect(account_id)
        for login in list(self.pending_logins.values()):
            await self._safe_disconnect(login["client"])
        self.pending_logins.clear()

    # -------------------------------------------------------- session import
    async def import_sessions(
        self,
        files: list[tuple[str, bytes]],
        api_id: Any = None,
        api_hash: Any = None,
        proxy_id: int | str | None = None,
    ) -> list[dict[str, Any]]:
        """proxy_id: None = không proxy; số = gán đúng proxy đó (chỉ khi import 1 file);
        "auto" = mỗi tài khoản tự nhận 1 proxy trống riêng (1 tài khoản ↔ 1 proxy)."""
        api_id_val, api_hash_val = await self.resolve_api_creds(api_id, api_hash)
        auto_proxy = proxy_id == "auto"
        if not auto_proxy and proxy_id is not None:
            proxy_id = int(proxy_id)
            if len(files) > 1:
                raise AccountError("Mỗi proxy chỉ dùng cho 1 tài khoản: import nhiều file thì chọn "
                                   "\"Tự gán proxy trống\" hoặc import từng file")
            await self.ensure_proxy_free(proxy_id)
        free_pool = await self.free_proxy_ids() if auto_proxy else []
        results: list[dict[str, Any]] = []
        created: list[int] = []
        for filename, content in files:
            entry: dict[str, Any] = {"file": filename}
            try:
                if not filename.lower().endswith(".session"):
                    raise AccountError("Chỉ chấp nhận file .session")
                if not content.startswith(b"SQLite format 3\x00"):
                    raise AccountError("File không phải SQLite session")
                base = sanitize_name(Path(filename).stem)
                session_name = base
                suffix = 1
                while (SESSIONS_DIR / f"{session_name}.session").exists() or await self.db.fetchone(
                    "SELECT id FROM accounts WHERE session_name=?", (session_name,)
                ):
                    suffix += 1
                    session_name = f"{base}_{suffix}"
                path = SESSIONS_DIR / f"{session_name}.session"
                path.write_bytes(content)
                try:
                    validate_telethon_session(path)
                except AccountError:
                    path.unlink(missing_ok=True)
                    raise
                acc_proxy = (free_pool.pop(0) if free_pool else None) if auto_proxy else proxy_id
                account_id = await self.db.insert(
                    "INSERT INTO accounts(session_name, api_id, api_hash, proxy_id, status, created_at) "
                    "VALUES (?,?,?,?, 'NEW', ?)",
                    (session_name, api_id_val, api_hash_val, acc_proxy, now_str()),
                )
                created.append(account_id)
                entry.update({"ok": True, "account_id": account_id, "session_name": session_name,
                              "proxy_id": acc_proxy})
                if auto_proxy and acc_proxy is None:
                    entry["warning"] = "Hết proxy trống → tài khoản đang kết nối trực tiếp (thêm proxy rồi bấm Tự gán)"
            except AccountError as exc:
                entry.update({"ok": False, "error": str(exc)})
            results.append(entry)

        sem = asyncio.Semaphore(5)

        async def _check(acc_id: int) -> dict[str, Any]:
            async with sem:
                return await self.check_live(acc_id)

        checks = await asyncio.gather(*(_check(i) for i in created))
        check_map = {c["account_id"]: c for c in checks}
        for entry in results:
            if entry.get("ok"):
                entry["check"] = check_map.get(entry["account_id"])
        await log_activity(
            self.db, "IMPORT_SESSIONS", status="DONE",
            detail=f"Import {len(created)}/{len(files)} session thành công",
        )
        return results

    # -------------------------------------------------------------- login
    async def login_start(
        self, phone: str, api_id: Any = None, api_hash: Any = None, proxy_id: int | None = None
    ) -> dict[str, Any]:
        await self._cleanup_pending()
        phone = normalize_phone(phone)
        api_id_val, api_hash_val = await self.resolve_api_creds(api_id, api_hash)
        if proxy_id:
            await self.ensure_proxy_free(int(proxy_id))
        session_name = sanitize_name("acc_" + phone.lstrip("+"))
        existing = await self.db.fetchone("SELECT id, status FROM accounts WHERE session_name=?", (session_name,))
        if existing and existing["status"] == "LIVE":
            raise AccountError(f"Số {phone} đã có trong hệ thống (tài khoản #{existing['id']})")
        if existing:
            await self.disconnect(existing["id"])
            await self.db.update("DELETE FROM accounts WHERE id=?", (existing["id"],))
        for ext in (".session", ".session-journal"):
            (SESSIONS_DIR / f"{session_name}{ext}").unlink(missing_ok=True)

        client = await self._build_client(session_name, api_id_val, api_hash_val, proxy_id)
        try:
            await asyncio.wait_for(client.connect(), timeout=60)
            sent = await client.send_code_request(phone)
        except errors.PhoneNumberInvalidError as exc:
            await self._safe_disconnect(client)
            raise AccountError("Số điện thoại không hợp lệ") from exc
        except errors.PhoneNumberBannedError as exc:
            await self._safe_disconnect(client)
            raise AccountError("Số điện thoại đã bị Telegram cấm") from exc
        except errors.FloodWaitError as exc:
            await self._safe_disconnect(client)
            raise AccountError(f"Yêu cầu mã quá nhiều, chờ {exc.seconds}s") from exc
        except (OSError, ConnectionError, asyncio.TimeoutError) as exc:
            await self._safe_disconnect(client)
            raise AccountError(f"Không kết nối được Telegram: {exc!r}") from exc

        login_id = uuid.uuid4().hex
        self.pending_logins[login_id] = {
            "client": client,
            "phone": phone,
            "phone_code_hash": sent.phone_code_hash,
            "session_name": session_name,
            "api_id": api_id_val,
            "api_hash": api_hash_val,
            "proxy_id": proxy_id,
            "created": time.monotonic(),
        }
        return {"login_id": login_id, "status": "CODE_SENT", "phone": phone}

    def _pending(self, login_id: str) -> dict[str, Any]:
        login = self.pending_logins.get(login_id)
        if not login:
            raise AccountError("Phiên đăng nhập đã hết hạn, hãy bắt đầu lại")
        return login

    async def login_code(self, login_id: str, code: str) -> dict[str, Any]:
        login = self._pending(login_id)
        client: TelegramClient = login["client"]
        code = re.sub(r"\D", "", code or "")
        try:
            await client.sign_in(phone=login["phone"], code=code, phone_code_hash=login["phone_code_hash"])
        except errors.SessionPasswordNeededError:
            return {"login_id": login_id, "status": "PASSWORD_REQUIRED"}
        except errors.PhoneCodeInvalidError as exc:
            raise AccountError("Mã OTP không đúng") from exc
        except errors.PhoneCodeExpiredError as exc:
            await self.login_cancel(login_id)
            raise AccountError("Mã OTP đã hết hạn, hãy gửi lại") from exc
        except errors.FloodWaitError as exc:
            raise AccountError(f"Thao tác quá nhanh, chờ {exc.seconds}s") from exc
        account_id = await self._finalize_login(login_id)
        return {"status": "OK", "account_id": account_id}

    async def login_password(self, login_id: str, password: str) -> dict[str, Any]:
        login = self._pending(login_id)
        client: TelegramClient = login["client"]
        try:
            await client.sign_in(password=password)
        except errors.PasswordHashInvalidError as exc:
            raise AccountError("Mật khẩu 2FA không đúng") from exc
        except errors.FloodWaitError as exc:
            raise AccountError(f"Thao tác quá nhanh, chờ {exc.seconds}s") from exc
        account_id = await self._finalize_login(login_id)
        return {"status": "OK", "account_id": account_id}

    async def login_cancel(self, login_id: str) -> None:
        login = self.pending_logins.pop(login_id, None)
        if not login:
            return
        await self._safe_disconnect(login["client"])
        for ext in (".session", ".session-journal"):
            (SESSIONS_DIR / f"{login['session_name']}{ext}").unlink(missing_ok=True)

    async def _cleanup_pending(self) -> None:
        cutoff = time.monotonic() - 900
        for login_id, login in list(self.pending_logins.items()):
            if login["created"] < cutoff:
                await self.login_cancel(login_id)

    async def _finalize_login(self, login_id: str) -> int:
        login = self.pending_logins.pop(login_id)
        client: TelegramClient = login["client"]
        me = await client.get_me()
        account_id = await self.db.insert(
            "INSERT INTO accounts(session_name, phone, api_id, api_hash, proxy_id, tg_user_id, first_name, "
            "last_name, username, status, last_checked, created_at) VALUES (?,?,?,?,?,?,?,?,?, 'LIVE', ?, ?)",
            (
                login["session_name"], login["phone"], login["api_id"], login["api_hash"],
                login["proxy_id"], me.id, me.first_name, me.last_name, me.username, now_str(), now_str(),
            ),
        )
        self.clients[account_id] = client
        await log_activity(self.db, "LOGIN", account_id=account_id, status="LIVE",
                           detail=f"Đăng nhập mới {login['phone']}")
        await hub.broadcast("account", {"id": account_id})
        return account_id

    # ------------------------------------------------------------- checks
    async def check_live(self, account_id: int) -> dict[str, Any]:
        result: dict[str, Any] = {"account_id": account_id}
        try:
            client = await self.get_client(account_id)
            me = await client.get_me()
            if me is None:
                raise AccountError("Không lấy được thông tin tài khoản")
            full = await client(functions.users.GetFullUserRequest(me))
            prev = await self.db.get_account(account_id)
            # Tài khoản đang bị tự ngắt (PAUSED) giữ nguyên trạng thái tới khi hết hạn/được mở lại.
            keep_paused = bool(prev and prev.get("status") == "PAUSED" and is_paused(prev.get("paused_until")))
            await self._set_status(
                account_id,
                status="PAUSED" if keep_paused else "LIVE",
                status_detail=prev.get("status_detail") if keep_paused else "Kết nối OK",
                tg_user_id=me.id,
                phone=("+" + me.phone) if me.phone else None,
                first_name=me.first_name,
                last_name=me.last_name,
                username=me.username,
                bio=getattr(full.full_user, "about", None),
            )
            acc = await self.db.get_account(account_id)
            if acc and acc.get("pause_reason") == "Session chết":
                await self.db.update_fields("accounts", account_id, {"paused_until": None, "pause_reason": None})
            result.update({"status": "PAUSED" if keep_paused else "LIVE",
                           "name": f"{me.first_name or ''} {me.last_name or ''}".strip()})
        except DEAD_SESSION_ERRORS as exc:
            await self.breaker.handle(exc, account_id=account_id, context="Kiểm tra Live/Die")
            result.update({"status": "DIE", "error": type(exc).__name__})
        except AccountError as exc:
            acc = await self.db.get_account(account_id)
            status = "DIE" if acc and acc["status"] == "DIE" else "ERROR"
            if status == "ERROR":
                await self._set_status(account_id, status="ERROR", status_detail=str(exc)[:300])
            result.update({"status": status, "error": str(exc)})
        except errors.FloodWaitError as exc:
            await self.breaker.handle(exc, account_id=account_id, context="Kiểm tra Live/Die")
            result.update({"status": "FLOOD_WAIT", "error": str(exc)})
        except errors.RPCError as exc:
            await self._set_status(account_id, status="ERROR", status_detail=str(exc)[:300])
            result.update({"status": "ERROR", "error": str(exc)})
        return result

    async def check_spambot(self, account_id: int) -> dict[str, Any]:
        result: dict[str, Any] = {"account_id": account_id}
        try:
            async with self.lock(account_id):
                client = await self.get_client(account_id)
                bot = await client.get_entity("SpamBot")
                try:
                    await client(functions.contacts.UnblockRequest(bot))
                except errors.RPCError:
                    pass
                sent = await client.send_message(bot, "/start")
                reply_text = ""
                deadline = time.monotonic() + 25
                while time.monotonic() < deadline:
                    await asyncio.sleep(2)
                    msgs = await client.get_messages(bot, limit=3)
                    replies = [m for m in msgs if m.id > getattr(sent, "id", 0) and not m.out and m.message]
                    if replies:
                        reply_text = replies[0].message
                        break
            if not reply_text:
                spam_status = "UNKNOWN"
                detail = "@SpamBot không phản hồi"
            else:
                low = reply_text.lower()
                if any(marker in low for marker in SPAMBOT_FREE_MARKERS):
                    spam_status = "FREE"
                elif any(marker in low for marker in SPAMBOT_LIMITED_MARKERS):
                    spam_status = "LIMITED"
                else:
                    spam_status = "UNKNOWN"
                detail = reply_text[:500]
            await self._set_status(account_id, spam_status=spam_status, spam_detail=detail)
            await log_activity(self.db, "SPAMBOT_CHECK", account_id=account_id, status=spam_status,
                               detail=detail[:300])
            result.update({"spam_status": spam_status, "detail": detail})
            if spam_status == "LIMITED" and await self.db.get_bool("SPAMBOT_AUTO_PAUSE", True):
                until = await self.breaker.trip_account(
                    account_id, "@SpamBot báo tài khoản đang bị hạn chế gửi tin (LIMITED)",
                    context="Kiểm tra @SpamBot", spam_status="LIMITED")
                result["paused_until"] = until
        except AccountError as exc:
            result.update({"spam_status": "ERROR", "error": str(exc)})
        except errors.RPCError as exc:
            await self.breaker.handle(exc, account_id=account_id, context="Kiểm tra @SpamBot")
            result.update({"spam_status": "ERROR", "error": str(exc)})
        return result

    async def check_many(self, account_ids: list[int], spambot: bool = False) -> list[dict[str, Any]]:
        sem = asyncio.Semaphore(5)

        async def _one(acc_id: int) -> dict[str, Any]:
            async with sem:
                res = await self.check_live(acc_id)
                if spambot and res.get("status") == "LIVE":
                    await asyncio.sleep(random.uniform(1, 3))
                    res["spambot"] = await self.check_spambot(acc_id)
                return res

        results = await asyncio.gather(*(_one(i) for i in account_ids))
        live = sum(1 for r in results if r.get("status") == "LIVE")
        await log_activity(
            self.db, "CHECK_ACCOUNTS", status="DONE",
            detail=f"Kiểm tra {len(results)} tài khoản: {live} Live, {len(results) - live} lỗi/Die"
                   + (" (kèm @SpamBot)" if spambot else ""),
        )
        return list(results)

    # ------------------------------------------------------------ profile
    async def update_profile(
        self,
        account_id: int,
        first_name: str | None = None,
        last_name: str | None = None,
        username: str | None = None,
        bio: str | None = None,
        avatar_path: Path | None = None,
    ) -> dict[str, Any]:
        changes: list[str] = []
        problems: list[str] = []
        async with self.lock(account_id):
            client = await self.get_client(account_id)
            profile_kwargs: dict[str, str] = {}
            if first_name:
                profile_kwargs["first_name"] = first_name[:64]
            if last_name is not None:
                profile_kwargs["last_name"] = last_name[:64]
            if bio is not None:
                profile_kwargs["about"] = bio
            if profile_kwargs:
                try:
                    await client(functions.account.UpdateProfileRequest(**profile_kwargs))
                    changes.append("hồ sơ")
                except errors.AboutTooLongError:
                    problems.append("Bio quá dài (tối đa 70 ký tự với tài khoản thường)")
                except errors.FirstNameInvalidError:
                    problems.append("Tên hiển thị không hợp lệ")
            if username is not None:
                clean = username.lstrip("@").strip()
                try:
                    await client(functions.account.UpdateUsernameRequest(username=clean))
                    changes.append("username")
                except errors.UsernameNotModifiedError:
                    pass
                except errors.UsernameOccupiedError:
                    problems.append(f"Username @{clean} đã có người dùng")
                except errors.UsernameInvalidError:
                    problems.append(f"Username @{clean} không hợp lệ")
            if avatar_path is not None:
                uploaded = await client.upload_file(str(avatar_path))
                await client(functions.photos.UploadProfilePhotoRequest(file=uploaded))
                changes.append("avatar")
        await self.check_live(account_id)
        status = "OK" if not problems else ("PARTIAL" if changes else "FAILED")
        await log_activity(
            self.db, "PROFILE_SYNC", account_id=account_id, status=status,
            level="INFO" if not problems else "WARNING",
            detail=f"Cập nhật: {', '.join(changes) or 'không có'}"
                   + (f" | Lỗi: {'; '.join(problems)}" if problems else ""),
        )
        return {"account_id": account_id, "status": status, "changes": changes, "problems": problems}

    async def sync_profiles(
        self,
        account_ids: list[int],
        first_name_tpl: str | None,
        last_name_tpl: str | None,
        username_tpl: str | None,
        bio_tpl: str | None,
        avatar_path: Path | None,
    ) -> list[dict[str, Any]]:
        """Áp dụng mẫu hồ sơ cho nhiều tài khoản. Hỗ trợ biến {index}, {id}, {phone4}."""
        results: list[dict[str, Any]] = []
        for index, account_id in enumerate(account_ids, start=1):
            acc = await self.db.get_account(account_id)
            if not acc:
                continue
            values = {
                "index": index,
                "id": account_id,
                "phone4": (acc.get("phone") or "")[-4:],
                "first_name": acc.get("first_name") or "",
            }
            try:
                res = await self.update_profile(
                    account_id,
                    first_name=render_template(first_name_tpl, values) if first_name_tpl else None,
                    last_name=render_template(last_name_tpl, values) if last_name_tpl is not None else None,
                    username=render_template(username_tpl, values) if username_tpl else None,
                    bio=render_template(bio_tpl, values) if bio_tpl is not None else None,
                    avatar_path=avatar_path,
                )
            except AccountError as exc:
                res = {"account_id": account_id, "status": "FAILED", "problems": [str(exc)]}
            except errors.RPCError as exc:
                await self.breaker.handle(exc, account_id=account_id, context="Đồng bộ hồ sơ")
                res = {"account_id": account_id, "status": "FAILED", "problems": [str(exc)]}
            results.append(res)
            if index < len(account_ids):
                await asyncio.sleep(random.uniform(3, 8))
        return results

    # --------------------------------------------------------------- admin
    # ------------------------------------------- proxy riêng cho từng tài khoản
    async def ensure_proxy_free(self, proxy_id: int, exclude_account: int | None = None) -> None:
        """Mỗi proxy chỉ được gán cho đúng 1 tài khoản."""
        if not await self.db.get_proxy(proxy_id):
            raise AccountError(f"Proxy #{proxy_id} không tồn tại")
        owner = await self.db.fetchone(
            "SELECT id, phone, session_name FROM accounts WHERE proxy_id=? AND id IS NOT ? LIMIT 1",
            (proxy_id, exclude_account))
        if owner:
            raise AccountError(
                f"Proxy #{proxy_id} đang được tài khoản #{owner['id']} "
                f"({owner['phone'] or owner['session_name']}) sử dụng — mỗi proxy chỉ dùng cho 1 tài khoản")

    async def free_proxy_ids(self) -> list[int]:
        """Proxy chưa gán cho tài khoản nào: ưu tiên proxy đã test OK, rồi chưa test; bỏ proxy test lỗi."""
        rows = await self.db.fetchall(
            "SELECT id, last_status FROM proxies p WHERE NOT EXISTS "
            "(SELECT 1 FROM accounts a WHERE a.proxy_id = p.id) ORDER BY id ASC")
        ok = [r["id"] for r in rows if (r["last_status"] or "").startswith("OK")]
        untested = [r["id"] for r in rows if not r["last_status"]]
        return ok + untested

    async def auto_assign_proxies(self) -> dict[str, Any]:
        """Gán proxy trống cho tài khoản chưa có proxy hoặc đang DÙNG CHUNG proxy với tài khoản khác
        (tài khoản có id nhỏ nhất giữ proxy cũ). Tài khoản Die được bỏ qua."""
        shared = await self.db.fetchall(
            "SELECT a.id FROM accounts a WHERE a.proxy_id IS NOT NULL AND EXISTS "
            "(SELECT 1 FROM accounts b WHERE b.proxy_id = a.proxy_id AND b.id < a.id) AND a.status != 'DIE' "
            "ORDER BY a.id")
        no_proxy = await self.db.fetchall(
            "SELECT id FROM accounts WHERE proxy_id IS NULL AND status != 'DIE' ORDER BY id")
        targets = [r["id"] for r in shared] + [r["id"] for r in no_proxy]
        pool = await self.free_proxy_ids()
        assigned: list[dict[str, int]] = []
        for acc_id in targets:
            if not pool:
                break
            px = pool.pop(0)
            await self.db.update_fields("accounts", acc_id, {"proxy_id": px})
            await self.disconnect(acc_id)
            assigned.append({"account_id": acc_id, "proxy_id": px})
        missing = len(targets) - len(assigned)
        await log_activity(
            self.db, "PROXY_ASSIGN", level="WARNING" if missing else "INFO", status="DONE",
            detail=f"Tự gán {len(assigned)} proxy riêng cho tài khoản"
                   + (f"; còn {missing} tài khoản thiếu proxy (cần thêm proxy)" if missing else ""))
        await hub.broadcast("account", {})
        return {"assigned": len(assigned), "missing": missing, "details": assigned}

    async def set_proxy(self, account_id: int, proxy_id: int | None) -> None:
        if proxy_id is not None:
            await self.ensure_proxy_free(int(proxy_id), exclude_account=account_id)
        await self.db.update_fields("accounts", account_id, {"proxy_id": proxy_id})
        await self.disconnect(account_id)
        await hub.broadcast("account", {"id": account_id})

    async def delete_account(self, account_id: int, delete_session_file: bool = True) -> None:
        acc = await self.db.get_account(account_id)
        if not acc:
            return
        await self.disconnect(account_id)
        await self.db.update("DELETE FROM accounts WHERE id=?", (account_id,))
        if delete_session_file:
            for ext in (".session", ".session-journal"):
                (SESSIONS_DIR / f"{acc['session_name']}{ext}").unlink(missing_ok=True)
        await log_activity(self.db, "DELETE_ACCOUNT", status="DELETED",
                           detail=f"Xoá tài khoản #{account_id} ({acc.get('phone') or acc['session_name']})")
        await hub.broadcast("account", {"id": account_id, "deleted": True})
