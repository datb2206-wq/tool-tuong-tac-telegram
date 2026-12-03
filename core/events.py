"""WebSocket hub + ghi nhật ký hoạt động (activity_logs) và phát realtime."""
from __future__ import annotations

import asyncio
import logging
from typing import Any

from fastapi import WebSocket

from database import Database, now_str

logger = logging.getLogger("crm.events")


class EventHub:
    """Quản lý các kết nối WebSocket của Dashboard và phát sự kiện."""

    def __init__(self) -> None:
        self._clients: set[WebSocket] = set()
        self._lock = asyncio.Lock()

    async def register(self, ws: WebSocket) -> None:
        await ws.accept()
        async with self._lock:
            self._clients.add(ws)

    async def unregister(self, ws: WebSocket) -> None:
        async with self._lock:
            self._clients.discard(ws)

    @property
    def client_count(self) -> int:
        return len(self._clients)

    async def broadcast(self, event_type: str, data: Any) -> None:
        async with self._lock:
            clients = list(self._clients)
        if not clients:
            return
        payload = {"type": event_type, "data": data, "ts": now_str()}
        dead: list[WebSocket] = []
        for ws in clients:
            try:
                await asyncio.wait_for(ws.send_json(payload), timeout=5)
            except Exception:  # noqa: BLE001 - client mất kết nối
                dead.append(ws)
        if dead:
            async with self._lock:
                for ws in dead:
                    self._clients.discard(ws)


hub = EventHub()

LOG_SELECT = """
SELECT l.*,
       COALESCE(a.first_name || COALESCE(' ' || a.last_name, ''), a.phone, a.session_name) AS account_label,
       a.phone AS account_phone,
       g.title AS group_title
FROM activity_logs l
LEFT JOIN accounts a ON a.id = l.account_id
LEFT JOIN groups g ON g.id = l.group_id
"""


async def log_activity(
    db: Database,
    event: str,
    *,
    level: str = "INFO",
    account_id: int | None = None,
    group_id: int | None = None,
    topic: str | None = None,
    original_message: str | None = None,
    reply_text: str | None = None,
    status: str | None = None,
    detail: str | None = None,
) -> dict[str, Any] | None:
    """Ghi 1 dòng nhật ký vào DB và đẩy realtime tới Dashboard."""
    py_level = getattr(logging, level.upper(), logging.INFO)
    logger.log(
        py_level,
        "[%s] acc=%s group=%s status=%s %s",
        event,
        account_id,
        group_id,
        status,
        detail or topic or "",
    )
    try:
        log_id = await db.insert(
            "INSERT INTO activity_logs(created_at, level, event, account_id, group_id, topic, "
            "original_message, reply_text, status, detail) VALUES (?,?,?,?,?,?,?,?,?,?)",
            (
                now_str(),
                level.upper(),
                event,
                account_id,
                group_id,
                topic,
                (original_message or None) and original_message[:2000],
                (reply_text or None) and reply_text[:2000],
                status,
                (detail or None) and detail[:2000],
            ),
        )
        row = await db.fetchone(LOG_SELECT + " WHERE l.id=?", (log_id,))
    except Exception:  # noqa: BLE001
        logger.exception("Không ghi được activity log")
        return None
    await hub.broadcast("log", row)
    return row
