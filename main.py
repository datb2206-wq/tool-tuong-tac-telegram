"""Telegram Multi-Account CRM & AI Support Copilot — FastAPI + WebSocket + background runner.

Chạy:  python main.py   →  mở http://127.0.0.1:8000
"""
from __future__ import annotations

import asyncio
import csv
import io
import logging
import os
import re
import sys
import uuid
import zipfile
from contextlib import asynccontextmanager
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Optional

import uvicorn
from fastapi import FastAPI, File, Form, HTTPException, Request, UploadFile, WebSocket, WebSocketDisconnect
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response
from fastapi.templating import Jinja2Templates
from pydantic import BaseModel, Field

from core.account_manager import AccountError, AccountManager
from core.ai_engine import AIEngine
from core.auth import COOKIE_NAME, create_token, hash_password, verify_password, verify_token
from core.events import LOG_SELECT, hub, log_activity
from core.group_manager import GroupError, GroupManager
from core.safety import AdminNotifier, CircuitBreaker
from core.worker import DRAFT_SELECT, Worker, links_allowed_by_rights, resolve_link_policy
from database import (
    BASE_DIR, DATA_DIR, DB_PATH, DEFAULT_SETTINGS, SESSIONS_DIR, UPLOADS_DIR,
    db, now_str, today_str,
)

# Khoá cài đặt nhạy cảm không cho ghi qua API cài đặt chung.
SENSITIVE_SETTINGS = {"DASHBOARD_PASSWORD_HASH", "AUTH_SECRET"}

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
    state.groups = GroupManager(db, state.accounts, state.breaker)
    state.ai = AIEngine(db)
    state.worker = Worker(db, state.accounts, state.groups, state.ai, state.breaker, state.notifier)
    await state.worker.start()
    await log_activity(db, "SYSTEM", status="STARTED", detail="Hệ thống khởi động")
    try:
        yield
    finally:
        await state.worker.stop()
        for task in list(_bg_tasks):
            task.cancel()
        await asyncio.gather(*_bg_tasks, return_exceptions=True)
        await state.accounts.disconnect_all()
        await state.notifier.close()
        await db.close()


app = FastAPI(title="Telegram CRM & AI Support Copilot", lifespan=lifespan)
templates = Jinja2Templates(directory=str(BASE_DIR / "templates"))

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
    if path in PUBLIC_PATHS or path == "/favicon.ico":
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
    set_proxy: bool = False


class GroupAddPayload(BaseModel):
    chat_ref: str
    account_id: int
    tag: Optional[str] = None
    join: bool = False
    auto_mode: bool = False
    daily_limit: Optional[int] = None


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
    return templates.TemplateResponse(request, "index.html", {"app_title": "Telegram CRM & AI Copilot"})


@app.websocket("/ws")
async def websocket_endpoint(ws: WebSocket) -> None:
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
        "SELECT p.*, (SELECT COUNT(*) FROM accounts a WHERE a.proxy_id=p.id) AS account_count "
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
       a.paused_until, a.pause_reason, a.last_checked, a.created_at,
       p.name AS proxy_name, p.proxy_type AS proxy_type,
       (SELECT COUNT(*) FROM draft_replies d WHERE d.account_id=a.id AND d.status='SENT'
          AND substr(d.sent_at,1,10)=?) AS sent_today,
       (SELECT COUNT(*) FROM groups g WHERE g.account_id=a.id) AS group_count
FROM accounts a LEFT JOIN proxies p ON p.id=a.proxy_id
"""


@app.get("/api/accounts")
async def list_accounts() -> list[dict[str, Any]]:
    return await db.fetchall(ACCOUNT_SELECT + " ORDER BY a.id DESC", (today_str(),))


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
        payload, api_id or None, api_hash or None, int(proxy_id) if proxy_id.strip() else None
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
    started = state.worker.run_group_now(group_id)
    if not started:
        raise ValueError("Nhóm đang được phân tích")
    return {"started": True}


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
    values = {k: v for k, v in payload.items() if k in DEFAULT_SETTINGS and k not in SENSITIVE_SETTINGS}
    int_keys = {
        "CHECK_INTERVAL_MIN", "CHECK_INTERVAL_MAX", "CONTEXT_MESSAGES", "MIN_NEW_MESSAGES",
        "ACCOUNT_DAILY_LIMIT", "GROUP_DAILY_LIMIT", "ACCOUNT_SEND_GAP_SECONDS", "DRAFT_EXPIRE_HOURS",
        "MAX_PARALLEL_GROUPS", "FLOOD_BUFFER_SECONDS", "HEALTH_CHECK_MINUTES",
        "WORKING_START", "WORKING_END", "ENGAGE_REACTION_RATE", "ENGAGE_REACTION_DAILY_LIMIT",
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
    await db.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    await state.worker.stop()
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
    finally:
        await db.connect()
        await state.worker.start()
    await log_activity(db, "RESTORE", status="DONE",
                       detail=f"Phục hồi DB + {restored_sessions} session từ bản sao lưu")
    return {"ok": True, "sessions": restored_sessions,
            "note": "Đã phục hồi. Nên bấm Check Live/Die để kết nối lại các tài khoản."}


if __name__ == "__main__":
    uvicorn.run(
        "main:app",
        host=os.environ.get("CRM_HOST", "127.0.0.1"),
        port=int(os.environ.get("CRM_PORT", "8000")),
        reload=False,
        log_level="info",
    )
