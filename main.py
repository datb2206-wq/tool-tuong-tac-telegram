"""Telegram Multi-Account CRM & AI Support Copilot — FastAPI + WebSocket + background runner.

Chạy:  python main.py   →  tự mở http://127.0.0.1:8000  (hoặc chạy TeleCRM-Copilot.exe sau khi build)
"""
from __future__ import annotations

import asyncio
import csv
import io
import logging
import os
import re
import socket
import sys
import threading
import uuid
import webbrowser
import zipfile
from datetime import date, datetime
from contextlib import asynccontextmanager
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Optional

import uvicorn
from fastapi import FastAPI, File, Form, HTTPException, Request, UploadFile, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse, Response
from fastapi.templating import Jinja2Templates
from pydantic import BaseModel, Field

from core.account_manager import AccountError, AccountManager
from core.ai_engine import AIEngine
from core import license as lic
from core.auth import COOKIE_NAME, create_token, hash_password, verify_password, verify_token
from core.events import LOG_SELECT, hub, log_activity
from core.group_manager import GroupError, GroupManager
from core.join_queue import JoinQueue
from core.safety import AdminNotifier, CircuitBreaker
from core.maintenance import Maintenance
from core.scheduler import Scheduler, split_templates
from core.dm_responder import DMResponder
from core.worker import DRAFT_SELECT, Worker, links_allowed_by_rights, resolve_link_policy
from database import (
    BASE_DIR, BACKUPS_DIR, DATA_DIR, DB_PATH, DEFAULT_SETTINGS, FROZEN, RESOURCE_DIR, SESSIONS_DIR,
    UPLOADS_DIR, db, now_str, shift_str, today_str,
)

# Khoá cài đặt nhạy cảm không cho ghi qua API cài đặt chung.
SENSITIVE_SETTINGS = {"DASHBOARD_PASSWORD_HASH", "AUTH_SECRET", "LICENSE_KEY"}
# Khoá nội bộ do hệ thống tự ghi (không cho sửa từ form cài đặt).
INTERNAL_SETTINGS = {"LAST_AUTO_BACKUP_AT", "LAST_DAILY_REPORT_DATE", "LICENSE_ACTIVATED_AT", "LICENSE_LAST_SEEN"}

for _stream in (sys.stdout, sys.stderr):
    if hasattr(_stream, "reconfigure"):
        _stream.reconfigure(encoding="utf-8", errors="replace")

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)-7s %(name)s: %(message)s",
)
logging.getLogger("telethon").setLevel(logging.WARNING)
logging.getLogger("httpx").setLevel(logging.WARNING)
logger = logging.getLogger("crm.main")

state = SimpleNamespace()
_bg_tasks: set[asyncio.Task] = set()


def spawn(coro: Any, label: str) -> None:
    """Chạy tác vụ dài ở nền, log lỗi nếu có."""

    async def _runner() -> None:
        try:
            await coro
        except Exception as exc:  # noqa: BLE001
            logger.exception("Tác vụ nền %s lỗi", label)
            await log_activity(db, "BACKGROUND", level="ERROR", status="ERROR", detail=f"{label}: {exc!r}")

    task = asyncio.create_task(_runner(), name=label)
    _bg_tasks.add(task)
    task.add_done_callback(_bg_tasks.discard)


@asynccontextmanager
async def lifespan(app: FastAPI):
    await db.connect()
    state.notifier = AdminNotifier(db)
    state.breaker = CircuitBreaker(db, state.notifier)
    state.accounts = AccountManager(db, state.breaker)
    state.breaker.on_account_dead = state.accounts.disconnect
    state.breaker.on_account_tripped = state.accounts.disconnect
    state.groups = GroupManager(db, state.accounts, state.breaker)
    state.join_queue = JoinQueue(db, state.accounts, state.groups, state.breaker)
    state.ai = AIEngine(db)
    state.worker = Worker(db, state.accounts, state.groups, state.ai, state.breaker, state.notifier)
    state.scheduler = Scheduler(db, state.accounts, state.groups, state.breaker, state.worker.working_hours_ok)
    state.scheduler.ai = state.ai  # tuỳ chọn "AI viết lại mỗi lần gửi" của Lịch gửi
    state.dm = DMResponder(db, state.accounts, state.breaker, state.worker.working_hours_ok, state.ai)
    state.maintenance = Maintenance(db, state.accounts, state.groups, state.notifier, state.worker)
    state.engine_running = False
    state.engine_lock = asyncio.Lock()
    info = await license_info(force=True)
    if info.valid:
        await start_engine()
        await log_activity(db, "SYSTEM", status="STARTED", detail="Hệ thống khởi động")
    else:
        logger.warning("Chưa kích hoạt License (%s) — worker tạm dừng tới khi nhập key", info.reason)
        await log_activity(db, "LICENSE", level="WARNING", status="LOCKED", detail=info.reason)
    watchdog = asyncio.create_task(_license_watchdog(), name="license-watchdog")
    try:
        yield
    finally:
        watchdog.cancel()
        await asyncio.gather(watchdog, return_exceptions=True)
        await state.join_queue.stop()
        await stop_engine()
        for task in list(_bg_tasks):
            task.cancel()
        await asyncio.gather(*_bg_tasks, return_exceptions=True)
        await state.accounts.disconnect_all()
        await state.notifier.close()
        await db.close()


app = FastAPI(title="Telegram CRM & AI Support Copilot", lifespan=lifespan)
templates = Jinja2Templates(directory=str(RESOURCE_DIR / "templates"))


# ------------------------------------------------------------------ license
LICENSE_PUBLIC_PATHS = {"/", "/api/license/status", "/api/license/activate", "/favicon.ico"}
_license_cache: dict[str, Any] = {"info": None, "at": 0.0}


async def license_info(force: bool = False) -> lic.LicenseInfo:
    """Kiểm tra lại key đã lưu (chữ ký, hạn, máy). Cache 30 giây để không đọc DB mỗi request."""
    loop_now = asyncio.get_running_loop().time()
    cached = _license_cache["info"]
    if not force and cached is not None and loop_now - _license_cache["at"] < 30:
        return cached
    key = (await db.get_setting("LICENSE_KEY")).strip()
    # Chống lùi đồng hồ hệ thống để kéo dài hạn: dùng ngày lớn nhất từng ghi nhận.
    today = date.today()
    last_seen_s = (await db.get_setting("LICENSE_LAST_SEEN")).strip()
    try:
        last_seen = datetime.strptime(last_seen_s, "%Y-%m-%d").date() if last_seen_s else None
    except ValueError:
        last_seen = None
    effective = max(today, last_seen) if last_seen else today
    if key and (last_seen is None or today > last_seen):
        await db.set_settings({"LICENSE_LAST_SEEN": today.isoformat()})
    info = lic.verify_key(key, today=effective) if key else lic.LicenseInfo(False, "Chưa kích hoạt License Key")
    _license_cache.update(info=info, at=loop_now)
    return info


async def _member_sync_loop() -> None:
    """Định kỳ đọc danh sách nhóm của mọi tài khoản để biết tài khoản nào đang ở nhóm nào (cho Lịch gửi)."""
    import random as _r
    await asyncio.sleep(90)  # chờ các tài khoản kết nối xong
    while True:
        accs = await db.fetchall(
            "SELECT id FROM accounts WHERE enabled=1 AND status='LIVE' AND (paused_until IS NULL OR paused_until < ?)",
            (now_str(),))
        for a in accs:
            try:
                await state.groups.list_account_dialogs(int(a["id"]))
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001
                logger.warning("Không đồng bộ được nhóm của tài khoản %s: %s", a["id"], exc)
            await asyncio.sleep(_r.uniform(8, 20))
        await asyncio.sleep(6 * 3600)


async def start_engine() -> None:
    async with state.engine_lock:
        if state.engine_running:
            return
        await state.worker.start()
        await state.scheduler.start()
        await state.dm.start()
        await state.maintenance.start()
        state.member_task = asyncio.create_task(_member_sync_loop(), name="member-sync")
        state.engine_running = True


async def stop_engine() -> None:
    async with state.engine_lock:
        if not state.engine_running:
            return
        await state.maintenance.stop()
        task = getattr(state, "member_task", None)
        if task:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
            state.member_task = None
        await state.scheduler.stop()
        await state.dm.stop()
        await state.worker.stop()
        state.engine_running = False


async def _license_watchdog() -> None:
    """Định kỳ kiểm tra lại license: hết hạn khi đang chạy → dừng worker."""
    while True:
        await asyncio.sleep(600)
        try:
            info = await license_info(force=True)
            if not info.valid and state.engine_running:
                await stop_engine()
                await state.accounts.disconnect_all()
                await log_activity(db, "LICENSE", level="WARNING", status="LOCKED",
                                   detail=f"Dừng hệ thống: {info.reason}")
                await hub.broadcast("license", {"active": False, "reason": info.reason})
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001
            logger.exception("License watchdog lỗi")


def _license_payload(info: lic.LicenseInfo) -> dict[str, Any]:
    return {"active": info.valid, **info.to_dict(), "machine_id": lic.machine_id(),
            "configured": lic.has_secret()}


@app.get("/api/license/status")
async def license_status() -> dict[str, Any]:
    return _license_payload(await license_info(force=True))


@app.post("/api/license/activate")
async def license_activate(payload: dict[str, Any]) -> dict[str, Any]:
    key = str(payload.get("key") or "").strip()
    info = lic.verify_key(key)
    if not info.valid:
        await log_activity(db, "LICENSE", level="WARNING", status="INVALID",
                           detail=f"Kích hoạt thất bại: {info.reason}")
        raise HTTPException(400, info.reason)
    await db.set_settings({
        "LICENSE_KEY": key.upper(),
        "LICENSE_ACTIVATED_AT": now_str(),
        "LICENSE_LAST_SEEN": date.today().isoformat(),
    })
    info = await license_info(force=True)
    if not info.valid:  # VD: đồng hồ máy bị lùi so với lần chạy trước
        raise HTTPException(400, info.reason)
    await start_engine()
    expiry = f"hết hạn {info.expires:%d/%m/%Y}" if info.expires else "vĩnh viễn"
    await log_activity(db, "LICENSE", status="ACTIVATED", detail=f"Kích hoạt key #{info.key_id} ({expiry})")
    return _license_payload(info)


@app.post("/api/license/deactivate")
async def license_deactivate() -> dict[str, Any]:
    """Gỡ key khỏi máy này (để nhập key khác). Yêu cầu đã kích hoạt + đăng nhập."""
    await db.set_settings({"LICENSE_KEY": "", "LICENSE_ACTIVATED_AT": ""})
    await stop_engine()
    await state.accounts.disconnect_all()
    info = await license_info(force=True)
    await log_activity(db, "LICENSE", status="DEACTIVATED", detail="Đã gỡ License Key khỏi máy")
    return _license_payload(info)

# ------------------------------------------------------------------ auth
PUBLIC_PATHS = {"/login", "/api/auth/login", "/api/auth/status"}


async def _is_authenticated(request_or_ws: Any) -> tuple[bool, bool]:
    """Trả về (bắt_buộc_đăng_nhập, đã_đăng_nhập)."""
    pw_hash = (await db.get_setting("DASHBOARD_PASSWORD_HASH")).strip()
    if not pw_hash:
        return False, True  # chế độ mở: không bắt đăng nhập
    secret = await db.get_setting("AUTH_SECRET")
    token = request_or_ws.cookies.get(COOKIE_NAME)
    return True, verify_token(token, secret)


@app.middleware("http")
async def auth_middleware(request: Request, call_next):
    path = request.url.path
    if path == "/favicon.ico":
        return await call_next(request)
    info = await license_info()
    if not info.valid:
        if path in LICENSE_PUBLIC_PATHS:
            return await call_next(request)  # "/" hiển thị màn hình khoá License
        if path.startswith("/api/"):
            return JSONResponse(status_code=402, content={"detail": f"LICENSE_REQUIRED: {info.reason}"})
        return RedirectResponse("/", status_code=302)
    if path in PUBLIC_PATHS:
        return await call_next(request)
    if path == "/" and not (await _is_authenticated(request))[0]:
        return await call_next(request)
    required, authed = await _is_authenticated(request)
    if required and not authed:
        if path.startswith("/api/"):
            return JSONResponse(status_code=401, content={"detail": "Chưa đăng nhập hoặc phiên đã hết hạn"})
        return RedirectResponse("/login", status_code=302)
    return await call_next(request)


@app.get("/login", response_class=HTMLResponse)
async def login_page(request: Request) -> HTMLResponse:
    return templates.TemplateResponse(request, "login.html", {})


@app.get("/api/auth/status")
async def auth_status(request: Request) -> dict[str, Any]:
    required, authed = await _is_authenticated(request)
    return {"auth_required": required, "authenticated": authed}


@app.post("/api/auth/login")
async def auth_login(payload: dict[str, Any]) -> JSONResponse:
    pw_hash = (await db.get_setting("DASHBOARD_PASSWORD_HASH")).strip()
    if not pw_hash:
        return JSONResponse({"ok": True, "note": "Chưa đặt mật khẩu, chế độ mở"})
    if not verify_password(str(payload.get("password", "")), pw_hash):
        await log_activity(db, "AUTH", level="WARNING", status="LOGIN_FAILED", detail="Đăng nhập Dashboard thất bại")
        return JSONResponse(status_code=401, content={"detail": "Mật khẩu không đúng"})
    hours = await db.get_float("SESSION_HOURS", 24)
    token = create_token(await db.get_setting("AUTH_SECRET"), hours)
    resp = JSONResponse({"ok": True})
    resp.set_cookie(COOKIE_NAME, token, httponly=True, samesite="lax",
                    max_age=int(hours * 3600), path="/")
    return resp


@app.post("/api/auth/logout")
async def auth_logout() -> JSONResponse:
    resp = JSONResponse({"ok": True})
    resp.delete_cookie(COOKIE_NAME, path="/")
    return resp


@app.post("/api/auth/set-password")
async def auth_set_password(payload: dict[str, Any]) -> dict[str, Any]:
    current = str(payload.get("current_password", ""))
    new = str(payload.get("new_password", ""))
    existing = (await db.get_setting("DASHBOARD_PASSWORD_HASH")).strip()
    if existing and not verify_password(current, existing):
        raise HTTPException(400, "Mật khẩu hiện tại không đúng")
    if new:
        if len(new) < 4:
            raise HTTPException(400, "Mật khẩu mới tối thiểu 4 ký tự")
        await db.set_settings({"DASHBOARD_PASSWORD_HASH": hash_password(new)})
        detail = "Đã đặt/đổi mật khẩu Dashboard"
    else:
        await db.set_settings({"DASHBOARD_PASSWORD_HASH": ""})
        detail = "Đã TẮT đăng nhập Dashboard (chế độ mở)"
    await log_activity(db, "AUTH", status="PASSWORD_CHANGED", detail=detail)
    return {"ok": True, "detail": detail, "protected": bool(new)}


@app.exception_handler(AccountError)
@app.exception_handler(GroupError)
@app.exception_handler(ValueError)
async def business_error_handler(request: Request, exc: Exception) -> JSONResponse:
    return JSONResponse(status_code=400, content={"detail": str(exc)})


# ------------------------------------------------------------------ schemas
class IdsPayload(BaseModel):
    ids: list[int] = Field(default_factory=list)
    spambot: bool = False


class ProxyPayload(BaseModel):
    name: str
    proxy_type: str = "socks5"
    host: str
    port: int
    username: Optional[str] = None
    password: Optional[str] = None
    rdns: bool = True


class ProxyBulkPayload(BaseModel):
    lines: str
    proxy_type: str = "socks5"


class LoginStartPayload(BaseModel):
    phone: str
    api_id: Optional[str] = None
    api_hash: Optional[str] = None
    proxy_id: Optional[int] = None


class LoginCodePayload(BaseModel):
    login_id: str
    code: str


class LoginPasswordPayload(BaseModel):
    login_id: str
    password: str


class AccountUpdatePayload(BaseModel):
    proxy_id: Optional[int] = None
    daily_limit: Optional[int] = None
    enabled: Optional[bool] = None
    dm_autoreply: Optional[bool] = None
    dm_templates: Optional[str] = None  # kịch bản tự trả lời riêng; "" = dùng mẫu chung
    ai_auto: Optional[bool] = None  # AI tự phân tích các nhóm của tài khoản này
    ai_prompt: Optional[str] = None  # kịch bản AI riêng cho mọi nhóm của tài khoản; "" = dùng System Prompt chung
    set_proxy: bool = False


class GroupAddPayload(BaseModel):
    chat_ref: str
    account_id: int
    tag: Optional[str] = None
    join: bool = False
    auto_mode: bool = False
    daily_limit: Optional[int] = None


class JoinQueuePayload(BaseModel):
    refs: str
    account_ids: list[int]
    min_delay: int = 60
    max_delay: int = 120
    mode: str = "all"            # all = mọi TK join mọi nhóm; split = mỗi nhóm 1 TK, chia lần lượt
    per_account_daily: int = 20  # tối đa lượt join / tài khoản / ngày (0 = không giới hạn)
    add_to_groups: bool = False
    tag: Optional[str] = None


class GroupBulkAddPayload(BaseModel):
    refs: str
    account_id: int
    tag: Optional[str] = None
    join: bool = False


class DraftApprovePayload(BaseModel):
    reply_text: Optional[str] = None


# --------------------------------------------------------------------- pages
@app.get("/", response_class=HTMLResponse)
async def index(request: Request) -> HTMLResponse:
    info = await license_info()
    if info.valid:  # đã kích hoạt: vẫn tôn trọng mật khẩu Dashboard
        required, authed = await _is_authenticated(request)
        if required and not authed:
            return RedirectResponse("/login", status_code=302)
    return templates.TemplateResponse(request, "index.html", {
        "app_title": "Telegram CRM & AI Copilot",
        "license": _license_payload(info),
    })


@app.websocket("/ws")
async def websocket_endpoint(ws: WebSocket) -> None:
    if not (await license_info()).valid:
        await ws.close(code=4402)
        return
    required, authed = await _is_authenticated(ws)
    if required and not authed:
        await ws.close(code=4401)
        return
    await hub.register(ws)
    try:
        await ws.send_json({"type": "hello", "data": {"time": now_str()}})
        while True:
            message = await ws.receive_text()
            if message == "ping":
                await ws.send_json({"type": "pong", "data": {}})
    except WebSocketDisconnect:
        pass
    except Exception:  # noqa: BLE001
        pass
    finally:
        await hub.unregister(ws)


# --------------------------------------------------------------------- stats
@app.get("/api/stats")
async def stats() -> dict[str, Any]:
    acc_rows = await db.fetchall("SELECT status, COUNT(*) AS c FROM accounts GROUP BY status")
    accounts_by_status = {r["status"]: r["c"] for r in acc_rows}
    draft_rows = await db.fetchall("SELECT status, COUNT(*) AS c FROM draft_replies GROUP BY status")
    drafts_by_status = {r["status"]: r["c"] for r in draft_rows}
    now = now_str()
    return {
        "accounts_total": sum(accounts_by_status.values()),
        "accounts_by_status": accounts_by_status,
        "accounts_paused": await db.fetchval(
            "SELECT COUNT(*) FROM accounts WHERE paused_until IS NOT NULL AND paused_until > ?", (now,), 0),
        "groups_total": await db.fetchval("SELECT COUNT(*) FROM groups", (), 0),
        "groups_active": await db.fetchval(
            "SELECT COUNT(*) FROM groups WHERE enabled=1 AND can_send_messages=1 "
            "AND (paused_until IS NULL OR paused_until < ?)", (now,), 0),
        "drafts_by_status": drafts_by_status,
        "pending": drafts_by_status.get("PENDING", 0),
        "sent_today": await db.count_sent_today(),
        "analyzed_today": await db.fetchval(
            "SELECT COUNT(*) FROM activity_logs WHERE event='ANALYZE' AND status IN "
            "('SKIP','DRAFT_PENDING','AUTO_APPROVED') AND substr(created_at,1,10)=?", (today_str(),), 0),
        "worker_enabled": await db.get_bool("WORKER_ENABLED"),
        "auto_mode_enabled": await db.get_bool("AUTO_MODE_ENABLED"),
        "inflight_groups": state.worker.inflight,
        "ws_clients": hub.client_count,
    }


@app.post("/api/worker/toggle")
async def worker_toggle(payload: dict[str, Any]) -> dict[str, Any]:
    key = payload.get("key", "WORKER_ENABLED")
    if key not in ("WORKER_ENABLED", "AUTO_MODE_ENABLED"):
        raise HTTPException(400, "Khoá không hợp lệ")
    enabled = bool(payload.get("enabled"))
    await db.set_settings({key: "1" if enabled else "0"})
    label = "Worker phân tích" if key == "WORKER_ENABLED" else "Chế độ tự động gửi (nhóm nội bộ)"
    await log_activity(db, "SETTINGS", status="ON" if enabled else "OFF", detail=f"{label}: {'BẬT' if enabled else 'TẮT'}")
    state.worker.wake()
    await hub.broadcast("stats", {})
    return {"key": key, "enabled": enabled}


# ------------------------------------------------------------------ proxies
@app.get("/api/proxies")
async def list_proxies() -> list[dict[str, Any]]:
    rows = await db.fetchall(
        "SELECT p.*, (SELECT COUNT(*) FROM accounts a WHERE a.proxy_id=p.id) AS account_count, "
        "(SELECT a.id FROM accounts a WHERE a.proxy_id=p.id ORDER BY a.id LIMIT 1) AS account_id, "
        "(SELECT COALESCE(a.phone, a.first_name, a.session_name) FROM accounts a WHERE a.proxy_id=p.id "
        " ORDER BY a.id LIMIT 1) AS account_label "
        "FROM proxies p ORDER BY p.id DESC"
    )
    for r in rows:
        r["password"] = "••••" if r.get("password") else None
    return rows


def _validate_proxy_type(value: str) -> str:
    value = value.lower().strip()
    if value not in ("socks5", "socks4", "http"):
        raise ValueError("Loại proxy phải là socks5, socks4 hoặc http")
    return value


@app.post("/api/proxies")
async def add_proxy(p: ProxyPayload) -> dict[str, Any]:
    proxy_id = await db.insert(
        "INSERT INTO proxies(name, proxy_type, host, port, username, password, rdns, created_at) "
        "VALUES (?,?,?,?,?,?,?,?)",
        (p.name.strip() or f"{p.host}:{p.port}", _validate_proxy_type(p.proxy_type), p.host.strip(), int(p.port),
         p.username or None, p.password or None, 1 if p.rdns else 0, now_str()),
    )
    return {"id": proxy_id}


@app.post("/api/proxies/bulk")
async def add_proxies_bulk(p: ProxyBulkPayload) -> dict[str, Any]:
    """Mỗi dòng: host:port hoặc host:port:user:pass hoặc type://user:pass@host:port"""
    added, errors_ = 0, []
    for raw in p.lines.splitlines():
        line = raw.strip()
        if not line:
            continue
        try:
            ptype = _validate_proxy_type(p.proxy_type)
            user = password = None
            if "://" in line:
                scheme, rest = line.split("://", 1)
                ptype = _validate_proxy_type(scheme.replace("socks5h", "socks5"))
                if "@" in rest:
                    cred, rest = rest.rsplit("@", 1)
                    user, _, password = cred.partition(":")
                host, port = rest.rsplit(":", 1)
            else:
                parts = line.split(":")
                if len(parts) == 2:
                    host, port = parts
                elif len(parts) == 4:
                    host, port, user, password = parts
                else:
                    raise ValueError("Sai định dạng")
            await db.insert(
                "INSERT INTO proxies(name, proxy_type, host, port, username, password, rdns, created_at) "
                "VALUES (?,?,?,?,?,?,1,?)",
                (f"{host}:{port}", ptype, host, int(port.strip("/")), user or None, password or None, now_str()),
            )
            added += 1
        except ValueError as exc:
            errors_.append(f"{line}: {exc}")
    return {"added": added, "errors": errors_}


@app.post("/api/proxies/auto-assign")
async def auto_assign_proxies() -> dict[str, Any]:
    """Mỗi tài khoản 1 proxy riêng: gán proxy trống cho TK chưa có / đang dùng chung proxy."""
    return await state.accounts.auto_assign_proxies()


@app.delete("/api/proxies/{proxy_id}")
async def delete_proxy(proxy_id: int) -> dict[str, Any]:
    affected = await db.fetchall("SELECT id FROM accounts WHERE proxy_id=?", (proxy_id,))
    await db.update("DELETE FROM proxies WHERE id=?", (proxy_id,))
    for acc in affected:
        await state.accounts.disconnect(acc["id"])
    return {"ok": True}


@app.post("/api/proxies/{proxy_id}/test")
async def test_proxy(proxy_id: int) -> dict[str, Any]:
    proxy = await db.get_proxy(proxy_id)
    if not proxy:
        raise HTTPException(404, "Proxy không tồn tại")
    loop = asyncio.get_running_loop()
    started = loop.time()
    try:
        import socks  # PySocks

        def _probe() -> None:
            s = socks.socksocket()
            s.set_proxy(
                {"socks5": socks.SOCKS5, "socks4": socks.SOCKS4, "http": socks.HTTP}[proxy["proxy_type"]],
                proxy["host"], int(proxy["port"]), bool(proxy["rdns"]),
                proxy.get("username") or None, proxy.get("password") or None,
            )
            s.settimeout(12)
            try:
                s.connect(("149.154.167.50", 443))  # Telegram DC2
            finally:
                s.close()

        await loop.run_in_executor(None, _probe)
        latency = int((loop.time() - started) * 1000)
        status = f"OK {latency}ms"
        ok = True
    except Exception as exc:  # noqa: BLE001
        status = f"LỖI: {exc}"[:200]
        ok = False
    await db.update_fields("proxies", proxy_id, {"last_status": status, "last_checked": now_str()})
    return {"ok": ok, "status": status}


# ----------------------------------------------------------------- accounts
ACCOUNT_SELECT = """
SELECT a.id, a.session_name, a.phone, a.api_id, a.proxy_id, a.tg_user_id, a.first_name, a.last_name,
       a.username, a.bio, a.status, a.status_detail, a.spam_status, a.spam_detail, a.daily_limit, a.enabled,
       a.paused_until, a.pause_reason, a.last_checked, a.created_at, a.dm_autoreply, a.dm_templates, a.ai_auto, a.ai_prompt,
       (SELECT COUNT(*) FROM dm_replies r WHERE r.account_id=a.id AND r.status='SENT'
          AND substr(r.created_at,1,10)=?) AS dm_today,
       p.name AS proxy_name, p.proxy_type AS proxy_type,
       (SELECT COUNT(*) FROM draft_replies d WHERE d.account_id=a.id AND d.status='SENT'
          AND substr(d.sent_at,1,10)=?) AS sent_today,
       (SELECT COUNT(*) FROM groups g WHERE g.account_id=a.id) AS group_count
FROM accounts a LEFT JOIN proxies p ON p.id=a.proxy_id
"""


@app.get("/api/accounts")
async def list_accounts() -> list[dict[str, Any]]:
    return await db.fetchall(ACCOUNT_SELECT + " ORDER BY a.id DESC", (today_str(), today_str()))


@app.post("/api/accounts/import")
async def import_accounts(
    files: list[UploadFile] = File(...),
    api_id: str = Form(""),
    api_hash: str = Form(""),
    proxy_id: str = Form(""),
) -> dict[str, Any]:
    payload = []
    for f in files:
        content = await f.read()
        payload.append((f.filename or "unknown.session", content))
    results = await state.accounts.import_sessions(
        payload, api_id or None, api_hash or None,
        "auto" if proxy_id.strip() == "auto" else (int(proxy_id) if proxy_id.strip() else None),
    )
    await hub.broadcast("account", {})
    return {"results": results}


@app.post("/api/accounts/login/start")
async def login_start(p: LoginStartPayload) -> dict[str, Any]:
    return await state.accounts.login_start(p.phone, p.api_id, p.api_hash, p.proxy_id)


@app.post("/api/accounts/login/code")
async def login_code(p: LoginCodePayload) -> dict[str, Any]:
    return await state.accounts.login_code(p.login_id, p.code)


@app.post("/api/accounts/login/password")
async def login_password(p: LoginPasswordPayload) -> dict[str, Any]:
    return await state.accounts.login_password(p.login_id, p.password)


@app.post("/api/accounts/login/cancel")
async def login_cancel(payload: dict[str, Any]) -> dict[str, Any]:
    await state.accounts.login_cancel(str(payload.get("login_id", "")))
    return {"ok": True}


async def _resolve_ids(ids: list[int]) -> list[int]:
    if ids:
        return ids
    return [r["id"] for r in await db.fetchall("SELECT id FROM accounts ORDER BY id")]


@app.post("/api/accounts/check")
async def check_accounts(p: IdsPayload) -> dict[str, Any]:
    ids = await _resolve_ids(p.ids)
    spawn(state.accounts.check_many(ids, spambot=p.spambot), "check-accounts")
    return {"started": True, "count": len(ids)}


@app.post("/api/accounts/spambot")
async def spambot_accounts(p: IdsPayload) -> dict[str, Any]:
    ids = await _resolve_ids(p.ids)

    async def _run() -> None:
        for acc_id in ids:
            await state.accounts.check_spambot(acc_id)
            await asyncio.sleep(2)

    spawn(_run(), "spambot-check")
    return {"started": True, "count": len(ids)}


@app.post("/api/accounts/profile")
async def sync_profile(
    ids: str = Form(...),
    first_name: str = Form(""),
    last_name: str = Form(""),
    username: str = Form(""),
    bio: str = Form(""),
    change_last_name: str = Form("0"),
    change_bio: str = Form("0"),
    avatar: Optional[UploadFile] = File(None),
) -> dict[str, Any]:
    id_list = [int(x) for x in ids.split(",") if x.strip().isdigit()]
    if not id_list:
        raise ValueError("Chưa chọn tài khoản")
    avatar_path: Optional[Path] = None
    if avatar is not None and avatar.filename:
        ext = Path(avatar.filename).suffix.lower()
        if ext not in (".jpg", ".jpeg", ".png", ".webp"):
            raise ValueError("Avatar phải là ảnh jpg/png/webp")
        avatar_path = UPLOADS_DIR / f"avatar_{uuid.uuid4().hex}{ext}"
        avatar_path.write_bytes(await avatar.read())

    async def _run() -> None:
        try:
            await state.accounts.sync_profiles(
                id_list,
                first_name or None,
                last_name if change_last_name == "1" else None,
                username or None,
                bio if change_bio == "1" else None,
                avatar_path,
            )
        finally:
            if avatar_path and avatar_path.exists():
                avatar_path.unlink(missing_ok=True)

    spawn(_run(), "profile-sync")
    return {"started": True, "count": len(id_list)}


@app.post("/api/accounts/bulk-action")
async def accounts_bulk_action(payload: dict[str, Any]) -> dict[str, Any]:
    """Bật/tắt hàng loạt tài khoản hoặc chế độ tự trả lời tin nhắn riêng."""
    ids = [int(i) for i in payload.get("ids") or [] if str(i).isdigit()]
    if not ids:
        raise ValueError("Chưa chọn tài khoản")
    action = payload.get("action")
    column = {"enable": ("enabled", 1), "disable": ("enabled", 0),
              "dm_on": ("dm_autoreply", 1), "dm_off": ("dm_autoreply", 0),
              "ai_on": ("ai_auto", 1), "ai_off": ("ai_auto", 0)}.get(action)
    if not column:
        raise ValueError("Thao tác không hợp lệ")
    marks = ",".join("?" * len(ids))
    n = await db.update(f"UPDATE accounts SET {column[0]}=? WHERE id IN ({marks})", (column[1], *ids))
    await hub.broadcast("account", {})
    state.worker.wake()
    return {"ok": True, "count": n}

@app.post("/api/accounts/{account_id}")
async def update_account(account_id: int, p: AccountUpdatePayload) -> dict[str, Any]:
    if not await db.get_account(account_id):
        raise HTTPException(404, "Tài khoản không tồn tại")
    if p.set_proxy:
        await state.accounts.set_proxy(account_id, p.proxy_id)
    fields: dict[str, Any] = {}
    if p.daily_limit is not None:
        fields["daily_limit"] = p.daily_limit if p.daily_limit > 0 else None
    if p.enabled is not None:
        fields["enabled"] = 1 if p.enabled else 0
    if p.dm_autoreply is not None:
        fields["dm_autoreply"] = 1 if p.dm_autoreply else 0
    if p.ai_auto is not None:
        fields["ai_auto"] = 1 if p.ai_auto else 0
        state.worker.wake()
    if p.dm_templates is not None:
        fields["dm_templates"] = p.dm_templates.strip()[:20000] or None
    if p.ai_prompt is not None:
        fields["ai_prompt"] = p.ai_prompt.strip()[:20000] or None
    if fields:
        await db.update_fields("accounts", account_id, fields)
    await hub.broadcast("account", {"id": account_id})
    return {"ok": True}


@app.post("/api/accounts/{account_id}/resume")
async def resume_account(account_id: int) -> dict[str, Any]:
    await state.breaker.resume_account(account_id)
    result = await state.accounts.check_live(account_id)
    state.worker.wake()
    return result


@app.delete("/api/accounts/{account_id}")
async def delete_account(account_id: int, delete_file: bool = True) -> dict[str, Any]:
    await state.accounts.delete_account(account_id, delete_file)
    return {"ok": True}


# ------------------------------------------------------------------- groups
@app.get("/api/groups")
async def list_groups() -> list[dict[str, Any]]:
    return await state.groups.list_groups()


@app.post("/api/groups")
async def add_group(p: GroupAddPayload) -> dict[str, Any]:
    return await state.groups.add_group(p.chat_ref, p.account_id, p.tag, p.join, p.auto_mode, p.daily_limit)


@app.get("/api/accounts/{account_id}/dialogs")
async def account_dialogs(account_id: int) -> list[dict[str, Any]]:
    """Mọi nhóm tài khoản đang tham gia trên Telegram (để chọn thêm vào phần mềm)."""
    return await state.groups.list_account_dialogs(account_id)


@app.get("/api/join-queue")
async def join_queue_state() -> dict[str, Any]:
    return state.join_queue.snapshot()


@app.post("/api/join-queue/start")
async def join_queue_start(p: JoinQueuePayload) -> dict[str, Any]:
    refs = [r.strip() for r in p.refs.splitlines() if r.strip()]
    return await state.join_queue.start(refs, p.account_ids, min_delay=p.min_delay, max_delay=p.max_delay,
                                        mode=p.mode, per_account_daily=p.per_account_daily,
                                        add_to_groups=p.add_to_groups, tag=p.tag)


@app.post("/api/join-queue/{action}")
async def join_queue_control(action: str) -> dict[str, Any]:
    if action == "pause":
        return await state.join_queue.pause()
    if action == "resume":
        return await state.join_queue.resume()
    if action == "stop":
        return await state.join_queue.stop()
    raise ValueError("Thao tác không hợp lệ")


@app.post("/api/groups/bulk")
async def add_groups_bulk(p: GroupBulkAddPayload) -> dict[str, Any]:
    refs = [r.strip() for r in p.refs.splitlines() if r.strip()]

    async def _run() -> None:
        for i, ref in enumerate(refs):
            try:
                await state.groups.add_group(ref, p.account_id, p.tag, p.join)
            except (GroupError, AccountError) as exc:
                await log_activity(db, "ADD_GROUP", level="WARNING", account_id=p.account_id,
                                   status="FAILED", detail=f"{ref}: {exc}")
            if i < len(refs) - 1:
                await asyncio.sleep(8 if p.join else 3)

    spawn(_run(), "bulk-add-groups")
    return {"started": True, "count": len(refs)}


@app.post("/api/groups/bulk-action")
async def groups_bulk_action(payload: dict[str, Any]) -> dict[str, Any]:
    """Thao tác cho nhiều nhóm cùng lúc."""
    ids = [int(i) for i in payload.get("ids") or [] if str(i).isdigit()]
    if not ids:
        raise ValueError("Chưa chọn nhóm")
    action = payload.get("action")
    value = payload.get("value")
    simple = {
        "enable": {"enabled": True}, "disable": {"enabled": False},
        "auto_on": {"auto_mode": True}, "auto_off": {"auto_mode": False},
        "set_account": {"account_id": value}, "set_tag": {"tag": value},
        "set_limit": {"daily_limit": value},
    }
    if action in simple:
        done = 0
        for gid in ids:
            try:
                await state.groups.update_group(gid, simple[action])
                done += 1
            except (GroupError, HTTPException):
                pass
        state.worker.wake()
        await hub.broadcast("group", {})
        return {"ok": True, "count": done}
    if action == "run":
        started = sum(1 for gid in ids if state.worker.run_group_now(gid))
        return {"ok": True, "count": started}
    if action == "inspect":
        async def _inspect() -> None:
            for i, gid in enumerate(ids):
                try:
                    await state.groups.inspect_group(gid)
                except (GroupError, AccountError) as exc:
                    await log_activity(db, "INSPECT", level="WARNING", group_id=gid, status="FAILED", detail=str(exc))
                if i < len(ids) - 1:
                    await asyncio.sleep(2)
        spawn(_inspect(), "bulk-inspect-groups")
        return {"ok": True, "count": len(ids)}
    if action == "resume":
        for gid in ids:
            await state.breaker.resume_group(gid)
        state.worker.wake()
        return {"ok": True, "count": len(ids)}
    if action == "delete":
        leave = bool(value)
        async def _delete() -> None:
            for gid in ids:
                try:
                    await state.groups.delete_group(gid, leave)
                except Exception as exc:  # noqa: BLE001
                    await log_activity(db, "DELETE_GROUP", level="WARNING", group_id=gid, status="FAILED", detail=str(exc))
                if leave:
                    await asyncio.sleep(3)
            await hub.broadcast("group", {})
        if leave:
            spawn(_delete(), "bulk-delete-groups")
        else:
            await _delete()
        return {"ok": True, "count": len(ids)}
    raise ValueError("Thao tác không hợp lệ")


@app.put("/api/groups/{group_id}")
async def update_group(group_id: int, payload: dict[str, Any]) -> dict[str, Any]:
    result = await state.groups.update_group(group_id, payload)
    state.worker.wake()
    return result


@app.delete("/api/groups/{group_id}")
async def delete_group(group_id: int, leave: bool = False) -> dict[str, Any]:
    await state.groups.delete_group(group_id, leave)
    return {"ok": True}


@app.post("/api/groups/{group_id}/inspect")
async def inspect_group(group_id: int) -> dict[str, Any]:
    return await state.groups.inspect_group(group_id)


@app.get("/api/groups/{group_id}/topics")
async def group_topics(group_id: int, refresh: int = 0) -> list[dict[str, Any]]:
    """Danh sách chủ đề của nhóm Forum. refresh=1 → đọc lại từ Telegram."""
    if refresh:
        await state.groups.refresh_group_topics(group_id)
    return await state.groups.list_topics(group_id)


@app.post("/api/groups/{group_id}/topic")
async def set_group_topic(group_id: int, payload: dict[str, Any]) -> dict[str, Any]:
    """Chọn chủ đề cần đăng cho nhóm (AI + Lịch gửi). topic_id 0/1 = General."""
    group = await state.groups.set_group_topic(group_id, payload.get("topic_id"))
    state.worker.wake()
    return group


@app.get("/api/group-topics")
async def all_group_topics() -> dict[str, list[dict[str, Any]]]:
    """Chủ đề của mọi nhóm Forum (cho form Lịch gửi chọn chủ đề theo từng nhóm)."""
    out: dict[str, list[dict[str, Any]]] = {}
    for r in await db.fetchall(
            "SELECT group_id, topic_id, title, closed, hidden FROM group_topics ORDER BY group_id, topic_id<>1, LOWER(title)"):
        out.setdefault(str(r["group_id"]), []).append(
            {"topic_id": r["topic_id"], "title": r["title"], "closed": r["closed"], "hidden": r["hidden"]})
    return out


@app.post("/api/groups/inspect-all")
async def inspect_all_groups() -> dict[str, Any]:
    spawn(state.groups.inspect_all(), "inspect-all-groups")
    return {"started": True}


@app.post("/api/groups/{group_id}/resume")
async def resume_group(group_id: int) -> dict[str, Any]:
    await state.breaker.resume_group(group_id)
    try:
        group = await state.groups.inspect_group(group_id)
    except GroupError as exc:
        return {"ok": False, "detail": str(exc)}
    state.worker.wake()
    return {"ok": True, "group": group}


@app.post("/api/groups/{group_id}/run")
async def run_group(group_id: int) -> dict[str, Any]:
    group = await db.get_group(group_id)
    if not group:
        raise HTTPException(404, "Nhóm không tồn tại")
    if not group.get("account_id"):
        raise ValueError("Nhóm chưa gán tài khoản phụ trách")
    waiter: asyncio.Future = asyncio.get_running_loop().create_future()
    if not state.worker.run_group_now(group_id, waiter=waiter):
        raise ValueError("Nhóm đang được phân tích")
    # Đợi kết quả để Dashboard báo rõ "đã phân tích xong" (không chặn worker nếu quá lâu).
    try:
        result = await asyncio.wait_for(asyncio.shield(waiter), timeout=150)
    except asyncio.TimeoutError:
        return {"started": True, "status": "RUNNING"}
    if result.get("status") == "DRAFT" and result.get("draft_id"):
        draft = await db.fetchone("SELECT reply_text, status FROM draft_replies WHERE id=?", (result["draft_id"],))
        if draft:
            result.update(reply_text=draft["reply_text"], draft_status=draft["status"])
    return {"started": True, **result}


# ------------------------------------------------------------------- drafts
@app.get("/api/drafts")
async def list_drafts(status: str = "PENDING", limit: int = 100) -> list[dict[str, Any]]:
    limit = max(1, min(500, limit))
    if status == "ALL":
        return await db.fetchall(DRAFT_SELECT + " ORDER BY d.id DESC LIMIT ?", (limit,))
    return await db.fetchall(DRAFT_SELECT + " WHERE d.status=? ORDER BY d.id DESC LIMIT ?", (status, limit))


@app.post("/api/drafts/{draft_id}/approve")
async def approve_draft(draft_id: int, p: DraftApprovePayload) -> dict[str, Any]:
    return await state.worker.approve(draft_id, p.reply_text, actor="web")


@app.post("/api/drafts/{draft_id}/reject")
async def reject_draft(draft_id: int) -> dict[str, Any]:
    return await state.worker.reject(draft_id, actor="web")


@app.post("/api/drafts/approve-all")
async def approve_all_drafts() -> dict[str, Any]:
    n = await state.worker.approve_all(actor="web")
    return {"ok": True, "count": n}


@app.post("/api/drafts/reject-all")
async def reject_all_drafts() -> dict[str, Any]:
    n = await state.worker.reject_all(actor="web")
    return {"ok": True, "count": n}


@app.post("/api/drafts/{draft_id}/retry")
async def retry_draft(draft_id: int) -> dict[str, Any]:
    draft = await db.fetchone("SELECT * FROM draft_replies WHERE id=?", (draft_id,))
    if not draft:
        raise HTTPException(404, "Bản nháp không tồn tại")
    if draft["status"] not in ("FAILED", "EXPIRED", "REJECTED"):
        raise ValueError("Chỉ đưa lại hàng chờ các bản nháp FAILED/EXPIRED/REJECTED")
    await db.update_fields("draft_replies", draft_id,
                           {"status": "PENDING", "error": None, "created_at": now_str(), "decided_at": None})
    await hub.broadcast("draft", await db.fetchone(DRAFT_SELECT + " WHERE d.id=?", (draft_id,)))
    return {"ok": True}


# --------------------------------------------------------------------- logs
@app.get("/api/logs")
async def list_logs(limit: int = 200, level: str = "", event: str = "", before_id: int = 0) -> list[dict[str, Any]]:
    limit = max(1, min(1000, limit))
    where, params = [], []
    if level:
        where.append("l.level=?")
        params.append(level.upper())
    if event:
        where.append("l.event=?")
        params.append(event)
    if before_id:
        where.append("l.id<?")
        params.append(before_id)
    sql = LOG_SELECT + (" WHERE " + " AND ".join(where) if where else "") + " ORDER BY l.id DESC LIMIT ?"
    params.append(limit)
    return await db.fetchall(sql, params)


@app.delete("/api/logs")
async def clear_logs() -> dict[str, Any]:
    await db.update("DELETE FROM activity_logs")
    return {"ok": True}


# ----------------------------------------------------------------- settings
@app.get("/api/settings")
async def get_settings() -> dict[str, Any]:
    data = await db.get_settings()
    protected = bool(data.get("DASHBOARD_PASSWORD_HASH", "").strip())
    for key in SENSITIVE_SETTINGS:
        data.pop(key, None)
    data["DASHBOARD_PROTECTED"] = "1" if protected else "0"
    return data


@app.post("/api/settings")
async def save_settings(payload: dict[str, Any]) -> dict[str, Any]:
    # Không cho ghi khoá nhạy cảm (mật khẩu/secret) qua API cài đặt chung.
    values = {k: v for k, v in payload.items()
              if k in DEFAULT_SETTINGS and k not in SENSITIVE_SETTINGS and k not in INTERNAL_SETTINGS}
    int_keys = {
        "CHECK_INTERVAL_MIN", "CHECK_INTERVAL_MAX", "CONTEXT_MESSAGES", "MIN_NEW_MESSAGES",
        "ACCOUNT_DAILY_LIMIT", "GROUP_DAILY_LIMIT", "ACCOUNT_SEND_GAP_SECONDS", "DRAFT_EXPIRE_HOURS",
        "MAX_PARALLEL_GROUPS", "FLOOD_BUFFER_SECONDS", "HEALTH_CHECK_MINUTES",
        "WORKING_START", "WORKING_END", "ENGAGE_REACTION_RATE", "ENGAGE_REACTION_DAILY_LIMIT",
        "RATE_LIMIT_STRIKES", "RATE_LIMIT_WINDOW_MINUTES", "RATE_LIMIT_PAUSE_HOURS", "PERMISSION_SYNC_MINUTES",
        "AUTO_BACKUP_HOURS", "BACKUP_KEEP", "DRAFT_PURGE_DAYS", "LOG_RETENTION_DAYS",
    }
    for key in int_keys & values.keys():
        try:
            if int(float(values[key])) < 0:
                raise ValueError
        except (TypeError, ValueError) as exc:
            raise ValueError(f"{key} phải là số nguyên không âm") from exc
    if "CONTEXT_MESSAGES" in values and not 10 <= int(float(values["CONTEXT_MESSAGES"])) <= 100:
        raise ValueError("CONTEXT_MESSAGES nên trong khoảng 10–100 (khuyến nghị 20–50)")
    for hk in ("WORKING_START", "WORKING_END"):
        if hk in values and not 0 <= int(float(values[hk])) <= 23:
            raise ValueError(f"{hk} phải trong khoảng 0–23 (giờ)")
    if "ENGAGE_REACTION_RATE" in values and not 0 <= int(float(values["ENGAGE_REACTION_RATE"])) <= 100:
        raise ValueError("ENGAGE_REACTION_RATE phải trong khoảng 0–100 (%)")
    for key in ("RATE_LIMIT_STRIKES", "AUTO_BACKUP_HOURS", "BACKUP_KEEP", "RATE_LIMIT_PAUSE_HOURS"):
        if key in values and int(float(values[key])) < 1:
            raise ValueError(f"{key} phải ≥ 1")
    if "DAILY_REPORT_TIME" in values:
        m = re.match(r"^\s*(\d{1,2})(?::(\d{1,2}))?\s*$", str(values["DAILY_REPORT_TIME"]))
        if not m or int(m.group(1)) > 23 or int(m.group(2) or 0) > 59:
            raise ValueError("Giờ gửi báo cáo phải dạng HH:MM (VD 23:00)")
        values["DAILY_REPORT_TIME"] = f"{int(m.group(1)):02d}:{int(m.group(2) or 0):02d}"
    if "RECONNECT_DELAYS" in values:
        parts = [x for x in re.split(r"[,;\s]+", str(values["RECONNECT_DELAYS"])) if x]
        try:
            nums = [int(float(x)) for x in parts]
        except ValueError as exc:
            raise ValueError("RECONNECT_DELAYS phải là các số giây, VD 10,30,60") from exc
        if not nums or any(n < 1 for n in nums):
            raise ValueError("RECONNECT_DELAYS phải là các số giây ≥ 1, VD 10,30,60")
        values["RECONNECT_DELAYS"] = ",".join(str(n) for n in nums[:8])
    if "REFERENCE_URL" in values:
        values["REFERENCE_URL"] = _clean_reference_url(values["REFERENCE_URL"])
    if "CHECK_INTERVAL_MIN" in values and "CHECK_INTERVAL_MAX" in values:
        if int(float(values["CHECK_INTERVAL_MIN"])) > int(float(values["CHECK_INTERVAL_MAX"])):
            raise ValueError("CHECK_INTERVAL_MIN phải ≤ CHECK_INTERVAL_MAX")
    await db.set_settings(values)
    await log_activity(db, "SETTINGS", status="SAVED", detail=f"Cập nhật {len(values)} cấu hình")
    state.worker.wake()
    return {"ok": True}


@app.post("/api/settings/test-bot")
async def test_bot() -> dict[str, Any]:
    ok, message = await state.notifier.test()
    return {"ok": ok, "message": message}


@app.post("/api/settings/test-ai")
async def test_ai() -> dict[str, Any]:
    ok, message = await state.ai.test_connection()
    return {"ok": ok, "message": message}


# ------------------------------------------------------ cấu hình AI theo nhóm
def _clean_reference_url(raw: Any) -> str:
    """Chuẩn hoá link tài liệu: trống, hoặc 1 URL http(s)/t.me hợp lệ (không khoảng trắng)."""
    url = str(raw or "").strip()
    if not url:
        return ""
    if url.lower().startswith("t.me/"):
        url = "https://" + url
    if not re.match(r"^https?://[^\s/$.?#][^\s]*$", url, re.IGNORECASE):
        raise ValueError("Link tài liệu phải là URL dạng https://... (không chứa khoảng trắng)")
    return url


def _tri_state(raw: Any) -> int | None:
    """'auto'/''/None → None (theo mặc định); '1'/true → 1; '0'/false → 0."""
    value = str(raw if raw is not None else "").strip().lower()
    if value in ("", "auto", "none", "null"):
        return None
    return 1 if value in ("1", "true", "on", "yes") else 0


@app.get("/api/groups/{group_id}/ai")
async def get_group_ai(group_id: int) -> dict[str, Any]:
    group = await db.get_group(group_id)
    if not group:
        raise HTTPException(404, "Nhóm không tồn tại")

    def tri(v: Any) -> str:
        return "auto" if v is None else str(int(v))

    allow, url, reason = resolve_link_policy(group, await db.get_setting("REFERENCE_URL"))
    return {
        "ai_system_prompt": group.get("ai_system_prompt") or "",
        "ai_whitelist": group.get("ai_whitelist") or "",
        "ai_blacklist": group.get("ai_blacklist") or "",
        "reference_url": group.get("reference_url") or "",
        "allow_links": tri(group.get("allow_links")),
        "reactions_enabled": tri(group.get("reactions_enabled")),
        "detected_links_allowed": links_allowed_by_rights(group.get("banned_rights_json")),
        "effective_allow_links": allow,
        "effective_reference_url": url or "",
        "link_reason": reason,
    }


@app.put("/api/groups/{group_id}/ai")
async def set_group_ai(group_id: int, payload: dict[str, Any]) -> dict[str, Any]:
    if not await db.get_group(group_id):
        raise HTTPException(404, "Nhóm không tồn tại")
    fields = {
        "ai_system_prompt": (payload.get("ai_system_prompt") or "").strip() or None,
        "ai_whitelist": (payload.get("ai_whitelist") or "").strip() or None,
        "ai_blacklist": (payload.get("ai_blacklist") or "").strip() or None,
    }
    if "reference_url" in payload:
        fields["reference_url"] = _clean_reference_url(payload.get("reference_url")) or None
    if "allow_links" in payload:
        fields["allow_links"] = _tri_state(payload.get("allow_links"))
    if "reactions_enabled" in payload:
        fields["reactions_enabled"] = _tri_state(payload.get("reactions_enabled"))
    await db.update_fields("groups", group_id, fields)
    await hub.broadcast("group", {"id": group_id})
    return {"ok": True}


# --------------------------------------------------------- mẫu trả lời nhanh
@app.get("/api/canned")
async def list_canned() -> list[dict[str, Any]]:
    return await db.fetchall("SELECT * FROM canned_replies ORDER BY title COLLATE NOCASE")


@app.post("/api/canned")
async def add_canned(payload: dict[str, Any]) -> dict[str, Any]:
    title = (payload.get("title") or "").strip()
    content = (payload.get("content") or "").strip()
    if not title or not content:
        raise ValueError("Cần nhập cả tiêu đề và nội dung mẫu")
    cid = await db.insert(
        "INSERT INTO canned_replies(title, content, created_at) VALUES (?,?,?)",
        (title[:120], content[:2000], now_str()),
    )
    return {"id": cid}


@app.put("/api/canned/{canned_id}")
async def update_canned(canned_id: int, payload: dict[str, Any]) -> dict[str, Any]:
    title = (payload.get("title") or "").strip()
    content = (payload.get("content") or "").strip()
    if not title or not content:
        raise ValueError("Cần nhập cả tiêu đề và nội dung mẫu")
    n = await db.update(
        "UPDATE canned_replies SET title=?, content=? WHERE id=?",
        (title[:120], content[:2000], canned_id),
    )
    if not n:
        raise HTTPException(404, "Mẫu không tồn tại")
    return {"ok": True}


@app.delete("/api/canned/{canned_id}")
async def delete_canned(canned_id: int) -> dict[str, Any]:
    await db.update("DELETE FROM canned_replies WHERE id=?", (canned_id,))
    return {"ok": True}


# ------------------------------------------------------- tự trả lời tin nhắn riêng
@app.get("/api/dm/replies")
async def dm_replies(limit: int = 200) -> list[dict[str, Any]]:
    return await db.fetchall(
        """
        SELECT r.*, COALESCE(a.first_name || COALESCE(' ' || a.last_name, ''), a.phone, a.session_name) AS account_label
        FROM dm_replies r LEFT JOIN accounts a ON a.id=r.account_id
        ORDER BY r.id DESC LIMIT ?
        """, (max(1, min(1000, limit)),))


@app.post("/api/dm/settings")
async def dm_save_settings(payload: dict[str, Any]) -> dict[str, Any]:
    """Chỉ lưu các khoá DM_* (tách riêng khỏi form Cài đặt chung)."""
    values = {k: str(v) for k, v in payload.items() if k.startswith("DM_") and k in DEFAULT_SETTINGS}
    for key in ("DM_COOLDOWN_HOURS", "DM_MAX_AGE_HOURS", "DM_DAILY_LIMIT", "DM_POLL_SECONDS"):
        if key in values:
            try:
                if int(float(values[key])) < 0:
                    raise ValueError
            except (TypeError, ValueError) as exc:
                raise ValueError(f"{key} phải là số nguyên không âm") from exc
    if values.get("DM_AUTOREPLY_ENABLED") == "1" and not split_templates(
            values.get("DM_TEMPLATES", await db.get_setting("DM_TEMPLATES"))) and not await db.fetchval(
            "SELECT COUNT(*) FROM accounts WHERE TRIM(COALESCE(dm_templates, '')) <> ''", (), 0):
        raise ValueError("Nhập ít nhất 1 mẫu tin trả lời (mẫu chung hoặc kịch bản riêng của tài khoản) trước khi bật")
    await db.set_settings(values)
    state.dm.wake()
    return {"ok": True}


# --------------------------------------------------------------- lịch gửi mẫu tin
def _schedule_fields(payload: dict[str, Any]) -> dict[str, Any]:
    name = (payload.get("name") or "").strip()
    templates = (payload.get("templates") or "").strip()
    if not name:
        raise ValueError("Nhập tên lịch gửi")
    if not split_templates(templates):
        raise ValueError("Nhập ít nhất 1 mẫu tin")
    try:
        lo = int(payload.get("interval_min") or 120)
        hi = int(payload.get("interval_max") or lo)
        glo = int(payload.get("gap_min") or 60)
        ghi = int(payload.get("gap_max") or glo)
        limit = int(payload.get("daily_limit") if payload.get("daily_limit") not in (None, "") else 6)
    except (TypeError, ValueError):
        raise ValueError("Thời gian / giới hạn phải là số")
    if lo < 10:
        raise ValueError("Nghỉ giữa các vòng tối thiểu 10 phút để tránh bị Telegram coi là spam")
    if glo < 15:
        raise ValueError("Giãn cách giữa các nhóm tối thiểu 15 giây")
    return {
        "name": name[:120], "templates": templates[:20000],
        "interval_min": lo, "interval_max": max(lo, hi), "daily_limit": max(0, limit),
        "gap_min": glo, "gap_max": max(glo, ghi),
        "respect_hours": 1 if payload.get("respect_hours") else 0,
        "enabled": 1 if payload.get("enabled") else 0,
        "account_id": int(payload["account_id"]) if str(payload.get("account_id") or "").isdigit() else None,
        "ai_rewrite": 1 if payload.get("ai_rewrite") else 0,
    }


async def _schedule_set_topics(post_id: int, topics: Any) -> None:
    """topics = {group_id: topic_id | null}: chủ đề riêng của lịch cho từng nhóm (null = theo nhóm, 1 = General)."""
    if not isinstance(topics, dict):
        return
    for gid_raw, tid_raw in topics.items():
        if not str(gid_raw).lstrip("-").isdigit():
            continue
        gid = int(gid_raw)
        tid = None if tid_raw in (None, "", "null") else int(tid_raw)
        if tid is not None and tid > 1 and not await db.fetchone(
                "SELECT 1 FROM group_topics WHERE group_id=? AND topic_id=?", (gid, tid)):
            raise ValueError(f"Chủ đề #{tid} không thuộc nhóm #{gid} — tải lại danh sách chủ đề rồi chọn lại")
        await db.update("UPDATE scheduled_targets SET topic_id=? WHERE post_id=? AND group_id=?", (tid, post_id, gid))


async def _schedule_set_targets(post_id: int, group_ids: list[Any], account_id: int | None = None) -> None:
    ids = {int(g) for g in group_ids or [] if str(g).strip().lstrip("-").isdigit()}
    if account_id:
        # Lịch chạy riêng 1 tài khoản: chỉ giữ các nhóm mà tài khoản đó đang phụ trách.
        own = {r["id"] for r in await db.fetchall(
            "SELECT id FROM groups WHERE account_id=? UNION SELECT group_id FROM account_groups WHERE account_id=?",
            (account_id, account_id))}
        ids &= own
    if not ids:
        raise ValueError("Chọn ít nhất 1 nhóm nhận tin" + (" thuộc tài khoản đã chọn" if account_id else ""))
    current = {r["group_id"] for r in await db.fetchall(
        "SELECT group_id FROM scheduled_targets WHERE post_id=?", (post_id,))}
    for gid in current - ids:
        await db.update("DELETE FROM scheduled_targets WHERE post_id=? AND group_id=?", (post_id, gid))
    for gid in ids - current:
        if await db.fetchone("SELECT id FROM groups WHERE id=?", (gid,)):
            # Nhóm mới vào hàng chờ của vòng hiện tại, gửi lần lượt theo giãn cách giữa các nhóm.
            await db.insert("INSERT INTO scheduled_targets(post_id, group_id) VALUES (?,?)", (post_id, gid))


@app.get("/api/schedules")
async def list_schedules() -> list[dict[str, Any]]:
    posts = await db.fetchall("SELECT * FROM scheduled_posts ORDER BY id DESC")
    today = today_str()
    for p in posts:
        p["template_count"] = len(split_templates(p["templates"]))
        p["targets"] = await db.fetchall(
            """
            SELECT t.group_id, t.next_run_at, t.last_status, g.title AS group_title,
                   t.topic_id AS own_topic_id, g.is_forum,
                   COALESCE(t.topic_id, g.topic_id) AS topic_id,
                   CASE WHEN COALESCE(t.topic_id, g.topic_id, 1) <= 1
                        THEN (CASE WHEN g.is_forum=1 OR g.topic_title='General' THEN 'General' END)
                        ELSE COALESCE((SELECT gt.title FROM group_topics gt WHERE gt.group_id=t.group_id
                                       AND gt.topic_id=COALESCE(t.topic_id, g.topic_id)), g.topic_title,
                                      '#' || COALESCE(t.topic_id, g.topic_id)) END AS topic_title,
                   (SELECT gt.closed FROM group_topics gt WHERE gt.group_id=t.group_id
                      AND gt.topic_id=COALESCE(t.topic_id, g.topic_id, 1)) AS topic_closed,
                   COALESCE(?, g.account_id) AS account_id,
                   (COALESCE(t.done_round, 0) >= ?) AS round_done,
                   (SELECT COUNT(*) FROM scheduled_sends s WHERE s.post_id=t.post_id AND s.group_id=t.group_id
                      AND substr(s.sent_at,1,10)=?) AS sent_today
            FROM scheduled_targets t LEFT JOIN groups g ON g.id=t.group_id
            WHERE t.post_id=? ORDER BY t.group_id
            """, (p["account_id"], p["round_no"], today, p["id"]))
        p["round_sent"] = sum(1 for t in p["targets"] if t["round_done"])
        p["sent_today"] = sum(int(t["sent_today"] or 0) for t in p["targets"])
        p["sent_total"] = int(await db.fetchval(
            "SELECT COUNT(*) FROM scheduled_sends WHERE post_id=?", (p["id"],), 0))
    return posts


@app.post("/api/schedules")
async def add_schedule(payload: dict[str, Any]) -> dict[str, Any]:
    f = _schedule_fields(payload)
    if f["account_id"] and not await db.fetchone("SELECT id FROM accounts WHERE id=?", (f["account_id"],)):
        raise ValueError("Tài khoản không tồn tại")
    if not payload.get("group_ids"):
        raise ValueError("Chọn ít nhất 1 nhóm nhận tin")
    pid = await db.insert(
        "INSERT INTO scheduled_posts(name, templates, interval_min, interval_max, gap_min, gap_max, daily_limit, "
        "respect_hours, enabled, account_id, ai_rewrite, next_at, created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (f["name"], f["templates"], f["interval_min"], f["interval_max"], f["gap_min"], f["gap_max"], f["daily_limit"],
         f["respect_hours"], f["enabled"], f["account_id"], f["ai_rewrite"], shift_str(30), now_str()))
    try:
        await _schedule_set_targets(pid, payload.get("group_ids"), f["account_id"])
        await _schedule_set_topics(pid, payload.get("topics"))
    except ValueError:
        await db.update("DELETE FROM scheduled_posts WHERE id=?", (pid,))
        raise
    await log_activity(db, "SCHEDULED", status="CREATED", detail=f"Tạo lịch gửi «{f['name']}»")
    state.scheduler.wake()
    return {"id": pid}


@app.put("/api/schedules/{post_id}")
async def update_schedule(post_id: int, payload: dict[str, Any]) -> dict[str, Any]:
    if not await db.fetchone("SELECT id FROM scheduled_posts WHERE id=?", (post_id,)):
        raise HTTPException(404, "Lịch gửi không tồn tại")
    f = _schedule_fields(payload)
    await _schedule_set_targets(post_id, payload.get("group_ids"), f["account_id"])
    await _schedule_set_topics(post_id, payload.get("topics"))
    await db.update_fields("scheduled_posts", post_id, f)
    state.scheduler.wake()
    return {"ok": True}


@app.post("/api/schedules/{post_id}/toggle")
async def toggle_schedule(post_id: int, payload: dict[str, Any]) -> dict[str, Any]:
    enabled = 1 if payload.get("enabled") else 0
    n = await db.update("UPDATE scheduled_posts SET enabled=? WHERE id=?", (enabled, post_id))
    if not n:
        raise HTTPException(404, "Lịch gửi không tồn tại")
    await log_activity(db, "SCHEDULED", status="ON" if enabled else "OFF",
                       detail=f"{'Bật' if enabled else 'Tắt'} lịch gửi #{post_id}")
    state.scheduler.wake()
    return {"ok": True}


@app.post("/api/schedules/{post_id}/run-now")
async def run_schedule_now(post_id: int) -> dict[str, Any]:
    """Bắt đầu gửi ngay nhóm kế tiếp của vòng hiện tại (vẫn tuân thủ giãn cách, Slow Mode, giới hạn/ngày)."""
    if not await db.update("UPDATE scheduled_posts SET next_at=? WHERE id=?", (now_str(), post_id)):
        raise HTTPException(404, "Lịch gửi không tồn tại")
    n = await db.update("UPDATE scheduled_targets SET next_run_at=NULL WHERE post_id=?", (post_id,))
    state.scheduler.wake()
    return {"ok": True, "targets": n}


@app.post("/api/schedules/{post_id}/test")
async def test_schedule_send(post_id: int, payload: dict[str, Any]) -> dict[str, Any]:
    """Gửi NGAY 1 tin thử của lịch vào 1 nhóm/chủ đề; trả về chi tiết lỗi Telegram (nếu có)."""
    try:
        group_id = int(payload.get("group_id"))
    except (TypeError, ValueError):
        raise ValueError("Thiếu nhóm cần test")
    try:
        result = await state.scheduler.test_send(post_id, group_id)
    except asyncio.CancelledError:
        raise
    except Exception as exc:  # noqa: BLE001 — trả nguyên traceback lên cửa sổ kết quả thay vì báo lỗi chung
        import traceback
        tb = traceback.format_exc()
        logging.getLogger("crm.main").error("Test gửi lịch %s → nhóm %s lỗi: %s", post_id, group_id, tb)
        await log_activity(db, "SCHEDULED", level="ERROR", group_id=group_id, status="FAILED",
                           detail=f"Test gửi lịch #{post_id}: lỗi bất ngờ {type(exc).__name__}: {exc} | {tb[-1500:]}"[:2000])
        result = {"ok": False, "source": "tool", "error": f"Lỗi bất ngờ: {type(exc).__name__}: {exc}", "raw": tb[-3000:]}
    await hub.broadcast("schedule", {"id": post_id})
    return result


@app.delete("/api/schedules/{post_id}")
async def delete_schedule(post_id: int) -> dict[str, Any]:
    await db.update("DELETE FROM scheduled_targets WHERE post_id=?", (post_id,))
    await db.update("DELETE FROM scheduled_posts WHERE id=?", (post_id,))
    return {"ok": True}


# ----------------------------------------------------- thống kê & xuất CSV
@app.get("/api/stats/timeseries")
async def stats_timeseries(days: int = 14) -> dict[str, Any]:
    days = max(1, min(60, days))
    sent = await db.fetchall(
        "SELECT substr(sent_at,1,10) AS d, COUNT(*) AS c FROM draft_replies "
        "WHERE status='SENT' AND sent_at IS NOT NULL GROUP BY d ORDER BY d DESC LIMIT ?", (days,))
    analyzed = await db.fetchall(
        "SELECT substr(created_at,1,10) AS d, COUNT(*) AS c FROM activity_logs "
        "WHERE event='ANALYZE' GROUP BY d ORDER BY d DESC LIMIT ?", (days,))
    sent_map = {r["d"]: r["c"] for r in sent}
    analyzed_map = {r["d"]: r["c"] for r in analyzed}
    labels = sorted(set(sent_map) | set(analyzed_map))[-days:]
    top_groups = await db.fetchall(
        "SELECT COALESCE(g.title, g.chat_ref) AS label, COUNT(*) AS c FROM draft_replies d "
        "JOIN groups g ON g.id=d.group_id WHERE d.status='SENT' AND substr(d.sent_at,1,10)=? "
        "GROUP BY d.group_id ORDER BY c DESC LIMIT 10", (today_str(),))
    top_accounts = await db.fetchall(
        "SELECT COALESCE(a.first_name || COALESCE(' ' || a.last_name,''), a.phone, a.session_name) AS label, "
        "COUNT(*) AS c FROM draft_replies d JOIN accounts a ON a.id=d.account_id "
        "WHERE d.status='SENT' AND substr(d.sent_at,1,10)=? GROUP BY d.account_id ORDER BY c DESC LIMIT 10",
        (today_str(),))
    return {
        "labels": labels,
        "sent": [sent_map.get(d, 0) for d in labels],
        "analyzed": [analyzed_map.get(d, 0) for d in labels],
        "top_groups": top_groups,
        "top_accounts": top_accounts,
    }


@app.get("/api/logs/export")
async def export_logs(level: str = "", event: str = "", limit: int = 5000) -> Response:
    limit = max(1, min(50000, limit))
    where, params = [], []
    if level:
        where.append("l.level=?")
        params.append(level.upper())
    if event:
        where.append("l.event=?")
        params.append(event)
    sql = LOG_SELECT + (" WHERE " + " AND ".join(where) if where else "") + " ORDER BY l.id DESC LIMIT ?"
    params.append(limit)
    rows = await db.fetchall(sql, params)
    buf = io.StringIO()
    buf.write("﻿")  # BOM để Excel đọc đúng tiếng Việt
    cols = ["created_at", "level", "event", "account_label", "group_title",
            "topic", "original_message", "reply_text", "status", "detail"]
    writer = csv.writer(buf)
    writer.writerow(["Thời gian", "Mức", "Sự kiện", "Tài khoản", "Nhóm",
                     "Chủ đề", "Tin gốc", "Phản hồi", "Trạng thái", "Chi tiết"])
    for r in rows:
        writer.writerow([r.get(c, "") if r.get(c) is not None else "" for c in cols])
    filename = f"activity_logs_{today_str()}.csv"
    return Response(
        content=buf.getvalue(),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


# ------------------------------------------------------- sao lưu & phục hồi
@app.get("/api/backup")
async def backup() -> Response:
    """Tải về 1 file zip gồm database và toàn bộ file .session."""
    await db.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        if DB_PATH.exists():
            zf.write(DB_PATH, "crm.db")
        for sess in sorted(SESSIONS_DIR.glob("*.session")):
            zf.write(sess, f"sessions/{sess.name}")
    buf.seek(0)
    filename = f"crm_backup_{now_str().replace(':', '-').replace(' ', '_')}.zip"
    await log_activity(db, "BACKUP", status="DONE", detail=f"Tạo bản sao lưu {filename}")
    return Response(
        content=buf.getvalue(),
        media_type="application/zip",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@app.get("/api/backups")
async def list_backups() -> dict[str, Any]:
    """Danh sách bản sao lưu tự động/thủ công trong thư mục backups/ (giữ BACKUP_KEEP bản mới nhất)."""
    return {
        "items": state.maintenance.list_backups(),
        "last_auto": await db.get_setting("LAST_AUTO_BACKUP_AT"),
    }


@app.post("/api/backups/run")
async def run_backup_now() -> dict[str, Any]:
    """Nút "Sao lưu ngay": tạo backups/backup_YYYYMMDD_HHMM.zip và xoay vòng bản cũ."""
    return await state.maintenance.run_backup(source="manual")


@app.get("/api/backups/{name}")
async def download_saved_backup(name: str) -> FileResponse:
    path = state.maintenance.backup_path(name)
    if path is None:
        raise HTTPException(404, "Không tìm thấy bản sao lưu")
    return FileResponse(path, media_type="application/zip", filename=name)


@app.post("/api/maintenance/cleanup")
async def cleanup_now() -> dict[str, Any]:
    return await state.maintenance.run_cleanup_now()


@app.get("/api/report/daily")
async def preview_daily_report() -> dict[str, Any]:
    return {"text": await state.maintenance.build_daily_report()}


@app.post("/api/report/daily/send")
async def send_daily_report_now() -> dict[str, Any]:
    ok = await state.maintenance.send_daily_report()
    if not ok:
        raise HTTPException(400, "Không gửi được báo cáo: kiểm tra ADMIN_BOT_TOKEN / ADMIN_CHAT_ID (đã /start bot chưa?)")
    return {"ok": True}


@app.post("/api/restore")
async def restore(file: UploadFile = File(...)) -> dict[str, Any]:
    """Phục hồi từ file zip sao lưu (ghi đè database + session hiện tại)."""
    raw = await file.read()
    try:
        zf = zipfile.ZipFile(io.BytesIO(raw))
    except zipfile.BadZipFile as exc:
        raise HTTPException(400, "File không phải zip hợp lệ") from exc
    names = zf.namelist()
    if "crm.db" not in names:
        raise HTTPException(400, "File zip không chứa crm.db (không phải bản sao lưu hợp lệ)")

    # Gộp WAL vào DB chính rồi dừng mọi hoạt động trước khi thay thế dữ liệu.
    keep_license = {k: await db.get_setting(k) for k in ("LICENSE_KEY", "LICENSE_ACTIVATED_AT", "LICENSE_LAST_SEEN")}
    await db.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    await stop_engine()
    await state.accounts.disconnect_all()
    await db.close()

    import gc
    gc.collect()  # giúp Windows giải phóng handle file SQLite

    async def _retry_io(fn) -> None:
        last: Exception | None = None
        for _ in range(20):
            try:
                fn()
                return
            except PermissionError as exc:  # Windows giữ handle thêm chút
                last = exc
                await asyncio.sleep(0.4)
        if last:
            raise last

    try:
        # Sao lưu nhanh DB hiện tại (best-effort, bỏ qua nếu vướng).
        bak = DB_PATH.with_suffix(".db.bak")
        if DB_PATH.exists():
            try:
                await _retry_io(lambda: DB_PATH.replace(bak))
            except PermissionError:
                logger.warning("Không tạo được .bak (file đang bận), vẫn tiếp tục phục hồi")
        restored_sessions = 0
        for name in names:
            if name == "crm.db":
                data = zf.read(name)
                await _retry_io(lambda d=data: (DATA_DIR / "crm.db").write_bytes(d))
            elif name.startswith("sessions/") and name.endswith(".session"):
                safe = Path(name).name  # chống path traversal
                data = zf.read(name)
                await _retry_io(lambda d=data, s=safe: (SESSIONS_DIR / s).write_bytes(d))
                restored_sessions += 1
            elif name.startswith("uploads/") and not name.endswith("/"):
                safe = Path(name).name  # chống path traversal
                data = zf.read(name)
                UPLOADS_DIR.mkdir(parents=True, exist_ok=True)
                await _retry_io(lambda d=data, s=safe: (UPLOADS_DIR / s).write_bytes(d))
    finally:
        await db.connect()
        if keep_license["LICENSE_KEY"]:
            await db.set_settings(keep_license)
        await license_info(force=True)
        await start_engine()
    await log_activity(db, "RESTORE", status="DONE",
                       detail=f"Phục hồi DB + {restored_sessions} session từ bản sao lưu")
    return {"ok": True, "sessions": restored_sessions,
            "note": "Đã phục hồi. Nên bấm Check Live/Die để kết nối lại các tài khoản."}


def _port_in_use(host: str, port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.settimeout(0.5)
        return sock.connect_ex((host if host != "0.0.0.0" else "127.0.0.1", port)) == 0


def run() -> None:
    host = os.environ.get("CRM_HOST", "127.0.0.1")
    port = int(os.environ.get("CRM_PORT", "8000"))
    url = f"http://127.0.0.1:{port}"
    open_browser = os.environ.get("CRM_NO_BROWSER", "").strip() not in {"1", "true", "yes"}
    # Tạo sẵn thư mục dữ liệu cạnh file .exe (hoặc cạnh main.py khi chạy từ mã nguồn).
    for folder in (DATA_DIR, SESSIONS_DIR, UPLOADS_DIR, BACKUPS_DIR):
        folder.mkdir(parents=True, exist_ok=True)

    print("=" * 60)
    print("  TeleCRM Copilot — Telegram CRM & AI Support")
    print(f"  Dashboard : {url}")
    print(f"  Dữ liệu   : {BASE_DIR}")
    print("  Đóng cửa sổ này để TẮT phần mềm.")
    print("=" * 60)

    if _port_in_use(host, port):
        print(f"[INFO] Phần mềm đã chạy sẵn trên cổng {port} — chỉ mở lại trình duyệt.")
        if open_browser:
            webbrowser.open(url)
        if FROZEN:
            threading.Event().wait(3)
        return
    if open_browser:
        threading.Timer(1.5, lambda: webbrowser.open(url)).start()
    try:
        uvicorn.run(app, host=host, port=port, reload=False, log_level="info")
    except Exception:  # noqa: BLE001
        logger.exception("Không khởi động được server")
        if FROZEN:
            input("Nhấn Enter để thoát...")


if __name__ == "__main__":
    run()
